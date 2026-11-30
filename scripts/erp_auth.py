#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
erp_auth.py — ERP Token 统一治理（2026-11-30 企业级改造 Phase 1）

背景（docs/CODE_AUDIT.md R4）：改造前 8 个脚本各写一份 _token()，环境变量支持不一致
（fix_sku_names/prepublish_guard/erp_upload 不认 ERP_QNQUERYSTRING；erp_upload 不读
secrets 文件且缺文件抛裸 OSError；只有 erp_api_client 有 exp gate 与刷新链）。

本模块收口三件事：
  1. Token 读取优先级：env(ERP_QNQUERYSTRING|ERP_TOKEN) → ~/.workbuddy/secrets/erp_qnquerystring
     → 旧 scripts/erp_token.txt（读到即迁移到 secrets，600）。
  2. JWT 解码与状态（missing/expired/expiring/valid/unknown）。
  3. 过期错误：TokenError（带人话指引）。**不自动绕过登录**——本机落盘刷新链
     （erp_token_grab 扫 Chrome）作为可选回调注入，成功才替换，失败抛错交人工。

安全红线：
  - 不在任何输出/日志中回显 token 明文（只回显状态与剩余时长）。
  - 不写 token 进 skill 数据目录（secrets 目录 600）。
"""
import base64
import json
import os
import time

SECRETS_DIR = os.path.expanduser("~/.workbuddy/secrets")
SECRETS_FILE = os.path.join(SECRETS_DIR, "erp_qnquerystring")
LEGACY_TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")
EXP_BUFFER = 300  # 提前 5 分钟视为将过期（与 erp_api_client 原值一致）

REFRESH_GUIDE = (
    "[erp] token 缺失或已过期。请任选其一：\n"
    "  ① 让 Agent 用浏览器打开 erp.kuaidizs.cn 执行\n"
    "     (function(){return sessionStorage.getItem('qnquerystring')||localStorage.getItem('templateUserToken')||'';})()\n"
    f"     取回后写入 {SECRETS_FILE}（或运行 python3 scripts/erp_token_grab.py --save）。\n"
    "  ② 手动：浏览器登录 → F12 Console 执行上面 JS → 复制输出 →\n"
    "     python3 scripts/erp_api_client.py token --set <token>\n"
    "  （若浏览器显示登录页，请先完成登录；本工具不代做登录/验证码。）"
)


class TokenError(RuntimeError):
    """token 缺失/非法/过期。message 面向人，含刷新指引；不含 token 明文。"""


def _b64d(s):
    s += "=" * (-len(s) % 4)
    try:
        return base64.urlsafe_b64decode(s)
    except Exception:
        return b""


def decode_jwt(token):
    """返回 (payload dict, exp)；非法返回 (None, None)。"""
    try:
        parts = (token or "").split(".")
        if len(parts) != 3:
            return None, None
        payload = json.loads(_b64d(parts[1]))
        return payload, payload.get("exp")
    except Exception:
        return None, None


def token_remaining(token):
    _, exp = decode_jwt(token)
    if not exp:
        return None
    return exp - int(time.time())


def token_state(token):
    """(状态, 剩余秒)：missing / expired / expiring(<24h) / valid / unknown。"""
    if not token:
        return "missing", None
    rem = token_remaining(token)
    if rem is None:
        return "unknown", None
    if rem <= 0:
        return "expired", rem
    if rem < 86400:
        return "expiring", rem
    return "valid", rem


def fmt_remaining(rem):
    if rem is None:
        return "?"
    rem = int(rem)
    if rem <= 0:
        return f"已过期{-rem}s"
    d, r = divmod(rem, 86400)
    h, r = divmod(r, 3600)
    m, s = divmod(r, 60)
    if d:
        return f"{d}天{h}时{m}分"
    if h:
        return f"{h}时{m}分"
    return f"{m}分{s}秒"


def save_token(token):
    """写入 secrets 文件（0600）。仅存 token，不落其他敏感信息。"""
    os.makedirs(SECRETS_DIR, exist_ok=True)
    with open(SECRETS_FILE, "w", encoding="utf-8") as f:
        f.write(token.strip())
    try:
        os.chmod(SECRETS_FILE, 0o600)
    except OSError:
        pass


class TokenManager:
    """统一 token 读取。refresh_hook: 无参函数→新 token 或 None（可选，注入刷新链，
    本模块自身不实现任何绕登录逻辑）。"""

    def __init__(self, token=None, refresh_hook=None, verbose=False, exp_buffer=EXP_BUFFER):
        self._explicit = (token or "").strip()
        self._active = None
        self.refresh_hook = refresh_hook
        self.verbose = verbose
        self.exp_buffer = exp_buffer

    def _load_raw(self):
        """按优先级取 token，不做 exp 校验。返回 (token, source) 。"""
        if self._active:
            return self._active, "active"
        if self._explicit:
            return self._explicit, "arg"
        env = os.environ.get("ERP_QNQUERYSTRING") or os.environ.get("ERP_TOKEN")
        if env and env.strip():
            return env.strip(), "env"
        if os.path.exists(SECRETS_FILE):
            tok = open(SECRETS_FILE, encoding="utf-8").read().strip()
            if tok:
                return tok, "secrets"
        if os.path.exists(LEGACY_TOKEN_FILE):  # 一次性迁移（保持原 erp_api_client 行为）
            tok = open(LEGACY_TOKEN_FILE, encoding="utf-8").read().strip()
            if tok:
                save_token(tok)
                if self.verbose:
                    print(f"[erp][迁移] 旧 token 文件已迁移到 {SECRETS_FILE}（旧文件可删）")
                return tok, "legacy"
        return "", "none"

    def _try_refresh(self):
        if not self.refresh_hook:
            return None
        try:
            fresh = self.refresh_hook()
        except Exception:
            return None
        if fresh:
            state, _ = token_state(fresh)
            if state in ("valid", "expiring"):
                save_token(fresh)
                self._active = fresh.strip()
                if self.verbose:
                    print(f"[erp][token] 已刷新，剩余 {fmt_remaining(token_remaining(self._active))}")
                return self._active
        return None

    def get(self, allow_expired=False):
        """返回可用 token；缺失/过期时先试 refresh_hook，失败抛 TokenError（含指引）。
        allow_expired=True 时降级返回过期 token（调用方自行处理 703）。"""
        tok, _src = self._load_raw()
        state, rem = token_state(tok)
        if state == "valid":
            self._active = tok
            return tok
        if state == "expiring" and rem is not None and rem >= self.exp_buffer:
            self._active = tok
            return tok
        # missing / expired / expiring(临近) / unknown → 尝试刷新
        fresh = self._try_refresh()
        if fresh:
            return fresh
        if state == "expiring":
            # 刷新失败但 token 未过期：降级使用（与原 erp_api_client 行为一致）
            self._active = tok
            if self.verbose:
                print(f"[erp][警告] token 刷新失败，仍用当前 token（剩余 {fmt_remaining(rem)}）")
            return tok
        if allow_expired and tok:
            return tok
        raise TokenError(f"token 状态={state}（剩余 {fmt_remaining(rem)}）\n{REFRESH_GUIDE}")


_default_tm = None


def get_token(allow_expired=False):
    """各脚本 _token() 的统一替身：TokenManager 优先级链；过期时抛 TokenError
    前先走本机落盘刷新链（与 erp_api_client 原行为对齐，不绕登录）。"""
    global _default_tm
    if _default_tm is None:
        def _refresh():
            try:
                import erp_token_grab
                alive = []
                for _mtime, tok in erp_token_grab.grab_tokens():
                    state, rem = token_state(tok)
                    if state in ("valid", "expiring") and rem and rem > 0:
                        alive.append((rem, tok))
                return max(alive)[1] if alive else None
            except Exception:
                return None
        _default_tm = TokenManager(refresh_hook=_refresh)
    try:
        return _default_tm.get()
    except TokenError:
        if allow_expired:
            tok, _ = _default_tm._load_raw()
            if tok:
                return tok
        raise
