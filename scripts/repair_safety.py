#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
repair_safety.py — 自动修复安全层（2026-11-30 企业级改造 Phase 2）

对应任务「自动修复安全加固」，解决 CODE_AUDIT.md R1/R7：
  1. 修复前快照：原始 DTO 落盘（剔除认证类字段），文件名含 item+时间，不覆盖历史。
  2. 风险分级：A 低（补缺）/ B 中（改字段，需 diff 留痕）/ C 高（删SKU/改层级/改映射，
     **默认禁止自动执行**，必须 --approve）。分级依据 = 逐 mode 源码实读结论（审计第 5 节）。
  3. 纯函数 repair_plan(mode, dto) → (new_dto, changes)：修复逻辑与写接口解耦，
     dry-run 只跑 plan，不触碰 updateErpItemByNumIid。
  4. 修复后验证 validate_repair(mode, before, after)：独立业务校验（SKU数/结构/映射/
     图片/价格范围），**API success ≠ 修复成功**；全部必要项 PASS 才允许进入发布。

红线：本模块不改 AI 权限边界——AI 不得扩大 ALLOWED_FIELDS；C 类未经 --approve
返回 approved=False 并给出人工确认指引。快照不含 token/cookie/itemLink(secret)。
"""
import copy
import hashlib
import json
import os
import re
import time

# ---- 模式风险分级（依据审计对实际实现的逐 mode 结论，不看函数名） ----
RISK_LEVELS = {
    "fill_pic": "low",       # 仅给缺 skuPicUrl 的属性补主图，不删不改结构
    "fix_imgs": "medium",    # 删除宽高比越界的图（itemImgs/descImageList）——删除性操作
    "title": "medium",       # 改标题字段
    "single_tier": "high",   # 删 SKU 属性层 + 裁剪 skuPropertyList —— 改变 SKU 结构
    "price_cap": "high",     # 删极端价格 SKU + 清理 valueId —— 删 SKU、改价格映射
    "unify_pic": "high",     # 三处图字段全部覆盖为主图 —— 损失变体区分度（文档自认高危）
}
HIGH_RISK_MODES = {m for m, lv in RISK_LEVELS.items() if lv == "high"}

# B 类允许修改的字段白名单（AI/脚本不得扩大；新增字段 = 修改本表 = 需评审）
ALLOWED_FIELDS = {
    "title": {"title"},
    "fill_pic": {"skus[*].skuAttributesList[*].skuPicUrl"},
    "fix_imgs": {"itemImgs", "descImageList"},
    "single_tier": {"skus[*].skuAttributesList", "skuPropertyList"},
    "price_cap": {"skus", "skuPropertyList"},
    "unify_pic": {"skus[*].picUrl", "skus[*].skuAttributesList[*].skuPicUrl",
                  "skuPropertyList[*].propertyValueInfoList[*].url"},
}

# 快照剔除字段：认证/含 secret 的链接
_SNAPSHOT_DROP = {"itemLink", "operatorName", "sourceSellerId", "sourceSellerNick"}

# ERP DTO 业务约束（来源：prepublish_guard/selection-rules 实测口径）
MAX_SKU_PRICE_RATIO = 3.0     # 官方全托管价差口径（≤3倍；>7倍必失败）
SKU_TIER_MAX = 2
IMAGE_MIN, IMAGE_MAX = 3, 100000


def snapshot_dir(out_dir):
    d = os.path.join(out_dir, "repair_snapshots")
    os.makedirs(d, exist_ok=True)
    return d


def make_snapshot(num_iid, mode, dto, reason=""):
    """修复前快照（内存对象）。不含认证/含 secret 字段。返回 (snap, digest)。"""
    clean = {k: v for k, v in dto.items() if k not in _SNAPSHOT_DROP}
    digest = hashlib.sha256(
        json.dumps(clean, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]
    src = (dto.get("itemSourceLinks") or [{}])[0] if dto.get("itemSourceLinks") else {}
    snap = {
        "num_iid": str(num_iid),
        "offer_id": dto.get("erpCode") or src.get("sourceNumIid", ""),
        "repair_mode": mode,
        "risk_level": RISK_LEVELS.get(mode, "medium"),
        "reason": reason,
        "snapshot_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dto_sha256_16": digest,
        "original_dto": clean,
    }
    return snap, digest


def save_snapshot(snap, out_dir):
    d = snapshot_dir(out_dir)
    name = "snapshot_%s_%s_%s.json" % (snap["num_iid"], snap["repair_mode"],
                                       time.strftime("%Y%m%d_%H%M%S"))
    path = os.path.join(d, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    return path


def _img_url(x):
    if isinstance(x, dict):
        return str(x.get("url") or "")
    return str(x or "")


def _price(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- 纯修复逻辑
def repair_plan(mode, dto, img_ratio_fn=None, keep_title=None, main_pic_fallback=None):
    """执行修复逻辑（纯函数，不写任何东西）。
    返回 (new_dto, changes, notes)。changes: [{field, before, after, reason}]。
    img_ratio_fn(url)->ratio|None 注入图片探测（dry-run 时可用账本缓存）。"""
    new = copy.deepcopy(dto)
    changes, notes = [], []
    skus = new.get("skus") or []
    imgs = new.get("itemImgs") or []
    main_pic = main_pic_fallback or ""
    if not main_pic:
        if new.get("picUrl"):
            main_pic = _img_url(new["picUrl"])
        elif imgs:
            main_pic = _img_url(imgs[0])

    if mode == "fill_pic":
        # A 类：仅补缺失 skuPicUrl，不动结构
        filled = 0
        for s in skus:
            for a in (s.get("skuAttributesList") or []):
                if not a.get("skuPicUrl") and main_pic:
                    a["skuPicUrl"] = main_pic
                    filled += 1
        if filled:
            changes.append({"field": "skus[*].skuAttributesList[*].skuPicUrl",
                            "before": f"{len(skus)} skus, 部分缺图", "after": f"补 {filled} 处",
                            "reason": "fill missing skuPicUrl with main image"})
        else:
            notes.append("无可补属性（已有图或无主图可用）")

    elif mode == "fix_imgs":
        # B 类：删宽高比越界图（探测失败= None 不拦截，与旧行为一致）
        ratio_fn = img_ratio_fn or (lambda u: None)
        for field in ("itemImgs", "descImageList"):
            lst = new.get(field) or []
            keep, dropped = [], []
            for it in lst:
                url = _img_url(it)
                ratio = ratio_fn(url) if url else None
                if ratio is not None and not (0.5 <= ratio <= 32):
                    dropped.append({"url": url[:120], "ratio": round(ratio, 2)})
                    continue
                keep.append(it)
            if dropped:
                new[field] = keep
                changes.append({"field": field, "before": len(lst),
                                "after": len(keep), "dropped": dropped,
                                "reason": "image aspect ratio outside 0.5-32"})
        if not changes:
            notes.append("无越界图（探测失败按放行处理）")

    elif mode == "single_tier":
        # C 类：属性层裁剪到 1 层（优先 pid=1236）+ 同步裁剪 skuPropertyList
        before_tiers = sorted({len(s.get("skuAttributesList") or []) for s in skus})
        for s in skus:
            attrs = s.get("skuAttributesList") or []
            if len(attrs) <= 1:
                continue
            keep = [a for a in attrs if str(a.get("pid")) == "1236"]
            if not keep:
                keep = [attrs[0]]
            s["skuAttributesList"] = keep
        kept_vids, kept_pids = set(), set()
        for s in skus:
            for a in (s.get("skuAttributesList") or []):
                if a.get("vid"):
                    kept_vids.add(str(a["vid"]))
                if a.get("pid"):
                    kept_pids.add(str(a["pid"]))
        new_spl = []
        for prop in (new.get("skuPropertyList") or []):
            vals = [v for v in (prop.get("propertyValueInfoList") or [])
                    if not v.get("valueId") or str(v["valueId"]) in kept_vids]
            if vals and (not prop.get("propertyId") or str(prop["propertyId"]) in kept_pids):
                prop["propertyValueInfoList"] = vals
                new_spl.append(prop)
        new["skuPropertyList"] = new_spl
        changes.append({"field": "skus[*].skuAttributesList + skuPropertyList",
                        "before": f"层数集合={before_tiers}, sku数={len(skus)}",
                        "after": f"层数=1, sku数={len(skus)}, 属性值={len(kept_vids)}",
                        "reason": "collapse to single tier (Shopee tier_variations limit)"})

    elif mode == "price_cap":
        # C 类：删极端价 SKU 压价差 ≤3 倍 + 同步清理 valueId
        removed_skus = []
        while True:
            ps = [_price(s.get("price")) for s in skus]
            vp = [p for p in ps if p is not None and p > 0]
            if len(vp) < 2 or max(vp) / min(vp) <= MAX_SKU_PRICE_RATIO:
                break
            mid = sum(vp) / len(vp)
            hi, lo = max(vp), min(vp)
            target = hi if (hi - mid) >= (mid - lo) else lo
            idx = next((i for i, s in enumerate(skus) if _price(s.get("price")) == target), None)
            if idx is None:
                break
            removed_skus.append({"skuId": skus[idx].get("skuId"), "price": target,
                                 "name": (skus[idx].get("skuName") or "")[:40]})
            del skus[idx]
        if removed_skus:
            kept_vids = set()
            for s in skus:
                for a in (s.get("skuAttributesList") or []):
                    if a.get("vid"):
                        kept_vids.add(str(a["vid"]))
            for prop in (new.get("skuPropertyList") or []):
                prop["propertyValueInfoList"] = [
                    v for v in (prop.get("propertyValueInfoList") or [])
                    if not v.get("valueId") or str(v["valueId"]) in kept_vids]
            new["skus"] = skus
            changes.append({"field": "skus + skuPropertyList",
                            "before": f"sku数={len(skus) + len(removed_skus)}",
                            "after": f"sku数={len(skus)}", "removed_skus": removed_skus,
                            "reason": f"price ratio > {MAX_SKU_PRICE_RATIO}"})

    elif mode == "unify_pic":
        # C 类：三处图字段统一主图（损失变体区分度）
        if not main_pic:
            notes.append("无主图可用，跳过")
        else:
            n = 0
            for s in skus:
                if s.get("picUrl") != main_pic:
                    s["picUrl"] = main_pic
                    n += 1
                for a in (s.get("skuAttributesList") or []):
                    if a.get("skuPicUrl") != main_pic:
                        a["skuPicUrl"] = main_pic
                        n += 1
            for prop in (new.get("skuPropertyList") or []):
                for v in (prop.get("propertyValueInfoList") or []):
                    if v.get("url") != main_pic:
                        v["url"] = main_pic
                        n += 1
            if n:
                changes.append({"field": "变体图三字段", "before": f"{n} 处非主图",
                                "after": "全部统一为主图",
                                "reason": "tier option image must come from itemImgs (avoid 映像编号 mismatch)",
                                "side_effect": "变体图区分度丢失"})

    else:
        raise ValueError(f"未知修复模式: {mode}")

    if keep_title and new.get("title") != keep_title:
        # 防标题回写旧值（沿用旧 --keep-title 语义，归入 diff）
        changes.append({"field": "title", "before": new.get("title", ""),
                        "after": keep_title, "reason": "keep-title pin"})
        new["title"] = keep_title
    return new, changes, notes


# ---------------------------------------------------------------- 修复后验证
def validate_repair(mode, before, after):
    """独立业务验证。返回 {passed, checks, errors}。
    全模式共同项：必填字段/SKU数不回退(除 price_cap 有账)/映射完整/价格范围/图集完整。"""
    checks, errors = [], []

    def chk(name, ok, detail=""):
        checks.append({"name": name, "passed": bool(ok), "detail": detail})
        if not ok:
            errors.append(f"{name}: {detail}")

    chk("required_fields", all(after.get(k) not in (None, "") for k in ("numIid", "title")),
        "numIid/title 必填")

    b_skus = before.get("skus") or []
    a_skus = after.get("skus") or []
    chk("sku_present", len(a_skus) > 0, f"SKU 数={len(a_skus)}")
    if mode != "price_cap":
        chk("sku_count_unchanged", len(a_skus) == len(b_skus),
            f"{len(b_skus)}→{len(a_skus)}（非 price_cap 模式不得删 SKU）")
    else:
        removed = len(b_skus) - len(a_skus)
        chk("sku_removed_within_budget", removed <= max(1, len(b_skus) // 3),
            f"删除 {removed}/{len(b_skus)}，超过 1/3 预算应人工复核")

    # SKU 属性完整性 + 映射
    bad_attr = [s.get("skuId") for s in a_skus if not (s.get("skuAttributesList") or [])]
    chk("sku_attrs_present", not bad_attr, f"空属性 SKU: {bad_attr[:5]}")
    if mode == "single_tier":
        over = [s.get("skuId") for s in a_skus if len(s.get("skuAttributesList") or []) > 1]
        chk("single_tier_enforced", not over, f"仍多层的 SKU: {over[:5]}")
    vids = set()
    for prop in (after.get("skuPropertyList") or []):
        for v in (prop.get("propertyValueInfoList") or []):
            if v.get("valueId"):
                vids.add(str(v["valueId"]))
    missing = []
    for s in a_skus:
        for a in (s.get("skuAttributesList") or []):
            if a.get("vid") and str(a["vid"]) not in vids:
                missing.append(str(a["vid"]))
    chk("sku_property_mapping", not missing,
        f"SKU 引用了 skuPropertyList 不存在的 valueId: {sorted(set(missing))[:5]}")

    # 价格
    ps = [_price(s.get("price")) for s in a_skus]
    vp = [p for p in ps if p is not None]
    chk("price_valid", all(p is not None and p > 0 for p in ps), "存在空/非正价格")
    if len(vp) >= 2:
        ratio = max(vp) / min(vp) if min(vp) > 0 else 999
        chk("price_ratio", ratio <= MAX_SKU_PRICE_RATIO + 0.001, f"价差 {ratio:.2f} 倍超限")
    if mode == "price_cap":
        ok = all(_price(s.get("price")) and _price(s.get("price")) > 0 for s in a_skus)
        chk("price_cap_result", ok and (len(vp) < 2 or max(vp) / min(vp) <= MAX_SKU_PRICE_RATIO),
            "压价差未达标")

    # 库存映射
    bad_qty = [s.get("skuId") for s in a_skus
               if not str(s.get("quantity", "")).isdigit() or not (0 <= int(s.get("quantity") or 0) <= 500000)]
    chk("stock_range", not bad_qty, f"库存非法的 SKU: {bad_qty[:5]}")

    # 图片
    a_imgs = [_img_url(x) for x in (after.get("itemImgs") or []) if _img_url(x)]
    chk("images_present", len(a_imgs) >= IMAGE_MIN, f"图集 {len(a_imgs)} 张 < {IMAGE_MIN}")
    bad_url = [u for u in a_imgs if not re.match(r"^https?://", u)]
    chk("image_url_scheme", not bad_url, f"非法图片 URL: {bad_url[:3]}")
    if mode == "fix_imgs":
        chk("fix_imgs_no_overdelete",
            len(a_imgs) >= IMAGE_MIN and len(after.get("descImageList") or []) > 0,
            "删图后图集/描述图不达标")
    if mode == "fill_pic":
        nopics = sum(1 for s in a_skus for a in (s.get("skuAttributesList") or [])
                     if not a.get("skuPicUrl"))
        chk("fill_pic_done", nopics == 0 or not main_of(after), f"仍有 {nopics} 属性缺图")
    if mode == "unify_pic":
        off = sum(1 for prop in (after.get("skuPropertyList") or [])
                  for v in (prop.get("propertyValueInfoList") or [])
                  if v.get("url") and v["url"] != (a_imgs[0] if a_imgs else v.get("url")))
        chk("unify_pic_done", off == 0, f"{off} 处选项图与主图不一致")

    # 结构完整性：层级 ≤2
    tiers = {len((after.get("skuPropertyList") or []))}
    chk("tier_limit", list(tiers)[0] <= SKU_TIER_MAX, f"属性层数 {list(tiers)[0]} > {SKU_TIER_MAX}")

    return {"passed": not errors, "checks": checks, "errors": errors}


def main_of(dto):
    p = dto.get("picUrl")
    return _img_url(p) if p else (_img_url((dto.get("itemImgs") or [None])[0]) if dto.get("itemImgs") else "")


def risk_gate(mode, approved):
    """C 类高风险修复必须人工 --approve。返回 (allowed, message)。"""
    level = RISK_LEVELS.get(mode, "medium")
    if level == "high" and not approved:
        return False, (f"风险等级={level}（{mode}）：该操作会删除 SKU/改变层级/抹掉变体映射，"
                       "默认禁止自动执行。人工确认影响面后加 --approve 执行；"
                       "AI 不得自行扩大 ALLOWED_FIELDS。")
    return True, f"风险等级={level}"
