#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
title_compliance.py — 标题/规格名的平台合规硬闸（治 319E Keyword Spam 这类"改完还被下架"）

为什么要有这个脚本：
  2026-11-17 实测，TH 站商品被下架，违规码 [319E]
  "ชื่อสินค้านี้มีการใช้คำที่สื่อถึงสินค้าชนิดอื่น หรือชนิดเดียวมากกว่า 3 ครั้ง (Keyword Spam)"
  被判死的标题是 1688 原标题的直译：
    中文：新年礼物 蝴蝶结兔子发夹女 儿童发饰 头饰 18件 套装礼盒 小女孩 刘海夹
    泰语：ของขวัญปีใหม่ โบว์กระต่าย กิ๊บสาว อุปกรณ์ผม ผ้าโพกศีรษะ 18ชิ้น ชุดกล่องของขวัญ สาวน้อยน่ารัก เรียบ คลิป
  问题不在"词多"，在**同时出现 5 个不同品类的名词**（发夹/发饰/头饰/礼盒/夹子），
  系统无法判定这是什么商品，直接按堆砌处理。1688 标题天然这么写，直译就是违规。
  clean_title.py 只管平台名和行话，管不了这一类 —— 所以补这个闸。

规则（每条给 code，便于归因）：
  SPAM_PLATFORM  平台/竞品名（亚马逊/ebay/速卖通…）          FAIL
  SPAM_JARGON    批发/现货/可定制/跨境/外贸…                   FAIL
  BRAND_RISK     品牌名 / 品牌风格借势（Chanel、小香风、同款…）FAIL  ← 假冒(BPPB)主因
  SPAM_MULTI     标题含 ≥2 个不同"品类组"的名词（核心规则）    FAIL   ← 319E 主因
  SPAM_REPEAT    同一品类组的词出现 ≥3 次                      FAIL   ← 319E 字面阈值
  LEN_TITLE      超 Shopee 上限 / 超翻译友好长度               FAIL / WARN
  SPAM_BOOST     营销泛词 ≥3（爆款/热销/网红/高级感…）         WARN（保留做草稿清理提示）
  TITLE_HYPE     营销/时效/风格词（2024新款/ins风/韩国网红…） FAIL ← 官方禁主观/促销/无关词
  SKU_LEN        规格名 >20 字符                               WARN（翻译撞名前置信号）
  SKU_MULTI_NOUN 规格名里混入品类名词（颜色规格里写"发夹"）    WARN

用法：
  python3 title_compliance.py --text "新年礼物蝴蝶结兔子发夹女儿童发饰头饰18件套装礼盒小女孩刘海夹"
  python3 title_compliance.py --num-iid 1572346606049357831          # 拉 ERP 采集箱原标题
  python3 title_compliance.py --num-iid <ID> --lang th --skus "ไวน์แดง,แป้งเกาหลี"
  python3 title_compliance.py --csv ./erp_data/items.csv --col title  # 批量
  python3 title_compliance.py --text "..." --suggest                  # 输出单品类草稿

退出码：0 = PASS/WARN（可发布）；1 = 有 FAIL（禁止提交）。

边界（别把它当万能的）：
  · 品类词表覆盖我们实际在卖的类目（发饰/家居/宠物/美妆/厨房/玩具），新类目要扩表。
  · 目标语（泰/越/印尼）词表是**翻译后的形态**，不是词根分析；机翻新词认不出来是正常。
  · --suggest 只产**中文草稿**，目标语标题必须人工/AI 重新翻译并复核，不做机翻替换。
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rules_loader import (  # noqa: E402
    IP_BRAND_GROUPS,
    TITLE_HYPE_GROUPS,
    load_redline,
    redline_text_hits,
)

BASE = "https://erp.kuaidizs.cn"
SECRETS_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")

TITLE_MAX = 120          # Shopee 标题字符上限（各站一致）
TITLE_WARN = 60          # 超过这个长度，VN/TH 机翻失败率明显上升（实测经验值）

