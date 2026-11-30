#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
match_guard.py — 1688 匹配结果质量校验

背景：Step2 用英文/本地语标题抽词去 1688 搜中文现货，机翻或形态偏差会造成错配。
2026-11-17 实测 16 条匹配里 3 条明显错配（"水钻儿童蝴蝶结"→"刘海小抓夹"），
还有 4 个 offerId 被多条候选重复命中。原来是靠肉眼发现的，本脚本把这两件事变成机器判断。

校验两项：
  1. 形态一致性：英文标题的核心形态词，在中文 1688 标题里必须有对应词，否则标 suspect
  2. offerId 去重：同一 offerId 被多个候选命中，只保留匹配度最高的一个，其余标 dup

用法：
  python3 scripts/match_guard.py --csv matched.csv --a-col shopee_title --b-col off_title --id-col offerId
  python3 scripts/match_guard.py --csv matched.csv --out checked.csv --strict

退出码：0 = 无 suspect；1 = 存在 suspect（供流水线判断是否放行）。
"""
import argparse
import csv
import re
import sys

# 英文形态 → 中文可能的写法（任一命中即算一致）
FORM_MAP = [
    (r"shark|claw|grip|grab", r"抓夹|鲨鱼夹|盘发夹|发抓"),
    (r"duckbill|alligator|hairpin|bb\s*clip", r"鸭嘴夹|一字夹|bb\s*夹|边夹|刘海夹|发夹"),
    (r"bow|butterfly|bowknot", r"蝴蝶结"),
    (r"flower|floral|plumeria|rose|cherry", r"花"),
    (r"star", r"星星|星形|五角星"),
    (r"pearl", r"珍珠"),
    (r"rhinestone|diamond|crystal", r"水钻|镶钻|钻"),
    (r"plush|fleece|furry", r"毛绒|绒"),
    (r"silicone", r"硅胶"),
    (r"acrylic|resin|transparent", r"亚克力|树脂|透明"),
    (r"headband|turban", r"发箍|头箍|发带"),
    (r"wig|extension", r"假发|接发"),
    (r"storage\s*box|organizer|container", r"收纳|储物|整理"),
    (r"\brack\b|shelf|cabinet|stand", r"置物架|架|柜|挂"),
    (r"ice\s*(cube|ball|tray|mold)", r"冰格|制冰|冰球|模具"),
    (r"clean|wipe|scrub|dust", r"清洁|抹布|除尘|掸|擦"),
    (r"\bcar\b|trunk|automotive", r"车载|车内|汽车|后备箱"),
    (r"toy|teaser", r"玩具|逗猫|磨牙"),
]
# 场景词：只要两边都有其一即可（不强制）
SOFT = [
    (r"kids?|baby|girls?|children", r"儿童|宝宝|女童|童"),
    (r"korean|korea", r"韩|韩版|韩系"),
    (r"\b\d+\s*(pcs|piece|set)\b", r"套装|件套|个装|\d+\s*(件|个|只)"),
]


def forms_in(en_title):
    """返回英文标题命中的形态规则索引集合"""
    hit = set()
    t = (en_title or "").lower()
    for i, (en, _zh) in enumerate(FORM_MAP):
        if re.search(en, t):
            hit.add(i)
    return hit


def zh_match(idx, zh_title):
    return bool(re.search(FORM_MAP[idx][1], zh_title or ""))


def check_pair(en_title, zh_title):
    """返回 (verdict, detail)"""
    idxs = forms_in(en_title)
    if not idxs:
        return "unknown", "英文标题无可识别形态词，需人工看"
    ok = [i for i in idxs if zh_match(i, zh_title)]
    if not ok:
        want = ",".join(FORM_MAP[i][0] for i in idxs)
        return "suspect", f"形态全不匹配:英文=[{want}]"
    if len(ok) < len(idxs):
        miss = [FORM_MAP[i][0] for i in idxs if i not in ok]
        return "partial", f"部分形态缺失:[{','.join(miss)}]"
    return "ok", ""


def main():
    ap = argparse.ArgumentParser(description="1688 匹配结果质量校验")
    ap.add_argument("--csv", required=True)
    ap.add_argument("--a-col", default="shopee_title", help="原商品标题列（英/本地语）")
    ap.add_argument("--b-col", default="off_title", help="1688 商品标题列")
    ap.add_argument("--id-col", default="offerId")
    ap.add_argument("--out", help="输出校验后 CSV")
    ap.add_argument("--strict", action="store_true", help="partial 也视为不通过")
    args = ap.parse_args()

    rows = list(csv.DictReader(open(args.csv, encoding="utf-8-sig")))
    if not rows:
        print("[!] 空文件", file=sys.stderr)
        sys.exit(1)
    for c in (args.a_col, args.b_col):
        if c not in rows[0]:
            print(f"[!] 缺少列 {c}，现有列: {list(rows[0].keys())}", file=sys.stderr)
            sys.exit(1)

    # 第一遍：形态校验
    for r in rows:
        v, d = check_pair(r.get(args.a_col, ""), r.get(args.b_col, ""))
        r["match_check"] = v
        r["match_detail"] = d

    # 第二遍：offerId 去重（同 offerId 保留形态最一致、其次 1688 月销最高的）
    rank = {"ok": 3, "partial": 2, "unknown": 1, "suspect": 0}
    if args.id_col in rows[0]:
        best = {}
        for r in rows:
            oid = (r.get(args.id_col) or "").strip()
            if not oid:
                continue
            key = (rank.get(r["match_check"], 0), _num(r.get("off_sold", 0)))
            if oid not in best or key > best[oid][0]:
                best[oid] = (key, r)
        for r in rows:
            oid = (r.get(args.id_col) or "").strip()
            if oid and best.get(oid) and best[oid][1] is not r:
                r["match_check"] = "dup"
                r["match_detail"] = "同一 offerId 被多条候选命中，保留更优的一条"

    # 汇总
    import collections
    cnt = collections.Counter(r["match_check"] for r in rows)
    print("=" * 62)
    print(f"【匹配质量校验】{args.csv}  共 {len(rows)} 条")
    print("  " + " | ".join(f"{k}:{v}" for k, v in sorted(cnt.items())))
    bad = [r for r in rows if r["match_check"] == "suspect"
           or (args.strict and r["match_check"] == "partial")]
    if bad:
        print(f"\n⚠ 需人工复核 {len(bad)} 条：")
        for r in bad:
            print(f"  [{r['match_check']}] {r['match_detail']}")
            print(f"    原品 : {str(r.get(args.a_col,''))[:56]}")
            print(f"    1688: {str(r.get(args.b_col,''))[:56]}")
    else:
        print("\n✓ 无形态错配")
    if cnt.get("dup"):
        print(f"\nℹ 剔除重复 offerId {cnt['dup']} 条后，唯一货源 {len(rows)-cnt['dup']} 个")

    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            for r in rows:
                w.writerow(r)
        print(f"\nCSV → {args.out}")

    sys.exit(1 if bad else 0)


def _num(x):
    try:
        return float(str(x).replace("+", "").strip())
    except Exception:
        return 0.0


if __name__ == "__main__":
    main()
