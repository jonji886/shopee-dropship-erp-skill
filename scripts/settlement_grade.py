#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
settlement_grade.py — 在售商品按结算价分级 + 调价可行性判断

输入：ERP 在线商品 JSON（online_onsale_*.json，元素含 numIid / title / platformItemSkuList[].settlementPrice）
输出：控制台摘要 + 可选 CSV（含分级、前台价、反解来源价、处置建议）

核心公式（来自 references/selection-rules.md L101-107）：
  结算价 = (来源价 + 2) × 1.4          # 2=国内仓运费+包装，1.4=目标毛利
  前台价 ≈ 结算价 + markup              # markup=国际物流+本地配送+佣金+平台利润

**markup 与 fx 都是假设，不是平台真实值。** 本脚本会在报告头部强制打印，
  验收方式：卖家后台「建议零售价」− 结算价 = 真实 markup。

关键判断：
  想压到某个前台价，需要的结算价 = 前台价换算成人民币 − markup；
  若为负 ⇒ 在该模板下数学上做不到，只能换更便宜的货源或换品类（调价无效）。

用法：
  python3 scripts/settlement_grade.py --file erp_data/online_onsale_after_off50.json
  python3 scripts/settlement_grade.py --file x.json --markup 8 --fx 1.7 --out grade.csv