# ---------------------------------------------------------------- 词表
# 每个 list = 一个"品类组"：同组内视为同一品类，不同组并存即"品类堆叠"
ZH_GROUPS = {
    "发夹": ["发夹", "发卡", "边夹", "刘海夹", "bb夹", "鸭嘴夹", "鲨鱼夹", "抓夹",
             "顶夹", "一字夹", "水滴夹", "小夹子", "夹子", "卡子"],
    "发饰头饰": ["发饰", "头饰", "饰品", "配饰", "头饰品"],
    "发圈头绳": ["发圈", "头绳", "皮筋", "发绳", "大肠圈", "扎发圈", "橡皮筋"],
    "发箍发带": ["发箍", "头箍", "发带", "头带", "束发带"],
    "头巾": ["头巾", "包头巾", "包头", "头帕"],
    "穿戴甲": ["穿戴甲", "甲片", "假指甲", "美甲贴"],
    "收纳": ["收纳", "整理箱", "置物", "储物"],
    "清洁工具": ["清洁刷", "刷子", "抹布", "清洁布", "拖把", "除尘掸"],
    "宠物": ["宠物", "猫玩具", "狗玩具", "逗猫", "猫抓板"],
    "美妆": ["口红", "唇釉", "粉饼", "散粉", "面膜", "精华", "眼影"],
}

TH_GROUPS = {
    "กิ๊บ/คลิป": ["กิ๊บ", "คลิป", "คลิปหนีบผม", "ที่หนีบผม"],
    "อุปกรณ์ผม(泛)": ["อุปกรณ์ผม", "เครื่องประดับผม", "ของตกแต่งผม"],
    "ที่คาดผม": ["ที่คาดผม", "ผ้าคาดผม", "ที่รัดผม", "ยางรัดผม", "หนังยาง"],
    "ผ้าโพกศีรษะ": ["ผ้าโพกศีรษะ", "โพกศีรษะ", "ผ้าโพก"],
    "เล็บปลอม": ["เล็บปลอม", "เล็บเทียม", "ตะไบเล็บ"],
    "เครื่องสำอาง": ["แป้ง", "ลิปสติก", "อายแชโดว์", "มาส์ก", "เซรั่ม"],
    "ของเล่นสัตว์": ["ของเล่นแมว", "ของเล่นสุนัข", "ที่ลับเล็บ"],
}

VI_GROUPS = {
    "kẹp tóc": ["kẹp tóc", "kẹp", "cặp tóc"],
    "phụ kiện tóc": ["phụ kiện tóc", "đồ trang trí tóc"],
    "dây buộc tóc": ["dây buộc tóc", "chun buộc tóc", "dây thun"],
}

LANG_GROUPS = {"zh": ZH_GROUPS, "th": TH_GROUPS, "vi": VI_GROUPS}

PLATFORM_WORDS = ["亚马逊", "amazon", "ebay", "etsy", "wish", "速卖通",
                  "aliexpress", "shopee mall", "lazada",
                  "temu", "淘宝", "taobao", "拼多多", "pinduoduo", "京东", "jd", "抖音"]
JARGON_WORDS = ["批发", "现货", "可定制", "跨境", "外贸", "出口", "海外",
                "原单", "尾单", "专供", "一件代发", "代发", "wholesale",
                "in stock", "ready stock", "cod"]
BOOST_WORDS = ["爆款", "热销", "网红", "高级感", "ins", "超值", "包邮", "限量",
               "新款", "2025", "2026", "best seller", "hot sale", "ถูกสุด", "ลดราคา"]

# 改写时要清掉、但不构成违规的"无信息量修饰"：删掉能显著提升可读性，
# 且避免「ins风」只删 ins 留下孤儿字「风」（2026-12-01 实测草稿碎片问题）
STYLE_WORDS = ["ins风", "法式", "韩版", "韩系", "韩式", "日系", "日式", "欧美风",
               "美式", "港风", "复古风", "宫廷风", "小众设计", "设计感", "氛围感",
               "温柔风", "气质", "简约", "百搭", "时尚", "潮流", "个性", "优雅",
               "韩国", "日本", "日韩", "欧美", "意大利", "法国", "英国", "美国",
               "2023", "2024", "2027"]


