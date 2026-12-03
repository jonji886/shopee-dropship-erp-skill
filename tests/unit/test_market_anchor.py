# market_anchor 锚点实算单测（2026-12-03 橡皮图章 bug 回归）
import json
import math
import os

import market_anchor as ma

FIX = [
    {"price": "1.78", "sold": 10000, "currency": "RM (MYR)"},
    {"price": "2.99", "sold": 10000, "currency": "RM (MYR)"},
    {"price": "2.86", "sold": 10000, "currency": "RM (MYR)"},
    {"price": "3.52", "sold": 10000, "currency": "RM (MYR)"},
    {"price": "1.65", "sold": 10000, "currency": "RM (MYR)"},
    {"price": "999.00", "sold": 0, "currency": "RM (MYR)"},   # 离群高价应被低权重压制
    {"price": "35.00", "sold": 100, "currency": "₱ (PHP)"},   # 异站点，MY 过滤应剔除
    {"price": "0", "sold": 10, "currency": "RM (MYR)"},       # 无效价
]


def test_site_filter_and_anchor(monkeypatch):
    # 固定汇率保证断言确定性（fx 真值另由在线/回退测试覆盖）
    monkeypatch.setattr(ma, "get_fx", lambda cs, allow_network=True:
                        ({"MYR": 1.6, "PHP": 0.104}, "test"))
    res = ma.compute_anchor(FIX, site="MY")
    assert res["anchor_cny"] is not None
    # MY 有效 6 条（0 价剔除），PHP 条目按站点过滤剔除
    assert res["by_currency"][0]["currency"] == "MYR"
    assert res["by_currency"][0]["n"] == 6
    # 加权中位应落在主体价格 1.65-3.52×1.6 = 2.64-5.63 区间，
    # 而非被 999 离群带飞（旧锚点 25.67/18.0 正落在离群侧）
    assert 2.0 < res["anchor_cny"] < 6.5


def test_min_sold_filter(monkeypatch):
    monkeypatch.setattr(ma, "get_fx", lambda cs, allow_network=True:
                        ({"MYR": 1.6, "PHP": 0.104}, "test"))
    res = ma.compute_anchor(FIX, site="MY", min_sold=100)
    assert res["by_currency"][0]["n"] == 5  # sold=0 的 999 离群款剔除
    assert res["anchor_cny"] < 5.63


def test_no_products_returns_none(monkeypatch):
    monkeypatch.setattr(ma, "get_fx", lambda cs, allow_network=True: ({"MYR": 1.6}, "t"))
    res = ma.compute_anchor([], site="MY")
    assert res["anchor_cny"] is None
    assert "error" in res


def test_fx_fallback_table_has_all_sites():
    for iso in ("MYR", "PHP", "THB", "VND", "SGD", "IDR", "BRL"):
        assert iso in ma.FALLBACK_FX_CNY and ma.FALLBACK_FX_CNY[iso] > 0


def test_wmedian_basic():
    pairs = [(1.0, 1), (2.0, 1), (100.0, 1)]
    assert ma._wmedian(pairs) == 2.0
    # 权重悬殊：低价值 10 份 vs 高价值 1 份 → 中位仍在低值侧
    pairs2 = [(1.0, 10), (100.0, 1)]
    assert ma._wmedian(pairs2) == 1.0
    assert ma._wmedian([]) is None


def test_site_of_iso_mapping():
    assert ma.site_of({"currency": "RM (MYR)"}) == "MY"
    assert ma.site_of({"currency": "₱ (PHP)"}) == "PH"
    assert ma.site_of({"currency": ""}) == ""
