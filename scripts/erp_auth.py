#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
erp_auth.py — ERP Token 统一治理（2026-12-01 加固）

背景：改造前 8 个脚本各写一份 _token()；统一后又发现 exp gate 把"签发声明"当成
服务端有效性证明——浏览器换了 token 或服务端提前吊销时，本地 exp 未到就一直用旧
token，703 后 get() 仍返回同一个 token，"重试"必然再失败。

本模块收口五件事：
  1. Token 读取优先级：显式参数 → 会话内同步值 → env → secrets → legacy（自动迁移）。
  2. JWT 解码与状态（missing/expired/expiring/valid/unknown），exp 只做快速排除。
  3. 会话启动浏览器对账 reconcile_browser()：同账号轮换自动同步；换账号抛
     TokenConflictError 停下（防静默切号）。
  4. 服务端鉴权探针 probe_token()：valid/invalid/unknown 三态，only 明确鉴权码判失效。
  5. invalidate() + get(force_refresh=True)：703 后必须真刷新，失败不降级返回旧 token。
     **不自动绕过登录**——刷新链只从本机 Chrome 落盘读取，失败抛错交人工。

安全红线：
  - 不在任何输出/日志中回显 token 明文（只回显状态与剩余时长）。
  - 不写 token 进 skill 数据目录（secrets 目录 600）。
