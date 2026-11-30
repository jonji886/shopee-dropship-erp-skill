#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""token 管理单测（Phase 1）：优先级/迁移/过期/脱敏。不落真实文件——tmp_path。"""
import base64
import json
import os
import time

import pytest
from erp_auth import TokenManager, TokenError, decode_jwt, token_state, save_token


def make_jwt(exp_offset):
    payload = {"userId": "test", "exp": int(time.time()) + exp_offset}
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg':'HS256'})}.{b64(payload)}.{'x'*32}"


@pytest.fixture
def env_token(monkeypatch):
    tok = make_jwt(7200)
    monkeypatch.setenv("ERP_QNQUERYSTRING", tok)
    return tok


def test_decode_and_state(env_token):
    payload, exp = decode_jwt(env_token)
    assert payload["userId"] == "test"
    # <24h 按设计归为 expiring（临近过期仍可用，见 TokenManager.get）
    state, rem = token_state(env_token)
    assert state == "expiring" and 3600 < rem <= 7200
    long_tok = make_jwt(172800)  # 48h
    assert token_state(long_tok)[0] == "valid"


def test_invalid_jwt_unknown():
    state, rem = token_state("not.a.jwt")
    assert state == "unknown"


def test_env_priority_over_files(tmp_path, monkeypatch):
    good = make_jwt(7200)
    monkeypatch.setenv("ERP_QNQUERYSTRING", good)
    sf = tmp_path / "secrets_file"
    sf.write_text(make_jwt(7200)[:-3] + "ZZZ")  # 不同值
    tm = TokenManager()
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(sf))
    assert tm.get() == good  # env 优先


def test_secrets_fallback_and_legacy_migration(tmp_path, monkeypatch):
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    legacy = tmp_path / "erp_token.txt"
    good = make_jwt(7200)
    legacy.write_text(good)
    sf = tmp_path / "erp_qnquerystring"
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(sf))
    monkeypatch.setattr(tm_mod, "LEGACY_TOKEN_FILE", str(legacy))
    tm = TokenManager()
    assert tm.get() == good
    assert sf.read_text().strip() == good  # 已迁移
    assert os.stat(sf).st_mode & 0o077 == 0  # 600，无组/其他权限


def test_expired_raises_guidance(tmp_path, monkeypatch):
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    sf = tmp_path / "erp_qnquerystring"
    sf.write_text(make_jwt(-100))
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(sf))
    monkeypatch.setattr(tm_mod, "LEGACY_TOKEN_FILE", str(tmp_path / "none.txt"))
    tm = TokenManager()
    with pytest.raises(TokenError) as ei:
        tm.get()
    msg = str(ei.value)
    assert "已过期" in msg and "登录" in msg
    assert make_jwt(-100)[:20] not in msg  # 不泄露 token 明文


def test_refresh_hook_success(tmp_path, monkeypatch):
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    sf = tmp_path / "erp_qnquerystring"
    sf.write_text(make_jwt(-100))
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(sf))
    monkeypatch.setattr(tm_mod, "LEGACY_TOKEN_FILE", str(tmp_path / "none.txt"))
    fresh = make_jwt(3600)
    tm = TokenManager(refresh_hook=lambda: fresh)
    assert tm.get() == fresh
    assert sf.read_text().strip() == fresh  # 刷新后回写


def test_refresh_hook_garbage_ignored(tmp_path, monkeypatch):
    """刷新链返回过期/非法 token 不得被采纳。"""
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    sf = tmp_path / "erp_qnquerystring"
    sf.write_text(make_jwt(-100))
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(sf))
    monkeypatch.setattr(tm_mod, "LEGACY_TOKEN_FILE", str(tmp_path / "none.txt"))
    tm = TokenManager(refresh_hook=lambda: make_jwt(-50))
    with pytest.raises(TokenError):
        tm.get()


def test_missing_everywhere(tmp_path, monkeypatch):
    monkeypatch.delenv("ERP_QNQUERYSTRING", raising=False)
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    tm_mod = __import__("erp_auth")
    monkeypatch.setattr(tm_mod, "SECRETS_FILE", str(tmp_path / "a"))
    monkeypatch.setattr(tm_mod, "LEGACY_TOKEN_FILE", str(tmp_path / "b"))
    with pytest.raises(TokenError):
        TokenManager().get()
