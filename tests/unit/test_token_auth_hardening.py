#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2026-12-01 token 治理加固单测：对账/失效/强制刷新/服务端探活。

不碰真实浏览器与网络：浏览器 getter、探活 hook、HTTP opener 全部注入。
"""
import base64
import json
import time

import pytest

import erp_auth
from erp_auth import (TokenManager, TokenError, TokenConflictError,
                      decode_jwt, probe_token)
from erp_client import ERPClient


def make_jwt(exp_offset, uid="u1"):
    b64 = lambda d: base64.urlsafe_b64encode(
        json.dumps(d).encode()).decode().rstrip("=")
    payload = {"userId": uid, "iss": "jwt_auth0", "exp": int(time.time()) + exp_offset}
    return f"{b64({'alg': 'HS256'})}.{b64(payload)}.{'x' * 32}"


def candidate(tok):
    payload, exp = decode_jwt(tok)
    return [(int(exp), tok, payload)]


class Resp:
    def __init__(self, body, status=200):
        self.status = status
        self._b = json.dumps(body).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ---- probe_token 三态 ----

def test_probe_valid():
    verdict, detail = probe_token("x", opener=lambda *a, **k: Resp({"success": True, "data": {}}))
    assert verdict == "valid" and detail == "ok"


def test_probe_invalid_703():
    verdict, detail = probe_token(
        "x", opener=lambda *a, **k: Resp({"success": False, "errorCode": 703}))
    assert verdict == "invalid" and "703" in detail


def test_probe_unknown_network_must_not_block():
    def boom(*a, **k):
        raise TimeoutError("timeout")
    verdict, detail = probe_token("x", opener=boom)
    assert verdict == "unknown" and "Timeout" in detail


# ---- TokenManager 失效与强制刷新 ----

def test_force_refresh_failure_never_returns_rejected_token(tmp_path, monkeypatch):
    """核心回归：服务端 703 后刷新失败，绝不能降级返回那个被拒绝的 token。"""
    stale = make_jwt(7200)
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(tmp_path / "s"))
    monkeypatch.setattr(erp_auth, "LEGACY_TOKEN_FILE", str(tmp_path / "n"))
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    tm = TokenManager(token=stale, refresh_hook=lambda: None, reconcile=False)
    with pytest.raises(TokenError):
        tm.get(force_refresh=True)


def test_force_refresh_success_replaces_active(tmp_path, monkeypatch):
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(tmp_path / "s"))
    old, fresh = make_jwt(7200), make_jwt(7200)
    tm = TokenManager(token=old, refresh_hook=lambda: fresh, reconcile=False)
    assert tm.get(force_refresh=True) == fresh
    assert tm.get() == fresh


# ---- 浏览器对账 ----

def test_reconcile_same_user_syncs_newer_browser_token(tmp_path, monkeypatch):
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    sf = tmp_path / "secrets"
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(sf))
    local, browser = make_jwt(3600, "same"), make_jwt(7200, "same")
    sf.write_text(local)
    tm = TokenManager(browser_getter=lambda: candidate(browser))
    tok, note = tm.reconcile_browser()
    assert note == "synced" and tok == browser
    assert sf.read_text().strip() == browser


def test_reconcile_different_user_stops(monkeypatch):
    tm = TokenManager(browser_getter=lambda: candidate(make_jwt(7200, "B")))
    monkeypatch.setenv("ERP_QNQUERYSTRING", make_jwt(3600, "A"))
    with pytest.raises(TokenConflictError) as ei:
        tm.reconcile_browser()
    assert "userId" in str(ei.value) and "已中止" in str(ei.value)


def test_reconcile_overrides_stale_env_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(tmp_path / "s"))
    stale = make_jwt(3600, "same")
    browser = make_jwt(7200, "same")
    monkeypatch.setenv("ERP_QNQUERYSTRING", stale)
    tm = TokenManager(browser_getter=lambda: candidate(browser))
    assert tm.get() == browser


def test_reconcile_no_browser_keeps_local(monkeypatch):
    local = make_jwt(3600)
    monkeypatch.setenv("ERP_QNQUERYSTRING", local)
    tm = TokenManager(browser_getter=lambda: [])
    assert tm.get() == local


# ---- ERPClient 端到端（注入 opener / hook） ----

def test_client_703_invalidates_and_sends_fresh_token(tmp_path, monkeypatch):
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(tmp_path / "s"))
    old, fresh = make_jwt(3600), make_jwt(3600)
    sent = []

    def op(req, timeout=None):
        sent.append(req.get_header("Qnquerystring"))
        if len(sent) == 1:
            return Resp({"success": False, "errorCode": 703})
        return Resp({"success": True, "data": {"ok": 1}})

    tm = TokenManager(token=old, refresh_hook=lambda: fresh, reconcile=False)
    c = ERPClient(tm=tm, opener=op, min_interval=0, verify_hook=None)
    r = c.read("/x", {})
    assert r.success is True
    assert sent == [old, fresh]


def test_client_probe_invalid_refreshes_before_first_request(tmp_path, monkeypatch):
    monkeypatch.setattr(erp_auth, "SECRETS_FILE", str(tmp_path / "s"))
    old, fresh = make_jwt(3600), make_jwt(3600)
    seen = []
    verdicts = iter(["invalid", "valid"])

    def verify(tok):
        seen.append(("probe", tok))
        return next(verdicts), "x"

    def op(req, timeout=None):
        seen.append(("send", req.get_header("Qnquerystring")))
        return Resp({"success": True, "data": {}})

    tm = TokenManager(token=old, refresh_hook=lambda: fresh, reconcile=False)
    c = ERPClient(tm=tm, opener=op, min_interval=0, verify_hook=verify)
    assert c.read("/x", {}).success is True
    assert seen == [("probe", old), ("probe", fresh), ("send", fresh)]


def test_client_probe_cached_per_token():
    tok = make_jwt(3600)
    calls = []

    def verify(t):
        calls.append(t)
        return "valid", "ok"

    tm = TokenManager(token=tok, reconcile=False)
    c = ERPClient(tm=tm, opener=lambda *a, **k: Resp({"success": True}),
                  min_interval=0, verify_hook=verify)
    c.read("/a", {})
    c.read("/b", {})
    assert len(calls) == 1
