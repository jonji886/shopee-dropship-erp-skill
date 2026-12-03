#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T3 集成：erp_api_client._post 委托 ERPClient 后的四命令 Mock 冒烟。

覆盖：
  token    ensure_token 走有效 env token（不触发刷新链）；
  items    读路径 707 自动重试（ERPClient 读语义）→ CSV 列名契约不变；
  collect  写路径超时 → recovery 分支显式提示 + exit(4)，写请求零重放；
  distribute 正常链（台账 created→SUBMITTING→SUBMITTED）+ 写超时链
           （本批任务落 RECOVERY_PENDING，exit(4)，batchPublish 只发一次）。
Mock 面与 test_mock_publish 相同：可编程 opener（routes 逐次弹出）。
"""
import base64
import csv
import io
import json
import sys
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

import erp_api_client as E
import task_store as ts_mod
from erp_client import ERPClient
from erp_auth import TokenManager
from task_store import TaskStore


def make_jwt(off=3600):
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg':'HS256'})}.{b64({'exp': int(time.time())+off})}.{'x'*24}"


class MockERP:
    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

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


OK = {"success": True}


@pytest.fixture
def mock_env(tmp_path, monkeypatch):
    """token/items 命令共用桩：ERPClient 单例注入 + 台账换 tmp DB。"""
    tok = make_jwt()
    monkeypatch.setenv("ERP_QNQUERYSTRING", tok)
    monkeypatch.setenv("ERP_TOKEN", tok)
    erp_client_mod = sys.modules["erp_client"]
    captured = {}

    def install(routes, **kw):
        mock = MockERP(routes)
        kw.setdefault("min_interval", 0)
        kw.setdefault("max_retries", 2)
        kw.setdefault("backoff", (0, 0))
        kw.setdefault("jitter", 0)
        c = ERPClient(tm=TokenManager(token=tok), opener=mock, **kw)
        captured["mock"] = mock
        monkeypatch.setattr(erp_client_mod, "_default_client", c)
        return mock

    store = TaskStore(str(tmp_path / "t3.sqlite"))
    monkeypatch.setattr(ts_mod, "TaskStore", lambda *a, **k: store)
    yield install, captured, store
    store.close()


def args_for(out, **kw):
    ns = SimpleNamespace(token="", out=str(out), ids="", ids_file="", page=1, size=100,
                         unclaimed=False, limit=None, shop="", force=False, category_map="")
    for k, v in kw.items():
        setattr(ns, k, v)
    return ns


# ---------------- token ----------------
def test_token_ensure_valid(mock_env, tmp_path, monkeypatch):
    # 探活是新增的服务端校验，此用例只测 env token 有效即返回，桩掉网络。
    monkeypatch.setattr(E, "probe_token", lambda tok: ("valid", "ok"))
    E.ensure_token(args_for(tmp_path))  # env token 有效即返回，不刷新不 exit


# ---------------- items（读语义：707 自动重试） ----------------
def test_items_retry_then_contract(mock_env, tmp_path):
    mock = mock_env[0]({
        "/item/center/queryErpItemListPage": [
            {"success": False, "errorCode": 707, "errorMessage": "操作过于频繁"},
            {**OK, "data": {"list": [{"platNumIid": "O1", "numIid": "N1", "title": "t",
                                      "itemSourceLinks": [{"sourceLink": "u"}]}],
                            "total": 1}},
        ]})
    E.cmd_items(args_for(tmp_path, ids="O1"))
    assert len(mock.calls) == 2          # 读请求允许重试
    assert mock.calls[0][0] == mock.calls[1][0]
    rows = list(csv.DictReader(open(tmp_path / "shared_goods.csv", encoding="utf-8-sig")))
    assert rows[0]["货源ID"] == "O1" and rows[0]["ERP内部ID"] == "N1"  # CLI 契约列名不变


# ---------------- collect（写超时：不重放 + 显式 recovery） ----------------
def test_collect_write_timeout_no_replay(mock_env, tmp_path):
    mock = mock_env[0]({"/item/center/batchPluginCollectItem": ["timeout"]})
    with pytest.raises(SystemExit) as ex:
        E.cmd_collect(args_for(tmp_path, ids="O1,O2"))
    assert ex.value.code == 4
    assert len(mock.write_calls("batchPluginCollectItem")) == 1  # 绝不重放


def test_collect_happy(mock_env, tmp_path):
    mock = mock_env[0]({"/item/center/batchPluginCollectItem":
                        [{**OK, "data": {"collectSuccessNum": 2, "collectFailNum": 0,
                                         "collectSkipNum": 0}}]})
    E.cmd_collect(args_for(tmp_path, ids="O1,O2"))
    assert len(mock.write_calls("batchPluginCollectItem")) == 1
    assert (tmp_path / "collect_result.csv").exists()


# ---------------- distribute ----------------
D_ROUTES_OK = {
    "/item/center/queryErpItemListPage": [
        {**OK, "data": {"list": [{"platNumIid": "O1", "numIid": "N1"}]}}],
    "/index/platformShop/getPlatformShops": [
        {**OK, "data": {"list": [{"sellerId": "S1", "sellerNick": "m",
                                  "shopType": "SHOPEE_MERCHANT",
                                  "status": 1, "tokenStatus": 1, "enableStatus": 1}]}}],
    "/item/distribute/batchPublish": [{**OK, "data": {}}],
}


def _write_category_map(tmp_path, mapping):
    p = tmp_path / "category_map.json"
    p.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    return str(p)


def test_distribute_requires_category_map(mock_env, tmp_path):
    """2026-12-03 Wrong Product Category 回归锁：空类目必须在任何写请求前被拒。"""
    mock = mock_env[0](D_ROUTES_OK)
    with pytest.raises(SystemExit) as ex:
        E.cmd_distribute(args_for(tmp_path, ids="O1"))
    assert "缺少 --category-map" in str(ex.value.code)
    assert len(mock.write_calls("batchPublish")) == 0


def test_distribute_rejects_partial_category_map(mock_env, tmp_path):
    mock = mock_env[0](D_ROUTES_OK)
    cmap = _write_category_map(tmp_path, {"O1": {"categoryIds": "1,2", "categoryNames": "配饰,发饰"}})
    with pytest.raises(SystemExit):
        E.cmd_distribute(args_for(tmp_path, ids="O1,O2", category_map=cmap))
    assert len(mock.write_calls("batchPublish")) == 0


def test_distribute_happy_ledger_chain(mock_env, tmp_path):
    store = mock_env[2]
    mock = mock_env[0](D_ROUTES_OK)
    cmap = _write_category_map(tmp_path, {"O1": {"categoryIds": "1,2", "categoryNames": "配饰,发饰"}})
    E.cmd_distribute(args_for(tmp_path, ids="O1", category_map=cmap))
    assert len(mock.write_calls("batchPublish")) == 1
    body = mock.write_calls("batchPublish")[0][1]
    assert body["distribItemVos"][0]["categoryIds"] == "1,2"
    assert body["distribItemVos"][0]["categoryNames"] == "配饰,发饰"
    t = store.find_by_offer("O1")[-1]
    assert t["status"] == "SUBMITTED"
    assert [e["event_type"] for e in store.events(t["task_id"])][:3] == \
        ["created", "transition", "transition"]


def test_distribute_write_timeout_recovery_pending(mock_env, tmp_path):
    store = mock_env[2]
    routes = {k: v for k, v in D_ROUTES_OK.items()}
    routes["/item/distribute/batchPublish"] = "timeout"
    mock = mock_env[0](routes)
    cmap = _write_category_map(tmp_path, {"O1": {"categoryIds": "1,2", "categoryNames": "配饰,发饰"}})
    with pytest.raises(SystemExit) as ex:
        E.cmd_distribute(args_for(tmp_path, ids="O1", category_map=cmap))
    assert ex.value.code == 4
    assert len(mock.write_calls("batchPublish")) == 1      # 写请求零重放（红线）
    t = store.find_by_offer("O1")[-1]
    assert t["status"] == "RECOVERY_PENDING"               # 占用拦截防盲目重提
