#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""接口契约 smoke test（2026-11-19 新增，移植自 tiktok-light-listing health_check 哲学）

一次跑完「外部契约 + 本地配置/数据」的最小健康检查。
目的：接口变版或依赖漂移，要在**开工前**发现，而不是在铺了一半货之后才发现
（本 skill 依赖 10+ 无 SLA 内部接口 + 前端动态渲染，skill 自述"前端改版会断"）。

设计原则：
- **只读**：不发 collect/distribute 任何写请求，最坏情况是打一次列表接口。
- 三档判定：PASS / WARN / FAIL。FAIL 才让退出码为 1；WARN 只是「需人工复核」。
- 每项独立 try，单点失败不中断其它检查。
- ERP 侧有 707 限流，网络检查内置 0.6s 节奏。

用法：
  python3 scripts/health_check.py              # 全量（含网络）
  python3 scripts/health_check.py --skip-net   # 只查本地依赖与配置（可离线跑）
  python3 scripts/health_check.py --only token,erp

单项说明：
  runtime  python3 / cramjam（erp_token_grab 的 snappy 依赖）/ swift（ocr_vision.swift）
  token    ~/.workbuddy/secrets/erp_qnquerystring 存在性、权限、exp 剩余 + 与浏览器登录态一致性
  erp      ERP 鉴权（只读列表 pageSize=1）+ 轻出海商户店预查（distribute 前置）
  frontend ERP 前端版本指纹，变版即 WARN（接口可能已变，需回归关键接口）
  gate     select_gate 结算价模板常量与 ERP 模板一致性提醒（漂移风险）+ whitelist.json
  data     backflow.csv 列契约 + index_check.csv + selection_candidates.csv + 已发台账
