#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
select_gate.py — Shopee 轻出海 collect 前选品硬闸（2026-11-12 新增，移植自 tiktok-light-listing 的 select_gate 哲学）

背景（2026-11 实测教训）：shopee selection-rules 的红线/门槛此前只写在文档里，
没有强制执行点，导致 241 款已发布品中 89 款来源价<2元、31 款价差>7倍、44 款标题
带行话——全部是"门槛没被代码拦住"漏进去的。本脚本把这些门槛代码化：

  FAIL（退出码 1，禁止进入 erp_api_client.py collect）：
    1. 来源价 priceLow < 2.0 元（跨境物流不经济，实测零出单主因之一）
    2. SKU 价格区间 priceHigh/priceLow > 3 倍（Shopee 官方《全托管-优化商品信息》
       要求变体间供货价差控制在 3 倍内；超 7 倍是整品发布失败的已验证品类特性）
    3. 标题命中红线关键词（IP联名/品牌/液体化工/带电/食品保健医疗/宗教/活体）
    4. 二维规格词（宽×长/卷材/磅数分档类 → SKU 价差必超限，选品阶段直接剔除）
    5. 包装类 / 汽配类（默认禁入口径，实测 11/11 失败 / 错受众）
    6. 类目不在高需求白名单且未命中需求关键词（治"供给侧盲选"；
       --no-demand-gate 可跳过，但请在 note 里写明需求证据）
    7. 结算价竞争力闸（2026-11-19 新增，官方任务二口径，selection-rules 8.3）：
       结算价 = priceLow×1.5+3（ERP 模板现行口径，2026-11 校准、12-03 在售快照 n=304 复核；按最低 SKU 口径；逐 SKU 分级见 settlement_grade.py）。
       A. 已知 domestic_front_price（国内前台到手价）→ 结算价 > 到手价 即 FAIL
          （官方依据：轻出海新卖家激励任务二"结算价不高于国内前台到手价"）；
       B. 缺 A 但有 opp_rmb_price（站内同款中位价换算人民币）→
          结算价 + 8 > opp_rmb_price 即 FAIL（+8 为自设 markup 假设，非官方值）；
       C. 两个锚点全缺 → FAIL（无市场锚点不铺；--no-price-gate 跳过须 note 说明）。
  WARN（不阻断，但必须按提示处理）：
    - 标题含行话/平台名（collect 后先跑 clean_title.py clean-all 再 distribute）
    - 标题含「可定制」（轻出海只卖标准现货，过 selection-rules 四附关卡1 三道检查）
    - priceHigh 缺失（无法验证价差）
    - 图集未打标（2026-11-26 P0 前移）：候选有 imageUrl 但 img_grade_url.json 账本无记录
      → 先跑 img_grade.py urls 打标（本地 OCR 零成本）再重过本闸。
  WARN（图片选源，2026-12-01 修正验证对象）：
    8. imageUrl 打标 D 级（含中文）→ **仅降权提示，不再 FAIL 阻断**。
       根因（2026-12-01 MY50 实测）：Step2 的 imageUrl 是 1688 搜索结果图，而实际发布用的是
       collect 后 ERP 采集的详情页主图 picUrl——两者 16/16 全不是同一张图。用搜索图做
       FAIL 硬闸=验证了错误的对象：既误杀（搜索图脏但采集图干净的品被挡在 collect 外），
       又给假安全感（搜索图 A/B 的品采集后被 prepublish_guard 现场判 D，26 款返工）。
       发布图的**唯一硬闸**是 collect 后 prepublish_guard 用 ERP 真 picUrl 的现场判定。
       本处 D 级只作选源优先级信号（D 级排在替补之后），不阻断 collect。

用法：
  python3 select_gate.py --init-template                 # 生成候选模板 CSV（erp_data/selection_candidates.csv）
  python3 select_gate.py --csv erp_data/selection_candidates.csv
  python3 select_gate.py --csv <...> --no-demand-gate    # 跳过需求门槛（不推荐）
  python3 select_gate.py --csv <...> --no-price-gate     # 跳过结算价闸（不推荐；须 note 说明）
  python3 select_gate.py --csv <...> --market-map mm.json  # 并入 {offerId:{domestic_front_price,opp_rmb_price}}