"""
import argparse
import csv
import json
import re
import statistics
import sys

# 品类规则：顺序敏感，先匹配更具体的
CAT_RULES = [
    ("制冰盒", r"制冰|冰球|冰格|冰块模具"),
    ("清洁布", r"抹布|清洁布|洗碗布|洗护袋|护洗袋"),
    ("厨房小件", r"沥水|水槽|洗菜|过滤网|漏网"),
    ("厨房耗材", r"酱料|蘸料|调味盒|一次性"),
    ("家居收纳", r"收纳|整理|储物|置物|收纳袋|收纳包"),
    ("文具贴纸", r"贴纸|手账"),
    ("宠物", r"宠物|猫咪|狗狗|犬|逗猫|拾便|猫砂|猫玩具|铲屎"),
    ("发饰", r"发夹|发饰|发圈|抓夹|发绳|头饰|发带|穿戴甲|美甲|甲片"),
    ("箱包配饰", r"钱包|皮夹|卡包|钥匙扣|挂件|手机链|挂绳"),
    ("服饰鞋", r"裤|衣|内裤|袜|拖鞋|鞋|罩衫|t恤"),
    ("杯壶", r"保温杯|水杯|杯壶"),
    ("美妆工具", r"睫毛|化妆|洗脸|护肤"),
    ("清洁用品", r"除尘|掸|拖|除毛|粘毛|去毛球|静电"),
    ("家纺", r"抱枕|枕|毛巾|浴巾"),
]
# 误判修正：命中这些组合时改判
CAT_FIX = [
    (r"猫眼", "穿戴甲|美甲|甲片", "美妆工具"),   # "猫眼" 不是宠物
]

LEVELS = [
    (20, "L0 紧急", "前台价 >=RM20，跨境高客单天花板之上"),
    (15, "L1 高", "前台价 RM15-20，仅礼盒/多件套可打"),
    (12, "L2 中", "前台价 RM12-15，需强类目支撑"),
    (9, "L3 低", "前台价 RM9-12，套装可试"),
    (0, "L4 观察", "前台价 <RM9，唯一接近低价带"),
]


def classify(title):
    for neg, must, fix in CAT_FIX:
        if re.search(neg, title) and re.search(must, title):
            return fix
    for name, rx in CAT_RULES:
        if re.search(rx, title, re.I):
            return name
    return "其他"


def level_of(front):
    for th, name, why in LEVELS:
        if front >= th:
            return name, why
    return "L4 观察", ""


def main():
    ap = argparse.ArgumentParser(description="在售商品结算价分级")
    ap.add_argument("--file", required=True, help="online_onsale_*.json")
    ap.add_argument("--markup", type=float, default=8.0, help="平台加价假设（元），默认 8")
    ap.add_argument("--fx", type=float, default=1.7, help="1 站点币 ≈ N 人民币，默认 1.7")
    ap.add_argument("--out", help="输出 CSV")
    ap.add_argument("--only", help="只保留某品类（如 发饰）")
    args = ap.parse_args()

    raw = json.load(open(args.file, encoding="utf-8"))
    items = raw if isinstance(raw, list) else (raw.get("list") or raw.get("data") or [])

    rows = []
    for it in items:
        ps = []
        for s in (it.get("platformItemSkuList") or []):
            try:
                v = float(s.get("settlementPrice") or 0)
                if v > 0:
                    ps.append(v)
            except Exception:
                pass
        if not ps:
            continue
        title = it.get("title") or ""
        cat = classify(title)
        if args.only and cat != args.only:
            continue
        med = statistics.median(ps)
        front_local = (med + args.markup) / args.fx
        rows.append({
            "numIid": str(it.get("numIid", "")),
            "title": title,
            "cat": cat,
            "nsku": len(ps),
            "pmin": round(min(ps), 2),
            "pmed": round(med, 2),
            "pmax": round(max(ps), 2),
            "spread": round(max(ps) / min(ps), 1) if min(ps) > 0 else 0,
            "front_local": round(front_local, 2),
            "src_cny": round(med / 1.4 - 2, 2),
        })
    if not rows:
        print("[!] 无有效结算价数据", file=sys.stderr)
        sys.exit(1)

    for r in rows:
        r["lvl"], r["why"] = level_of(r["front_local"])
    rows.sort(key=lambda r: -r["front_local"])

    # ---- 报告（假设强制前置）----
    print("=" * 68)
    print("【结算价分级】%s" % args.file)
    print("  ⚠ 假设 markup=+%s 元（skill 模板，非平台真实加价率，未验证）" % args.markup)
    print("  ⚠ 假设 1 站点币 = %s 人民币（估值）" % args.fx)
    print("  → 前台价 = (结算价 + %s) / %s；来源价 = 结算价 / 1.4 - 2" % (args.markup, args.fx))
    print("  → 验收：卖家后台「建议零售价」− 结算价 = 真实 markup，此值变化会让全表位移")
    print("=" * 68)

    import collections
    lv = collections.Counter(r["lvl"] for r in rows)
    print("\n分级：", " | ".join(f"{k} {v}" for k, v in sorted(lv.items())))
    fronts = [r["front_local"] for r in rows]
    print(f"前台价区间：{min(fronts):.1f} ~ {max(fronts):.1f}（中位 {statistics.median(fronts):.1f}）")
    print(f"结算价中位：¥{statistics.median([r['pmed'] for r in rows]):.2f}")

    print("\n按品类：")
    tab = collections.defaultdict(collections.Counter)
    for r in rows:
        tab[r["cat"]][r["lvl"]] += 1
    order = [x[1] for x in LEVELS]
    for c, cc in sorted(tab.items(), key=lambda z: -sum(z[1].values())):
        line = " ".join(f"{k.split()[0]}:{cc.get(k,0)}" for k in order if cc.get(k))
        print(f"  {c:8} 共{sum(cc.values()):>3}  {line}")

    print("\nTOP10（前台价最高）：")
    for r in rows[:10]:
        print(f"  RM{r['front_local']:>6.1f} 结¥{r['pmed']:>6.2f} 源¥{r['src_cny']:>5.2f} "
              f"{r['cat']:6} {r['title'][:32]}")

    # 价差告警
    bad = [r for r in rows if r["spread"] > 3]
    if bad:
        print(f"\n⚠ SKU 价差 >3 倍 {len(bad)} 个（会被 prepublish_guard 拦）：")
        for r in sorted(bad, key=lambda x: -x["spread"])[:6]:
            print(f"  ×{r['spread']:<5} ¥{r['pmin']}-{r['pmax']} {r['title'][:34]}")

    # 调价可行性
    print("\n调价可行性（以最高销量类目的价格带为参照）：")
    for target in (4, 6, 9.4):
        need_settle = target * args.fx - args.markup
        need_src = need_settle / 1.4 - 2
        ok = "可行" if need_src > 0 else "❌ 数学上不可行"
        print(f"  目标前台 RM{target:<5} → 需结算价 ¥{need_settle:>6.2f} → 需来源价 ¥{need_src:>6.2f}  {ok}")

    if args.out:
        cols = ["lvl", "numIid", "title", "cat", "nsku", "pmin", "pmed", "pmax",
                "spread", "front_local", "src_cny", "why"]
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)
        print(f"\nCSV → {args.out}（{len(rows)} 行）")


if __name__ == "__main__":
    main()
