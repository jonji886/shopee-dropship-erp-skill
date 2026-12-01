#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
erp_client.py — 统一 ERP API 客户端（2026-11-30 企业级改造 Phase 1）

解决（docs/CODE_AUDIT.md R2/R4/R5）：
  - token 读取收口到 erp_auth.TokenManager（统一 env→secrets→legacy 优先级 + exp gate）
  - HTTP 请求收口：连接/读取超时、限速令牌桶、指数退避+随机抖动
  - **读写分离的重试语义**：
      read_only=True  网络错误/707/5xx 可安全重试（幂等查询）
      read_only=False **不自动重放**。接口超时 ≠ 服务端未接受（batchPublish/collect/
                      update 均如此）；超时后返回 recovery_required=True，调用方必须先
                      查发布记录/采集箱对账，再决定补操作——绝不盲目重复提交。
  - 结构化错误（EReResult.to_dict()），错误类型依据实测响应：
      703=token缺失/失效（代码与文档实测口径）；707=操作过于频繁（响应体实测）；
      其余 errorCode 不臆造语义，统一归 BUSINESS_REJECTED 并保留原始 code/msg。
  - 日志脱敏：token/JWT 形态字符串、敏感 header 一律打码；异常信息截断。

与 erp_http.make_post 的关系：make_post 保留（旧调用方零改动），新代码用 ERPClient；
存量脚本通过 get_default_client() 逐步切换。
"""
import json
import random
import re
import sys
import time
import urllib.error
import urllib.request

from erp_auth import (TokenManager, TokenError, TokenConflictError,  # noqa: F401
                      REFRESH_GUIDE, probe_token)

BASE = "https://erp.kuaidizs.cn"
HEADERS = {
    "Content-Type": "application/json;charset=UTF-8",
    "appType": "3",  # 跨境数据域，实测缺省返回空
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
}

# 错误类型（仅 NETWORK/SERVER/协议层 + ERP 实测码；业务 errorCode 不臆造映射）
AUTH_EXPIRED = "AUTH_EXPIRED"          # 703（实测：token 缺失/失效）
AUTH_FAILED = "AUTH_FAILED"            # 鉴权被拒（非过期）
NETWORK_TIMEOUT = "NETWORK_TIMEOUT"
CONNECTION_ERROR = "CONNECTION_ERROR"
RATE_LIMITED = "RATE_LIMITED"          # 707（实测：操作过于频繁）
SERVER_ERROR = "SERVER_ERROR"          # HTTP 5xx
VALIDATION_ERROR = "VALIDATION_ERROR"  # 响应非 JSON / 结构不合法
BUSINESS_REJECTED = "BUSINESS_REJECTED"
UNKNOWN_ERROR = "UNKNOWN_ERROR"

_JWT_PAT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")


def sanitize(text, max_len=300):
    """日志脱敏：JWT 形态串打码、截断。用于任何将进入日志/stderr 的外部文本。"""
    if text is None:
        return ""
    s = str(text)
    s = _JWT_PAT.sub("[REDACTED_JWT]", s)
    s = re.sub(r"(qnquerystring['\"]?\s*[:=]\s*)[^\s,}]+", r"\1[REDACTED]", s, flags=re.I)
    s = re.sub(r"(Cookie['\"]?\s*[:=]\s*)[^\n]+", r"\1[REDACTED]", s, flags=re.I)
    if len(s) > max_len:
        s = s[:max_len] + "…[truncated]"
    return s


class ErpResult:
    """统一响应对象。success=True 时 data 有效；False 时 error_* 有效。"""

    __slots__ = ("success", "data", "error_type", "error_code", "error_message",
                 "retryable", "recovery_required", "http_status", "request_id")

    def __init__(self, success, data=None, error_type=None, error_code=None,
                 error_message=None, retryable=False, recovery_required=False,
                 http_status=None, request_id=None):
        self.success = success
        self.data = data
        self.error_type = error_type
        self.error_code = error_code
        self.error_message = error_message
        self.retryable = retryable
        self.recovery_required = recovery_required
        self.http_status = http_status
        self.request_id = request_id

    def to_dict(self):
        return {
            "success": self.success,
            "error_type": self.error_type,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "retryable": self.retryable,
            "recovery_required": self.recovery_required,
            "http_status": self.http_status,
            "request_id": self.request_id,
        }

    def raise_for_error(self):
        if not self.success:
            raise ErpError(self)
        return self.data


class ErpError(RuntimeError):
    def __init__(self, result: ErpResult):
        self.result = result
        super().__init__(f"{result.error_type}: {sanitize(result.error_message)}")


def classify(status, resp, exc=None):
    """依据实测响应分类错误。不臆造 ERP 业务码语义。"""
    if exc is not None:
        name = type(exc).__name__
        if "timeout" in str(exc).lower() or "Timeout" in name:
            return NETWORK_TIMEOUT, True
        return CONNECTION_ERROR, True
    if isinstance(resp, dict):
        msg = str(resp.get("errorMessage") or resp.get("message") or "")
        code = resp.get("errorCode", resp.get("code"))
        if str(code) == "707" or "频繁" in msg or "707" in msg:
            return RATE_LIMITED, True
        if str(code) == "703" or "token" in msg.lower():
            return AUTH_EXPIRED, False
    if status in (429,):
        return RATE_LIMITED, True
    if status == 401 or status == 403:
        return AUTH_FAILED, False
    if status == 707:
        return RATE_LIMITED, True
    if status >= 500:
        return SERVER_ERROR, True
    return UNKNOWN_ERROR, False


class ERPClient:
    """统一客户端。read(path, body) / write(path, body, idempotent_note=None)。

    token_getter 兼容旧接口：也可直接传 TokenManager 实例。
    logger: task_logger.TaskLogger 或 None（None 时 stderr 打人类行，全部过 sanitize）。
    """

    def __init__(self, base=BASE, tm=None, timeout=30, connect_timeout=10,
                 min_interval=1.0, max_retries=3, backoff=(2, 4, 8),
                 jitter=0.5, logger=None, verbose=False, opener=None, verify_hook=None):
        self.base = base
        self.tm = tm or TokenManager()
        self.timeout = timeout
        self.min_interval = min_interval
        self.max_retries = max_retries
        self.backoff = backoff
        self.jitter = jitter
        self.logger = logger
        self.verbose = verbose
        self.opener = opener or urllib.request.urlopen  # 测试注入口
        self.verify_hook = verify_hook  # 服务端鉴权探针；None=不探活（测试可关）
        self._verified_token = None    # 同 token 只探一次
        self._last = 0.0
        self.stats = {"calls": 0, "retries": 0, "throttled": 0, "write_blocked_retry": 0}

    # ---- 内部 ----
    def _log(self, event, **kw):
        if self.logger is not None:
            self.logger.event(event, **kw)
        elif self.verbose:
            extra = " ".join(f"{k}={sanitize(v, 80)}" for k, v in kw.items() if v not in (None, ""))
            print(f"[erp_client] {event} {extra}".rstrip(), file=sys.stderr)

    def _throttle(self):
        wait = self.min_interval - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def _raw_call(self, path, body, token):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        for k, v in HEADERS.items():
            req.add_header(k, v)
        req.add_header("qnquerystring", token)
        self.stats["calls"] += 1
        with self.opener(req, timeout=self.timeout) as r:
            return getattr(r, "status", 200), r.read().decode("utf-8", errors="replace")

    def _parse(self, raw):
        try:
            j = json.loads(raw or "{}")
            if not isinstance(j, dict):
                return None, (VALIDATION_ERROR, f"response not object: {type(j).__name__}")
            return j, None
        except Exception:
            return None, (VALIDATION_ERROR, "non-json response: " + sanitize(raw, 120))

    # ---- 公开 ----
    def request(self, path, body, read_only=True, retries=None):
        """执行一次请求，返回 ErpResult（不抛异常；raise_for_error 可选）。

        read_only=True：网络/限流/5xx 自动退避重试（幂等查询安全）。
        read_only=False：**任何发出后的失败都不重放**。TIMEOUT/CONNECTION 时标记
        recovery_required=True——服务端可能已接受请求，必须由调用方查记录对账后处置。
        """
        try:
            token = self.tm.get()
        except TokenConflictError as e:
            # 换账号必须停下，不能归类成"过期"让人误以为刷新就能解决
            return ErpResult(False, error_type=AUTH_FAILED, error_message=sanitize(str(e)),
                             retryable=False)
        except TokenError as e:
            return ErpResult(False, error_type=AUTH_EXPIRED, error_message=str(e),
                             retryable=False)

        # 服务端探活：exp 只做快速排除，真正可用由服务端确认；进程内同 token 只探一次
        if self.verify_hook and self._verified_token != token:
            try:
                verdict, detail = self.verify_hook(token)
            except Exception:
                verdict, detail = "unknown", "probe_error"
            if verdict == "invalid":
                self.tm.invalidate()
                try:
                    token = self.tm.get(force_refresh=True)
                    verdict2, detail2 = self.verify_hook(token)
                    if verdict2 == "invalid":
                        return ErpResult(False, error_type=AUTH_EXPIRED, error_code=detail2,
                                         error_message="服务端探活拒绝 token（刷新后仍 703）",
                                         retryable=False)
                except TokenError as e:
                    return ErpResult(False, error_type=AUTH_EXPIRED, error_message=sanitize(str(e)),
                                     retryable=False)
            self._verified_token = token
        limit = self.max_retries if retries is None else retries
        attempt = 0
        auth_retried = False
        while True:
            self._throttle()
            exc = None
            status = raw = None
            try:
                status, raw = self._raw_call(path, body, token)
            except urllib.error.HTTPError as e:
                status = e.code
                try:
                    raw = e.read().decode("utf-8", errors="replace")
                except Exception:
                    raw = ""
            except Exception as e:
                exc = e
            if exc is not None:
                etype, retryable = classify(0, None, exc)
                if not read_only:
                    # 写请求：发出后失败不重放（超时≠服务端未接受）
                    self.stats["write_blocked_retry"] += 1
                    self._log("erp_write_send_failed_no_replay", path=path, error_type=etype)
                    return ErpResult(False, error_type=etype,
                                     error_message=sanitize(f"{type(exc).__name__}: {exc}"),
                                     retryable=False, recovery_required=True)
                if retryable and attempt < limit:
                    self._sleep_backoff(attempt, etype)
                    attempt += 1
                    continue
                return ErpResult(False, error_type=etype, error_message=sanitize(exc),
                                 retryable=retryable)
            j, perr = self._parse(raw)
            if perr:
                etype, emsg = perr
                if not read_only:
                    return ErpResult(False, error_type=etype, error_message=emsg,
                                     retryable=False, recovery_required=True, http_status=status)
                if attempt < limit and etype == VALIDATION_ERROR:
                    self._sleep_backoff(attempt, etype)
                    attempt += 1
                    continue
                return ErpResult(False, error_type=etype, error_message=emsg, http_status=status)
            if j.get("success"):
                return ErpResult(True, data=j.get("data") or {}, http_status=status,
                                 request_id=j.get("requestId") or j.get("traceId"))
            # 业务失败
            etype, retryable = classify(status, j)
            if etype == RATE_LIMITED:
                self.stats["throttled"] += 1
                if not read_only:
                    # 707 在请求进入限流器时通常未执行，但无法证实——写请求保守不重放
                    self.stats["write_blocked_retry"] += 1
                    return ErpResult(False, error_type=etype, error_code=j.get("errorCode"),
                                     error_message=sanitize(j.get("errorMessage")),
                                     retryable=True, recovery_required=True, http_status=status)
                if attempt < limit:
                    self._sleep_backoff(attempt, etype)
                    attempt += 1
                    continue
            if etype == AUTH_EXPIRED:
                # 服务端 703：先作废本地缓存再刷新。旧 get() 见 exp 未到会返回同一个
                # token，导致"重试"必然再次 703 —— 这是 2026-12-01 修掉的核心 bug。
                # 写请求不重放提交由 read_only=False 的调用方/台账负责，这里只换 token。
                if not auth_retried:
                    auth_retried = True
                    try:
                        self.tm.invalidate()
                        token = self.tm.get(force_refresh=True)
                        self._verified_token = token
                        continue
                    except TokenError:
                        pass
                return ErpResult(False, error_type=etype, error_code=j.get("errorCode"),
                                 error_message=sanitize(j.get("errorMessage")),
                                 retryable=False, http_status=status)
            if etype == SERVER_ERROR and read_only and attempt < limit:
                self._sleep_backoff(attempt, etype)
                attempt += 1
                continue
            if etype == UNKNOWN_ERROR and status:
                etype = SERVER_ERROR if status >= 500 else BUSINESS_REJECTED
            elif etype == UNKNOWN_ERROR:
                etype = BUSINESS_REJECTED
            return ErpResult(False, error_type=etype,
                             error_code=j.get("errorCode"),
                             error_message=sanitize(j.get("errorMessage")),
                             retryable=retryable,
                             recovery_required=(not read_only and etype in (NETWORK_TIMEOUT, CONNECTION_ERROR)),
                             http_status=status,
                             request_id=j.get("requestId"))

    def _sleep_backoff(self, attempt, etype):
        base_w = self.backoff[min(attempt, len(self.backoff) - 1)]
        if etype == RATE_LIMITED:
            base_w *= 2  # 限流加倍等待
        w = base_w + random.uniform(0, self.jitter * base_w)
        self.stats["retries"] += 1
        self._log("erp_retry", wait_s=round(w, 1), attempt=attempt + 1, error_type=etype)
        time.sleep(w)

    def read(self, path, body=None, **kw):
        return self.request(path, body or {}, read_only=True, **kw)

    def write(self, path, body=None, **kw):
        return self.request(path, body or {}, read_only=False, **kw)


# ---- 兼容层：把 ERPClient 适配成旧 make_post 的 (status, resp) 契约 ----
def make_erp_post(client, path_for_recoverability=None):
    """返回 post(path, body) -> (status, resp_dict)，与 erp_http.make_post 同签名。

    读接口（默认白名单外的 query* 视为读）走 ERPClient.read；
    updateErpItemByNumIid / batchPublish / collect / 上下架 等写接口走 write，
    超时不重放、响应体带 recovery_required 标记（resp['_recovery_required']）。
    """
    WRITE_HINTS = ("updateErpItemByNumIid", "batchPublish", "batchPluginCollectItem",
                   "itemBatchUpDownShelf", "delete", "add", "save")

    def post(path, body):
        is_write = any(h in path for h in WRITE_HINTS)
        r = client.request(path, body, read_only=not is_write)
        if r.success:
            return 200, {"success": True, "data": r.data}
        resp = {"success": False,
                "errorCode": r.error_code,
                "errorMessage": r.error_message or r.error_type,
                "_error_type": r.error_type,
                "_retryable": r.retryable,
                "_recovery_required": r.recovery_required}
        return r.http_status or 0, resp
    return post


_default_client = None


def get_default_client(refresh_hook=None, verify_hook=None, **kw):
    """进程级默认客户端。

    注入两条链：refresh_hook 从浏览器取新 token；verify_hook 让服务端确认 token
    当前真的可用（exp 未到不代表没被吊销）。两者都不绕登录，失败交人工。
    """
    global _default_client
    if _default_client is None:
        if refresh_hook is None:
            def refresh_hook():
                try:
                    from erp_auth import browser_candidates
                    browser = browser_candidates()
                    return browser[0][1] if browser else None  # exp 最大
                except Exception:
                    return None
        if verify_hook is None:
            verify_hook = probe_token
        tm = TokenManager(refresh_hook=refresh_hook)
        _default_client = ERPClient(tm=tm, verify_hook=verify_hook, **kw)
    return _default_client
