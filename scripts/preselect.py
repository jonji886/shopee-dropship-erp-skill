#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
preselect.py — Step2 约束前移预筛（2026-11-26 提效改造新增）

背景（VERIFIED，批2 实测 Step2 耗时 7:06 且大量返工）：
  ① 初筛 glob 了全部 aibuy_data/kw_*.csv，混入旧关键词文件（挂绳/沥水篮）→ 重建池子；
  ② 没先按结算价闸的价格上限过滤就给高价品打标 → 打了注定被剔除的图；
  ③ 8 条 D 级主图分 3–4 轮补位检索/打标/下载；
  ④ 2 个发饰品按发饰真实价格带结算倒挂，定稿后才被 select_gate 剔除 → 再补检索替补。

本脚本把「只取本批关键词文件 + 已发台账去重 + 价格上下限 + 评分 + 红线词 +
select_gate 非图片项预检」一次性做完，输出合规池；后续只对池子打标/目检，
不再出现「打完标才发现不能铺」的返工。

用法：
  python3 scripts/preselect.py --keywords "穿戴甲 方形 短款,穿戴甲 豹纹 显白" \
      --anchor 25.67 --category "美妆个护-穿戴甲" --out ./erp_data
  python3 scripts/preselect.py --files aibuy_data/kw_A.csv,aibuy_data/kw_B.csv \
      --anchor 25.67 --max-price 9.75 --out ./erp_data

输出：
  <out>/preselect_pool.json   合规池（已过 select_gate 非图片项）
  <out>/preselect_urls.txt    池子主图 URL 清单（喂给 img_grade.py urls）
