#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""修复逻辑与验证单测（Phase 2）：正常修复/图片不可达/SKU属性缺失/SKU数量变化/
价格映射异常/高风险拦截。基于真实 DTO 结构合成样本（tests/fixtures/sample_product.json）。"""
import copy
import json
import os

import pytest
from repair_safety import (RISK_LEVELS, repair_plan, validate_repair, risk_gate,
                           make_snapshot, ALLOWED_FIELDS)

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "tests", "fixtures", "sample_product.json")


@pytest.fixture
def dto():
    return json.load(open(FIXTURE, encoding="utf-8"))


# ------------------------------------------------ 风险分级
def test_risk_levels_locked():
    assert RISK_LEVELS["fill_pic"] == "low"
    assert RISK_LEVELS["fix_imgs"] == "medium"
    assert RISK_LEVELS["single_tier"] == RISK_LEVELS["price_cap"] == RISK_LEVELS["unify_pic"] == "high"


def test_high_risk_blocked_without_approval():
    for mode in ("single_tier", "price_cap", "unify_pic"):
        ok, msg = risk_gate(mode, approved=False)
        assert ok is False and "人工" in msg
        ok2, _ = risk_gate(mode, approved=True)
        assert ok2 is True


def test_low_risk_passes():
    assert risk_gate("fill_pic", approved=False)[0] is True
    assert risk_gate("fix_imgs", approved=False)[0] is True


# ------------------------------------------------ fill_pic（A类）
def test_fill_pic_fills_missing_only(dto):
    before = copy.deepcopy(dto)
    new, changes, _ = repair_plan("fill_pic", dto)
    # 第3个SKU的 vid=1003 属性 skuPicUrl 为空 → 应补主图
    target = new["skus"][2]["skuAttributesList"][0]
    assert target["skuPicUrl"] == "https://img.example.com/main1.jpg"
    assert changes and changes[0]["field"].endswith("skuPicUrl")
    # 已有图不覆盖
    assert new["skus"][0]["skuAttributesList"][0]["skuPicUrl"] == "https://img.example.com/sku_black.jpg"
    v = validate_repair("fill_pic", before, new)
    assert v["passed"], v["errors"]


def test_fill_pic_no_mainpic_no_change(dto):
    dto["picUrl"] = ""
    dto["itemImgs"] = []
    for s in dto["skus"]:
        for a in s["skuAttributesList"]:
            a["skuPicUrl"] = ""
    new, changes, notes = repair_plan("fill_pic", dto)
    assert changes == []  # 无主图可用时不得凭空造图


# ------------------------------------------------ fix_imgs（B类）
def test_fix_imgs_drops_extreme_ratio(dto):
    def ratio_fn(url):
        return 0.3 if "main3" in url else 1.0  # main3 越界
    before = copy.deepcopy(dto)
    new, changes, _ = repair_plan("fix_imgs", dto, img_ratio_fn=ratio_fn)
    urls = [i["url"] if isinstance(i, dict) else i for i in new["itemImgs"]]
    assert not any("main3" in u for u in urls)
    assert len(new["itemImgs"]) == 4
    assert changes[0]["dropped"][0]["ratio"] == 0.3
    v = validate_repair("fix_imgs", before, new)
    assert v["passed"], v["errors"]  # 删1张后仍 ≥3


def test_fix_imgs_unreachable_not_dropped(dto):
    """探测失败(None)按放行——不得因网络问题误删图。"""
    before = copy.deepcopy(dto)
    new, changes, _ = repair_plan("fix_imgs", dto, img_ratio_fn=lambda u: None)
    assert changes == []
    assert new["itemImgs"] == before["itemImgs"]


def test_fix_imgs_refuses_overdelete(dto):
    """删到 <3 张会触发验证 FAIL（必要业务约束）。"""
    before = copy.deepcopy(dto)
    def ratio_fn(url):
        return 0.1 if any(k in url for k in ("main1", "main2", "main4")) else 1.0
    new, changes, _ = repair_plan("fix_imgs", dto, img_ratio_fn=ratio_fn)
    assert len(new["itemImgs"]) == 2
    v = validate_repair("fix_imgs", before, new)
    assert v["passed"] is False
    assert any(not c["passed"] and c["name"] == "images_present" for c in v["checks"])


# ------------------------------------------------ single_tier（C类）
def test_single_tier_collapses_and_cleans_props(dto):
    before = copy.deepcopy(dto)
    new, changes, _ = repair_plan("single_tier", dto)
    for s in new["skus"]:
        assert len(s["skuAttributesList"]) == 1
        assert str(s["skuAttributesList"][0]["pid"]) in ("1236",)  # 优先规格型号
    # skuPropertyList 只剩 pid=1236
    pids = {p["propertyId"] for p in new["skuPropertyList"]}
    assert pids == {"1236"}
    v = validate_repair("single_tier", before, new)
    assert v["passed"], v["errors"]


def test_single_tier_mapping_consistency(dto):
    """裁剪后 SKU 引用的 vid 必须仍在 skuPropertyList（否则验证 FAIL）。"""
    before = copy.deepcopy(dto)
    new, _c, _n = repair_plan("single_tier", dto)
    # 人为破坏：塞回一个孤立属性
    new["skus"][0]["skuAttributesList"].append({"pid": "9999", "vid": "8888"})
    v = validate_repair("single_tier", before, new)
    assert v["passed"] is False
    assert any(c["name"] == "sku_property_mapping" and not c["passed"] for c in v["checks"])


# ------------------------------------------------ price_cap（C类）
def test_price_cap_drops_extremes(dto):
    """3 SKU 价 6.15/6.8/9.9 → 9.9/6.15=1.61 ≤3 不删；造超阈样本验证删除。"""
    for s, p in zip(dto["skus"], ["6.15", "6.8", "99.0"]):
        s["price"] = p
    before = copy.deepcopy(dto)
    new, changes, _ = repair_plan("price_cap", dto)
    prices = [float(s["price"]) for s in new["skus"]]
    assert 99.0 not in prices
    assert changes and changes[0]["removed_skus"]
    v = validate_repair("price_cap", before, new)
    assert v["passed"], v["errors"]
    assert all(c["passed"] for c in v["checks"] if c["name"] in
               ("price_ratio", "sku_property_mapping", "price_cap_result"))


def test_price_cap_mapping_cleanup(dto):
    """删 SKU 后，其独占 valueId 必须从 skuPropertyList 清理。"""
    dto["skus"][2]["price"] = "99.0"
    dto["skus"][2]["skuAttributesList"] = [
        {"pid": "3216", "vid": "1003", "vName": "独有黑"}]  # 独占 vid
    dto["skuPropertyList"][0]["propertyValueInfoList"].append(
        {"valueId": "1003", "valueName": "独有黑", "url": ""})
    new, changes, _ = repair_plan("price_cap", dto)
    vids = {v["valueId"] for p in new["skuPropertyList"]
            for v in p["propertyValueInfoList"]}
    assert "1003" not in vids
    assert changes  # 确有删除


# ------------------------------------------------ unify_pic（C类）
def test_unify_pic_three_fields(dto):
    dto["skuPropertyList"][0]["propertyValueInfoList"][0]["url"] = "https://img.example.com/other.jpg"
    new, changes, _ = repair_plan("unify_pic", dto)
    main = "https://img.example.com/main1.jpg"
    for s in new["skus"]:
        assert s["picUrl"] == main
        for a in s["skuAttributesList"]:
            assert a["skuPicUrl"] == main
    for p in new["skuPropertyList"]:
        for v in p["propertyValueInfoList"]:
            assert v["url"] == main
    assert changes[0]["side_effect"]


# ------------------------------------------------ 快照
def test_snapshot_excludes_sensitive(dto):
    dto["itemLink"] = "https://erp.kuaidizs.cn/index.html#/product?secret=abc123"
    dto["operatorName"] = "13800000000"
    snap, digest = make_snapshot("123", "single_tier", dto)
    assert "itemLink" not in snap["original_dto"]
    assert "operatorName" not in snap["original_dto"]
    assert "abc123" not in json.dumps(snap)
    assert "13800000000" not in json.dumps(snap)
    assert snap["risk_level"] == "high"
    assert len(digest) == 16


# ------------------------------------------------ 通用验证
def test_validate_catches_zero_stock_string(dto):
    before = copy.deepcopy(dto)
    dto["skus"][0]["quantity"] = "999999999"  # 超 Shopee 上限 500000
    v = validate_repair("fill_pic", before, dto)
    assert v["passed"] is False
    assert any(c["name"] == "stock_range" and not c["passed"] for c in v["checks"])


def test_validate_empty_sku_list(dto):
    before = copy.deepcopy(dto)
    dto["skus"] = []
    v = validate_repair("unify_pic", before, dto)
    assert v["passed"] is False


def test_allowed_fields_closed_world():
    """AI/脚本不得扩大 ALLOWED_FIELDS——锁死当前集合，新增字段必改此表=需评审。"""
    assert set(ALLOWED_FIELDS) == {"title", "fill_pic", "fix_imgs",
                                   "single_tier", "price_cap", "unify_pic"}