# ---------------------------------------------------------------- 品牌词（唯一真源 = rules/redline.toml）
# 2026-12-01：VN 站「Phong Cách Chanel」被平台判 BPPB（Hàng giả/nhái＝假冒）。
# 根因是 redline.toml 的「品牌名」只有 6 个冷门牌，Chanel 完整穿过了三道闸。
# 这里直接复用选品闸的词表，避免「选品拦了但标题闸不认识」的两套标准。
def _load_brand_words():
    """IP/品牌/借势三组一次性载入；单一真源 = rules/redline.toml。

    2026-12-03 BR 事故补：原实现只读「品牌名+品牌风格借势」，IP 卡通组
    （KT/Kitty/海绵宝宝/轻松熊）在标题闸里完全不设防；SKU 更是完全没扫。
    """
    out = []
    try:
        r = load_redline().get("redline", {})
        for g in IP_BRAND_GROUPS:
            out.extend(r.get(g, []))
    except Exception as e:  # 词表读不到时退回最小集，不静默放行
        print(f"[title_compliance][WARN] redline.toml 加载失败，回退最小品牌集：{e}", file=sys.stderr)
        out = ["Chanel", "香奈儿", "小香风", "Gucci", "古驰", "Dior", "迪奥",
               "Louis Vuitton", "爱马仕", "Hermes", "同款",
               "KT", "Kitty", "海绵宝宝", "草莓熊", "轻松熊", "克罗心", "水冰月"]
    return sorted(set(w for w in out if w), key=len, reverse=True)


BRAND_WORDS = _load_brand_words()


# ---------------------------------------------------------------- 核心判定
# 判定口径对齐 Shopee 原文（319E）："คำที่สื่อถึงสินค้าชนิดอื่น **หรือชนิดเดียวมากกว่า 3 ครั้ง**"
#   → ① 标题里出现 ≥3 个不同的"品类词"（哪怕同义）= 堆砌
#      ② 同一个品类词出现 ≥3 次 = 堆砌
# 包装/规格词（礼盒/套装/件套/กล่อง/ชุด）不算"其他品类"，单独按 WARN 提示，不参与 ①②
AUX_WORDS = {
    "zh": ["礼盒", "礼品盒", "包装盒", "礼袋", "盒子", "礼箱", "套装", "套盒",
           "组合装", "件套", "包装", "盒装", "礼包"],
    "th": ["กล่อง", "กล่องของขวัญ", "บรรจุภัณฑ์", "ชุด", "เซ็ต", "แพ็ค", "ห่อ"],
    "vi": ["hộp", "hộp quà", "bao bì", "bộ", "set", "combo"],
}


def _count_words(text, groups):
    """逐个品类**词**计数（不是按组），长词优先，命中后抹掉避免被短词重复计。"""
    hits = {}
    work = text.lower()
    all_words = [(w, g) for g, ws in groups.items() for w in ws]
    for w, g in sorted(all_words, key=lambda x: len(x[0]), reverse=True):
        wl = w.lower()
        n = work.count(wl)
        if n:
            hits[w] = {"n": n, "group": g}
            work = work.replace(wl, "\u0000" * len(wl))
    return hits


def _group_of(word, groups):
    for g, ws in groups.items():
        if word in ws:
            return g
    return None


def _tidy(s):
    s = re.sub(r"\s+", " ", s)
    s = re.sub(r"^[\s,，、|\-]+|[\s,，、|\-]+$", "", s)
    s = re.sub(r"([,，、])\s*(?=[,，、])", "", s)
    return s.strip()