"""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from erp_auth import decode_jwt, token_state, browser_candidates  # noqa: E402
ERP = "https://erp.kuaidizs.cn"
TOKEN_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")
STATE_FILE = os.path.join(ROOT, "erp_data", "_run", "health_state.json")
BACKFLOW = os.path.join(ROOT, "erp_data", "backflow.csv")
INDEX_CHECK = os.path.join(ROOT, "erp_data", "index_check.csv")
CANDIDATES = os.path.join(ROOT, "erp_data", "selection_candidates.csv")
LEDGER = os.path.join(ROOT, "aibuy_data", "published_offers.csv")
WHITELIST = os.path.join(ROOT, "demand_data", "whitelist.json")

HEADERS = {
    "Content-Type": "application/json;charset=UTF-8",
    "appType": "3",
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
}

# 与 scripts/backflow.py 的 LEDGER_FIELDS 保持一致（列契约）
BACKFLOW_HEADER = [
    "source_id", "title", "publish_time", "shop",
    "t7_due", "t20_due",
    "t7_exposure", "t7_clicks", "t7_orders",
    "t20_exposure", "t20_clicks", "t20_orders", "t20_refund_rate",
    "verdict", "judged_at", "note",
]

RESULTS = []          # [(group, name, status, detail)]
_LAST_NET = [0.0]
MIN_INTERVAL = 0.6    # ERP 侧有 707 限流，检查也守节奏


# ── 工具 ──────────────────────────────────────────────
def add(group, name, status, detail):
    RESULTS.append((group, name, status, detail))


def http_post(url, body, token=None, timeout=25):
    """返回 (ok, payload, note)。payload 为 dict 或原始文本。"""
    now = time.time()
    if now - _LAST_NET[0] < MIN_INTERVAL:
        time.sleep(MIN_INTERVAL - (now - _LAST_NET[0]))
    _LAST_NET[0] = time.time()
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    for k, v in HEADERS.items():
        req.add_header(k, v)
    if token:
        req.add_header("qnquerystring", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = resp.status
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        code = e.code
    except Exception as e:
        return False, None, "网络失败: %s" % e
    try:
        j = json.loads(raw)
    except Exception:
        return False, raw[:160], "响应非 JSON (HTTP %s)" % code
    return True, j, "HTTP %s" % code


def http_get(url, timeout=20):
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", HEADERS["User-Agent"])
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return True, resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        return False, str(e)


def load_token():
    if not os.path.exists(TOKEN_FILE):
        return ""
    return io.open(TOKEN_FILE, encoding="utf-8").read().strip()


def token_exp(token):
    """解码复用 erp_auth，避免两处 JWT 解析口径漂移。"""
    _, exp = decode_jwt(token)
    return exp or 0


def save_state(**kw):
    try:
        d = {}
        if os.path.exists(STATE_FILE):
            d = json.loads(io.open(STATE_FILE, encoding="utf-8").read() or "{}")
        d.update(kw)
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        io.open(STATE_FILE, "w", encoding="utf-8").write(
            json.dumps(d, ensure_ascii=False, indent=2))
    except Exception as e:
        add("state", "写状态文件", "WARN", str(e))


def load_state():
    try:
        return json.loads(io.open(STATE_FILE, encoding="utf-8").read() or "{}")
    except Exception:
        return {}


# ── 检查项 ────────────────────────────────────────────
def check_runtime():
    group = "runtime"
    add(group, "python3", "PASS", "%s (%s)" % (sys.version.split()[0], sys.executable.split("/")[-1]))
    try:
        import cramjam  # noqa: F401
        add(group, "cramjam", "PASS", "可用（erp_token_grab 的 snappy 解压依赖）")
    except Exception:
        add(group, "cramjam", "WARN", "未安装：pip install cramjam —— erp_token_grab 只能回退裸 regex（对 UTF-16LE/snappy 无效）")
    for cmd, why in (("swift", "ocr_vision.swift 主图 OCR（img_grade 兜底）"),):
        p = shutil.which(cmd)
        if p:
            add(group, cmd, "PASS", p)
        else:
            add(group, cmd, "WARN", "未找到 —— %s 会降级或不可用" % why)


def check_token():
    group = "token"
    if not os.path.exists(TOKEN_FILE):
        add(group, "secrets/erp_qnquerystring", "FAIL",
            "缺失：先 python3 scripts/erp_token_grab.py --save（或浏览器登录 ERP 后再跑）")
        return ""
    tok = load_token()
    if not tok:
        add(group, "secrets/erp_qnquerystring", "FAIL", "文件为空")
        return ""
    mode = os.stat(TOKEN_FILE).st_mode & 0o777
    exp = token_exp(tok)
    rem = (exp - time.time()) / 86400 if exp else -1
    perm_note = "权限 %o" % mode
    if mode & 0o077:
        add(group, "secrets/erp_qnquerystring", "WARN",
            "存在但%s，组/其他用户可读（JWT 可冒用）→ chmod 600" % perm_note)
    elif rem < 0:
        add(group, "secrets/erp_qnquerystring", "FAIL",
            "已过期：重新登录 ERP 后 python3 scripts/erp_token_grab.py --save")
    elif rem < 1:
        add(group, "secrets/erp_qnquerystring", "WARN",
            "剩 %.1f 天，即将过期（<1天）→ 提前刷新" % rem)
    else:
        add(group, "secrets/erp_qnquerystring", "PASS",
            "存在，%s，剩余 %.1f 天" % (perm_note, rem))

    # 新增：本地缓存与浏览器登录态对账。exp 未到不代表服务端仍认，也不代表
    # 浏览器没换过账号——后者会导致采集/铺货静默落到另一个 ERP 账号。
    try:
        browser = browser_candidates()
    except Exception:
        browser = []
    if not browser:
        add(group, "浏览器一致性", "WARN",
            "浏览器无有效 token（未登录/存储位置变更）；以本地 token + 服务端探活为准")
    elif browser[0][1] != tok:
        _bexp, _btok, bpayload = browser[0]
        local_payload, _ = decode_jwt(tok)
        b_uid = bpayload.get("userId")
        l_uid = (local_payload or {}).get("userId")
        if l_uid and b_uid and str(l_uid) != str(b_uid):
            add(group, "浏览器一致性", "FAIL",
                "浏览器账号 userId=%s 与本地 userId=%s 不同；自动操作已阻断，"
                "确认后运行 token sync --force" % (b_uid, l_uid))
        else:
            add(group, "浏览器一致性", "WARN",
                "浏览器 token 比本地更新（同账号轮换）；下次运行会自动同步")
    else:
        add(group, "浏览器一致性", "PASS", "本地 token 与浏览器当前 token 一致")
    return tok if rem > 0 else ""


def check_erp(token):
    group = "erp"
    if not token:
        add(group, "鉴权", "SKIP", "无 token，跳过")
        return
    ok, payload, note = http_post(
        ERP + "/item/center/queryErpItemListPage",
        {"pageNo": 1, "pageSize": 1}, token=token)
    if not ok:
        add(group, "鉴权（采集箱只读列表）", "FAIL", note)
        return
    if payload.get("success"):
        d = payload.get("data") or {}
        add(group, "鉴权（采集箱只读列表）", "PASS", "success, total=%s（token 有效）" % d.get("total"))
    else:
        code = payload.get("errorCode")
        msg = payload.get("errorMessage", "")
        if code == 703 or "token" in str(msg):
            add(group, "鉴权（采集箱只读列表）", "FAIL",
                "token 失效(703)：重新登录 ERP 后跑 erp_token_grab.py --save")
        elif code == 707:
            add(group, "鉴权（采集箱只读列表）", "WARN", "限流(707)：稍后重跑，非契约问题")
        else:
            add(group, "鉴权（采集箱只读列表）", "FAIL", "code=%s msg=%s" % (code, msg))

    # distribute 前置：轻出海商户店必须在场且授权有效
    ok, payload, note = http_post(ERP + "/index/platformShop/getPlatformShops",
                                  {"platform": "shopees"}, token=token)
    if ok and payload.get("success"):
        d = payload.get("data") or {}
        rows = d.get("list") or []
        merchants = [s for s in rows if s.get("shopType") == "SHOPEE_MERCHANT"
                     and s.get("status") == 1 and s.get("tokenStatus") == 1 and s.get("enableStatus") == 1]
        add(group, "轻出海商户店（distribute 前置）", "PASS" if merchants else "FAIL",
            "有效 %d 家%s" % (len(merchants), "（默认勾选首家）" if merchants else " —— 无有效商户店，distribute 必失败，先查 ERP 店铺授权"))
    else:
        add(group, "轻出海商户店（distribute 前置）", "WARN", "接口不可读：%s" % note)


def check_frontend():
    group = "frontend"
    ok, html = http_get(ERP + "/index.html")
    if not ok:
        add(group, "前端版本", "WARN", "取不到 index.html：%s" % html[:80])
        return
    m = re.search(r"erp(?:g)?/(\d+\.\d+\.\d+)/", html) or re.search(r"erp/(\d+\.\d+\.\d+)", html)
    ver = m.group(1) if m else "?"
    prev = (load_state() or {}).get("frontend_version")
    if ver == "?":
        add(group, "前端版本", "WARN", "index.html 里认不出版本号，chunk 路径规则可能改了")
    elif prev and prev != ver:
        add(group, "前端版本", "WARN",
            "版本变了 %s → %s：接口/chunk 布局可能已改\n"
            "        → 回归 items / logs / batchPublish 三个关键接口再开工" % (prev, ver))
    elif prev:
        add(group, "前端版本", "PASS", "%s（与上次一致）" % ver)
    else:
        add(group, "前端版本", "PASS", "%s（首次记录）" % ver)
    save_state(frontend_version=ver, checked_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def check_gate():
    group = "gate"
    # select_gate 结算价常量与 ERP 模板一致性（无法在线读 ERP 模板 → 人工核对提醒）
    try:
        sys.path.insert(0, HERE)
        import select_gate
        add(group, "select_gate 模板常量", "WARN",
            "结算价=来源价×%.1f+%.1f、平台markup假设 %.1f 元 —— ERP 内模板若已改，须同步改 select_gate.py 顶部常量"
            % (select_gate.SETTLE_RATE, select_gate.SETTLE_ABS, select_gate.PLATFORM_MARKUP_CNY))
        for f in ("select_gate.py", "prepublish_guard.py", "title_compliance.py",
                  "backflow.py", "erp_token_grab.py", "erp_api_client.py"):
            add(group, "scripts/%s" % f, "PASS" if os.path.exists(os.path.join(HERE, f)) else "FAIL", "")
    except Exception as e:
        add(group, "select_gate 导入", "FAIL", "select_gate 导入失败：%s" % e)
    if os.path.exists(WHITELIST):
        try:
            wl = json.loads(io.open(WHITELIST, encoding="utf-8").read())
            n = len(wl.get("keywords") or []) + len(wl.get("categories") or [])
            add(group, "whitelist.json", "PASS", "白名单 %d 条（需求侧硬门槛已启用）" % n)
        except Exception as e:
            add(group, "whitelist.json", "WARN", "解析失败: %s" % e)
    else:
        add(group, "whitelist.json", "WARN", "缺失：select_gate 需求闸退回默认高需求类目口径")


def check_data():
    group = "data"
    if not os.path.exists(BACKFLOW):
        add(group, "backflow.csv", "FAIL", "缺失 → python3 scripts/backflow.py sync")
    else:
        first = io.open(BACKFLOW, encoding="utf-8-sig").readline().strip()
        cols = [c.strip() for c in first.split(",")]
        if cols == BACKFLOW_HEADER:
            add(group, "backflow.csv 列契约", "PASS", "%d 列一致" % len(cols))
        else:
            add(group, "backflow.csv 列契约", "FAIL",
                "列与 schema 不符：多 %s / 缺 %s"
                % (sorted(set(cols) - set(BACKFLOW_HEADER)),
                   sorted(set(BACKFLOW_HEADER) - set(cols))))
    if os.path.exists(INDEX_CHECK):
        add(group, "index_check.csv", "PASS", "入池体检记录存在")
    else:
        add(group, "index_check.csv", "WARN", "缺失：上架满 48h 的款还没有任何入池体检 → index-due")
    if os.path.exists(CANDIDATES):
        first = io.open(CANDIDATES, encoding="utf-8-sig").readline().strip()
        cols = [c.strip() for c in first.split(",")]
        has_anchor = "domestic_front_price" in cols or "opp_rmb_price" in cols
        add(group, "selection_candidates.csv", "PASS" if has_anchor else "WARN",
            "%d 列%s" % (len(cols), "" if has_anchor else "（缺结算价锚点列：select_gate 会判 anchor_missing）"))
    else:
        add(group, "selection_candidates.csv", "WARN", "缺失 → select_gate.py --init-template")
    if os.path.exists(LEDGER):
        add(group, "published_offers.csv（已发台账）", "PASS", "存在（Step4.5 去重比对用）")
    else:
        add(group, "published_offers.csv（已发台账）", "WARN", "缺失 → published_ledger.py append")


# ── 输出 ──────────────────────────────────────────────
def render():
    icon = {"PASS": "✅", "WARN": "⚠️ ", "FAIL": "❌", "SKIP": "⏭ "}
    lines = []
    cur = None
    for group, name, status, detail in RESULTS:
        if group != cur:
            lines.append("")
            lines.append("[%s]" % group)
            cur = group
        lines.append("  %s %-30s %s" % (icon.get(status, "?"), name, detail if detail else ""))
    counts = {}
    for _, _, st, _ in RESULTS:
        counts[st] = counts.get(st, 0) + 1
    lines.append("")
    lines.append("汇总: PASS %d / WARN %d / FAIL %d / SKIP %d"
                 % (counts.get("PASS", 0), counts.get("WARN", 0),
                    counts.get("FAIL", 0), counts.get("SKIP", 0)))
    if counts.get("FAIL"):
        lines.append("结论: 有 FAIL —— 先修 FAIL 项再开工（WARN 只代表需人工复核）")
    elif counts.get("WARN"):
        lines.append("结论: 无硬故障，但有 %d 项需人工复核" % counts.get("WARN", 0))
    else:
        lines.append("结论: 全绿，接口契约与依赖均可用")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="Shopee 轻出海接口契约 smoke test（只读）")
    ap.add_argument("--skip-net", action="store_true", help="只跑本地检查，不发网络请求")
    ap.add_argument("--only", default="", help="逗号分隔：runtime,token,erp,frontend,gate,data")
    args = ap.parse_args()

    only = {s.strip() for s in args.only.split(",") if s.strip()}

    def want(g):
        return (not only) or (g in only)

    if want("runtime"):
        check_runtime()
    token = check_token() if want("token") else ""
    if args.skip_net:
        if want("erp") or want("frontend"):
            add("net", "网络检查", "SKIP", "--skip-net：仅本地检查")
    else:
        if want("erp"):
            check_erp(token)
        if want("frontend"):
            check_frontend()
    if want("gate"):
        check_gate()
    if want("data"):
        check_data()

    print(render())
    sys.exit(1 if any(st == "FAIL" for _, _, st, _ in RESULTS) else 0)


if __name__ == "__main__":
    main()
