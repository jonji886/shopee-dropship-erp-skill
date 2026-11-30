#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
demand_cache_check.py — LinkFox 需求数据本地缓存台账（省积分，先查缓存再决定拉新）

背景：mcp__linkfox__proxy_call youying/shopee/getProductInfos 每次调用扣积分。
返回体每条商品带 statTime（友鹰数据统计时间，权威新鲜度），文件 mtime 是本地落盘时间。
本脚本只读 demand_data/，输出每个快照的新鲜度 verdict，供 Agent 决策：
  fresh   (statTime ≤7天)   → 直接复用，不花积分
  aging   (7<天 ≤14天)      → 稳定类目（发饰/配件）可复用并标注；结论敏感时重拉
  stale   (>14天 或无statTime) → 必须重拉
  nodata  缓存里没有该 <site>_<keyword> → 需拉新

用法：
  python3 scripts/demand_cache_check.py --site MY                 # 列出该站全部快照
  python3 scripts/demand_cache_check.py --site MY --kw hairclip phonecase   # 按词查 verdict
  python3 scripts/demand_cache_check.py --site MY --kw hairclip --json      # 机器可读输出
匹配规则：文件名 linkfox_<site>_<keyword>*.json（site 全称或两字码，keyword 不区分大小写、忽略下划线）。
同词多文件取 statTime 最新的一份。
"""
import argparse
import glob
import json
import os
import re
import sys
from datetime import datetime, timezone, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "..", "demand_data")
CN_TZ = timezone(timedelta(hours=8))
FRESH_DAYS, AGING_DAYS = 7, 14

def parse_stat_time(v):
    if not v:
        return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=CN_TZ)
        except ValueError:
            continue
    try:
        return datetime.fromtimestamp(int(float(s)) / (1000 if float(s) > 1e11 else 1), CN_TZ)
    except (ValueError, OSError):
        return None

def scan_files(site, data_dir):
    """返回 {keyword_norm: [(path, stat_dt, mtime_dt, n_products)]}，site 匹配全称或两字码。"""
    out = {}
    sites_full = {"MY": "malaysia", "PH": "philippines", "TH": "thailand", "VN": "vietnam",
                  "SG": "singapore", "ID": "indonesia", "BR": "brazil", "MX": "mexico", "TW": "taiwan"}
    tokens = {site.lower()} | {v.lower() for k, v in sites_full.items() if k.lower() == site.lower()}
    for f in glob.glob(os.path.join(data_dir, "linkfox_*.json")):
        m = re.match(r"linkfox_(.+?)_(.+?)(?:_\d{6,8})?\.json$", os.path.basename(f))
        if not m:
            continue
        site_tok, kw = m.group(1).lower(), m.group(2).lower()
        if site_tok not in tokens:
            continue
        try:
            d = json.load(open(f))
        except Exception:
            continue
        products = d.get("products") or (d.get("data") or {}).get("products") or []
        st = None
        for p in products[:20]:
            st = parse_stat_time(p.get("statTime"))
            if st:
                break
        mt = datetime.fromtimestamp(os.path.getmtime(f), CN_TZ)
        key = re.sub(r"[^a-z0-9]", "", kw)
        out.setdefault(key, []).append((f, st, mt, len(products)))
    return out

def verdict(dt, now):
    if dt is None:
        return "stale", None
    age = (now - dt).days + (now - dt).seconds / 86400
    if age <= FRESH_DAYS:
        return "fresh", age
    if age <= AGING_DAYS:
        return "aging", age
    return "stale", age

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--site", required=True)
    ap.add_argument("--kw", nargs="*", default=None)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--dir", default=DATA_DIR)
    args = ap.parse_args()
    now = datetime.now(CN_TZ)
    table = scan_files(args.site, args.dir)
    rows = []
    if args.kw:
        for kw in args.kw:
            key = re.sub(r"[^a-z0-9]", "", kw.lower())
            cands = table.get(key) or []
            if not cands:
                rows.append(dict(keyword=kw, verdict="nodata", file=None))
                continue
            best = max(cands, key=lambda x: (x[1] or datetime(1970, 1, 1, tzinfo=CN_TZ), x[2]))
            v, age = verdict(best[1], now)
            rows.append(dict(keyword=kw, verdict=v, age_days=round(age, 1) if age is not None else None,
                             stat_time=str(best[1])[:16] if best[1] else None, n=best[3], file=best[0]))
    else:
        for key, cands in sorted(table.items()):
            for f, st, mt, n in sorted(cands, key=lambda x: x[1] or x[2]):
                v, age = verdict(st or mt, now)
                rows.append(dict(keyword=key, verdict=v, age_days=round(age, 1) if age is not None else None,
                                 stat_time=str(st)[:16] if st else None, n=n, file=f))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        for r in rows:
            print(f"[{r['verdict']:5s}] {r['keyword']:22s} stat={str(r.get('stat_time'))[:10]} "
                  f"age={r.get('age_days')}d n={r.get('n')} {os.path.basename(r.get('file') or '-')}")
    # 退出码：全部 fresh=0；有 aging=2；有 stale/nodata=1（提示 Agent 需要拉新）
    vs = {r["verdict"] for r in rows}
    sys.exit(0 if vs <= {"fresh"} else (2 if vs <= {"fresh", "aging"} else 1))

if __name__ == "__main__":
    main()
