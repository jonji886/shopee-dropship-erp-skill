#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
market_anchor.py — 按类目从 LinkFox 快照实算结算价锚点（2026-12-03 新增）

背景（闸门失效根因，VERIFIED）：run_batch.py 把整批同一个 `--anchor` 常量写进每行
`opp_rmb_price`（穿戴甲默认 25.67 / 发饰批手填 18.00），而 MY 真实市场中位仅
发饰 ¥4.02 / 穿戴甲 ¥5.60（LinkFox 快照 RM2.52/RM3.51 × 中行牌价 1.5947），
锚点被高估 4.5 倍 → select_gate 闸门B（结算价+8 ≤ opp_rmb_price）恒 PASS，
价格闸从未拦下任何一款（my100_b1_nails 23 款全过、my100_b2_hair 30 款全过）。

本模块做两件事：
1. **锚点实算**：读 demand_data/linkfox_*.json（LinkFox youying/shopee 原始返回），
   按 --kw 匹配文件、--site 过滤站点，用**销量加权中位数**算市场锚点（CNY）：
   纯中位会被大量 RM0.1 清仓位拉低（发饰 100 条全量中位 RM2.52，但 TOP 销量款
   RM1.78-3.52），销量加权既抗离群又反映"实际卖得动的价格"。
2. **实时汇率**：open.er-api.com（免费无 key），失败回退内置牌价表（带 fetch 日期，
   超 7 天在 note 里标注过期风险）。

口径诚实：
- LinkFox 快照 = THIRD_PARTY_ONLY（第三方数据快照，非 Shopee 官方，档位化 sold）；
- 锚点语义 = 市场**前台零售价**（CNY）。闸门B 判 `结算价+8 ≤ 锚点` 中 +8 是
  skill 自设 markup 假设（未验证），报告必须原样携带；
- 销量加权用 log1p(sold) 平滑（sold 是 10000 封顶档位值，直接加权会被封顶款垄断）。

用法：
  python3 scripts/market_anchor.py --kw hairclip --site MY
  python3 scripts/market_anchor.py --kw hairclip --site MY --json
  # run_batch 集成：--anchor auto --demand-kw hairclip --site MY
