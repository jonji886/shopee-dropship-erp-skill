#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step1 候选过滤+打分（临时分析脚本，不写入 skill 主流程）。
读取 aibuy_data 下 MY_/PH_ 各榜 JSON，按 selection-rules 第一节红线、第二节过滤、打分。
输出：passed(干净可推) / flagged(边界需用户定夺) / dropped(明确红线) 三类。
"""
import json, os, glob, re

FILES = {
    "MY_gajet": "aibuy_data/MY_gajet.json",
    "MY_beauty": "aibuy_data/MY_beauty.json",
    "MY_women": "aibuy_data/MY_women.json",
    "PH_gajet": "aibuy_data/PH_gajet.json",
    "PH_beauty": "aibuy_data/PH_beauty.json",
    "PH_women": "aibuy_data/PH_women.json",
    "MY_fashion": "aibuy_data/MY_fashion.json",
    "PH_fashion": "aibuy_data/PH_fashion.json",
}

# ---- 红线关键词 ----
IP_HARD = ["hello kitty","sanrio","disney","marvel","pokemon","pikachu","ultraman","doraemon",
           "spongebob","minions","barbie","loopy","line friends","harry potter","nintendo",
           "mickey","minnie","elsa","baymax","凯蒂猫","三丽鸥","玲娜贝儿","草莓熊","漫威",
           "迪士尼","宝可梦","奥特曼","哆啦a梦","蜡笔小新","海绵宝宝","小黄人","芭比",
           "哈利波特","任天堂","米奇","米妮","艾莎","皮卡丘"]
# 商标品牌（无授权转售=侵权下架/封号），榜单常见品牌一律剔除
BRAND_HARD = ["rexona","avon","samsung","baseus","romoss","lovito","o.two.o","cosrx","agiva",
           "kavouge","panna lab","dashing","bengkung","bluewow","peridou","suavecito","pureyes",
           "suntaiho","amariel","extra pure","broshop","honzo","gluta","ketiak","bonita",
           "ted stocking","lolita","made in turkey","km a","xiaomi","redmi","iphone","oppo",
           "vivo","huawei","realme","honor","poco","infinix","adidas","nike","disney","pokemon"]
IP_SOFT = ["正版","联名","授权","同款"]  # 需结合上下文，标 flag
LIQUID_HARD = ["perfume","essential oil","fragrance","香水","精油","香薰","凝珠","洗衣",
               "胶水","环氧树脂","serum","精华液","shampoo","洗发","conditioner","护发素",
               "spray","喷雾","lotion","乳液","toner","爽肤水","liquid","液体"]
LIQUID_SOFT = ["cream","面霜","防晒","sunscreen","mask","面膜","gel","凝胶"]  # 膏体/含液，标 flag
ELEC_HARD = ["电池","干电池","充电宝","power bank","插电"]  # 明确带电
ELEC_SOFT = ["battery","电池","wireless earbuds","earbuds","耳机","charger","充电","电动"]  # 含锂电，标 flag
FOOD_HARD = ["food","食品","保健","医疗","药","vitamin","supplement","维生素","茶","零食",
             "主粮","pet food","宠物粮"]
RELIGION_HARD = ["quran","祈祷","prayer","宗教","祭祀"]
FRAGILE_SOFT = ["ceramic","陶瓷","glass","玻璃","易碎","vase","花瓶"]
MULTISPEC_SOFT = ["多规格","尺寸齐全","宽度","长度定制","1m×","5cm×","卷材","地垫","地毯",
                  "阻力带","拉力带","弹力带","磅数","号数","加厚款","标准款"]
PACKAGING_HARD = ["纸箱","纸袋","纸盒","包花纸","opp自封袋","礼品袋","蛋糕盒","包装盒"]
GARMENT_SOFT = ["pajama","睡衣","jacket","外套","shorts","短裤","dress","连衣裙","pants","长裤",
                "top","上衣","seluar","baju","korset","塑身","panties","内裤","underwear",
                "night dress","睡裙","kimono","gaun","leg warmer","legging","skirt","裙子"]

def title_lc(t):
    return (t or "").lower()

def classify(item):
    t = item.get("oppTitle","") or ""
    tl = title_lc(t)
    reasons = []
    # 硬红线
    for kw in IP_HARD:
        if kw in tl: reasons.append(f"IP硬红线:{kw}"); return ("drop", reasons)
    for kw in BRAND_HARD:
        if kw in tl: reasons.append(f"品牌侵权风险:{kw}"); return ("drop", reasons)
    for kw in LIQUID_HARD:
        if kw in tl: reasons.append(f"液体硬红线:{kw}"); return ("drop", reasons)
    for kw in FOOD_HARD:
        if kw in tl: reasons.append(f"食品/保健硬红线:{kw}"); return ("drop", reasons)
    for kw in RELIGION_HARD:
        if kw in tl: reasons.append(f"宗教硬红线:{kw}"); return ("drop", reasons)
    for kw in PACKAGING_HARD:
        if kw in t: reasons.append(f"包装类硬红线:{kw}"); return ("drop", reasons)
    for kw in ELEC_HARD:
        if kw in t: reasons.append(f"带电硬红线:{kw}"); return ("drop", reasons)
    # 软红线 -> flag
    for kw in IP_SOFT:
        if kw in t: reasons.append(f"IP字样需确认:{kw}")
    for kw in LIQUID_SOFT:
        if kw in tl: reasons.append(f"膏体/含液需确认:{kw}")
    for kw in ELEC_SOFT:
        if kw in tl: reasons.append(f"可能带电需确认:{kw}")
    for kw in FRAGILE_SOFT:
        if kw in tl: reasons.append(f"易碎需确认:{kw}")
    for kw in MULTISPEC_SOFT:
        if kw in t: reasons.append(f"多规格/卷材需确认:{kw}")
    for kw in GARMENT_SOFT:
        if kw in t: reasons.append(f"服装SKU复杂需确认:{kw}")
    return ("flag" if reasons else "pass", reasons)

def price_filters(item):
    rmb = float(item.get("oppRmbPrice") or 0)
    med = float(item.get("matchItmMedPrice") or 0)
    cnt = int(item.get("matchItmCnt") or 0)
    reasons = []
    if med > 0 and med < 2.0:
        reasons.append(f"来源价过低(中位{med}<2元,物流不经济)")
    if med > 0 and rmb <= med:
        reasons.append(f"倒挂(下游{rmb}<=中位{med})")
    if cnt >= 3000:
        reasons.append(f"极拥挤(同款{cnt})")
    if med > 0 and rmb/med < 1.10:
        reasons.append(f"微利(倍率{rmb/med:.2f}<1.10)")
    return rmb, med, cnt, reasons

def score(item, rmb, med, cnt, ranking):
    s = 0
    if med > 0:
        m = rmb/med
        if m >= 1.5: s += 3
        elif m >= 1.3: s += 2
        elif m >= 1.10: s += 1
    if 100 <= cnt <= 1500: s += 2
    elif cnt < 3000: s += 1
    if ranking <= 30: s += 2
    elif ranking <= 100: s += 1
    return s

passed, flagged, dropped = [], [], []
seen = set()
for grp, path in FILES.items():
    if not os.path.exists(path): continue
    data = json.load(open(path, encoding="utf-8"))
    for it in data:
        rid = it.get("rankId")
        if rid in seen: continue
        seen.add(rid)
        cls, rreasons = classify(it)
        rmb, med, cnt, preasons = price_filters(it)
        if cls == "drop":
            dropped.append({**it, "_reason": rreasons+preasons}); continue
        if preasons:  # 价格过滤直接淘汰(非红线，是商业不经济)
            dropped.append({**it, "_reason":["价格过滤"]+preasons}); continue
        if med < 2.0:  # 来源价<2元硬红线(跨境物流不经济)
            dropped.append({**it, "_reason":["来源价<2元"]}); continue
        sc = score(it, rmb, med, cnt, it.get("ranking",999))
        rec = {**it, "_score": sc, "_margin": round(rmb/med,2) if med else 0,
               "_rmb": rmb, "_med": med, "_cnt": cnt, "_grp": grp, "_reason": rreasons}
        if cls == "flag":
            flagged.append(rec)
        else:
            passed.append(rec)

passed.sort(key=lambda x:(-x["_score"], x["_cnt"]))
flagged.sort(key=lambda x:(-x["_score"], x["_cnt"]))
print(f"=== 汇总 === passed={len(passed)} flagged={len(flagged)} dropped={len(dropped)} (含价格过滤)")
print(f"\n=== PASSED 干净候选 Top 50 (按分数) ===")
print(f"{'分':>3} {'倍率':>5} {'同款':>5} {'下游¥':>7} {'中位¥':>7} {'榜':>4} 站点/类目/标题")
for r in passed[:50]:
    cat = (r.get("cateLvl3Name") or r.get("cateLvl2Name") or "")[:18]
    print(f"{r['_score']:>3} {r['_margin']:>5} {r['_cnt']:>5} {r['_rmb']:>7} {r['_med']:>7} {r['_grp']:>9} {cat} | {r.get('oppTitle','')[:46]}")

print(f"\n=== FLAGGED 边界品 Top 20 (需你定夺) ===")
for r in flagged[:20]:
    cat = (r.get("cateLvl3Name") or r.get("cateLvl2Name") or "")[:18]
    print(f"{r['_score']:>3} {r['_grp']:>9} {cat} | {r.get('oppTitle','')[:40]} || {','.join(r['_reason'])}")

json.dump({"passed":passed,"flagged":flagged,"dropped":dropped},
          open("aibuy_data/_scored.json","w",encoding="utf-8"), ensure_ascii=False, indent=1)
print("\n[ok] 已存 aibuy_data/_scored.json (passed/flagged/dropped)")
