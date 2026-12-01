# -*- coding: utf-8 -*-
"""失败归因分类器的行为测试。

用真实失败原文（来自 erp_data 实测与 references 归因库）锁定判定结果。
这些断言的价值：任何一次改规则/改匹配逻辑，只要动了这 7 条的结论，立刻红灯。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from classify_failure import FALLBACK_ID, classify  # noqa: E402

# (原文, 期望类别, 期望动作) —— 全部为真实出现过的失败文本
REAL_CASES = [
    ("发布失败：名称翻译失败", "TRANSLATE_TITLE", "SHORTEN_TITLE"),
    ("发布失败：选项名称翻译失败", "TRANSLATE_SKU", "RENAME_SKU"),
    ("“注册ID”属性为必填项，请检查并更新。", "ATTR_REQUIRED", "FILL_ATTR_OR_DISCARD"),
    ("规格选项名称重复。请使用唯一名称。", "SKU_STRUCT", "REPAIR_SKU_STRUCT"),
    ("目标平台店铺商品编码已存在", "ERPCODE_DUP", "ROTATE_ERPCODE"),
    ("库存须 0-500000 范围", "STOCK_RANGE", "RESET_STOCK_SOURCE"),
    ("规格之间价格比例不能大于7倍", "PRICE_GAP", "DISCARD_OFFER"),
]


@pytest.mark.parametrize("raw,expect_cat,expect_action", REAL_CASES)
def test_real_failure_texts(raw, expect_cat, expect_action):
    v = classify(raw)
    assert v["category"] == expect_cat
    assert v["action"] == expect_action


def test_sku_translate_not_swallowed_by_title():
    """最容易错的一条：含『名称翻译失败』子串，但结论必须相反。"""
    assert classify("发布失败：选项名称翻译失败")["category"] == "TRANSLATE_SKU"
    assert classify("发布失败：名称翻译失败")["category"] == "TRANSLATE_TITLE"


def test_image_word_does_not_steal_variant_rule():
    """文本含『图片』，但根因是变体图数量不一致，属于结构问题不是图片问题。"""
    raw = ("层级变体选项的图片数量不等于层级变体选项的数量，"
           "全局层级选项的图片数量不等于第一层级选项的数量")
    assert classify(raw)["category"] == "SKU_STRUCT"


@pytest.mark.parametrize("raw", [None, "", "   ", "\n\n"])
def test_empty_falls_back_without_raising(raw):
    v = classify(raw)
    assert v["category"] == FALLBACK_ID
    assert v["needs_human"], "兜底类必须带人工处置说明，否则等于没有处置"


def test_unseen_text_goes_to_fallback():
    v = classify("全新的、规则里没有的错误描述")
    assert v["category"] == FALLBACK_ID
    assert not v["matched_fingerprint"]


def test_whitespace_noise_tolerated():
    """真实日志里数字两侧会带空格，不归一化就会漏判。"""
    assert classify("库存须 0 - 500000 范围")["category"] == "STOCK_RANGE"


def test_casefold_and_prefix_noise():
    assert classify("[BR] 目标平台店铺商品编码已存在\nrequest_id=abc")["category"] == "ERPCODE_DUP"


def test_verdict_carries_actionable_fields():
    v = classify("目标平台店铺商品编码已存在")
    assert v["action_kind"] in ("write", "config", "manual", "none")
    assert v["risk"] in ("A", "B", "C")
    assert v["playbook"], "每条判定都要带处置步骤"