"""
import argparse
import glob
import json
import math
import os
import re
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMAND_DIR = os.path.join(ROOT, "demand_data")

# 内置回退牌价：1 站点币 ≈ N 人民币（中行 2026-12-03 牌价，100 林吉特=159.47）
FALLBACK_FX_CNY = {
    "MYR": 1.5947, "PHP": 0.1042, "THB": 0.1966, "VND": 0.000256,
    "SGD": 5.1598, "IDR": 0.000362, "BRL": 1.1927, "MXN": 0.334, "TWD": 0.221,
}
FALLBACK_DATE = "2026-12-03"  # 内置表日期；回退时若距今 >7 天须标注过期风险
FX_CACHE_TTL = 24 * 3600
FX_CACHE = os.path.join(ROOT, "demand_data", "_fx_cache.json")


def _fetch_fx_online():
    """open.er-api.com 拉实时汇率，返回 {ISO: 1单位外币≈CNY}。失败抛异常。"""
    url = "https://open.er-api.com/v6/latest/CNY"
    with urllib.request.urlopen(url, timeout=10) as r:
        d = json.load(r)
    if d.get("result") != "success":
        raise RuntimeError("fx api result=%s" % d.get("result"))
    out = {}
    for iso, per_cny in (d.get("rates") or {}).items():
        if iso in FALLBACK_FX_CNY and per_cny:
            try:
                out[iso] = 1.0 / float(per_cny)
            except (TypeError, ValueError, ZeroDivisionError):
                pass
    if not out:
        raise RuntimeError("fx api: no usable rates")
    return out, str(d.get("time_last_update_utc", ""))


def get_fx(currencies, allow_network=True):
    """返回 ({ISO: cny_rate}, source_str)。缓存 → 在线 → 内置表 三级回退。"""
    currencies = sorted({c for c in currencies if c})
    # 1) 缓存
    try:
        cache = json.load(open(FX_CACHE, encoding="utf-8"))
        if (time.time() - cache.get("ts", 0)) < FX_CACHE_TTL:
            rates = cache.get("rates") or {}
            if all(c in rates for c in currencies):
                return ({c: rates[c] for c in currencies},
                        "缓存汇率 %s" % time.strftime(
                            "%Y-%m-%d", time.localtime(cache.get("ts", 0))))
    except Exception:
        pass
    # 2) 在线
    if allow_network:
        try:
            rates, stamp = _fetch_fx_online()
            merged = {**(json.load(open(FX_CACHE, encoding="utf-8")).get("rates")
                        if os.path.exists(FX_CACHE) else {}), **rates}
            os.makedirs(os.path.dirname(FX_CACHE), exist_ok=True)
            json.dump({"ts": time.time(), "rates": merged, "stamp": stamp},
                      open(FX_CACHE, "w", encoding="utf-8"))
            return ({c: rates[c] for c in currencies if c in rates},
                    "实时汇率 open.er-api.com %s" % stamp)
        except Exception as e:
            print("[market_anchor] 在线汇率失败，回退内置牌价表(%s): %s"
                  % (FALLBACK_DATE, e), file=sys.stderr)
    # 3) 内置表
    age = (time.time() - time.mktime(
        time.strptime(FALLBACK_DATE, "%Y-%m-%d"))) / 86400
    tag = "内置牌价表 %s" % FALLBACK_DATE
    if age > 7:
        tag += "（⚠ 距今 %.0f 天，过期风险须人工确认）" % age
    return ({c: FALLBACK_FX_CNY[c] for c in currencies if c in FALLBACK_FX_CNY}, tag)


def load_products(path):
    d = json.load(open(path, encoding="utf-8-sig"))
    return d.get("products") or (d.get("data") or {}).get("products") or []


def iso_of(product):
    m = re.search(r"\(([A-Za-z]{3})\)", str(product.get("currency") or ""))
    return m.group(1).upper() if m else ""


def _wmedian(pairs):
    """[(value, weight)] 加权中位数。"""
    pairs = sorted(pairs)
    total = sum(w for _, w in pairs)
    if total <= 0:
        return None
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= total / 2.0:
            return v
    return pairs[-1][0]


def compute_anchor(products, site="", min_sold=0, band=None):
    """LinkFox products[] → 锚点 dict。价格按 currency ISO 分组各自换算 CNY 再合并，
    避免混站快照互相污染；site 非空时只取该站；band=(lo,hi) 按当地币价格带过滤
    （套装策略必须带 band：全量中位被单件红海主导，套装档锚点取 RM8-15 子集）。"""
    fx_map, fx_src = get_fx([iso_of(p) for p in products])
    per_cur = {}
    for p in products:
        iso = iso_of(p) or "UNKNOWN"
        cur = site_of(p) if site else ""
        if site and cur and cur != site:
            continue
        try:
            price_local = float(p.get("price") or 0)
        except (TypeError, ValueError):
            continue
        if price_local <= 0:
            continue
        if band and not (band[0] <= price_local <= band[1]):
            continue
        sold = int(p.get("sold") or 0)
        if sold < min_sold:
            continue
        per_cur.setdefault(iso, []).append((price_local, sold))
    rows = []
    all_pairs = []  # (cny_price, log1p weight)
    for iso, lst in per_cur.items():
        rate = fx_map.get(iso)
        if not rate:
            continue
        n = len(lst)
        plain = sorted(x for x, _ in lst)
        wmed_local = _wmedian([(x, math.log1p(s)) for x, s in lst])
        cny_pairs = [(x * rate, math.log1p(s)) for x, s in lst]
        wmed_cny = _wmedian(cny_pairs)
        med_cny = plain[n // 2] * rate
        rows.append({"currency": iso, "n": n,
                     "plain_median_local": round(plain[n // 2], 2),
                     "weighted_median_local": round(wmed_local or 0, 2),
                     "median_cny": round(med_cny, 2),
                     "weighted_median_cny": round(wmed_cny or 0, 2)})
        all_pairs += cny_pairs
    anchor = _wmedian(all_pairs) if all_pairs else None
    if anchor is None:
        return {"anchor_cny": None, "error": "快照中无可用价格（检查 --kw 命中文件/字段）",
                "by_currency": rows, "fx_source": fx_src}
    out = {"anchor_cny": round(anchor, 2),
           "method": "销量加权中位数(log1p平滑)×实时汇率",
           "by_currency": rows, "fx_source": fx_src}
    if band:
        # band 策略的判据语义：商品允许落在 [band_lo, band_hi] 档内。
        # anchor_cny=档内中位（排序/参照用）；anchor_hi_cny=档上限（闸门B/来源价推导用），
        # 用中位推 max_price 会把档内中高价货源误杀（12-03 实测 ¥7.8 真18件套被毙）。
        rates = [fx_map.get(iso) for iso in per_cur if fx_map.get(iso)]
        out["anchor_hi_cny"] = round(band[1] * (max(rates) if rates else 1.6), 2)
    out["caveat"] = ("THIRD_PARTY_ONLY：LinkFox 快照档位价；锚点=市场前台零售价(CNY)，"
                     "闸门B 判据 结算价+markup假设8 ≤ 锚点"
                     + ("；band 策略 max_price 必须用 anchor_hi_cny" if band else ""))
    return out


def site_of(p):
    """从 currency 括号内 ISO 码推站点码（LinkFox 字段口径）。"""
    m = re.search(r"\(([A-Za-z]{3})\)", str(p.get("currency") or ""))
    if m:
        iso2site = {"MYR": "MY", "PHP": "PH", "THB": "TH", "VND": "VN",
                    "SGD": "SG", "IDR": "ID", "BRL": "BR", "MXN": "MX", "TWD": "TW"}
        return iso2site.get(m.group(1).upper(), "")
    return ""


def find_files(kw):
    hits = sorted(glob.glob(os.path.join(DEMAND_DIR, "linkfox_*%s*.json" % kw)))
    return hits


def main():
    ap = argparse.ArgumentParser(description="按类目从 LinkFox 快照实算结算价锚点")
    ap.add_argument("--kw", required=True, help="匹配 demand_data/linkfox_*<kw>*.json")
    ap.add_argument("--site", default="", help="站点码过滤 MY/PH/TH/VN/SG/ID/BR")
    ap.add_argument("--min-sold", type=int, default=0,
                    help="只统计 sold≥N 的款（默认全量；档位化 sold）")
    ap.add_argument("--band", default="",
                    help="当地币价格带 '8,15'：只对套装/礼盒策略启用！锚点取该档中位，"
                         "必须同时用 --must-contain 锁死套装形态，否则单件货源会被"
                         "套装档锚点假通过（重演橡皮图章事故）")
    ap.add_argument("--json", action="store_true", help="输出 JSON（供 run_batch 消费）")
    a = ap.parse_args()
    band = None
    if a.band.strip():
        try:
            lo, hi = [float(x) for x in a.band.split(",")]
            band = (lo, hi)
        except Exception:
            print("[market_anchor] --band 需形如 '8,15'", file=sys.stderr)
            return 2
    files = find_files(a.kw)
    if not files:
        print("[market_anchor] ✗ 无匹配快照文件: demand_data/linkfox_*%s*.json"
              "\n  → 先让 Agent 调 LinkFox MCP 取数落盘，或换 --kw" % a.kw,
              file=sys.stderr)
        return 2
    products = []
    for f in files:
        try:
            products += load_products(f)
        except Exception as e:
            print("[market_anchor] 跳过坏文件 %s: %s" % (os.path.basename(f), e),
                  file=sys.stderr)
    res = compute_anchor(products, site=a.site, min_sold=a.min_sold, band=band)
    if band:
        res["band_local"] = list(band)
    res["files"] = [os.path.basename(f) for f in files]
    res["kw"] = a.kw
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0 if res.get("anchor_cny") else 1


if __name__ == "__main__":
    sys.exit(main())
