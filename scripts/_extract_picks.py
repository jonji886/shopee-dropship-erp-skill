#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 _scored.json 的 passed 精确提取最终 10 款（合规/通用/轻小/多样），附 1688 搜索关键词。"""
import json

data = json.load(open("aibuy_data/_scored.json", encoding="utf-8"))
passed = data["passed"]

# (grp, 标题子串, 1688中文关键词)
specs = [
    ("PH_gajet", "Flower Phone Lanyard Airpods Lanyard", "手机挂绳 长短可调"),
    ("PH_gajet", "Wrist Phone Strap with Bead", "手腕手机绳 串珠 饰品"),
    ("PH_gajet", "Phone Case Lanyard Pink Bow", "手机壳 挂绳 链条 串珠"),
    ("PH_beauty", "24pcs Long Almond Fake Nails Set", "假指甲 美甲贴 杏仁 长款"),
    ("PH_beauty", "Eyelash Curler with Comb Set", "睫毛夹 带梳 便携"),
    ("PH_beauty", "Mesh Travel Makeup Bag", "化妆包 旅行 网纱 收纳"),
    ("PH_fashion", "Korean Hair Styling Tool Mini Claw", "发夹 鳄鱼夹 迷你 韩式"),
    ("PH_fashion", "Tassel Flower Hair Clip", "花朵 发卡 流苏 珍珠"),
    ("MY_fashion", "Korean Style Hairband Black Headwrap", "发带 头巾 马尾 韩式"),
    ("MY_fashion", "Cute Korean Baby Brooch Pin", "胸针 别针 韩式 宝宝"),
]

picks = []
for grp, sub, kw in specs:
    cand = [p for p in passed if p.get("_grp")==grp and sub.lower() in (p.get("oppTitle") or "").lower()]
    if not cand:
        print(f"[warn] 未命中 {grp} / {sub}")
        continue
    c = cand[0]
    picks.append({
        "grp": grp, "rankId": c.get("rankId"), "site": c.get("siteCode"),
        "cat": c.get("cateLvl3Name") or c.get("cateLvl2Name"),
        "title": c.get("oppTitle"), "imageUrl": c.get("oppImageUrl"),
        "rmb": c.get("_rmb"), "med": c.get("_med"), "cnt": c.get("_cnt"),
        "search_kw": kw,
    })

json.dump(picks, open("aibuy_data/_picks.json","w",encoding="utf-8"), ensure_ascii=False, indent=1)
print(f"提取 {len(picks)} 款:")
for i,p in enumerate(picks,1):
    print(f"  {i:>2}. [{p['site']}/{p['grp'].split('_')[1]}] 中位¥{p['med']} 倍率{p['rmb']/p['med']:.2f} | {p['search_kw']}  | {p['title'][:42]}")
