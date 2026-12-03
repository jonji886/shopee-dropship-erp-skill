#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linkfox_demand.py — LinkFox 真实 Shopee listing JSON → Step2（1688 供给匹配）候选喂料

输入：demand_data/linkfox_*.json（LinkFox MCP youying/shopee/getProductInfos 原始返回，含 errcode/products[]）
      Agent 调 MCP 后把返回体存成该文件（可多站多词多文件）。
输出：demand_data/lf_candidates.json（passed+rejected 全量，带原因）
      demand_data/lf_candidates.csv（仅 passed，按 score 降序，Step2 直接消费）

红线（标题级；主图级 IP 由 Agent 视觉核查 imageUrl，不在脚本）：
      品牌贴牌词 / 知名动漫·卡通·影视IP词 / "正版·联名·授权"字样 → 一票否决

两种筛选策略（--strategy）：
      volume  跟爆款：要 sold 高、评分高、评价多（老链接才有）。适合"验证需求是否真实存在"。
      entry   新店切入位：要 sold 中低、评价少、评分够（新品也能进）。适合"找冷启动位置"。
              ⚠ 默认 volume 是历史行为；找新店切入位必须显式 --strategy entry，
                否则会用 sold≥10000 把全部潜力位筛掉（实测 200 条只留 17 条，且全是封顶爆款）。

用法：
  python3 scripts/linkfox_demand.py --strategy entry --site MY        # 找 MY 站新店可切入位
  python3 scripts/linkfox_demand.py --strategy entry --cross-border-only
  python3 scripts/linkfox_demand.py                                   # 历史默认（volume）
  python3 scripts/linkfox_demand.py --min-sold 200 --max-sold 5000 --max-ratings 800   # 手调
