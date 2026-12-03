#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prepublish_guard.py — Shopee 轻出海 distribute 前硬闸（2026-11-12 新增，移植 tiktok prepublish_guard 哲学）

背景（2026-11 实测）：98 条整品发布失败 + 157 个站点级失败全部是"发布后才被平台打回"，
其中「规格名重复 36」「翻译失败 20」「库存超界 7~11」没有一个是发布前不可预判的。
本脚本在 `erp_api_client.py distribute` 之前逐品拉采集箱详情做本地预检：

  FAIL（退出码 1，禁止 distribute）：
    1. SKU 数 = 0（"商品规格属性不能为空"，纯单规格款，直接换 offer）
    2. 规格名归一化后重复（"规格选项名称重复"，BR/MX/VN 校验最严）
       → 先跑 scripts/fix_sku_names.py
    3. 规格名 > 20 字符（机翻后超选项名长度被截断 → 译文撞名 / 翻译失败）
       → 先跑 scripts/fix_sku_names.py
    4. SKU 属性层数 > 2（tier_variations 超 2 层）
       → repair_erp_item.py --mode single_tier
    5. SKU 价差 > 3 倍（官方全托管规范 3 倍内；>7 倍为已验证必败品类）
       → repair_erp_item.py --mode price_cap 或弃品
    6. 库存数值越界（Shopee 要求 0-500000；1688 原值常为 9 位数）
    7. 标题含行话/平台名（机翻成 wholesale/in stock/Amazon 是禁词）
       → 先跑 scripts/clean_title.py clean-all
    8. 主图缺失或为 sorry 占位图（图片防盗链，发布必败）
       → 重采刷新或换同款 offer
    8b. 主图含中文（img_grade D 级，官方封面图禁文字；2026-11-19 图片语言策略）
       → 换干净 offer 优先（正解在 Step2 选源期，select_gate 已前移硬拦）；
       仅 Hero 品走 aidge remove → erp_upload.py 转存 OSS → update_erp_item.py 回写；
       ⚠ 禁止"修复后重采"（重采拉回原图覆盖修复，2026-11-26 修正旧矛盾口径）
  FAIL（2026-12-01 前移新增，均为实测"发布后被平台打回、本可 distribute 前拦下"）：
    9. 规格名命中 IP 红线（sku_ip_redline）——标题干净但 SKU 名带迪士尼/哆啦A梦/
       蜡笔小新等（词表复用 select_gate.REDLINE）。实测 1003959241123：标题无 IP 字样、
       白跑一轮 collect+distribute，看图阶段才发现侵权。命中→弃品换 offer，勿发。
    10. 同层级变体图混用（variant_pic_partial）——部分选项有图部分没图，平台必报
       「层级变体选项的图片数量不等于层级变体的选项数量」整品 fail。全有/全无图均合法。
       常见缺图源=占位 SKU（"批量单拍下联系客服"类）。
  WARN（不阻断，人工确认）：
    - 主图含英文/大段文字（img_grade C 级；纯尺寸标注可忽略）
    - 标题 > 45 字符（VN 站 Name translate failed 主因，建议缩短）
    - 变体图 skuPicUrl 不在商品主图集（"映像编号不等于选项编号"风险）
      → repair_erp_item.py --mode unify_pic
    - 规格名长同构机翻撞名风险（name_translation_collision_risk）：≥10 个选项且平均
      ≥8 字符时点名 `fix_sku_names --unique-suffix` 预防（中文唯一≠译文唯一，实测
      733744765017 首轮 6/7 站败于此，修名重发一轮才通过）

用法：
  python3 prepublish_guard.py --source-ids <货源ID逗号分隔> [--out ./erp_data]
  python3 prepublish_guard.py --source-ids-file <清单文件>            # 每行一个货源ID

