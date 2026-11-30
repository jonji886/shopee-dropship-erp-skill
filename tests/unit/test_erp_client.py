#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ERPClient 单测（Phase 1）：Token缺失/过期、网络超时、HTTP429/500、非JSON、
业务错误、写请求超时不重放、脱敏。全部注入 fake opener，不碰真实网络。"""
import base64
import json
import time
import urllib.error

import pytest
from erp_client import (ERPClient, AUTH_EXPIRED, RATE_LIMITED, SERVER_ERROR,
                        NETWORK_TIMEOUT, CONNECTION_ERROR, VALIDATION_ERROR,
                        BUSINESS_REJECTED, sanitize)
from erp_auth import TokenManager


def make_jwt(exp_offset):
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg':'HS256'})}.{b64({'exp': int(time.time())+exp_offset})}.{'x'*24}"


VALID = make_jwt(3600)
EXPIRED = make_jwt(-3600)


class Resp:
    def __init__(self, status, body):
        self.status = status
        self._b = body if isinstance(body, bytes) else json.dumps(body).encode()

    def read(self):
        return self._b

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def tm_for(tok):
    return TokenManager(token=tok)


def client(opener, tok=VALID, **kw):
    kw.setdefault("min_interval", 0)
    kw.setdefault("backoff", (0, 0, 0))
    kw.setdefault("jitter", 0)
    kw.setdefault("max_retries", 2)
    return ERPClient(tm=tm_for(tok), opener=opener, **kw)


def test_no_token():
    c = client(lambda *a, **k: Resp(200, {"success": True}), tok="")
    # TokenManager(token="") 无有效 token → get() 走 refresh/fallback，最终 TokenError
    c.tm = TokenManager(token="", refresh_hook=None)
    # 屏蔽真实文件/env 影响
    import erp_auth
    c.tm._load_raw = lambda: ("", "none")
    r = c.read("/x", {})
    assert r.success is False and r.error_type == AUTH_EXPIRED


def test_expired_token_classified():
    def op(req, timeout=None):
        return Resp(200, {"success": False, "errorCode": 703, "errorMessage": "登录失效"})
    c = client(op)
    c.tm._try_refresh = lambda: None  # 禁刷新，观察分类
    r = c.read("/x", {})
    assert r.success is False and r.error_type == AUTH_EXPIRED
    assert "703" in (r.error_message or "") or "失效" in (r.error_message or "")


def test_http_429_retry_then_rate_limited():
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        raise urllib.error.HTTPError("u", 429, "Too Many", {}, None)
    r = client(op, max_retries=2).read("/x", {})
    assert r.success is False and r.error_type == RATE_LIMITED
    assert calls["n"] == 3  # 初次 + 2 次重试（429 属可重试）


def test_http_500_retry_then_server_error():
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        return Resp(500, {"error": "boom"})
    r = client(op, max_retries=2).read("/x", {})
    assert r.success is False and r.error_type == SERVER_ERROR
    assert calls["n"] == 3


def test_network_timeout_read_retries():
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        raise TimeoutError("read timeout")
    r = client(op, max_retries=2).read("/x", {})
    assert r.success is False and r.error_type in (NETWORK_TIMEOUT, CONNECTION_ERROR)
    assert calls["n"] == 3  # 读请求可重试


def test_write_timeout_no_replay_and_recovery_flag():
    """核心安全约束：写请求发出后超时/连接错误 → 不重放，recovery_required=True。"""
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        raise TimeoutError("read timeout")
    r = client(op, max_retries=3).write("/item/distribute/batchPublish", {})
    assert r.success is False
    assert r.recovery_required is True
    assert r.retryable is False
    assert calls["n"] == 1  # 绝不重复提交


def test_write_rate_limited_no_replay():
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        return Resp(200, {"success": False, "errorCode": 707, "errorMessage": "操作过于频繁"})
    r = client(op, max_retries=3).write("/item/center/updateErpItemByNumIid", {})
    assert r.success is False and r.error_type == RATE_LIMITED
    assert r.recovery_required is True
    assert calls["n"] == 1  # 写请求限流也不自动重放（保守）


def test_non_json_validation_error():
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        return Resp(200, b"<html>captcha</html>")  # 反爬验证页
    r = client(op, max_retries=1).read("/x", {})
    assert r.success is False and r.error_type == VALIDATION_ERROR


def test_business_rejected():
    def op(req, timeout=None):
        return Resp(200, {"success": False, "errorCode": 9001, "errorMessage": "商品详情图片不能为空"})
    r = client(op).read("/x", {})
    assert r.success is False and r.error_type == BUSINESS_REJECTED
    assert r.error_code == 9001


def test_success_returns_data():
    def op(req, timeout=None):
        return Resp(200, {"success": True, "data": {"list": [1, 2, 3]}})
    r = client(op).read("/x", {})
    assert r.success is True and r.data["list"] == [1, 2, 3]


def test_read_707_backoff_retry_success():
    """读请求：先 707 一次，随后成功——验证自动退避重试。"""
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return Resp(200, {"success": False, "errorCode": 707, "errorMessage": "频繁"})
        return Resp(200, {"success": True, "data": {"ok": 1}})
    r = client(op, max_retries=2).read("/x", {})
    assert r.success is True and calls["n"] == 2


def test_auth_703_retry_with_refresh_once():
    """token 过期触发一次刷新，刷新成功后重试命中。"""
    calls = {"n": 0}

    def op(req, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return Resp(200, {"success": False, "errorCode": 703, "errorMessage": "失效"})
        return Resp(200, {"success": True, "data": {}})
    c = client(op)
    c.tm._try_refresh = lambda: VALID  # 模拟刷新链成功返回新 token
    r = c.read("/x", {})
    assert r.success is True and calls["n"] == 2


def test_sanitize_redacts_jwt_and_cookie():
    secret = make_jwt(3600)
    out = sanitize(f"header {secret} tail qnquerystring: abc Cookie: xyz=1")
    assert "[REDACTED" in out
    assert secret not in out


def test_logs_never_contain_token(monkeypatch, capsys):
    """客户端 verbose 日志/错误信息不得出现 token 明文。"""
    def op(req, timeout=None):
        return Resp(200, {"success": False, "errorCode": 703, "errorMessage": "token expired"})
    c = client(op, verbose=True)
    c.tm._try_refresh = lambda: None
    r = c.read("/x", {})
    captured = capsys.readouterr()
    assert VALID not in captured.out + captured.err
