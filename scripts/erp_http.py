#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
erp_http.py — 快递助手 ERP 内部接口统一请求层（2026-11-26 提效改造新增）

背景（VERIFIED，2026-11-26 批2 实测）：
  原 6 个脚本各写一份 post()，只有 MIN_INTERVAL 节流、没有 707 自动重试。
  批量操作（库存归一 20 条 = 60 次密集调用）触发 707 后整批标「拉详情失败」，
  只能靠外层循环 3 轮自愈，实测该段耗时 6 分 31 秒。
  erp_api_client._post 曾自带 707 退避但默认近似关闭（2026-11-30 T3 起已改为委托 ERPClient，读写分离重试）。

本模块把「令牌桶节流 + 707 指数退避 + 网络抖动重试」收口到一处，
供 update_erp_item / prepublish_guard / fix_stock / fix_sku_names /
clean_title / repair_erp_item 复用（这些脚本原 post 签名完全一致）。

契约：
  make_post(token_getter, ...) -> post(path, body) -> (status_code, resp_dict)
  与原有 post 完全同签名，替换后调用方零改动。
  post.stats 暴露 {calls, throttled, retries} 供编排脚本统计。

707 判定（实测响应体）：{"success":false,"errorCode":707,"errorMessage":"操作过于频繁"}
也可能落在 HTTP 状态码 707；两种都认。退避 3/6/12 秒，最多 3 次。

注意：token 缺失/703 刷新的逻辑仍由各脚本 / erp_api_client 自己负责，
本模块不碰鉴权刷新，避免破坏原有 token 治理。
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = "https://erp.kuaidizs.cn"
DEFAULT_BACKOFF = (3, 6, 12)  # 秒；与 erp_api_client._post 的 4/8/12 同量级


def is_throttled(status, resp):
    """判断是否为 707 限流（HTTP 码 / body errorCode / 文案三种口径都认）。"""
    if status == 707:
        return True
    if not isinstance(resp, dict):
        return False
    for k in ("errorCode", "code", "errcode", "statusCode"):
        if str(resp.get(k)) == "707":
            return True
    msg = str(resp.get("errorMessage") or resp.get("message") or resp.get("msg") or "")
    return "707" in msg or "频繁" in msg or "操作过于" in msg


def make_post(token_getter, min_interval=1.0, retries=3, backoff=DEFAULT_BACKOFF,
              base=BASE, timeout=30, verbose=True):
    """返回一个带节流与 707 退避的 post(path, body)。

    token_getter: 无参函数，返回 JWT 字符串（各脚本原有的 _token）。
    min_interval: 全局令牌桶最小间隔（保留各脚本原值，不擅自调快）。
    retries: 707 / 网络错误的额外重试次数。
    """
    last = [0.0]
    stats = {"calls": 0, "throttled": 0, "retries": 0}

    def post(path, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        st, resp = 0, {"success": False, "errorMessage": "no response"}
        for attempt in range(retries + 1):
            now = time.time()
            wait = min_interval - (now - last[0])
            if wait > 0:
                time.sleep(wait)
            last[0] = time.time()

            req = urllib.request.Request(base + path, data=data, method="POST")
            req.add_header("Content-Type", "application/json;charset=UTF-8")
            req.add_header("appType", "3")
            req.add_header("User-Agent", "Mozilla/5.0")
            tok = token_getter()
            if tok:
                req.add_header("qnquerystring", tok)
            stats["calls"] += 1

            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    st = r.status
                    raw = r.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                st = e.code
                raw = e.read().decode("utf-8", errors="replace")
            except Exception as e:  # 网络抖动：同样退避重试，不改变签名
                if attempt < retries:
                    w = backoff[min(attempt, len(backoff) - 1)]
                    if verbose:
                        print(f"[erp_http] 网络错误 {path}: {e}，{w}s 后重试 {attempt + 1}/{retries}",
                              file=sys.stderr)
                    time.sleep(w)
                    stats["retries"] += 1
                    continue
                return 0, {"success": False, "errorMessage": f"network:{e}"}

            try:
                resp = json.loads(raw or "{}")
            except Exception:
                resp = {"success": False, "errorMessage": "non-json:" + raw[:200]}

            if is_throttled(st, resp):
                stats["throttled"] += 1
                if attempt < retries:
                    w = backoff[min(attempt, len(backoff) - 1)]
                    if verbose:
                        print(f"[erp_http] 707 限流 {path}，{w}s 后重试（{attempt + 1}/{retries}）",
                              file=sys.stderr)
                    time.sleep(w)
                    stats["retries"] += 1
                    continue
            return st, resp
        return st, resp

    post.stats = stats
    return post
