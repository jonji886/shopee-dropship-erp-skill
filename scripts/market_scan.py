#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
market_scan.py — 类目跨境可行性体检（Step 0.5 工具化）

输入：LinkFox `youying/shopee/getProductInfos` 返回体落盘的 JSON
      （demand_data/linkfox_<site>_<kw>.json，含 errcode / totalSize / products[]）
输出：控制台报告 + 可选 JSON/CSV

它回答四个问题：
  1. 这个类目中国卖家能不能打？（cbOption 与 shopLocation 双口径）
  2. 钱在哪个价格带？（价格带 × sold 中位）
  3. 爆款长什么样？（形态词频）
  4. 新店从哪切进去？（中国跨境 + 中低销量 + 少评价 的具体 listing）

为什么必须拆口径：cbOption=1 只代表"跨境"，马来西亚市场含大量印尼跨境。
实测服饰类 10 条"跨境"里只有 2 条是中国发货，用 cbOption 会把 8% 读成 38%。
见 references/market-viability.md 第 1 节。

用法：
  python3 scripts/market_scan.py --file demand_data/linkfox_malaysia_hairclip.json
  python3 scripts/market_scan.py --dir demand_data --kw hairclip --site MY
  python3 scripts/market_scan.py --file xxx.json --markup 8 --fx 1.7 --out scan.json