"""
import argparse
import csv
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import select_gate  # noqa: E402  复用同一套硬闸，避免两处规则漂移

# 与 select_gate 结算价模板一致（如模板变更须同步）
SETTLE_RATE = select_gate.SETTLE_RATE       # 1.3
SETTLE_ABS = select_gate.SETTLE_ABS         # 5.0
MARKUP = select_gate.PLATFORM_MARKUP_CNY   # 8.0

# 批2 实测有效的补充过滤词（IP/平台/行话/风险形态）
EXTRA_BAD = [
    "三丽鸥", "库洛米", "Kitty", "迪士尼", "宝可梦", "皮卡丘", "米奇", "米妮",
    "汉服", "新中式", "古风", "国风", "正版", "授权",
    # 2026-12-03 移除 "儿童"：无出处且与目标类目冲突——MY 发饰套装头部款就是
    # Kids Hair Clip Set（RM9.15 sold10000，类目=Kids Hair Accessories，LinkFox 12-01
    # 快照 VERIFIED），排除"儿童"等于掐死套装化主打形态；IP 风险由主图卡通形象闸负责。
    "批发", "跨境", "定制", "多规格", "尺寸可选", "亚马逊", "卡通",
    "小红书", "夜市", "摆摊", "抖音", "一件代发",
    # 错受众品（批2 实测混入池子：展示板/练习甲片不是可穿戴成品，发夹按穿戴甲锚点会假通过）
    "展示板", "色卡", "练习甲", "打版", "初学者", "甲片托", "空盒", "工具套装",
]


def soldnum(s):
    s = str(s or "").replace("+", "")
    try:
        return float(s.replace("万", "")) * 10000 if "万" in s else float(s or 0)
    except (TypeError, ValueError):
        return 0


def redline_words():
    words = []
    for group in select_gate.REDLINE.values():
        words.extend(group)
    words.extend(select_gate.SPEC_2D)
    words.extend(select_gate.PACKAGING)
    words.extend(select_gate.AUTO_PARTS)
    words.extend(EXTRA_BAD)
    return words


def load_published(path):
    pub = set()
    if os.path.exists(path):
        for r in csv.DictReader(open(path, encoding="utf-8-sig")):
            if (r.get("offerId") or "").strip():
                pub.add(r["offerId"].strip())
    return pub


def gate_precheck(row, extra_kw):
    """跑 select_gate 的非图片项（imageUrl 留空 → 不触发图片闸），返回 FAIL 列表。"""
    tmp = {
        "offerId": row["offerId"], "title": row["title"],
        "priceLow": row["price"], "priceHigh": row["price"],
        "category": row.get("category", ""), "note": "",
        "imageUrl": "", "collage": "0",
        "domestic_front_price": "", "opp_rmb_price": row.get("anchor", ""),
    }
    ok, issues = select_gate.check_row(tmp, demand_gate=True, price_gate=True,
                                       extra_kw=extra_kw)
    return [i["code"] for i in issues if i["level"] == "FAIL"]


def main():
    ap = argparse.ArgumentParser(description="Step2 约束前移预筛")
    ap.add_argument("--keywords", default="", help="本批关键词，逗号分隔（对应 aibuy_data/kw_<kw>.csv）")
    ap.add_argument("--files", default="", help="直接指定 CSV 文件，逗号分隔（与 --keywords 二选一）")
    ap.add_argument("--anchor", type=float, default=25.67,
                    help="站内同款中位价换算人民币（元）；用于结算价竞争力闸与推导价格上限。"
                         "单独跑本脚本时不要沿用默认 25.67（2026-12-03 前的历史事故锚点），"
                         "用 scripts/market_anchor.py 实算后传入；经 run_batch 调用时由编排层注入")
    ap.add_argument("--max-price", type=float, default=0.0,
                    help="显式价格上限（元）；不传则按 (anchor-5-8)/1.3 推导")
    ap.add_argument("--min-price", type=float, default=2.0)
    ap.add_argument("--min-score", type=float, default=4.0)
    ap.add_argument("--category", default="美妆个护-穿戴甲")
    ap.add_argument("--must-contain", default="",
                    help="标题必须命中的核心词（逗号分隔，任一命中即可）；"
                         "用于把池子锁死在目标形态，避免混入发夹/工具等不同锚点品类"
                         "（批2 两个发夹按穿戴甲锚点假通过、定稿后才被闸门剔除→返工）")
    ap.add_argument("--ledger", default=str(ROOT / "aibuy_data" / "published_offers.csv"))
    ap.add_argument("--exclude", default="", help="额外排除的 offerId，逗号分隔")
    ap.add_argument("--out", default=str(ROOT / "erp_data"))
    a = ap.parse_args()

    files = []
    if a.files:
        files = [x.strip() for x in a.files.split(",") if x.strip()]
    elif a.keywords:
        for kw in [x.strip() for x in a.keywords.split(",") if x.strip()]:
            files.append(str(ROOT / "aibuy_data" / ("kw_%s.csv" % kw)))
    else:
        ap.error("需要 --keywords 或 --files")

    max_price = a.max_price or (a.anchor - SETTLE_ABS - MARKUP) / SETTLE_RATE
    pub = load_published(a.ledger)
    exclude = set(x.strip() for x in a.exclude.split(",") if x.strip())
    bad = redline_words()
    extra_kw = select_gate.load_extra_keywords()
    must = [w.strip() for w in a.must_contain.split(",") if w.strip()]

    stats = Counter()
    pool = {}
    seen_titles = {}  # 同款不同 offer 去重：标题完全相同只保留销量高的那条，
                      # 避免同批铺两个同款被 Shopee 判「另一产品重复」
    for f in files:
        if not os.path.exists(f):
            print("[preselect] 跳过不存在文件: %s" % f, file=sys.stderr)
            stats["file_missing"] += 1
            continue
        kw = Path(f).stem.replace("kw_", "")
        for r in csv.DictReader(open(f, encoding="utf-8-sig")):
            stats["raw"] += 1
            oid = (r.get("offerId") or "").strip()
            title = (r.get("标题") or "").strip()
            if not oid or not title:
                stats["empty"] += 1
                continue
            if oid in pub or oid in exclude:
                stats["dup_or_excluded"] += 1
                continue
            try:
                price = float(r.get("起批价") or 0)
                score = float(r.get("评分") or 0)
            except (TypeError, ValueError):
                stats["bad_number"] += 1
                continue
            if price < a.min_price or price > max_price:
                stats["price_out"] += 1
                continue
            if score < a.min_score:
                stats["low_score"] += 1
                continue
            if any(w.lower() in title.lower() for w in bad):
                stats["redline"] += 1
                continue
            if must and not any(w.lower() in title.lower() for w in must):
                stats["must_contain_miss"] += 1
                continue
            tkey = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff]", "", title).lower()
            if tkey and tkey in seen_titles:
                stats["same_title_dup"] += 1
                continue
            seen_titles[tkey] = oid
            rec = {
                "offerId": oid, "title": title, "price": price, "score": score,
                "sold": r.get("1688月销", ""), "img": (r.get("图片") or "").strip(),
                "kw": kw, "category": a.category, "anchor": a.anchor,
            }
            fails = gate_precheck(rec, extra_kw)
            if fails:
                stats["gate_" + fails[0]] += 1
                continue
            if not rec["img"].startswith("http"):
                stats["no_img"] += 1
                continue
            pool.setdefault(oid, rec)

    ranked = sorted(pool.values(), key=lambda o: (-soldnum(o["sold"]), -o["score"]))
    os.makedirs(a.out, exist_ok=True)
    pool_path = os.path.join(a.out, "preselect_pool.json")
    urls_path = os.path.join(a.out, "preselect_urls.txt")
    json.dump(ranked, open(pool_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(urls_path, "w", encoding="utf-8") as fh:
        for o in ranked:
            fh.write(o["img"] + "\n")

    print("[preselect] 文件 %d 个；价格上限 ¥%.2f（anchor=%.2f）" % (len(files), max_price, a.anchor))
    print("[preselect] 过滤统计: " + ", ".join("%s=%d" % kv for kv in sorted(stats.items())))
    print("[preselect] 合规池 %d 条 → %s" % (len(ranked), pool_path))
    print("[preselect] 待打标 URL %d 条 → %s" % (len(ranked), urls_path))
    if ranked:
        print("[preselect] Top8 预览:")
        for o in ranked[:8]:
            print("  %s | ¥%.2f | 销%s | %s" % (o["offerId"], o["price"], o["sold"], o["title"][:38]))
    return 0 if ranked else 2


if __name__ == "__main__":
    sys.exit(main())