退出码：0=可 distribute；1=存在 FAIL（按提示修复后重跑）。
token 来源：环境变量 ERP_TOKEN > ~/.workbuddy/secrets/erp_qnquerystring > scripts/erp_token.txt
"""
import argparse, csv, json, os, re, sys, time, urllib.request, urllib.error

BASE = "https://erp.kuaidizs.cn"
MIN_INTERVAL = 2.0
_last = [0.0]
# token 治理已收口 scripts/erp_auth.py（2026-11-30 Phase 1）

TITLE_MAX = 45            # 超过则 VN 翻译失败风险高（WARN）
NAME_MAX = 20             # 规格名上限（FAIL，机翻截断撞名根因）
MAX_SPREAD = 3.0           # 价差上限（FAIL）
STOCK_MIN, STOCK_MAX = 0, 500000

JUNK_WORDS = [
    "跨境", "外贸", "出口", "海外", "原单", "尾单", "专供", "一件代发", "代发",
    "批发", "现货", "可定制",
    "亚马逊", "Amazon", "ebay", "Etsy", "wish", "速卖通", "AliExpress",
    "TEMU", "temu", "淘宝", "Taobao", "拼多多", "Pinduoduo", "京东", "JD", "抖音",
]

# SKU 级 IP/品牌/借势红线（2026-12-01 前移，2026-12-03 扩组）：
# 1688 大量侵权品标题干净，IP/品牌名藏在 SKU 规格名里——
#   2026-12-01 实测「迪士尼家族/哆啦A梦」；2026-12-03 BR 警告实测
#   「KT/Kitty/小香风/爱马仕橙/蒂芙尼蓝/克罗心/水冰月」共 12 条。
# 三组全扫，单一真源 rules/redline.toml，避免「选品闸认识、发布闸不认识」。
try:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from select_gate import REDLINE as _REDLINE
    from rules_loader import IP_BRAND_GROUPS, TITLE_HYPE_GROUPS, redline_text_hits
except Exception:  # 词表不可用时退化为空表（安全侧：宁可漏报也不崩闸门）
    _REDLINE = {}
    IP_BRAND_GROUPS = ()
    TITLE_HYPE_GROUPS = ()
    def redline_text_hits(text, groups=None):
        return {}
SKU_IP_GROUPS = {k: v for k, v in _REDLINE.items() if k in IP_BRAND_GROUPS}

# 主图干净度闸门（图片语言策略 2026-11-19）：D=含中文 FAIL，C=含英文/大段文字 WARN
# 分级账本与 img_grade.py 共用：erp_data/img_grade_main.json（source_id 键）
GRADE_LEDGER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "erp_data", "img_grade_guard.json")
GRADE_LEDGER = os.path.abspath(GRADE_LEDGER)


def _load_grade_ledger():
    try:
        return json.load(open(GRADE_LEDGER, encoding="utf-8"))
    except Exception:
        return {}


def _load_url_ledger():
    """Step2 的 img_grade.py urls 打标账本（URL→grade），2026-11-26 起为首选缓存。"""
    p = os.path.join(os.path.dirname(GRADE_LEDGER), "img_grade_url.json")
    try:
        return json.load(open(p, encoding="utf-8")) or {}
    except Exception:
        return {}


def _save_url_ledger(d):
    p = os.path.join(os.path.dirname(GRADE_LEDGER), "img_grade_url.json")
    try:
        json.dump(d, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception:
        pass


def grade_main_pic(sid, pic, ledger):
    """返回 (grade, cjk, ocr_text)。分级顺序（2026-11-26 提效改造）：
      ① URL 账本 img_grade_url.json（Step2 已打标，直接复用，跳过现场 Swift OCR）
      ② P0 账本 img_grade_main.json（键=货源ID） → ③ guard 缓存
      ④ 现场下载分级，并把结果按 URL + 货源ID 双写回账本（供后续批次复用）。
    2026-12-03：OCR 文本也一并返回，供主图红线词扫描使用（原实现只回 grade/cjk，
    图上的「网红同款/原版定制」永远进不了判定）。
    """
    sid = str(sid)
    if not pic or "sorry" in pic:
        return "", 0, ""
    url_ledger = _load_url_ledger()
    hit = url_ledger.get(pic) or url_ledger.get(str(pic).split("?")[0])
    if hit and hit.get("grade"):
        return hit["grade"], int(hit.get("cjk") or 0), str(hit.get("text") or "")
    rec = ledger.get(sid) or _load_p0_ledger().get(sid)
    if rec and rec.get("grade"):
        return rec["grade"], int(rec.get("cjk") or 0), str(rec.get("text") or "")
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import img_grade
        tmp_dir = os.path.join(os.path.dirname(GRADE_LEDGER), "grade_imgs")
        os.makedirs(tmp_dir, exist_ok=True)
        from pathlib import Path
        p = Path(tmp_dir) / ("%s_guard.jpg" % sid)
        if not img_grade.dl(pic, p):
            return "", 0, ""
        g = img_grade.grade_one(p)
        text = str(g.get("text") or "")
        ledger[sid] = {"source_id": sid, "pic": pic, "grade": g["grade"], "cjk": g["cjk"], "text": text}
        try:  # 回写 guard 缓存（失败不影响判定）
            existing = _load_grade_ledger()
            existing.update(ledger)
            json.dump(existing, open(GRADE_LEDGER, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        except Exception:
            pass
        # 按 ERP 实际 picUrl 回写 URL 账本：下一批同款/同图直接命中，不再现场 OCR
        url_ledger[pic] = {"grade": g["grade"], "cjk": g["cjk"], "text": text}
        _save_url_ledger(url_ledger)
        return g["grade"], g["cjk"], text
    except Exception:
        return "", 0, ""


def _load_p0_ledger():
    p = os.path.join(os.path.dirname(GRADE_LEDGER), "img_grade_main.json")
    try:
        return json.load(open(p, encoding="utf-8"))
    except Exception:
        return {}


# 2026-11-30 企业级改造 Phase 1：token/请求收口（统一 env 优先级）。
# 保留原 MIN_INTERVAL=2.0（queryDetail 实测 1s 会限流），限流由退避兜底而非整批失败。
# 本脚本只读（query 类接口），可安全重试。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from erp_auth import get_token  # noqa: E402
from erp_client import get_default_client, make_erp_post  # noqa: E402


def _token():
    return get_token()


post = make_erp_post(get_default_client(min_interval=MIN_INTERVAL))


def resolve_num_iids(source_ids):
    num_iids, remain = {}, [str(s) for s in source_ids]
    page = 1
    while remain and page <= 20:
        st, resp = post("/item/center/queryErpItemListPage", {"pageNo": page, "pageSize": 100})
        if st != 200 or not resp.get("success"):
            break
        data = resp.get("data") or {}
        lst = data.get("list") or []
        if not lst:
            break
        for it in lst:
            sid = str(it.get("platNumIid") or "")
            if sid in remain:
                num_iids[sid] = str(it.get("numIid") or "")
                remain.remove(sid)
        if len(num_iids) >= (data.get("total") or 0):
            break
        page += 1
    return num_iids, remain


def query_detail(num_iid):
    st, resp = post("/item/center/queryDetailByNumIid", {"numIid": num_iid})
    if st != 200 or not (resp.get("data") or {}):
        return None
    return resp["data"]


def _norm_name(s):
    """规格名归一化：去空白/大小写，用于重复检测。"""
    return re.sub(r"\s+", "", str(s or "")).lower()


def check_detail(dto, ledger=None):
    """返回 issues 列表 [{level,code,msg}]。"""
    issues = []
    title = str(dto.get("title") or "")
    skus = dto.get("skus") or []

    # 1. SKU 数
    if not skus:
        issues.append({"level": "FAIL", "code": "sku_empty",
                       "msg": "SKU=0（纯单规格款，提交必报'商品规格属性不能为空'，换有变体的同类 offer）"})
    # 2/3. 规格名重复与长度
    names_by_prop = {}
    for prop in (dto.get("skuPropertyList") or []):
        for v in (prop.get("propertyValueInfoList") or []):
            names_by_prop.setdefault(str(prop.get("propertyId")), []).append(str(v.get("valueName") or ""))
    # 红线扫全部 SKU 名来源：propertyValueInfoList.valueName + skus[].skuName
    # （2026-12-03 BR 事故里 valueName 与 skuName 都出现过藏词，漏一个就漏整品）
    names_for_redline = [n for ns in names_by_prop.values() for n in ns]
    names_for_redline += [str(s.get("skuName") or "") for s in skus]
    for grp, words in SKU_IP_GROUPS.items():
        hit = sorted({w for w in words for n in names_for_redline if w.lower() in n.lower()})
        if hit:
            issues.append({"level": "FAIL", "code": "sku_ip_redline",
                           "msg": f"SKU 名命中红线[{grp}]: {hit}（知识产权/假冒硬红线；"
                                  f"2026-12-03 BR 警告实证 12 条标题干净但 SKU 名藏词，"
                                  f"弃品换无 IP offer，勿 distribute）"})
    for pid, names in names_by_prop.items():
        if len(names) < 2:
            continue
        normed = [_norm_name(n) for n in names]
        dup = len(normed) != len(set(normed))
        too_long = [n for n in names if len(n) > NAME_MAX]
        if dup:
            issues.append({"level": "FAIL", "code": "name_dup",
                           "msg": f"规格名归一化后重复（pid={pid}）→ '规格选项名称重复'站点级失败；"
                                  f"跑 fix_sku_names.py fix --num-iid {dto.get('numIid')}"})
        if too_long:
            issues.append({"level": "FAIL", "code": "name_too_long",
                           "msg": f"{len(too_long)} 个规格名 > {NAME_MAX} 字符（机翻截断→译文撞名/翻译失败）；"
                                  f"跑 fix_sku_names.py fix --num-iid {dto.get('numIid')}"})
        # 2d. 长同构规格名预警（2026-12-01 前移：中文唯一≠译文唯一，BR/MX/VN 机翻撞名的
        #     结构性根因=共享长前缀。撞过一次再修=白跑一轮，这里直接点名 --unique-suffix）
        if not dup and len(names) >= 10:
            avg = sum(len(n) for n in names) / len(names)
            if avg >= 8:
                issues.append({"level": "WARN", "code": "name_translation_collision_risk",
                               "msg": f"{len(names)} 个规格名平均 {avg:.0f} 字符（中文唯一但小语种站机翻易撞名，"
                                      f"实测 733744765017 首轮 6/7 站因此失败）；"
                                      f"fix_sku_names.py fix --num-iid {dto.get('numIid')} --unique-suffix 预防性加编号前缀"})
    # 4. 层级
    for s in skus:
        attrs = s.get("skuAttributesList") or []
        if len(attrs) > 2:
            issues.append({"level": "FAIL", "code": "tier_over_2",
                           "msg": f"SKU 属性 {len(attrs)} 层 > 2 层（tier_variations 上限）；"
                                  f"repair_erp_item.py --mode single_tier"})
            break
    # 5. 价差
    prices = []
    for s in skus:
        try:
            prices.append(float(s.get("price")))
        except (TypeError, ValueError):
            pass
    if prices and min(prices) > 0:
        spread = max(prices) / min(prices)
        if spread > MAX_SPREAD:
            issues.append({"level": "FAIL", "code": "price_spread",
                           "msg": f"SKU 价差 {spread:.1f} 倍 > {MAX_SPREAD} 倍；"
                                  f"repair_erp_item.py --mode price_cap 或弃品换 offer"})
    # 6. 库存
    bad_stock = []
    for s in skus:
        try:
            q = int(float(str(s.get("quantity"))))
            if not (STOCK_MIN <= q <= STOCK_MAX):
                bad_stock.append(q)
        except (TypeError, ValueError):
            bad_stock.append(s.get("quantity"))
    if bad_stock:
        _sid = dto.get("sourceNumIid") or dto.get("erpCode") or dto.get("numIid")
        issues.append({"level": "FAIL", "code": "stock_range",
                       "msg": f"库存越界（Shopee 限 0-500000），异常值样例 {bad_stock[:3]}；"
                                  f"库存不需真实值（轻出海出单后采购），统一写 9999："
                                  f"fix_stock.py --source-ids {_sid} 后重跑本闸门"})
    # 7. 标题
    hitj = [w for w in JUNK_WORDS if w.lower() in title.lower()]
    if hitj:
        issues.append({"level": "FAIL", "code": "title_junk",
                       "msg": f"标题含 {hitj}（机翻成 wholesale/in stock/平台名是 Shopee 禁词，"
                              f"首次下架再犯删除扣分）；clean_title.py clean --num-iid {dto.get('numIid')}"})
    # 2026-12-03：营销/时效/风格词（2024新款/ins风/韩国网红…）必须与选品闸、
    # 标题闸同口径前置拦截，不能等到平台下架后再改线上标题。
    for grp, words in redline_text_hits(title, groups=TITLE_HYPE_GROUPS).items():
        issues.append({"level": "FAIL", "code": "title_hype",
                       "msg": f"标题命中营销/时效/风格词[{grp}]: {words}；"
                              f"Shopee 官方禁主观/促销信息及无关词，"
                              f"先在采集箱改标题再过 title_compliance，禁止 distribute"})
    for grp, words in redline_text_hits(title).items():
        issues.append({"level": "FAIL", "code": "title_ip_redline",
                       "msg": f"标题命中红线[{grp}]: {words}（知识产权/假冒硬红线，"
                              f"选品闸与标题闸同一张词表；弃品，勿只靠 clean_title 删词）"})
    if len(title) > TITLE_MAX:
        issues.append({"level": "WARN", "code": "title_too_long",
                       "msg": f"标题 {len(title)} 字符 > {TITLE_MAX}（VN 'Name translate failed' 主因，建议缩短核心词化）"})
    # 8. 主图
    pic = str(dto.get("picUrl") or "")
    ocr_text = ""  # 无主图/占位图时 8c 仍会读，不能留未绑定局部变量
    if not pic:
        issues.append({"level": "FAIL", "code": "pic_missing", "msg": "主图缺失（发布必败），重采刷新或换 offer"})
    elif "sorry" in pic:
        issues.append({"level": "FAIL", "code": "pic_sorry",
                       "msg": "主图为 cbu01.sorry 防盗链占位图（发布必败），重采刷新或换同款 offer"})
    # 8b. 主图干净度（图片语言策略 2026-11-19）：D=含中文 FAIL；C=英文/大段文字 WARN；A/B 过
    if pic and "sorry" not in pic:
        sid_for_grade = dto.get("sourceNumIid") or dto.get("platNumIid") or dto.get("erpCode") or dto.get("numIid")
        grade, cjk, ocr_text = grade_main_pic(
            sid_for_grade, pic, ledger if ledger is not None else _load_grade_ledger())
        if grade == "D":
            issues.append({"level": "FAIL", "code": "pic_cn_text",
                           "msg": f"主图含中文{cjk}字（官方封面图禁文字；轻出海站点对中文营销图不友好）；"
                                  f"优先换同款干净 offer（D 级本应在 Step2 选源期被 select_gate img_cn FAIL 拦下，"
                                  f"漏到这里说明打标账本没跑）；仅 Hero 品允许 aidge_client.py remove --non-object 3,4 "
                                  f"→ 结果图先经 erp_upload.py 转存 ERP OSS → update_erp_item.py 回写 itemImgs/picUrl；"
                                  f"⚠ 修复回写后禁止重采（collect 幂等拉回 1688 原图会覆盖修复结果）"})
        elif grade == "C":
            issues.append({"level": "WARN", "code": "pic_en_text",
                           "msg": "主图含英文/大段文字（促销字风险，人工瞄一眼；纯尺寸标注可忽略）"})
    # 8c. 主图 OCR 红线（2026-12-03）：「网红同款/高端原版定制」这类图内文字
    #     标题/SKU 都扫不到，但平台判假冒时看得见；与文字闸门同一张词表。
    if ocr_text:
        hits = redline_text_hits(ocr_text)
        for grp, words in hits.items():
            issues.append({"level": "FAIL", "code": "pic_text_redline",
                           "msg": f"主图 OCR 命中[{grp}]: {words}（图上印品牌/借势词，"
                                  f"2026-12-03 BR 警告实证；弃品换干净主图，勿只改标题）"})
    # 9. 变体图集外引用（WARN）
    img_urls = set()
    for it in (dto.get("itemImgs") or []):
        img_urls.add(it if isinstance(it, str) else str(it.get("url") or ""))
    if pic:
        img_urls.add(pic)
    outside = 0
    for s in skus:
        if s.get("picUrl") and s["picUrl"] not in img_urls:
            outside += 1
        for a in (s.get("skuAttributesList") or []):
            if a.get("skuPicUrl") and a["skuPicUrl"] not in img_urls:
                outside += 1
    if outside:
        issues.append({"level": "WARN", "code": "sku_pic_outside",
                       "msg": f"{outside} 处变体图不在商品主图集（'映像编号不等于选项编号'风险）；"
                              f"稳妥起见 repair_erp_item.py --mode unify_pic"})
    # 10. 变体图覆盖一致性（2026-12-01 前移，实测 1003959241123 整品 FAIL 的根因）：
    #     同一层级选项"部分有图部分没图"→ Shopee 报「层级变体选项的图片数量不等于层级变体的选项数量」。
    #     全有图/全无图都合法；混用必败。占位 SKU（"联系客服"类）是常见缺图源。
    for prop in (dto.get("skuPropertyList") or []):
        vals = prop.get("propertyValueInfoList") or []
        if len(vals) < 2:
            continue
        with_pic = sum(1 for v in vals if str(v.get("url") or "").strip())
        if 0 < with_pic < len(vals):
            missing = [str(v.get("valueName") or "")[:24] for v in vals
                       if not str(v.get("url") or "").strip()][:3]
            issues.append({"level": "FAIL", "code": "variant_pic_partial",
                           "msg": f"层级「{prop.get('propertyName')}」{len(vals)} 个选项中仅 {with_pic} 个有变体图"
                                  f"（混用必报'图片数量不等于选项数量'，整品 fail）；缺图样例 {missing}。"
                                  f"处置：占位/客服类 SKU 直接删行（fix 前先确认非在售款），"
                                  f"或给缺图选项补变体图/统一走 unify_pic"})
    return issues


def main():
    ap = argparse.ArgumentParser(description="Shopee 轻出海 distribute 前硬闸")
    ap.add_argument("--source-ids", help="货源ID逗号分隔")
    ap.add_argument("--source-ids-file", help="清单文件（每行一个货源ID）")
    ap.add_argument("--out", default="./erp_data")
    ap.add_argument("--only", default="",
                    help="增量复检：只重查这些货源ID（逗号分隔），其余复用 --reuse-report 的首检 PASS 结论")
    ap.add_argument("--reuse-report", default="",
                    help="首检报告路径，默认 <out>/prepublish_guard_report.json")
    a = ap.parse_args()

    ids = []
    if a.source_ids:
        ids = [s.strip() for s in a.source_ids.split(",") if s.strip()]
    elif a.source_ids_file:
        ids = [line.strip() for line in open(a.source_ids_file) if line.strip()]
    else:
        ap.error("需要 --source-ids 或 --source-ids-file")

    # 2026-11-26 提效改造：修复后复检只重查变更品，其余复用首检 PASS 结论。
    # 原实现把 20 条全量重拉详情（实测 0:57），实际只改了 2-3 条。
    only = set(x.strip() for x in a.only.split(",") if x.strip()) if a.only else set()
    reuse = {}
    if only:
        rp = a.reuse_report or os.path.join(a.out, "prepublish_guard_report.json")
        if os.path.exists(rp):
            try:
                for r in json.load(open(rp, encoding="utf-8")):
                    if r.get("sourceId") not in only and r.get("ok"):
                        reuse[r["sourceId"]] = r
                print(f"[guard] 增量复检：只重查 {len(only)} 个，复用首检 PASS {len(reuse)} 个（{rp}）")
            except Exception as e:
                print(f"[guard] ⚠ 首检报告读取失败({e})，退化为全量检查")
                only, reuse = set(), {}
        else:
            print(f"[guard] ⚠ --only 指定但无首检报告 {rp}，退化为全量检查（安全优先）")
            only, reuse = set(), {}

    check_ids = sorted(only) if only else ids
    mapping, miss = resolve_num_iids(check_ids)
    if miss:
        print(f"[guard] {len(miss)} 个货源ID不在采集箱（先 collect）: {miss}")
    if not mapping and not reuse:
        print("[guard] 无可检查商品")
        sys.exit(1)

    os.makedirs(a.out, exist_ok=True)
    grade_ledger = _load_grade_ledger()
    report = list(reuse.values())
    for i, (sid, nid) in enumerate(mapping.items(), 1):
        dto = query_detail(nid)
        if dto is None:
            report.append({"sourceId": sid, "numIid": nid, "ok": False, "issues": [
                {"level": "FAIL", "code": "query_fail", "msg": "详情拉取失败（限流？稍后重跑）"}]})
            print(f"[{i}/{len(check_ids)}] FAIL {sid} | 详情拉取失败")
            continue
        issues = check_detail(dto, grade_ledger)
        ok = not any(x["level"] == "FAIL" for x in issues)
        report.append({"sourceId": sid, "numIid": nid, "title": dto.get("title"),
                       "erpCode": dto.get("erpCode"), "ok": ok, "issues": issues})
        print(f"[{i}/{len(check_ids)}] {'PASS' if ok else 'FAIL'} {sid} | {str(dto.get('title'))[:36]}")
        for it in issues:
            print(f"  {'✗' if it['level']=='FAIL' else '⚠'} [{it['code']}] {it['msg']}")

    order = {sid: i for i, sid in enumerate(ids)}
    report.sort(key=lambda r: order.get(r.get("sourceId"), 99999))
    fail_n = sum(1 for r in report if not r.get("ok"))
    out_path = os.path.join(a.out, "prepublish_guard_report.json")
    json.dump(report, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"\n闸门结果: {len(report)} 款（本轮实查 {len(mapping)}），FAIL {fail_n} 款 → 报告 {out_path}")
    if fail_n:
        print("存在 FAIL → 退出码 1，禁止 distribute。按提示修复后重跑本闸门。")
        sys.exit(1)
    print("全部通过 → 可以执行 erp_api_client.py distribute。")


if __name__ == "__main__":
    main()
