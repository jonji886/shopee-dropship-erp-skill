#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Step2 AI 自动匹配：对每款榜单品，从 1688 搜索结果中选最优现货 offer。
规则（selection-rules 第三节）：同类硬过滤 / 评分>=4.0 / 源头工厂现货 / 月销高 / 起订量低 /
起批价>=2元 / 单规格（避开多规格卷材磅数）/ 无 IP品牌液体红线。
"""
import glob
import json

IP_HARD = ["hello kitty","sanrio","disney","marvel","pokemon","pikachu","ultraman","doraemon",
           "spongebob","minions","barbie","loopy","line friends","harry potter","nintendo",
           "mickey","minnie","elsa","凯蒂猫","三丽鸥","玲娜贝儿","迪士尼","宝可梦","奥特曼",
           "哆啦a梦","海绵宝宝","小黄人","芭比","哈利波特","皮卡丘","正版","联名","授权",
           "漫威","电影同款","明星同款","动漫","ip联名","警官"]
BRAND_HARD = ["rexona","avon","samsung","baseus","romoss","lovito","o.two.o","cosrx","agiva",
           "xiaomi","redmi","iphone","oppo","vivo","huawei","realme","honor","poco","infinix",
           "adidas","nike","goojodoq","royu","ibcccndc","pinkflash","wardah","la girl","cannon"]
LIQUID = ["香水","精油","香薰","洗衣","胶水","serum","精华","shampoo","洗发","lotion","乳液",
          "toner","爽肤水","perfume","oil","liquid","膏","cream","防晒","sunscreen","面膜","mask",
          "deodorant","除臭","soap","肥皂","pomade","发蜡","gel","凝胶","scrub","磨砂"]
MULTISPEC = ["多规格","尺寸齐全","宽度","长度定制","卷材","地垫","地毯","阻力带","拉力带","弹力带",
             "磅数","号数","加厚款","定制","可定制","oem","印logo","刻字"]
FOOD = ["食品","保健","医疗","药","vitamin","supplement","维生素","茶","零食","主粮","pet food"]

# 每款必须含的产品词（同类硬过滤）
MUST = {
    "手机挂绳 长短可调": ["挂绳","挂链","手机绳","手机链","lanyard","挂件","吊绳","手机挂"],
    "手腕手机绳 串珠 饰品": ["手机绳","手腕绳","串珠","手绳","lanyard","挂绳","手链","腕带"],
    "手机壳 挂绳 链条 串珠": ["挂绳","链条","手机壳","手机链","lanyard","壳挂","串珠"],
    "假指甲 美甲贴 杏仁 长款": ["假指甲","美甲","指甲贴","甲片","美甲贴","fake nail","nail"],
    "睫毛夹 带梳 便携": ["睫毛夹","eyelash","镊","美睫"],
    "化妆包 旅行 网纱 收纳": ["化妆包","洗漱包","收纳包","化妆袋","makeup bag","美容包"," toiletry","cosmetic"],
    "发夹 鳄鱼夹 迷你 韩式": ["发夹","鲨鱼夹","抓夹","鳄鱼夹","发卡","hair clip","clip","发抓"],
    "花朵 发卡 流苏 珍珠": ["发卡","发夹","花朵","流苏","珍珠","hair clip","发饰","一字夹"],
    "发带 头巾 马尾 韩式": ["发带","头巾","马尾","发箍","headband","hairband","发圈带"],
    "胸针 别针 韩式 宝宝": ["胸针","别针","brooch","pin","胸花","徽章"],
}

def _num(v):
    if v is None: return 0
    s = str(v).strip().replace("+","").replace(",","")
    mult = 1
    if "万" in s: mult = 10000
    if "千" in s: mult = 1000
    s = s.replace("万","").replace("千","")
    try: return int(float(s) * mult)
    except Exception: return 0

def bad(tl):
    for kw in IP_HARD+BRAND_HARD+LIQUID+MULTISPEC+FOOD:
        if kw in tl: return kw
    return None

def match(pick):
    kw = pick["search_kw"]
    med = float(pick.get("med") or 0)
    f = glob.glob(f"aibuy_data/kw_{kw}.json")
    if not f: return None, "no_search_file"
    offers = json.load(open(f[0], encoding="utf-8"))
    must = MUST.get(kw, [])
    cands = []
    for o in offers:
        t = (o.get("title") or "")
        tl = t.lower()
        r = bad(tl)
        if r: continue
        if must and not any(m.lower() in tl for m in must): continue
        price = float(o.get("price") or 0)
        score = float(o.get("compositeScore") or 0)
        if score < 4.0: continue
        if price < 2.0: continue   # 来源价<2元：跨境物流不经济，硬剔除
        ms = _num(o.get("monthSold"))
        bq = _num(o.get("beginQuantity"))
        sf = o.get("sourceFactory") or ""
        # 匹配分：优先价格落在 [2, 中位价×1.3]（贴近成本、结算价有竞争力），
        # 其次月销/评分/源头工厂，惩罚偏离中位价的贵货源
        bonus = 300 if (2.0 <= price <= med*1.3 + 0.01) else -max(0.0, price-med)*40
        ms_score = score*10 + (200 if sf else 0) + bonus - bq*0.05 + min(ms,5000)*0.3
        cands.append((ms_score, o, price, ms, score, bq, sf, r))
    if not cands:
        # 放宽：允许 <2元 但标记（无≥2候选时）
        for o in offers:
            t = (o.get("title") or ""); tl = t.lower()
            if bad(tl): continue
            if must and not any(m.lower() in tl for m in must): continue
            price = float(o.get("price") or 0)
            score = float(o.get("compositeScore") or 0)
            if score < 4.0: continue
            ms = _num(o.get("monthSold")); bq = _num(o.get("beginQuantity")); sf = o.get("sourceFactory") or ""
            ms_score = score*10 + min(ms,5000)*0.3 - bq*0.05
            cands.append((ms_score, o, price, ms, score, bq, sf, "price<2"))
    if not cands:
        return None, "no_qualified_offer"
    cands.sort(key=lambda x: x[0], reverse=True)
    best = cands[0][1]
    return best, {"price":cands[0][2],"monthSold":cands[0][3],"score":cands[0][4],
                  "beginQ":cands[0][5],"factory":cands[0][6],"pool":len(cands)}

picks = json.load(open("aibuy_data/_picks.json", encoding="utf-8"))
results = []
for p in picks:
    best, info = match(p)
    if best is None:
        results.append({**p, "_match":None, "_info":info})
        print(f"[X] {p['search_kw']}: {info}")
        continue
    results.append({**p, "_match":best.get("offerId"), "_match_title":best.get("title"),
                    "_match_price":best.get("price"), "_match_url":best.get("link"),
                    "_match_ms":best.get("monthSold"), "_match_score":best.get("compositeScore"),
                    "_match_factory":best.get("sourceFactory"), "_match_beginq":best.get("beginQuantity"),
                    "_pool":info["pool"]})
    print(f"[OK] {p['search_kw'][:14]:14} 1688¥{best.get('price')} 月销{best.get('monthSold')} 评{best.get('compositeScore')} 起订{best.get('beginQuantity')} 厂={best.get('sourceFactory')} | {best.get('title')[:34]}")

json.dump(results, open("aibuy_data/_step2_matched.json","w",encoding="utf-8"), ensure_ascii=False, indent=1)
ok = [r for r in results if r.get("_match")]
print(f"\n匹配成功 {len(ok)}/{len(results)}；已存 aibuy_data/_step2_matched.json")