CSV 列（UTF-8，带或不带 BOM 均可）：
  offerId,title,priceLow,priceHigh,category,note[,imageUrl][,collage][,domestic_front_price][,opp_rmb_price]
  imageUrl=候选主图URL（查 img_grade_url.json 账本提示 D/C 级）；collage=Step2 判定的拼图封面(1/0)；
  domestic_front_price/opp_rmb_price=结算价竞争力锚点（元，人民币；可由 --market-map 注入）。

退出码：0=全部通过（可 collect）；1=存在 FAIL（禁止 collect，按 issue 修复或剔除）。
纯本地只读，不联网、不看图；图片级红线（主图 IP 形象）仍需人工/多模态复核。
"""
import argparse
import csv
import json
import os
import sys

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WHITELIST_FILE = os.path.join(SKILL_DIR, "demand_data", "whitelist.json")

MIN_PRICE_LOW = 2.0        # 来源价下限（selection-rules 第二节）
MAX_SPREAD = 3.0           # 变体价差上限（Shopee 官方全托管规范）

# 结算价竞争力闸（selection-rules 8.3，2026-11-19）
SETTLE_RATE = 1.5          # 结算价模板：来源价×150%（2026-11-02 校准 aa141be；12-03 实测 n=304 桶中位复核 ×1.5+3 吻合，旧值 1.3 为废弃模板）
SETTLE_ABS = 3.0           # 结算价模板：+3.00 元（同上）
PLATFORM_MARKUP_CNY = 8.0  # 前台售价 ≈ 结算价 + 8 元（自设假设：物流+配送+佣金+平台利润，非官方值）

# ---- 红线关键词（selection-rules 第一节，命中即 FAIL） ----
REDLINE = {
    "IP联名/卡通形象": [
        "HelloKitty", "Hello Kitty", "凯蒂猫", "三丽鸥", "Sanrio",
        "迪士尼", "Disney", "米奇", "米妮", "草莓熊", "玲娜贝儿", "艾莎",
        "漫威", "Marvel", "蜘蛛侠", "钢铁侠", "美国队长",
        "宝可梦", "皮卡丘", "Pokémon", "Pokemon", "奥特曼", "迪迦",
        "哆啦A梦", "蜡笔小新", "海绵宝宝", "小黄人", "Minions",
        "芭比", "Barbie", "Loopy", "露比", "Line Friends", "哈利波特",
        "任天堂", "马里奥",
        "KT", "Kitty", "轻松熊", "克罗心", "Chrome Hearts", "水冰月", "美少女战士",
        "星黛露", "达菲", "库洛米", "美乐蒂", "玉桂狗", "帕恰狗", "布丁狗",
        "史努比", "Snoopy", "布朗熊", "莎莉鸡",
        "联名", "正版", "授权同款",
    ],
    "品牌名": ["Godrej", "VANZO", "Cmall", "ShopWithJoy", "STABILO", "FOXDRY"],
    "液体/膏体/化工": [
        "洗衣凝珠", "洗衣液", "精油", "香水", "香薰", "胶水",
        "环氧树脂", "指甲油", "爽肤水", "精华液",
    ],
    "带电": ["电池", "充电宝", "电动", "插电", "USB充", "锂电", "23A"],
    "食品/保健/医疗": [
        "食品级", "零食", "花茶", "麦芽茶", "维C", "钙片", "保健",
        "药品", "医疗", "器械", "狗粮", "猫粮", "宠物零食", "猫条",
    ],
    "宗教/敏感": ["宗教", "祭祀", "佛龛", "香炉"],
    "活体/种苗": ["种子", "种苗", "活体", "昆虫"],
}

# 二维规格/卷材/磅数分档（第一节第9条，品类特性，换 offer 无效 → 直接剔除）
SPEC_2D = [
    "防草布", "除草布", "地布", "防水胶带", "铝箔胶带", "自粘卷材",
    "丁基", "密封条", "管材", "按米", "按尺寸", "多规格", "尺寸齐全",
    "宽度长度", "定制尺寸", "阻力带", "拉力带", "弹力带", "拉力绳",
    "磅数", "数磅", "1m×", "×5m", "卷装", "整卷",
]

# 包装类（第一节第10条默认禁入）/ 汽配类（第11条默认禁入）
PACKAGING = ["纸箱", "纸盒", "牛皮纸袋", "包花纸", "OPP", "自封袋", "礼品袋", "蛋糕盒", "包装盒", "彩盒"]
AUTO_PARTS = ["汽车", "车用", "车载", "汽配", "车蜡", "雨刮", "机油", "冷媒", "改装"]

# 标题行话/平台名（collect 后 clean_title.py 处理，不阻断）
JUNK_WORDS = [
    "跨境", "外贸", "出口", "海外", "原单", "尾单", "专供", "一件代发", "代发",
    "批发", "现货", "可定制",
    "亚马逊", "Amazon", "ebay", "Etsy", "wish", "速卖通", "AliExpress",
]

# ============================================================ 词表来源切换（2026-12-01）
# 唯一真源已迁到 rules/redline.toml。上面的内置定义保留为**快照**，作用是：
#   ① 环境里 rules/ 丢失时仍可用；② tests/unit/test_rules_sync.py 断言两者等价，防止配置漂移。
# 改词表请改 rules/redline.toml，不要改上面的常量（改了会与测试冲突）。
try:
    from rules_loader import load_redline as _load_redline
    _RULES = _load_redline()
    REDLINE = _RULES["redline"]
    SPEC_2D = _RULES["spec_2d"]
    PACKAGING = _RULES["packaging"]
    AUTO_PARTS = _RULES["auto_parts"]
    JUNK_WORDS = _RULES["junk_words"]
    if "junk_prefix_only" in _RULES:
        JUNK_PREFIX_ONLY = _RULES["junk_prefix_only"]
except Exception as _e:  # noqa: BLE001 —— 配置坏了不能连带选品闸失效
    print(f"[select_gate][WARN] rules/redline.toml 加载失败，回退内置快照：{_e}", file=sys.stderr)
    JUNK_PREFIX_ONLY = ["跨境", "外贸", "出口", "海外", "原单", "尾单", "专供", "一件代发", "代发", "批发", "现货"]

# 高需求类目关键词（selection-rules 第二节软门槛的默认口径；
# whitelist.json 存在时叠加其中的 keywords/categories 命中）
DEMAND_KEYWORDS = [
    # 手机配件 / 电子数码
    "手机", "手机壳", "充电", "耳机", "数据线", "支架", "手机链", "挂绳", "蓝牙", "iPhone",
    # 女装 / 服饰
    "女装", "连衣裙", "半身裙", "上衣", "T恤", "衬衫", "卫衣", "韩版", "穿搭", "睡衣",
    # 美妆个护
    "美甲", "穿戴甲", "睫毛", "化妆", "美妆", "护肤", "口红", "粉底", "眉笔", "发圈",
    # 配饰
    "发夹", "发卡", "发带", "头饰", "发饰", "项链", "耳环", "耳饰", "手链", "戒指",
    "胸针", "领针", "挂件", "钥匙扣", "手镯", "脚链",
    # 轻小家居收纳
    "收纳", "整理袋", "收纳盒", "储物", "置物", "收纳包", "洗漱包", "收纳袋",
]

# whitelist.json 里的类目名 → 标题关键词（用于把官方/第三方类目白名单映射到中文标题）
WHITELIST_CATEGORY_ALIASES = {
    "女装服饰": DEMAND_KEYWORDS[10:21], "时尚女装": DEMAND_KEYWORDS[10:21], "时尚服饰": DEMAND_KEYWORDS[10:21],
    "手机数码配件": DEMAND_KEYWORDS[0:10], "电子数码": DEMAND_KEYWORDS[0:10], "电子家电": DEMAND_KEYWORDS[0:10],
    "美妆个护": DEMAND_KEYWORDS[21:31], "美妆保养": DEMAND_KEYWORDS[21:31],
    "家居生活": DEMAND_KEYWORDS[31:40], "居家生活": DEMAND_KEYWORDS[31:40],
    "穆斯林服饰头巾": ["头巾", "穆斯林", "长袍", "罩袍"],
}


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def load_extra_keywords():
    """whitelist.json 存在时，把其中的 keywords 与 categories(经别名映射) 并入需求关键词。"""
    extra = []
    if not os.path.exists(WHITELIST_FILE):
        return extra
    try:
        wl = json.load(open(WHITELIST_FILE, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return extra
    extra.extend([str(k).strip() for k in (wl.get("keywords") or []) if str(k).strip()])
    for cat in (wl.get("categories") or []):
        extra.extend(WHITELIST_CATEGORY_ALIASES.get(str(cat).strip(), []))
    return extra


def check_row(row, demand_gate=True, price_gate=True, extra_kw=None):
    """返回 (pass_bool, issues[{level,code,msg}])"""
    issues = []
    title = (row.get("title") or "").strip()
    lo = _f(row.get("priceLow"))
    hi = _f(row.get("priceHigh"))
    kw = DEMAND_KEYWORDS + (extra_kw or [])

    if not title:
        issues.append({"level": "FAIL", "code": "title_empty", "msg": "标题为空"})
    # 1. 红线
    for group, words in REDLINE.items():
        hit = [w for w in words if w.lower() in title.lower()]
        if hit:
            issues.append({"level": "FAIL", "code": f"redline_{group}",
                           "msg": f"命中红线[{group}]: {hit}（selection-rules 一节，跳过不发布）"})
    # 2. 二维规格
    hit2 = [w for w in SPEC_2D if w in title]
    if hit2:
        issues.append({"level": "FAIL", "code": "spec_2d",
                       "msg": f"二维规格/卷材/磅数分档词: {hit2}（SKU价差必超限，换offer无效，直接换品）"})
    # 3. 包装/汽配
    hitp = [w for w in PACKAGING if w in title]
    if hitp:
        issues.append({"level": "FAIL", "code": "packaging",
                       "msg": f"包装类默认禁入: {hitp}（实测 11/11 失败，除非单规格成品且显式点名）"})
    hita = [w for w in AUTO_PARTS if w in title]
    if hita:
        issues.append({"level": "FAIL", "code": "auto_parts",
                       "msg": f"汽配类默认禁入: {hita}（错受众+无需求证据，除非显式点名轻小件）"})
    # 4. 价格门槛
    if lo is None:
        issues.append({"level": "FAIL", "code": "price_missing",
                       "msg": "priceLow 缺失或非数值（来源价是硬门槛，必须填）"})
    else:
        if lo < MIN_PRICE_LOW:
            issues.append({"level": "FAIL", "code": "price_too_low",
                           "msg": f"来源价 {lo} < {MIN_PRICE_LOW} 元：跨境物流约8-13元吃死毛利，实测零出单（换品）"})
        if hi is not None and lo > 0 and hi / lo > MAX_SPREAD:
            issues.append({"level": "FAIL", "code": "price_spread",
                           "msg": f"价差 {hi/lo:.1f} 倍 > {MAX_SPREAD} 倍上限（官方全托管规范3倍内；"
                                  f"换价差窄的 offer 或弃品）"})
        elif hi is None:
            issues.append({"level": "WARN", "code": "price_high_missing",
                           "msg": "priceHigh 缺失，未验证价差（补齐再过闸）"})
    # 4b. 结算价竞争力闸（selection-rules 8.3，2026-11-19；锚点列可由 --market-map 注入）
    if price_gate and lo is not None:
        settle = lo * SETTLE_RATE + SETTLE_ABS
        dom = _f(row.get("domestic_front_price"))
        opp = _f(row.get("opp_rmb_price"))
        if dom is not None:
            if settle > dom:
                issues.append({"level": "FAIL", "code": "settlement_vs_domestic",
                               "msg": f"结算价≈{settle:.1f}元(priceLow×{SETTLE_RATE}+{SETTLE_ABS}) > "
                                      f"国内前台到手价 {dom}元（官方任务二：结算价须不高于国内到手价；换低价货源优先于调模板）"})
        elif opp is not None:
            if settle + PLATFORM_MARKUP_CNY > opp:
                issues.append({"level": "FAIL", "code": "settlement_vs_market",
                               "msg": f"结算价≈{settle:.1f}元 + 平台markup假设{PLATFORM_MARKUP_CNY}元 > "
                                      f"站内同款中位价(人民币) {opp}元（前台价≈结算价+8为自设假设，非官方值；换低价货源）"})
        else:
            issues.append({"level": "FAIL", "code": "settlement_anchor_missing",
                           "msg": "结算价竞争力锚点全缺（domestic_front_price / opp_rmb_price）：无市场锚点不铺"
                                  "（官方任务二口径）；补锚点或 --no-price-gate 跳过须在 note 写明理由"})
    # 5. 需求侧门槛
    if demand_gate:
        hit_kw = [w for w in kw if w and w.lower() in title.lower()]
        if not hit_kw:
            issues.append({"level": "FAIL", "code": "demand_miss",
                           "msg": "标题未命中高需求类目关键词（女装/美妆/手机配件/配饰/轻小家居收纳，"
                                  "或 demand_data/whitelist.json 白名单词）。无需求证据不铺，"
                                  "治'盲选长尾=零出单'；有外部需求证据请导出 CSV 跑 demand_filter.py 重生成白名单"})
    # 6. 行话/平台名（不阻断，collect 后清洗）
    hitj = [w for w in JUNK_WORDS if w.lower() in title.lower()]
    if hitj:
        issues.append({"level": "WARN", "code": "title_junk",
                       "msg": f"标题含行话/平台名: {hitj}（collect 后先 clean_title.py clean-all 再 distribute，"
                              f"机翻成 wholesale/in stock/Amazon 是 Shopee 禁词）"})
    if "可定制" in title:
        issues.append({"level": "WARN", "code": "customizable",
                       "msg": "含「可定制」：过 selection-rules 四附关卡1 三道检查（规格/模式/交付），"
                              "能力标签品铺货时按标准款卖"})
    # 7. 图集干净度（图片语言策略 2026-11-19，只查账本不联网）
    # 7b. 拼图封面（collage 列，来自 Step2 AI 看图判定 is_collage）：官方封面禁多商品拼图
    collage = (row.get("collage") or "").strip().lower()
    if collage in ("1", "y", "yes", "true", "是"):
        issues.append({"level": "WARN", "code": "img_collage",
                       "msg": "主图为宫格拼图（官方封面规则 Single product 禁止）：铺货前从该 offer 图集"
                              "挑一张单品图换为封面（选图即可，勿用抠图——会把整格商品都抠出来）"})
    img_url = (row.get("imageUrl") or "").strip()
    if img_url and IMG_GATE:
        g = IMG_LEDGER.get(img_url) or {}
        grade = g.get("grade")
        if grade == "D":
            # 2026-12-01 降级 FAIL→WARN：imageUrl 是 1688 搜索图，非发布用的 ERP 采集主图
            # （MY50 实测 16/16 不同图）。发布图硬闸在 collect 后 prepublish_guard。
            issues.append({"level": "WARN", "code": "img_cn",
                           "msg": "imageUrl(1688搜索图)打标 D（含中文）→ 仅作选源降权，不阻断 collect；"
                                  "发布图的唯一硬闸是 collect 后 prepublish_guard 对 ERP 真实 picUrl 的判定。"
                                  "同关键词有 A/B 级货源可优先换，但勿因搜索图脏就弃品（采集图可能干净）。"})
        elif grade == "C":
            issues.append({"level": "WARN", "code": "img_en",
                           "msg": "主图打标为 C（含英文/大段文字）：瞄一眼是否促销字，尺寸标注可忽略"})
        elif not grade:
            issues.append({"level": "WARN", "code": "img_ungraded",
                           "msg": "imageUrl 未打标：跑 python3 scripts/img_grade.py urls --file <候选URL清单> "
                                  "（本地OCR零成本）后重过本闸"})
    ok = not any(i["level"] == "FAIL" for i in issues)
    return ok, issues


IMG_LEDGER = {}
IMG_GATE = True   # --no-img-gate 置 False：静默图片相关 WARN（D 级自 2026-12-01 起已是 WARN，不阻断）


def load_img_ledger():
    global IMG_LEDGER
    p = os.path.join(SKILL_DIR, "erp_data", "img_grade_url.json")
    try:
        IMG_LEDGER = json.load(open(p, encoding="utf-8"))
    except Exception:
        IMG_LEDGER = {}


TEMPLATE_HEADER = ["offerId", "title", "priceLow", "priceHigh", "category", "note",
                   "imageUrl", "collage", "domestic_front_price", "opp_rmb_price"]


def main():
    ap = argparse.ArgumentParser(description="Shopee 轻出海 collect 前选品硬闸")
    ap.add_argument("--csv", help="候选清单 CSV（列: " + ",".join(TEMPLATE_HEADER) + "）")
    ap.add_argument("--init-template", action="store_true", help="生成候选模板 CSV")
    ap.add_argument("--out-template", default="erp_data/selection_candidates.csv")
    ap.add_argument("--no-demand-gate", action="store_true",
                    help="跳过需求侧关键词门槛（不推荐；需在 note 写明需求证据）")
    ap.add_argument("--no-price-gate", action="store_true",
                    help="跳过结算价竞争力闸（不推荐；需在 note 写明价格锚点缺失原因）")
    ap.add_argument("--market-map", help="可选 JSON：{offerId: {domestic_front_price, opp_rmb_price}}，"
                                         "自动并入候选行（单位元/人民币）")
    ap.add_argument("--no-img-gate", action="store_true",
                    help="跳过 imageUrl 打标提示（D 级已是 WARN 不阻断；本参数仅静默图片相关 WARN，向后兼容）")
    a = ap.parse_args()

    if a.init_template:
        os.makedirs(os.path.dirname(a.out_template) or ".", exist_ok=True)
        with open(a.out_template, "w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerow(TEMPLATE_HEADER)
        print(f"模板已生成: {a.out_template}")
        print("填法：offerId=1688数字ID；priceLow/priceHigh=该offer最低/最高起批价（元）；"
              "category=三级类目名（选填）；note=需求证据/跳过需求门槛的理由（选填）")
        return

    if not a.csv or not os.path.exists(a.csv):
        ap.error(f"--csv 文件不存在: {a.csv}")

    extra = load_extra_keywords()
    if extra:
        print(f"[gate] 已叠加 demand_data/whitelist.json 白名单关键词 {len(extra)} 个")

    market_map = {}
    if a.market_map:
        try:
            market_map = json.load(open(a.market_map, encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            ap.error(f"--market-map 读取失败: {e}")
        print(f"[gate] 已加载结算价锚点映射 {len(market_map)} 条（{a.market_map}）")

    global IMG_GATE
    if a.no_img_gate:
        IMG_GATE = False
        print("[gate] ⚠ 主图 D 级硬闸已跳过（--no-img-gate）")
    load_img_ledger()
    if IMG_LEDGER:
        print(f"[gate] 已加载图集打标账本 {len(IMG_LEDGER)} 条（img_grade_url.json）")
    else:
        print("[gate] ⚠ img_grade_url.json 账本为空/不存在：Step2 候选务必先跑 "
              "img_grade.py urls 打标，否则 D 级主图到 prepublish_guard 才拦，白走采集段")

    rows = list(csv.DictReader(open(a.csv, encoding="utf-8-sig")))
    if not rows:
        print("[gate] CSV 无数据行")
        sys.exit(1)

    fail_n, warn_n = 0, 0
    for i, row in enumerate(rows, 1):
        offer = (row.get("offerId") or "").strip()
        if market_map and offer in market_map:
            for k, v in (market_map.get(offer) or {}).items():
                if v is not None and not (row.get(k) or "").strip():
                    row[k] = v
        skip_demand = a.no_demand_gate or "需求证据" in (row.get("note") or "")
        ok, issues = check_row(row, demand_gate=not skip_demand,
                               price_gate=not a.no_price_gate, extra_kw=extra)
        status = "PASS" if ok else "FAIL"
        print(f"[{i}/{len(rows)}] {status} offerId={offer} | {(row.get('title') or '')[:40]}")
        for it in issues:
            mark = "  ✗" if it["level"] == "FAIL" else "  ⚠"
            print(f"{mark} [{it['code']}] {it['msg']}")
            if it["level"] == "FAIL":
                fail_n += 1
            else:
                warn_n += 1
    print(f"\n闸门结果: {len(rows)} 款候选，FAIL {fail_n} 项，WARN {warn_n} 项")
    if fail_n:
        print("存在 FAIL → 退出码 1，禁止 collect。修复/剔除后再过闸。")
        sys.exit(1)
    print("全部通过 → 可以执行 erp_api_client.py collect（WARN 项记得 collect 后处理）。")


if __name__ == "__main__":
    main()