def check_title(title, lang="zh", groups=None):
    """返回 (verdict, issues[], hits)"""
    groups = groups or LANG_GROUPS.get(lang, ZH_GROUPS)
    aux = AUX_WORDS.get(lang, AUX_WORDS["zh"])
    issues = []
    low = title.lower()

    for w in PLATFORM_WORDS:
        if w in low:
            issues.append({"code": "SPAM_PLATFORM", "level": "FAIL",
                           "detail": f"含平台/竞品名「{w}」"})
    for w in JARGON_WORDS:
        if w in low:
            issues.append({"code": "SPAM_JARGON", "level": "FAIL",
                           "detail": f"含行话/服务禁词「{w}」"})
    # 品牌/借势：短词被长词覆盖时只报长的（「小香风」不该再重复报「香风」）
    brand_hit = [w for w in BRAND_WORDS if w and w.lower() in low]
    brand_hit = [w for w in brand_hit
                 if not any(w is not o and w.lower() in o.lower() for o in brand_hit)]
    for w in brand_hit:
        issues.append({"code": "BRAND_RISK", "level": "FAIL",
                       "detail": f"含品牌/借势词「{w}」；实测 VN 站按 BPPB（假冒仿品）整品锁定，"
                                 f"比 319E 更重，必须去掉再发"})

    # 2026-12-03：营销/时效/风格词同样前置硬拦。官方禁主观性言论/促销信息、
    # 禁与商品无关的词；「2024新款」是过期声明，「ins风/韩国网红」是社交借势。
    # 词表唯一真源 = rules/redline.toml，与选品闸/发布闸同源。
    for grp, words in redline_text_hits(title, groups=TITLE_HYPE_GROUPS).items():
        issues.append({"code": "TITLE_HYPE", "level": "FAIL",
                       "detail": f"标题命中营销/时效/风格词[{grp}]: {words}；"
                                 f"官方禁主观/促销/无关词，前置必须删，不要用「先上再说」赌巡查"})

    hits = _count_words(title, groups)
    distinct = len(hits)
    detail = "、".join(f"{w}×{v['n']}" for w, v in hits.items())
    if distinct >= 2:
        issues.append({"code": "SPAM_MULTI", "level": "FAIL",
                       "detail": f"标题含 {distinct} 个不同品类词（{detail}）；319E 主因——"
                                 f"系统无法判断你卖的是哪一种商品"
                                 f"（2026-12-01 收紧：原阈值 3，邮件实证 2 个品类词即被判）"})
    for w, v in hits.items():
        if v["n"] >= 3:
            issues.append({"code": "SPAM_REPEAT", "level": "FAIL",
                           "detail": f"品类词「{w}」出现 {v['n']} 次，触及 Shopee 明文阈值（>3 次）"})

    aux_hit = [w for w in aux if w in low]
    if len(aux_hit) >= 2:
        issues.append({"code": "SPAM_AUX", "level": "WARN",
                       "detail": f"包装/规格词 {len(aux_hit)} 个（{'/'.join(aux_hit)}），"
                                 f"不算违规但加重堆砌观感，留一个即可"})

    n = len(title)
    if n > TITLE_MAX:
        issues.append({"code": "LEN_TITLE", "level": "FAIL",
                       "detail": f"标题 {n} 字符，超 Shopee 上限 {TITLE_MAX}"})
    elif n > TITLE_WARN:
        issues.append({"code": "LEN_TITLE", "level": "WARN",
                       "detail": f"标题 {n} 字符（> {TITLE_WARN}），VN/TH 机翻失败率升高"})

    boost = [w for w in BOOST_WORDS if w in low]
    if len(boost) >= 3:
        issues.append({"code": "SPAM_BOOST", "level": "WARN",
                       "detail": f"营销泛词 {len(boost)} 个（{'/'.join(boost[:5])}），占权重且易被判堆砌"})

    verdict = "FAIL" if any(i["level"] == "FAIL" for i in issues) else (
        "WARN" if issues else "PASS")
    return verdict, issues, hits