"""
import argparse
import csv
import glob
import json
import math
import os
import re
import sys

BRAND_TOKENS = ["godrej", "vanzo", "cmall", "shopwithjoy", "stabilo", "foxdry"]
IP_TOKENS = ["hello kitty", "kitty", "sanrio", "三丽鸥", "迪士尼", "disney", "米奇", "米妮", "草莓熊",
             "玲娜贝儿", "艾莎", "漫威", "marvel", "蜘蛛侠", "钢铁侠", "美国队长", "宝可梦", "皮卡丘",
             "pokemon", "奥特曼", "哆啦a梦", "doraemon", "蜡笔小新", "海绵宝宝", "小黄人", "minions",
             "芭比", "barbie", "loopy", "露比", "line friends", "哈利波特", "harry potter", "任天堂", "nintendo"]
AUTH_TOKENS = ["正版", "联名", "授权"]

# 币种 → 站点码。LinkFox 的 currency 形如 "RM (MYR)" / "₱ (PHP)"，括号内是 ISO 码。
SITE_BY_CURRENCY = {"MYR": "MY", "PHP": "PH", "THB": "TH", "VND": "VN", "SGD": "SG",
                    "IDR": "ID", "BRL": "BR", "MXN": "MX", "TWD": "TW"}
SITE_ALIAS = {"malaysia": "MY", "philippines": "PH", "thailand": "TH", "vietnam": "VN",
              "singapore": "SG", "indonesia": "ID", "brazil": "BR", "mexico": "MX", "taiwan": "TW"}

# 策略预设。显式命令行参数优先于策略。
STRATEGY = {
    "volume": dict(min_sold=10000, max_sold=1e9, min_rating=4.8, min_ratings=200, max_ratings=1e9),
    "entry": dict(min_sold=200, max_sold=5000, min_rating=4.4, min_ratings=20, max_ratings=800),
}


def norm_site(v):
    """把 'malaysia' / 'MY' / 'myr' 统一成 'MY'；认不出返回空串。"""
    if not v:
        return ""
    s = str(v).strip()
    up = s.upper()
    if up in SITE_BY_CURRENCY:
        return SITE_BY_CURRENCY[up]
    if up in SITE_BY_CURRENCY.values():
        return up
    return SITE_ALIAS.get(s.lower(), "")


def site_of(p):
    """从单条商品推断站点：currency 的 ISO 码优先，其次 shopLocation。"""
    cur = p.get("currency") or ""
    m = re.search(r"\(([A-Za-z]{3})\)", cur)
    if m and m.group(1).upper() in SITE_BY_CURRENCY:
        return SITE_BY_CURRENCY[m.group(1).upper()]
    m2 = re.search(r"\b([A-Za-z]{3})\b", cur)
    if m2 and m2.group(1).upper() in SITE_BY_CURRENCY:
        return SITE_BY_CURRENCY[m2.group(1).upper()]
    return norm_site(p.get("shopLocation", ""))


def redline_hit(title):
    t = (title or "").lower()
    for tok in BRAND_TOKENS + IP_TOKENS:
        if tok in t:
            return "品牌/IP命中:%s" % tok
    for tok in AUTH_TOKENS:
        if tok in t:
            return "授权字样:%s(需Agent视觉复核是否真IP)" % tok
    return None


def f(x):
    try:
        return float(str(x).replace(",", "").replace("%", "").strip())
    except Exception:
        return 0.0


def score(p):
    sold, pay = f(p.get("sold")), f(p.get("payment"))
    rating, ratings = f(p.get("rating")), f(p.get("ratings"))
    price, sku = f(p.get("price")), f(p.get("skuNumber"))
    s_sold = math.log10(sold + 1) / 5.0
    s_pay = math.log10(pay + 1) / 7.0
    s_rating = max(0.0, (rating - 4.5) / 0.5)
    s_ratings = math.log10(ratings + 1) / 4.0
    s_sku = (1.0 - min(sku / 30.0, 1.0)) if sku > 0 else 0.5
    sc = 0.30 * s_sold + 0.20 * s_pay + 0.20 * s_rating + 0.15 * s_ratings + 0.15 * s_sku
    return round(min(sc, 1.0), 4), dict(sold=sold, pay=pay, rating=rating, ratings=ratings, price=price, sku=sku)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir")
    ap.add_argument("--site", default="", help="只保留该站点：MY/PH/TH/VN/SG/ID/BR/MX/TW 或 malaysia 等全称")
    ap.add_argument("--kw", default="", help="只处理文件名含该关键词的 linkfox_*.json")
    ap.add_argument("--strategy", choices=["volume", "entry"], default="volume",
                    help="volume=跟爆款(历史默认) / entry=找新店可切入位(中低销量+少评价)")
    ap.add_argument("--min-sold", type=float, default=None)
    ap.add_argument("--max-sold", type=float, default=None)
    ap.add_argument("--min-rating", type=float, default=None)
    ap.add_argument("--min-ratings", type=float, default=None)
    ap.add_argument("--max-ratings", type=float, default=None)
    ap.add_argument("--min-price", type=float, default=0.0)
    ap.add_argument("--max-price", type=float, default=1e9)
    ap.add_argument("--cross-border-only", action="store_true", help="只保留跨境店(cbOption=1)")
    ap.add_argument("--topn", type=int, default=50)
    ap.add_argument("--out")
    a = ap.parse_args()

    preset = dict(STRATEGY[a.strategy])
    for k in ("min_sold", "max_sold", "min_rating", "min_ratings", "max_ratings"):
        v = getattr(a, k)
        if v is not None:
            preset[k] = v
    want_site = norm_site(a.site) or a.site.strip().upper()

    here = os.path.dirname(os.path.abspath(__file__))
    data_dir = a.dir or os.path.join(os.path.dirname(here), "demand_data")
    out_path = a.out or os.path.join(data_dir, "lf_candidates.json")
    csv_path = os.path.splitext(out_path)[0] + ".csv"

    files = sorted(glob.glob(os.path.join(data_dir, "linkfox_*.json")))
    if a.kw:
        files = [x for x in files if a.kw.lower() in os.path.basename(x).lower()]
    if not files:
        print("[!] demand_data/ 下无可用的 linkfox_*.json：先由 Agent 调用 LinkFox MCP 并把返回体存盘")
        sys.exit(1)

    passed, rejected = [], []
    seen = set()
    for fp in files:
        try:
            data = json.load(open(fp, encoding="utf-8"))
        except Exception as e:
            print("  · 跳过无法解析 %s: %s" % (os.path.basename(fp), e))
            continue
        if data.get("errcode") != 200:
            print("  · 跳过非200 %s: errcode=%s" % (os.path.basename(fp), data.get("errcode")))
            continue
        prods = data.get("products") or []
        kept = 0
        for p in prods:
            title = p.get("title") or ""
            site = site_of(p)
            if want_site and site != want_site:
                continue
            kept += 1
            cur = p.get("currency", "") or ""
            pid = p.get("pid", "")
            rec = dict(title=title, imageUrl=p.get("imageUrl", ""),
                       categoryStructure=p.get("categoryStructure", ""), site=site,
                       sold=f(p.get("sold")), payment=f(p.get("payment")),
                       rating=f(p.get("rating")), ratings=f(p.get("ratings")),
                       price=f(p.get("price")), currency=cur,
                       shopLocation=p.get("shopLocation", ""), cbOption=p.get("cbOption", ""),
                       skuNumber=p.get("skuNumber", ""),
                       shopeeUrl=p.get("shopeeUrl") or p.get("productPageUrl", ""), pid=pid,
                       _file=os.path.basename(fp))
            hit = redline_hit(title)
            if hit:
                rec["reject"] = hit
                rejected.append(rec)
                continue
            if pid and pid in seen:
                rec["reject"] = "重复pid(多文件重复)"
                rejected.append(rec)
                continue
            sc, m = score(p)
            eff = round(m["sold"] / max(m["ratings"], 1.0), 1)
            rec["eff"] = eff
            if a.cross_border_only and str(rec["cbOption"]) != "1":
                rec["reject"] = "非跨境店(cbOption=%s)" % rec["cbOption"]
                rejected.append(rec)
                continue
            if not (preset["min_sold"] <= m["sold"] <= preset["max_sold"]):
                rec["reject"] = "销量越界(sold=%s 不在 %s-%s)" % (m["sold"], preset["min_sold"], preset["max_sold"])
                rejected.append(rec)
                continue
            if not (preset["min_ratings"] <= m["ratings"] <= preset["max_ratings"]):
                rec["reject"] = "评价数越界(ratings=%s 不在 %s-%s)" % (m["ratings"], preset["min_ratings"], preset["max_ratings"])
                rejected.append(rec)
                continue
            if m["rating"] < preset["min_rating"]:
                rec["reject"] = "评分不足(rating=%s < %s)" % (m["rating"], preset["min_rating"])
                rejected.append(rec)
                continue
            if not (a.min_price <= m["price"] <= a.max_price):
                rec["reject"] = "价格越带(%s 不在 %s-%s)" % (m["price"], a.min_price, a.max_price)
                rejected.append(rec)
                continue
            rec["score"] = sc
            passed.append(rec)
            if pid:
                seen.add(pid)
        print("  · 读取 %s：%d 条，站点命中 %d" % (os.path.basename(fp), len(prods), kept))

    passed.sort(key=lambda r: (r.get("score", 0), r.get("eff", 0)), reverse=True)
    passed = passed[:a.topn]
    for i, r in enumerate(passed, 1):
        r["rank"] = i

    import datetime
    with open(out_path, "w", encoding="utf-8") as fo:
        json.dump({"generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
                   "strategy": a.strategy, "site_filter": want_site or "ALL",
                   "cross_border_only": a.cross_border_only,
                   "thresholds": dict(preset, price_band=[a.min_price, a.max_price], topn=a.topn),
                   "passed": passed, "rejected": rejected}, fo, ensure_ascii=False, indent=2)

    cols = ["rank", "title", "imageUrl", "categoryStructure", "site", "sold", "payment", "rating",
            "ratings", "eff", "price", "currency", "shopLocation", "cbOption", "skuNumber",
            "shopeeUrl", "pid", "score"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fc:
        w = csv.DictWriter(fc, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in passed:
            w.writerow(r)

    total = len(passed) + len(rejected)
    print("\n=== LinkFox 候选喂料（strategy=%s, site=%s）===" % (a.strategy, want_site or "ALL"))
    print("  通过(喂Step2): %d / 候选 %d；淘汰: %d" % (len(passed), total, len(rejected)))
    import collections
    print("  通过站点分布: %s" % dict(collections.Counter(r["site"] for r in passed)))
    print("  写入: %s" % out_path)
    print("  CSV : %s" % csv_path)


if __name__ == "__main__":
    main()
