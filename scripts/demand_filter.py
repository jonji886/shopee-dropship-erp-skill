#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
demand_filter.py — 把 demand_data/ 下的 Shopee 需求数据 CSV 转成 Step1 硬门槛用的 whitelist.json

数据来源（按可信度，无需爬 Shopee，直连已被墙）：
  - 官方免费（最权威）：Shopee 卖家中心「商业洞察」TOP500 热搜词 / Shopee 大学「市场周报」
  - 主源·知虾（Zhixia/萌啦科技，第三方认可度最高、官方 Open API）：蓝海词需会员；
              热销词/飙升热词/热销新词 免费档带「导出」按钮，CSV 含 搜索指数/蓝海指数/商品数
  - 补充·海鹰数据（网页版完全免费,200条/次导出，爬虫源，仅作交叉校验）
  - 已内置：demand_data/2026_sea_baseline.csv（2026 公开聚合 + 知虾 2026-06 越南蓝海词/泰国类目占比）

CSV 列规范（自动识别，大小写/中英文键名均可）：
  方案A（推荐，内置基线用）：entity_type(category|keyword) + name + site + signal_type + value
  方案B（自由导出）：类目级 category + site + gmv_share_pct/product_count_pct；
                    关键词级 keyword + site + search_volume(数值,阈值筛)
                             或 keyword + site + blueocean_tier(高/中高,直接入白名单)

用法：
  python3 scripts/demand_filter.py                  # 用默认阈值读 demand_data/*.csv
  python3 scripts/demand_filter.py --min-volume 3000 --min-share 8
  python3 scripts/demand_filter.py --dir /path --out /path/whitelist.json