"""
import argparse
import collections
import csv
import glob
import json
import os
import re
import statistics
import sys

# 形态词典：按「类目相关性」分组，命中即计数。可按需扩展。
FORM_PATTERNS = [
    ("套装/多件", r"\b\d+\s*(pcs|piece|set)\b|pcs/set|套装|组合装|多件|件套"),
    ("儿童/婴儿", r"baby|kids?|girls?|children|儿童|宝宝|女童|男童|幼儿"),
    ("韩系/Korean", r"korean|korea|韩系|韩版|韩国"),
    ("抓夹/鲨鱼夹", r"shark|claw|grip|grab|抓夹|鲨鱼夹|盘发夹"),
    ("鸭嘴夹/一字夹", r"duckbill|alligator|一字夹|鸭嘴夹|bb\s*夹"),
    ("蝴蝶结", r"bow|蝴蝶结"),
    ("花朵", r"flower|floral|plumeria|rose|花朵|花艺|碎花"),
    ("星星/几何", r"\bstar\b|星星|几何"),
    ("珍珠/水钻", r"pearl|rhinestone|diamond|crystal|珍珠|水钻|镶钻"),
    ("毛绒/绒", r"plush|fleece|furry|毛绒|加绒|植绒"),
    ("硅胶", r"silicone|硅胶"),
    ("亚克力/树脂", r"acrylic|resin|transparent|亚克力|树脂|透明"),
    ("发箍/发带", r"headband|headwear|turban|发箍|发带|头箍"),
    ("收纳盒/箱", r"storage\s*box|organizer|container|收纳盒|收纳箱|收纳包|整理箱"),
    ("置物架/挂架", r"\brack\b|shelf|cabinet|stand|置物架|挂架|置物"),
    ("车载", r"\bcar\b|trunk|automotive|车载|车内|后备箱"),
    ("制冰/模具", r"ice\s*(cube|ball|tray|mold)|冰格|制冰|冰球|模具"),
    ("清洁/去污", r"clean|wash|scrub|dust|抹布|清洁|去污|除尘|掸"),
    ("玩具/逗猫", r"toy|teaser|逗猫|玩具|磨牙"),
    ("假发/接发", r"wig|extension|hairpiece|假发|接发"),
]

# 三条否决条件的提示词（不能自动判定，只做命中提示，需人工确认）
VETO_HINTS = {
    "大件/体积件嫌疑": r"cabinet|rack|shelf|drawer|trunk|50l|38l|large capacity|大容量|置物架|柜|箱|架",
    "有尺码嫌疑": r"\b(xs|s/m|l/xl|xxl|size)\b|连衣裙|裤|裙|t恤|内衣|鞋|blouse|dress|pants|shirt",
    "低值耗材嫌疑": r"cloth|wipe|tissue|bag|liner|抹布|纸巾|垃圾袋|保鲜袋|一次性",
}


def fnum(x):
    try:
        return float(str(x).replace(",", "").strip())
    except Exception:
        return 0.0


def load_products(args):
    files = []
    d = args.dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demand_data")
    if args.file:
        files = [args.file]
    else:
        files = sorted(glob.glob(os.path.join(d, "linkfox_*.json")))
        if args.kw:
            files = [x for x in files if args.kw.lower() in os.path.basename(x).lower()]
    if not files:
        print("[!] 没有可读的 linkfox_*.json", file=sys.stderr)
        sys.exit(1)
    site_want = (args.site or "").upper()
    out, meta = [], []
    for fp in files:
        try:
            data = json.load(open(fp, encoding="utf-8"))
        except Exception as e:
            print(f"  · 跳过 {os.path.basename(fp)}: {e}")
            continue
        if data.get("errcode") != 200:
            print(f"  · 跳过 {os.path.basename(fp)}: errcode={data.get('errcode')}")
            continue
        ps = data.get("products") or []
        if site_want:
            ps = [p for p in ps if _site_of(p) == site_want]
        out.extend(ps)
        meta.append({"file": os.path.basename(fp), "pool": data.get("totalSize"), "n": len(ps)})
        print(f"  · {os.path.basename(fp)}: 池 {data.get('totalSize')} / 取 {len(ps)}")
    return out, meta


def _site_of(p):
    cur = p.get("currency") or ""
    m = re.search(r"\(([A-Za-z]{3})\)", cur)
    mp = {"MYR": "MY", "PHP": "PH", "THB": "TH", "VND": "VN", "SGD": "SG",
          "IDR": "ID", "BRL": "BR", "MXN": "MX", "TWD": "TW"}
    if m:
        return mp.get(m.group(1).upper(), "")
    return ""


def is_cn(p):
    loc = str(p.get("shopLocation") or "")
    return ("China" in loc) or ("中国" in loc)


def band_keys(edges):
    """按 edges 生成区间标签：前 n-1 段为 [a,b)，末段为 >=last。"""
    keys = [f"{edges[i]:g}-{edges[i+1]:g}" for i in range(len(edges) - 2)]
    keys.append(f">={edges[-2]:g}")
    return keys


def band_of(price, edges):
    for i in range(len(edges) - 2):
        if price < edges[i + 1]:
            return f"{edges[i]:g}-{edges[i+1]:g}"
    return f">={edges[-2]:g}"


def analyze(ps, markup, fx):
    n = len(ps)
    prices = sorted(fnum(p.get("price")) for p in ps if fnum(p.get("price")) > 0)
    res = {"n": n, "currency_note": "价格按站点原币种，不做汇率换算"}

    # 1 跨境口径
    cb = [p for p in ps if str(p.get("cbOption")) == "1"]
    cn = [p for p in ps if is_cn(p)]
    res["cross_border"] = {
        "cb_option_1": len(cb), "cb_share": round(len(cb) / n * 100, 1) if n else 0,
        "mainland_china": len(cn), "cn_share": round(len(cn) / n * 100, 1) if n else 0,
        "gap_note": "cbOption 与 shopLocation=China 差值大时，说明大量跨境是邻国（印尼等），不能算中国卖家份额"
        if len(cb) - len(cn) >= 3 else "",
    }

    # 2 价格带 × 销量
    edges = [0, 2, 5, 10, 20, 50, 1e9]
    g = collections.defaultdict(list)
    for p in ps:
        pr = fnum(p.get("price"))
        if pr > 0:
            g[band_of(pr, edges)].append(p)
    bands = []
    for k in band_keys(edges):
        v = g.get(k, [])
        if not v:
            continue
        bands.append({
            "band": k, "count": len(v),
            "sold_med": statistics.median([fnum(x.get("sold")) for x in v]),
            "ratings_med": statistics.median([fnum(x.get("ratings")) for x in v]),
            "cn_count": sum(1 for x in v if is_cn(x)),
        })
    res["price_bands"] = bands
    if prices:
        res["price_stat"] = {"min": prices[0], "p25": prices[len(prices) // 4],
                             "median": round(statistics.median(prices), 2),
                             "p75": prices[3 * len(prices) // 4], "max": prices[-1]}

    # 3 形态词频
    forms = []
    for name, rx in FORM_PATTERNS:
        c = sum(1 for p in ps if re.search(rx, str(p.get("title") or ""), re.I))
        if c:
            forms.append({"form": name, "count": c, "share": round(c / n * 100, 1)})
    res["forms"] = sorted(forms, key=lambda x: -x["count"])

    # 4 评价效率
    eff = sorted(ps, key=lambda p: -(fnum(p.get("sold")) / max(fnum(p.get("ratings")), 1)))
    res["eff_top"] = [{"title": (p.get("title") or "")[:60],
                       "sold": fnum(p.get("sold")), "ratings": fnum(p.get("ratings")),
                       "eff": round(fnum(p.get("sold")) / max(fnum(p.get("ratings")), 1), 1)}
                      for p in eff[:5]]

    # 5 可切入位：中国跨境 + 中低销量 + 少评价
    entry = [p for p in ps if is_cn(p) and 200 <= fnum(p.get("sold")) <= 5000
             and 20 <= fnum(p.get("ratings")) <= 800 and fnum(p.get("rating")) >= 4.4]
    entry.sort(key=lambda p: -fnum(p.get("sold")))
    res["entry"] = [{"title": (p.get("title") or "")[:64], "price": fnum(p.get("price")),
                     "sold": fnum(p.get("sold")), "rating": round(fnum(p.get("rating")), 2),
                     "ratings": fnum(p.get("ratings")), "url": p.get("shopeeUrl", "")}
                    for p in entry[:12]]

    # 6 否决条件提示
    res["veto_hints"] = []
    for name, rx in VETO_HINTS.items():
        c = sum(1 for p in ps if re.search(rx, str(p.get("title") or ""), re.I))
        if c >= max(3, n * 0.15):
            res["veto_hints"].append({"hint": name, "hits": c, "share": round(c / n * 100, 1)})

    # 7 价格带 ↔ 定价模板可行性
    res["markup"] = {"assumed_addon": markup, "assumed_fx": fx, "verified": False}
    if prices:
        med = statistics.median(prices)
        need_settle = med - markup / fx          # 目标前台(本币) - 平台加价
        need_src = need_settle / 1.4 - 2         # 结算价=(来源价+2)*1.4 反解
        res["template_check"] = {
            "target_front_local": round(med, 2),
            "need_settlement_cny": round(need_settle, 2),
            "need_source_cny": round(need_src, 2),
            "feasible": need_src > 0,
            "note": "来源价需为正；为负说明该类目在该价格带数学上做不了（模板固定加价吃掉全部空间）",
        }
    return res


def render(res, meta):
    L = []
    L.append("=" * 66)
    L.append("【类目跨境可行性体检】")
    for m in meta:
        L.append(f"  数据源 {m['file']}：池 {m['pool']}，取 {m['n']}")
    L.append(f"  样本 {res['n']} 条")
    L.append("  ⚠ 假设：加价率 +%s（skill 模板，非平台真实值，未验证）｜汇率 %s（估）"
             % (res["markup"]["assumed_addon"], res["markup"]["assumed_fx"]))
    L.append("=" * 66)

    cb = res["cross_border"]
    L.append("\n[1] 跨境口径（关键）")
    L.append(f"  cbOption=1 跨境 : {cb['cb_option_1']} 条（{cb['cb_share']}%）")
    L.append(f"  其中中国大陆    : {cb['mainland_china']} 条（{cb['cn_share']}%）  ← 看这个")
    if cb["gap_note"]:
        L.append(f"  ⚠ {cb['gap_note']}")
    if cb["cn_share"] < 10:
        L.append("  → 结论：中国跨境无位置（<10%），建议放弃该类目，不要进入选品")
    elif cb["cn_share"] < 20:
        L.append("  → 结论：可做但非主场（10-20%），只能打细分，别按主力类目投")
    else:
        L.append("  → 结论：跨境能做（>=20%）")

    L.append("\n[2] 价格带 × 销量")
    L.append(f"  {'价格带':14}{'条数':>5}{'sold中位':>10}{'评价中位':>10}{'中国跨境':>9}")
    for b in res["price_bands"]:
        L.append(f"  {b['band']:14}{b['count']:>5}{b['sold_med']:>10.0f}{b['ratings_med']:>10.0f}{b['cn_count']:>9}")
    if "price_stat" in res:
        s = res["price_stat"]
        L.append(f"  分位：min {s['min']} / p25 {s['p25']} / 中位 {s['median']} / p75 {s['p75']} / max {s['max']}")

    L.append("\n[3] 形态词频（TOP8）")
    for x in res["forms"][:8]:
        L.append(f"  {x['form']:14} {x['count']:>3} 条（{x['share']}%）")

    L.append("\n[4] 评价效率 TOP5（sold/评价，越高说明该品类评价率越低）")
    for x in res["eff_top"]:
        L.append(f"  ×{x['eff']:<6} sold{x['sold']:>6.0f} 评{x['ratings']:>5.0f} | {x['title']}")

    L.append("\n[5] 可切入位（中国跨境 + sold 200-5000 + 评价<=800）")
    if not res["entry"]:
        L.append("  无 —— 该区间已被锁死，只能换细分或放弃")
    for x in res["entry"]:
        L.append(f"  {x['price']:>7} sold{x['sold']:>6.0f} 评{x['rating']}({x['ratings']:>4.0f}) | {x['title']}")

    if res["veto_hints"]:
        L.append("\n[6] 否决条件命中提示（需人工确认，不能自动判死）")
        for v in res["veto_hints"]:
            L.append(f"  ⚠ {v['hint']}: 标题命中 {v['hits']} 条（{v['share']}%）")

    if "template_check" in res:
        t = res["template_check"]
        L.append("\n[7] 价格带 ↔ 定价模板")
        L.append(f"  该价格带中位 {t['target_front_local']} → 需结算价 ¥{t['need_settlement_cny']}"
                 f" → 需来源价 ¥{t['need_source_cny']}")
        L.append(f"  {'✅ 可行' if t['feasible'] else '❌ 不可行（来源价为负）'}：{t['note']}")
    L.append("")
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="类目跨境可行性体检")
    ap.add_argument("--file", help="单个 linkfox_*.json")
    ap.add_argument("--dir", help="demand_data 目录")
    ap.add_argument("--kw", help="文件名关键词过滤")
    ap.add_argument("--site", help="站点码 MY/PH/TH…")
    ap.add_argument("--markup", type=float, default=8.0, help="平台加价假设（元），默认 8，未验证")
    ap.add_argument("--fx", type=float, default=1.7, help="1 站点币 ≈ N 人民币，默认 1.7（估）")
    ap.add_argument("--out", help="输出 JSON")
    ap.add_argument("--csv", help="输出可切入位 CSV")
    args = ap.parse_args()

    ps, meta = load_products(args)
    if not ps:
        print("[!] 样本为空", file=sys.stderr)
        sys.exit(1)
    res = analyze(ps, args.markup, args.fx)
    print(render(res, meta))

    if args.out:
        json.dump({"meta": meta, "result": res}, open(args.out, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
        print(f"JSON → {args.out}")
    if args.csv and res["entry"]:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(res["entry"][0].keys()))
            w.writeheader()
            for x in res["entry"]:
                w.writerow(x)
        print(f"CSV  → {args.csv}")


if __name__ == "__main__":
    main()
