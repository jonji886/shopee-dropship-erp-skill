#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linkfox_demand.py — LinkFox 真实 Shopee listing JSON → Step2（1688 供给匹配）候选喂料

输入：demand_data/linkfox_*.json（LinkFox MCP youying/shopee/getProductInfos 原始返回，含 errcode/products[]）
      Agent 调 MCP 后把返回体存成该文件（可多站多词多文件）。
输出：demand_data/linkfox_candidates.json（passed+rejected 全量，带原因）
      demand_data/linkfox_candidates.csv（仅 passed，按 score 降序，Step2 直接消费）

红线（标题级；主图级 IP 由 Agent 视觉核查 imageUrl，不在脚本）：
      品牌贴牌词 / 知名动漫·卡通·影视IP词 / "正版·联名·授权"字样 → 一票否决
需求打分（替代遨虾的毛利/同款数维度，LinkFox 无供给侧字段）：
      sold(前30天销量档) / payment(前30天销售额) / rating≥4.8 / ratings≥200 / price 舒适带 / skuNumber 适中

用法：
  python3 scripts/linkfox_demand.py
  python3 scripts/linkfox_demand.py --site MY --kw "storage box"
  python3 scripts/linkfox_demand.py --min-sold 10000 --min-rating 4.8 --min-ratings 200 --topn 30
"""
import csv
import json
import glob
import math
import os
import sys
import argparse

BRAND_TOKENS = ["godrej", "vanzo", "cmall", "shopwithjoy", "stabilo", "foxdry"]
IP_TOKENS = ["hello kitty", "kitty", "sanrio", "三丽鸥", "迪士尼", "disney", "米奇", "米妮", "草莓熊",
             "玲娜贝儿", "艾莎", "漫威", "marvel", "蜘蛛侠", "钢铁侠", "美国队长", "宝可梦", "皮卡丘",
             "pokemon", "奥特曼", "哆啦a梦", "doraemon", "蜡笔小新", "海绵宝宝", "小黄人", "minions",
             "芭比", "barbie", "loopy", "露比", "line friends", "哈利波特", "harry potter", "任天堂", "nintendo"]
AUTH_TOKENS = ["正版", "联名", "授权"]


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
    ap.add_argument("--site", default="")
    ap.add_argument("--kw", default="")
    ap.add_argument("--min-sold", type=float, default=10000)
    ap.add_argument("--min-rating", type=float, default=4.8)
    ap.add_argument("--min-ratings", type=float, default=200)
    ap.add_argument("--min-price", type=float, default=0.0)
    ap.add_argument("--max-price", type=float, default=1e9)
    ap.add_argument("--topn", type=int, default=50)
    ap.add_argument("--out")
    a = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    data_dir = a.dir or os.path.join(os.path.dirname(here), "demand_data")
    out_path = a.out or os.path.join(data_dir, "lf_candidates.json")
    csv_path = os.path.splitext(out_path)[0] + ".csv"

    files = sorted(glob.glob(os.path.join(data_dir, "linkfox_*.json")))
    if not files:
        print("[!] demand_data/ 下无 linkfox_*.json：先由 Agent 调用 LinkFox MCP 并把返回体存盘")
        sys.exit(1)

    passed, rejected = [], []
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
        print("  · 读取 %s：%d 条" % (os.path.basename(fp), len(prods)))
        for p in prods:
            title = p.get("title") or ""
            hit = redline_hit(title)
            cur = p.get("currency", "") or ""
            site = a.site or (cur.replace("RM", "").replace("(MYR)", "").replace("()", "").strip()) or p.get("shopLocation", "")
            rec = dict(title=title, imageUrl=p.get("imageUrl", ""),
                       categoryStructure=p.get("categoryStructure", ""), site=site,
                       sold=f(p.get("sold")), payment=f(p.get("payment")),
                       rating=f(p.get("rating")), ratings=f(p.get("ratings")),
                       price=f(p.get("price")), currency=cur,
                       shopeeUrl=p.get("shopeeUrl") or p.get("productPageUrl", ""), pid=p.get("pid", ""))
            if hit:
                rec["reject"] = hit
                rejected.append(rec)
                continue
            sc, m = score(p)
            price = m["price"]
            if m["sold"] < a.min_sold or m["rating"] < a.min_rating or m["ratings"] < a.min_ratings:
                rec["reject"] = "需求门槛未达(sold≥%s,rating≥%s,ratings≥%s)" % (a.min_sold, a.min_rating, a.min_ratings)
                rejected.append(rec)
                continue
            if not (a.min_price <= price <= a.max_price):
                rec["reject"] = "价格越带(%s 不在 %s-%s)" % (price, a.min_price, a.max_price)
                rejected.append(rec)
                continue
            rec["score"] = sc
            passed.append(rec)

    passed.sort(key=lambda r: r.get("score", 0), reverse=True)
    passed = passed[:a.topn]
    for i, r in enumerate(passed, 1):
        r["rank"] = i

    import datetime
    with open(out_path, "w", encoding="utf-8") as fo:
        json.dump({"generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
                   "thresholds": {"min_sold": a.min_sold, "min_rating": a.min_rating,
                                  "min_ratings": a.min_ratings, "price_band": [a.min_price, a.max_price],
                                  "topn": a.topn},
                   "passed": passed, "rejected": rejected}, fo, ensure_ascii=False, indent=2)

    cols = ["rank", "title", "imageUrl", "categoryStructure", "site", "sold", "payment", "rating",
            "ratings", "price", "currency", "shopeeUrl", "pid", "score"]
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as fc:
        w = csv.DictWriter(fc, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        for r in passed:
            w.writerow(r)

    print("\n=== LinkFox 候选喂料 ===")
    print("  通过(喂Step2): %d / 候选 %d；淘汰: %d" % (len(passed), len(passed) + len(rejected), len(rejected)))
    print("  写入: %s" % out_path)
    print("  CSV : %s" % csv_path)
    print("  → Agent 用 title 抽核心词做 Step2 search --keyword；用 imageUrl 做 search-image --image-url")


if __name__ == "__main__":
    main()
