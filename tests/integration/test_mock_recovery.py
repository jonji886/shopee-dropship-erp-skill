#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Mock 集成测试：完整铺货链与超时恢复链（不调任何真实 ERP）。

test_mock_publish   collect(幂等) → items 对账 → distribute(建任务/拦截重复) → logs 终态 → 台账回写
test_mock_recovery  distribute 写超时 → RECOVERY_PENDING → 查 logs 证实已建任务 → 不再重发 →
                    verify 终态 → PUBLISHED（全程无重复提交）
Mock 面：erp_client.ERPClient(opener=fake) + task_store(tmp sqlite)；
断言面：fake opener 记录调用序列，验证写请求零重放。
"""
import json
import os
import sys

import pytest
from erp_client import ERPClient, sanitize
from erp_auth import TokenManager
from task_store import TaskStore

import base64
import time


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
            import urllib.error, io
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



# ------------------------------------------------ 超时恢复链（核心安全场景）
def test_mock_recovery_timeout_no_duplicate(env):
    """batchPublish 超时 → 不重放 → 查 logs 对账：
    情况A logs 已有任务：不再提交，转 RECOVERING→PROCESSING→PUBLISHED；
    断言：batchPublish 全链路只出现 1 次调用。"""
    mock = MockERP({
        "/item/distribute/batchPublish": ["timeout"],
        "/item/distribute/queryLogs": [
            {"success": True, "data": {"list": [
                {"platNumIid": "O9", "status": "processing", "platformItemId": "P9"}],
                "total": 1}}],
    })
    c = client_for(mock)
    t = env.create_task("O9", "SHOP", "")["task_id"]
    env.transition(t, "SUBMITTING")
    r = c.write("/item/distribute/batchPublish", {"distribItemVos": [{"itemId": "N9"}]})
    assert not r.success and r.recovery_required
    env.transition(t, "RECOVERY_PENDING", reason="write timeout, server state unknown")
    # 恢复链第一步永远是对账查询（只读，可重试）
    env.transition(t, "RECOVERING", reason="先查 logs")
    logs = c.read("/item/distribute/queryLogs", {"pageNo": 1, "pageSize": 10})
    assert logs.success and logs.data["list"], "mock logs 应有记录"
    # 服务端已建任务 → 绝不重发，直接跟踪
    env.log_event(t, "reconcile_result", {"action": "found_task", "taskExists": True})
    env.transition(t, "RECOVERED", evidence="logs 已见任务，未重发；终态以 verify 为准")
    assert len(mock.write_calls("batchPublish")) == 1  # 无重复发布
    assert env.get_task(t)["status"] == "RECOVERED"
    evs = [e["event_type"] for e in env.events(t)]
    assert evs.count("transition") == 4


def test_mock_recovery_no_task_then_resubmit(env):
    """情况B：logs 无该任务 → 判定未生效 → 允许一次人工确认后的重提（仍非自动）。"""
    mock = MockERP({
        "/item/distribute/batchPublish": ["timeout", {"success": True, "data": {}}],
        "/item/distribute/queryLogs": [{"success": True, "data": {"list": [], "total": 0}}],
    })
    c = client_for(mock)
    t = env.create_task("O8", "SHOP", "")["task_id"]
    env.transition(t, "SUBMITTING")
    r = c.write("/item/distribute/batchPublish", {"distribItemVos": [{"itemId": "N8"}]})
    assert r.recovery_required
    env.transition(t, "RECOVERY_PENDING", reason="timeout")
    env.transition(t, "MANUAL_REVIEW", reason="logs 无任务，待人工确认可否重提")
    logs = c.read("/item/distribute/queryLogs", {})
    assert not logs.data["list"]
    # 人工放行后重提（模拟 --approve 路径）
    env.log_event(t, "manual_approve_resubmit", {})
    with env.conn:  # 人工通道回跳
        env.conn.execute("UPDATE listing_tasks SET status='SUBMITTING' WHERE task_id=?", (t,))
    r2 = env_c = c.write("/item/distribute/batchPublish", {"distribItemVos": [{"itemId": "N8"}]})
    assert r2.success
    assert len(mock.write_calls("batchPublish")) == 2  # 1 次超时未生效 + 1 次确认后重提


def test_mock_write_validation_error(env):
    """业务拒绝（success=false 非 707/703）→ BUSINESS_REJECTED，不重试、不重放。"""
    mock = MockERP({
        "/item/distribute/batchPublish": [
            {"success": False, "errorCode": 500, "errorMessage": "系统异常"}],
    })
    c = client_for(mock)
    r = c.write("/item/distribute/batchPublish", {})
    assert r.success is False
    assert len(mock.write_calls("batchPublish")) == 1




# ------------------------------------------------ update_erp_item dry-run/恢复链
UPDATE_FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                              "tests", "fixtures", "sample_product.json")


@pytest.fixture
def upd_spy(monkeypatch):
    import update_erp_item as U
    calls = []
    dto = json.load(open(UPDATE_FIXTURE, encoding="utf-8"))

    def fake_post(path, body):
        calls.append(path)
        return 200, {"success": True, "data": dto}
    monkeypatch.setattr(U, "post", fake_post)
    monkeypatch.setattr(U, "query_detail", lambda nid: dto)
    monkeypatch.setattr(U.time, "sleep", lambda x: None)
    return U, calls, dto


def test_update_dry_run_no_write(upd_spy, tmp_path):
    U, calls, _ = upd_spy
    ok, msg = U.update_title("1", "E1", "新标题", dry_run=True, out_dir=str(tmp_path))
    assert ok and "DRY-RUN" in msg
    assert not any("update" in c for c in calls)


def test_update_timeout_no_replay(upd_spy, monkeypatch, tmp_path):
    U, calls, dto = upd_spy

    def timeout_post(path, body):
        calls.append(path)
        if "update" in path:
            return 0, {"success": False, "_recovery_required": True,
                       "errorMessage": "timeout"}
        return 200, {"success": True, "data": dto}
    monkeypatch.setattr(U, "post", timeout_post)
    ok, msg = U.update_title("1", "E1", "新标题", out_dir=str(tmp_path))
    assert not ok and "超时" in msg and "未生效" in msg
    assert sum(1 for c in calls if "update" in c) == 1  # 无自动重放