"""
import base64
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

SECRETS_DIR = os.path.expanduser("~/.workbuddy/secrets")
SECRETS_FILE = os.path.join(SECRETS_DIR, "erp_qnquerystring")
LEGACY_TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")
EXP_BUFFER = 300  # 提前 5 分钟视为将过期（与 erp_api_client 原值一致）
ERP_BASE = "https://erp.kuaidizs.cn"
PROBE_PATH = "/index/platformShop/getPlatformShops"  # 只读、pageSize=1，最廉价的服务端鉴权探针
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")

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


class TokenConflictError(TokenError):
    """浏览器当前登录账号与本地缓存 token 的 userId 不一致。

    这是必须停下的信号：继续跑会把采集/铺货静默落到另一个 ERP 账号。
    不自动切号，交人工用 token sync 明确确认。
    """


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


def browser_candidates():
    """浏览器里当前有效的 ERP token，按 exp 降序 [(exp, token, payload)]。

    只用 exp/iss/userId 做结构校验，不在此处判定"服务端是否仍认"——那是
    probe_token 的职责。取不到返回 []，调用方按"浏览器不可用"降级。
    """
    try:
        import erp_token_grab
        pairs = erp_token_grab.grab_tokens()
    except Exception:
        return []
    now = int(time.time())
    out = []
    for _mtime, tok in pairs:
        payload, exp = decode_jwt(tok)
        if not payload or not exp or int(exp) <= now:
            continue
        if payload.get("iss") != "jwt_auth0" and "userId" not in payload:
            continue
        out.append((int(exp), tok, payload))
    out.sort(key=lambda x: x[0], reverse=True)
    return out


def probe_token(token, base=ERP_BASE, opener=None, timeout=10):
    """服务端鉴权探针：返回 (verdict, detail)。

    verdict: valid（服务端确认可用）/ invalid（703，token 已失效）/
             unknown（网络、非 JSON、非鉴权类业务错误——不能据此判定 token 失效）。
    只输出状态码与错误类别，绝不回显 token。
    """
    body = json.dumps({"pageNo": 1, "pageSize": 1}).encode("utf-8")
    req = urllib.request.Request(base + PROBE_PATH, data=body, method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("appType", "3")
    req.add_header("User-Agent", "Mozilla/5.0")
    req.add_header("qnquerystring", token or "")
    fn = opener or urllib.request.urlopen
    try:
        with fn(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            raw = ""
        if e.code in (401, 403, 703):
            return "invalid", f"http_{e.code}"
        return "unknown", f"http_{e.code}"
    except Exception as e:
        return "unknown", f"network:{type(e).__name__}"
    try:
        j = json.loads(raw or "{}")
    except Exception:
        return "unknown", "non_json"
    if not isinstance(j, dict):
        return "unknown", "non_object"
    if j.get("success"):
        return "valid", "ok"
    code = str(j.get("errorCode", j.get("code", "")))
    msg = str(j.get("errorMessage", j.get("message", "")))
    # 只认明确的鉴权码。不靠消息里出现 "token" 就下结论——业务错误文案里
    # 也常带这个词，误判会让有效 token 被无谓作废。
    if code in ("703", "401", "403"):
        return "invalid", code
    return "unknown", (code or msg[:80] or "business_rejected")


class TokenManager:
    """统一 token 读取与会话生命周期治理。

    三条硬规则（2026-12-01 修订）：
      1. 会话首次 get() 先与浏览器对账：同账号轮换自动同步，换账号抛
         TokenConflictError 停下（绝不静默切号）。
      2. exp 只用于快速排除。服务端 703 后必须先 invalidate() 再刷新，
         禁止把同一个失效 token 再发一遍。
      3. refresh_hook 只负责"取新 token + 落盘"，不实现任何绕登录逻辑。
    """

    def __init__(self, token=None, refresh_hook=None, verbose=False, exp_buffer=EXP_BUFFER,
                 reconcile=True, browser_getter=None):
        self._explicit = (token or "").strip()
        self._active = None
        self.refresh_hook = refresh_hook
        self.verbose = verbose
        self.exp_buffer = exp_buffer
        self.reconcile = reconcile
        self.browser_getter = browser_getter or browser_candidates
        self._reconciled = False
        self._verified = None  # 探活通过的 token，进程内缓存

    def invalidate(self):
        """服务端已判定 token 失效：作废进程内缓存，下次 get() 必须走刷新链。"""
        self._active = None
        self._verified = None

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
            fresh = fresh.strip()
            state, _ = token_state(fresh)
            if state in ("valid", "expiring"):
                save_token(fresh)
                self._active = fresh
                self._verified = None
                if self.verbose:
                    print(f"[erp][token] 已刷新，剩余 {fmt_remaining(token_remaining(fresh))}")
                return fresh
        return None

    def reconcile_browser(self, force=False):
        """会话启动对账。返回 (token, note)；note ∈ explicit/same/synced/no-browser。

        冲突判定只看浏览器里 exp 最大的有效 token（代表当前登录态）。它和本地
        缓存的 userId 不同就抛 TokenConflictError —— 这是唯一必须停下的分支。
        显式传入的 token（--token）优先级最高，不参与自动同步。
        """
        if self._reconciled and not force:
            return self._load_raw()[0], "already"
        self._reconciled = True
        local, _src = self._load_raw()
        if self._explicit:
            return local, "explicit"
        try:
            browser = self.browser_getter() or []
        except Exception:
            browser = []
        if not browser:
            return local, "no-browser"
        _exp, cand, payload = browser[0]
        local_payload, _ = decode_jwt(local)
        local_state, _ = token_state(local)
        cand_uid = payload.get("userId")
        local_uid = local_payload.get("userId") if local_payload else None
        if (local_state in ("valid", "expiring") and local_uid and cand_uid
                and str(local_uid) != str(cand_uid)):
            raise TokenConflictError(
                f"浏览器当前 ERP 账号 userId={cand_uid}，本地缓存 userId={local_uid}。"
                "已中止操作以避免把采集/铺货静默落到另一个账号。"
                "确认要切换后运行: python3 scripts/erp_api_client.py token sync"
            )
        if cand == local:
            return local, "same"
        save_token(cand)
        self._active = cand  # 同时压过 env 里的陈旧副本
        self._verified = None
        if self.verbose:
            print(f"[erp][token] 检测到浏览器 token 更新，已同步（userId={cand_uid}）")
        return cand, "synced"

    def get(self, allow_expired=False, force_refresh=False):
        """返回可用 token。force_refresh=True 用于服务端 703 之后：必须先刷新成功，
        失败即抛错，绝不降级返回那个已被服务端拒绝的 token。"""
        if not self._reconciled:
            self.reconcile_browser()
        if force_refresh:
            self.invalidate()
            fresh = self._try_refresh()
            if fresh:
                return fresh
            raise TokenError(
                "服务端已判定 token 失效，浏览器刷新未取得新 token。\n" + REFRESH_GUIDE
            )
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
            # 刷新失败但 token 未过期：降级使用（本地 exp 判断，服务端 703 时会再兜底）
            self._active = tok
            if self.verbose:
                print(f"[erp][警告] token 刷新失败，仍用当前 token（剩余 {fmt_remaining(rem)}）")
            return tok
        if allow_expired and tok:
            return tok
        raise TokenError(f"token 状态={state}（剩余 {fmt_remaining(rem)}）\n{REFRESH_GUIDE}")


_default_tm = None


def get_token(allow_expired=False, verbose=False):
    """各脚本 _token() 的统一替身：对账 → 优先级链 → exp gate → 刷新链。"""
    global _default_tm
    if _default_tm is None:
        def _refresh():
            try:
                browser = browser_candidates()
                return browser[0][1] if browser else None
            except Exception:
                return None
        _default_tm = TokenManager(refresh_hook=_refresh, verbose=verbose)
    try:
        return _default_tm.get()
    except TokenError:
        if allow_expired:
            tok, _ = _default_tm._load_raw()
            if tok:
                return tok
        raise