def check_skus(skus, lang="zh", groups=None):
    """规格名检查：IP/品牌红线（FAIL） + 长度 + 混入品类名词（WARN）。

    2026-12-03 BR 事故：12 条线上侵权品标题全干净，IP/品牌词只藏在 SKU 名
    （KT/Kitty/小香风/爱马仕橙/蒂芙尼蓝）。原实现只查长度与品类词，
    SKU 里的侵权词直接穿过标题闸。现在 SKU 命中红线即 FAIL，与 prepublish_guard 同标准。

    说明：先剥掉"18件套/18 ชิ้น"这类数量+量词，它属于规格信息不是品类堆叠，
    否则每个颜色规格都会被误报（实测 14 条规格全假阳性）。
    """
    groups = groups or LANG_GROUPS.get(lang, ZH_GROUPS)
    SKU_MAX = 20
    raw = []
    redline_hits = {}
    for s in skus:
        s = (s or "").strip()
        if not s:
            continue
        bare = re.sub(r"\d+\s*(件套|件|ชิ้น|pcs|bộ|chiếc)", "", s)
        if len(s) > SKU_MAX:
            raw.append(("SKU_LEN", f"{len(s)}字符超{SKU_MAX}：「{s}」→ 机翻易撞名"))
        h = _count_words(bare, groups)
        if h:
            raw.append(("SKU_MULTI_NOUN", f"混入{list(h)}：「{s}」→ 颜色规格只该有颜色/包装"))
        for grp, words in redline_text_hits(s).items():
            redline_hits.setdefault(grp, set()).update(words)

    # 同类问题合并成一条，附例证数量，避免 14 个 SKU 刷 14 行
    issues, seen = [], {}
    for code, detail in raw:
        seen.setdefault(code, []).append(detail)
    for code, details in seen.items():
        head = details[0] if len(details) == 1 else f"{details[0]}（共 {len(details)} 条同类）"
        issues.append({"code": code, "level": "WARN", "detail": head})
    for grp, words in redline_hits.items():
        issues.append({"code": "SKU_REDLINE", "level": "FAIL",
                       "detail": f"规格名命中[{grp}]: {sorted(words)}；"
                                 f"标题干净不算过闸——2026-12-03 BR 站 12 条侵权品全是 SKU 名藏词，"
                                 f"直接弃品换无 IP offer"})
    return issues


def suggest_title(title, lang="zh", groups=None):
    """产出单品类中文草稿：
    只留一个品类词（出现最靠前的那个），删掉其余品类词、包装词、营销泛词、行话、品牌词。
    注意：这是**中文草稿**，目标语标题必须重新翻译，不是替换几个词就能上线。
    2026-12-01：加入品牌词/借势词删除（「小香风发夹」→「发夹」），否则草稿仍会被判 BRAND_RISK。"""
    groups = groups or LANG_GROUPS.get(lang, ZH_GROUPS)
    aux = AUX_WORDS.get(lang, AUX_WORDS["zh"])
    hits = _count_words(title, groups)
    out = title
    if hits:
        keep_word = min(hits, key=lambda w: title.lower().find(w.lower()))
        for w in hits:
            if w != keep_word:
                out = re.sub(re.escape(w), "", out, flags=re.IGNORECASE)
    # 品牌/借势按长度降序删，避免「小香风」只删了「香风」留个「小」
    for w in sorted(BRAND_WORDS, key=len, reverse=True):
        out = re.sub(re.escape(w), "", out, flags=re.IGNORECASE)
    # 2026-12-03：营销/时效/风格词同样从草稿里删掉，否则草稿一写回又被 TITLE_HYPE 拦。
    hype_words = load_redline()["redline"].get(TITLE_HYPE_GROUPS[0], [])
    for w in sorted(hype_words, key=len, reverse=True):
        out = re.sub(re.escape(w), "", out, flags=re.IGNORECASE)
    out = re.sub(r"20\d{2}\s*", "", out)  # 「2024新款」删掉「新款」后残留的年份
    for w in aux + BOOST_WORDS + STYLE_WORDS + JARGON_WORDS + PLATFORM_WORDS:
        out = re.sub(re.escape(w), "", out, flags=re.IGNORECASE)
    # 清掉删词后残留的孤儿字（「ins风」→「风」已被 STYLE_WORDS 整体覆盖，这里兜底单字）
    out = re.sub(r"(?<![\u4e00-\u9fa5])风(?=[\u4e00-\u9fa5]{2,})", "", out)
    return _tidy(out)


# ---------------------------------------------------------------- ERP 取数
# 2026-11-30 企业级改造 Phase 1：token 收口 erp_auth
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from erp_auth import TokenError, get_token  # noqa: E402