"""
import csv
import json
import os
import sys
import glob
from datetime import datetime

DEFAULT_MIN_VOLUME = 5000   # 关键词月搜索量门槛
DEFAULT_MIN_SHARE = 8.0     # 类目占比门槛(%)
BLUEOCEAN_ACCEPT = {"高", "中高", "high", "mid-high", "蓝海"}

NAME_ALIASES = {"name", "名称", "keyword", "关键词", "kw", "词", "搜索词", "category", "类目"}
SITE_ALIASES = {"site", "站点", "country", "region", "国家"}
SHARE_ALIASES = {"gmv_share_pct", "gmv占比", "product_count_pct", "产品数占比",
                 "share", "占比", "pct", "share_pct", "value", "数值", "metric"}
VOL_ALIASES = {"search_volume", "搜索量", "月搜索量", "搜索指数", "热度", "月热度", "volume", "monthly_volume"}
COUNT_ALIASES = {"商品数", "在售商品数", "product_count", "竞争商品数", "competition", "卖家数"}
TIER_ALIASES = {"blueocean_tier", "蓝海值", "tier", "蓝海等级"}
BO_NUM_ALIASES = {"blueocean_index", "蓝海指数", "蓝海值"}
SIGNAL_ALIASES = {"signal_type", "信号类型"}
ENTITY_ALIASES = {"entity_type", "实体类型"}


def _resolve(row, aliases):
    for k, v in row.items():
        if k and k.strip().lower() in aliases and v not in (None, ""):
            return v.strip()
    return None


def _to_float(s):
    try:
        return float(str(s).replace(",", "").replace("%", "").strip())
    except (ValueError, AttributeError):
        return None


def parse_csv(path):
    cats, kws = [], []
    with open(path, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return cats, kws
        fnames = {c.lower().strip() for c in reader.fieldnames if c}
        has_entity_type = bool(fnames & ENTITY_ALIASES)
        has_cat_col = bool(fnames & {"category", "类目", "cate", "cat"})
        has_kw_col = bool(fnames & {"keyword", "关键词", "kw"})

        for row in reader:
            name = (_resolve(row, NAME_ALIASES)
                    or _resolve(row, {"keyword", "关键词", "kw"})
                    or _resolve(row, {"category", "类目"}))
            site = _resolve(row, SITE_ALIASES) or "ALL"
            if not name:
                continue
            etype = (_resolve(row, ENTITY_ALIASES) or "").lower()
            share = _resolve(row, SHARE_ALIASES)
            vol = _resolve(row, VOL_ALIASES)
            tier = _resolve(row, TIER_ALIASES)
            signal = _resolve(row, SIGNAL_ALIASES)
            # 当 signal_type 标明"蓝海等级"类型时，等级值放在 value 列
            if tier is None and signal:
                s = signal.lower()
                if "蓝海" in s or "tier" in s or "blueocean" in s:
                    val = (row.get("value") or row.get("数值") or "").strip()
                    if val and val.lower() in BLUEOCEAN_ACCEPT:
                        tier = val

            if has_entity_type:
                is_cat = etype == "category"
            elif has_cat_col:
                is_cat = name == _resolve(row, {"category", "类目"})
            elif has_kw_col:
                is_cat = False
            else:
                is_cat = share is not None and vol is None and tier is None

            if is_cat:
                sv = _to_float(share)
                if sv is not None:
                    cats.append({"name": name, "site": site, "share": sv,
                                 "source": row.get("source", "") or row.get("来源", "")})
            else:
                cnt = _resolve(row, COUNT_ALIASES)
                v = _to_float(vol) if vol is not None else None
                c = _to_float(cnt) if cnt is not None else None
                bo_num = _to_float(_resolve(row, BO_NUM_ALIASES))  # 知虾「蓝海指数」数值
                bo_ratio = round(v / c, 3) if (v is not None and c) else None
                blueocean = bo_num if bo_num is not None else bo_ratio
                if v is not None:
                    kws.append({"name": name, "site": site, "volume": v,
                                "blueocean": blueocean,
                                "source": row.get("source", "") or row.get("来源", "")})
                elif bo_num is not None:   # 知虾导出自带蓝海指数、无搜索量时也入白名单
                    kws.append({"name": name, "site": site, "volume": None,
                                "blueocean": bo_num,
                                "source": row.get("source", "") or row.get("来源", "")})
                elif tier is not None and tier.lower() in BLUEOCEAN_ACCEPT:
                    kws.append({"name": name, "site": site, "volume": None,
                                "tier": tier, "source": row.get("source", "") or row.get("来源", "")})
    return cats, kws


def main():
    min_volume, min_share = DEFAULT_MIN_VOLUME, DEFAULT_MIN_SHARE
    here = os.path.dirname(os.path.abspath(__file__))
    data_dir = os.path.join(os.path.dirname(here), "demand_data")
    out_path = os.path.join(data_dir, "whitelist.json")
    i = 0
    args = sys.argv[1:]
    while i < len(args):
        a = args[i]
        if a == "--min-volume":
            min_volume = float(args[i + 1]); i += 2
        elif a == "--min-share":
            min_share = float(args[i + 1]); i += 2
        elif a == "--dir":
            data_dir = args[i + 1]; i += 2
        elif a == "--out":
            out_path = args[i + 1]; i += 2
        else:
            i += 1

    csv_files = sorted(glob.glob(os.path.join(data_dir, "*.csv")))
    if not csv_files:
        print(f"[!] demand_data/ 下无 CSV：{data_dir}")
        sys.exit(1)

    all_cats, all_kws = [], []
    for fp in csv_files:
        c, k = parse_csv(fp)
        all_cats += c; all_kws += k
        print(f"  · 读取 {os.path.basename(fp)}：类目 {len(c)} / 关键词 {len(k)}")

    pass_cats = [c for c in all_cats if c["share"] >= min_share]
    pass_kws_vol = [k for k in all_kws if k.get("volume") is not None and k["volume"] >= min_volume]
    pass_kws_blue = [k for k in all_kws if k.get("blueocean") is not None and k["blueocean"] >= 0.5]
    pass_kws_tier = [k for k in all_kws if k.get("tier") and k.get("volume") is None and k.get("blueocean") is None]
    pass_kws = pass_kws_vol + pass_kws_blue + pass_kws_tier

    def uniq(items):
        seen, out = set(), []
        for it in items:
            kk = (it["name"], it.get("site", "ALL"))
            if kk not in seen:
                seen.add(kk); out.append(it)
        return out

    pass_cats = uniq(pass_cats)
    pass_kws = uniq(pass_kws)

    whitelist = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "thresholds": {"min_search_volume": min_volume, "min_category_share_pct": min_share},
        "categories": sorted({c["name"] for c in pass_cats}),
        "keywords": sorted({k["name"] for k in pass_kws}),
        "sources": sorted({x.get("source", "") for x in pass_cats + pass_kws if x.get("source")}),
    }

    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(whitelist, f, ensure_ascii=False, indent=2)

    print(f"\n=== 生成 whitelist.json ===")
    print(f"  类目白名单({len(whitelist['categories'])}): {', '.join(whitelist['categories'])}")
    print(f"  关键词白名单({len(whitelist['keywords'])}): {', '.join(whitelist['keywords'])}")
    print(f"  命中类目: {len(pass_cats)} / 候选 {len(all_cats)}；命中关键词: {len(pass_kws)} / 候选 {len(all_kws)}")
    print(f"  写入: {out_path}")
    print(f"\n→ Step1 硬门槛将仅保留类目/关键词命中白名单的候选；")
    print(f"  接真实搜索量：把知虾/海鹰/官方商业洞察导出的 CSV 丢进 demand_data/ 重跑本脚本。")


if __name__ == "__main__":
    main()
