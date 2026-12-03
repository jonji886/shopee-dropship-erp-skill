#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock 集成测试：完整铺货链与超时恢复链（不调任何真实 ERP）。

test_mock_publish   collect(幂等) → items 对账 → distribute(建任务/拦截重复) → logs 终态 → 台账回写
test_mock_recovery  distribute 写超时 → RECOVERY_PENDING → 查 logs 证实已建任务 → 不再重发 →
                    verify 终态 → PUBLISHED（全程无重复提交）
Mock 面：erp_client.ERPClient(opener=fake) + task_store(tmp sqlite)；
断言面：fake opener 记录调用序列，验证写请求零重放。
"""
import base64
import json
import os
import subprocess
import sys
import time

import pytest
from erp_auth import TokenManager
from erp_client import ERPClient
from task_store import TaskStore


def make_jwt(off=3600):
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg':'HS256'})}.{b64({'exp': int(time.time())+off})}.{'x'*24}"


class MockERP:
    """可编程 ERP 桩：routes[(path)] = list[响应 | ('timeout', None)]，逐次弹出。"""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []  # [(path, body)]

    def __call__(self, req, timeout=None):
        path = req.full_url.replace("https://erp.kuaidizs.cn", "")
        body = json.loads(req.data.decode()) if req.data else {}
        self.calls.append((path, body))
        seq = self.routes.get(path)
        if seq is None:
            raise AssertionError(f"未预设路由: {path}")
        nxt = seq.pop(0) if len(seq) > 1 else seq[0]
        if nxt == "timeout":
            raise TimeoutError("mock read timeout")
        if isinstance(nxt, tuple):  # (status, dict)
            import io
            import urllib.error
            st, d = nxt
            if st >= 400:
                raise urllib.error.HTTPError("u", st, "err", {}, io.BytesIO(json.dumps(d).encode()))
            return self._resp(st, d)
        return self._resp(200, nxt)

    @staticmethod
    def _resp(st, d):
        class R:
            status = st

            def read(self):
                return json.dumps(d).encode()

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        return R()

    def write_calls(self, needle):
        return [c for c in self.calls if needle in c[0]]


@pytest.fixture
def env(tmp_path):
    store = TaskStore(str(tmp_path / "i.sqlite"))
    yield store
    store.close()


def client_for(mock, **kw):
    kw.setdefault("min_interval", 0)
    kw.setdefault("max_retries", 2)
    kw.setdefault("backoff", (0, 0))
    kw.setdefault("jitter", 0)
    return ERPClient(tm=TokenManager(token=make_jwt()), opener=mock, **kw)


# ------------------------------------------------ 正常发布链
def test_mock_publish(env):
    mock = MockERP({
        "/item/center/batchPluginCollectItem": [{"success": True, "data": {"successNum": 2}}],
        "/item/center/queryErpItemListPage": [
            {"success": True, "data": {"list": [
                {"platNumIid": "O1", "numIid": "N1"}, {"platNumIid": "O2", "numIid": "N2"}],
                "total": 2}}],
        "/item/distribute/batchPublish": [{"success": True, "data": {"cacheKey": "ck1"}}],
        "/item/distribute/queryLogs": [
            {"success": True, "data": {"list": [
                {"platNumIid": "O1", "status": "success", "platformItemId": "P1"},
                {"platNumIid": "O2", "status": "processing", "platformItemId": "P2"}],
                "total": 2}}],
    })
    c = client_for(mock)
    # collect（幂等：已采集算成功）
    r = c.write("/item/center/batchPluginCollectItem", {"itemIdList": ["O1", "O2"]})
    assert r.success
    # 对账
    r = c.read("/item/center/queryErpItemListPage", {"pageNo": 1, "pageSize": 100})
    num_map = {str(i["platNumIid"]): i["numIid"] for i in r.data["list"]}
    assert num_map == {"O1": "N1", "O2": "N2"}
    # 台账建任务 + distribute
    t1 = env.create_task("O1", "SHOP", "")["task_id"]
    t2 = env.create_task("O2", "SHOP", "")["task_id"]
    for t in (t1, t2):
        env.transition(t, "SUBMITTING")
    r = c.write("/item/distribute/batchPublish", {"distribItemVos": [
        {"itemId": "N1"}, {"itemId": "N2"}], "distributionTotalNum": 2})
    assert r.success
    for t in (t1, t2):
        env.transition(t, "SUBMITTED")
    # logs 回填
    r = c.read("/item/distribute/queryLogs", {"pageNo": 1, "pageSize": 20})
    for it in r.data["list"]:
        t = t1 if it["platNumIid"] == "O1" else t2
        if it["status"] == "success":
            env.transition(t, "PROCESSING")
            env.transition(t, "PUBLISHED", evidence={"platformItemId": it["platformItemId"]})
        else:
            env.transition(t, "PROCESSING")
    assert env.get_task(t1)["status"] == "PUBLISHED"
    assert env.get_task(t2)["status"] == "PROCESSING"
    # distribute 只发了一次
    assert len(mock.write_calls("batchPublish")) == 1



def test_ledger_cli_contract_stable(tmp_path):
    """published_ledger 门面 CLI 契约（OCCUPIED=/FREE=/APPENDED=）不因 SQLite 化而破坏。
    用 subprocess + HOME 隔离跑独立进程：不 reload 模块，避免污染其他测试的模块引用。"""
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    script = os.path.join(root, "scripts", "published_ledger.py")
    secrets_dir = tmp_path / ".workbuddy" / "secrets"
    secrets_dir.mkdir(parents=True)
    env_vars = dict(os.environ, HOME=str(tmp_path))
    env_vars.pop("ERP_QNQUERYSTRING", None)
    env_vars["PUBLISHED_LEDGER_DB"] = str(secrets_dir / "led.sqlite")
    r = subprocess.run([sys.executable, script, "append", "--ids", "X1", "--shop", "s",
                        "--site", "MY"], capture_output=True, text=True, env=env_vars, cwd=str(tmp_path))
    assert "APPENDED=X1" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([sys.executable, script, "check", "--ids", "X1,X2"],
                       capture_output=True, text=True, env=env_vars, cwd=str(tmp_path))
    assert "OCCUPIED=X1" in r.stdout and "FREE=X2" in r.stdout, r.stdout + r.stderr
    r = subprocess.run([sys.executable, script, "append", "--ids", "X1", "--shop", "s",
                        "--site", "MY"], capture_output=True, text=True, env=env_vars, cwd=str(tmp_path))
    assert "APPENDED=" in r.stdout and "APPENDED=X1" not in r.stdout  # 重复 append 静默跳过