def _token():
    try:
        return get_token()
    except TokenError as e:
        sys.exit(f"ERROR: {e}")


def _post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("appType", "3")
    req.add_header("qnquerystring", _token())
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_item(num_iid):
    r = _post("/item/center/queryDetailByNumIid", {"numIid": str(num_iid)})
    if not r.get("success"):
        sys.exit(f"ERROR: 取商品失败 {r.get('errorMessage')}")
    d = r.get("data") or {}
    skus = [(s.get("skuName") or s.get("name") or "") for s in (d.get("skus") or [])]
    return d.get("title") or "", skus


# ---------------------------------------------------------------- CLI
def run_one(label, title, skus, lang, do_suggest):
    verdict, issues, hits = check_title(title, lang)
    issues += check_skus(skus, lang)
    if any(i["level"] == "FAIL" for i in issues):
        verdict = "FAIL"
    print(f"\n[{verdict}] {label}")
    print(f"  标题({len(title)}字符): {title}")
    if hits:
        print("  品类命中: " + "、".join(f"{w}×{v['n']}" for w, v in hits.items()))
    for i in issues:
        print(f"  - {i['level']:<4} {i['code']:<15} {i['detail']}")
    if not issues:
        print("  - 无命中：单品类、无平台词、长度合规")
    if do_suggest and (verdict != "PASS" or hits):
        print(f"  草稿(中文，需重新翻译): {suggest_title(title, lang)}")
    return verdict


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", help="直接检查一段标题")
    ap.add_argument("--num-iid", help="从 ERP 采集箱拉标题与规格名")
    ap.add_argument("--ids-file", help="批量：每行一个 numIid")
    ap.add_argument("--csv", help="批量：CSV 文件")
    ap.add_argument("--col", default="title", help="CSV 标题列名（默认 title）")
    ap.add_argument("--lang", default="zh", choices=list(LANG_GROUPS), help="标题语言（默认 zh）")
    ap.add_argument("--skus", default="", help="规格名；多条用竖线分隔，无竖线时按逗号")
    ap.add_argument("--suggest", action="store_true", help="输出单品类中文草稿")
    ap.add_argument("--json-out", help="结果写入 JSON")
    args = ap.parse_args()

    def _split_skus(raw):
        # 规格名自身可能含逗号（"แป้งฝุ่น (กล่องนิ่ม,ชุด 18 ชิ้น)"），优先用 | 分隔
        sep = "|" if "|" in raw else ","
        return [s.strip() for s in raw.split(sep) if s.strip()]

    results = []
    if args.text:
        results.append(("text", args.text, _split_skus(args.skus)))
    if args.num_iid:
        t, skus = fetch_item(args.num_iid)
        results.append((f"numIid={args.num_iid}", t, skus))
    if args.ids_file:
        with open(args.ids_file, encoding="utf-8") as f:
            for line in f:
                iid = line.strip().split(",")[0]
                if not iid or iid.startswith("#"):
                    continue
                t, skus = fetch_item(iid)
                results.append((f"numIid={iid}", t, skus))
                time.sleep(2.0)          # queryDetailByNumIid 连调会限流
    if args.csv:
        import csv as _csv
        with open(args.csv, encoding="utf-8-sig") as f:
            for row in _csv.DictReader(f):
                results.append((row.get("numIid", "csv"), row.get(args.col, ""),
                                [s for s in (row.get("skus") or "").split(",") if s.strip()]))

    if not results:
        ap.error("需要 --text / --num-iid / --ids-file / --csv 之一")

    verdicts = []
    for label, title, skus in results:
        verdicts.append(run_one(label, title, skus, args.lang, args.suggest))

    fail = verdicts.count("FAIL")
    print(f"\n合计 {len(verdicts)} 条：FAIL {fail} / WARN {verdicts.count('WARN')} / PASS {verdicts.count('PASS')}")
    if fail:
        print("结论：存在 FAIL，禁止 distribute 提交（先在采集箱改标题，别改线上）")

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump({"total": len(verdicts), "fail": fail}, f, ensure_ascii=False, indent=2)

    sys.exit(1 if fail else 0)


if __name__ == "__main__":
    main()
