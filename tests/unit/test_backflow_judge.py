#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回流判定回归锁：缺数据绝不能被判成 kill（2026-12-03 事故）。"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from backflow import (  # noqa: E402
    V_KILL,
    V_NURTURE,
    V_PENDING,
    V_SCALE,
    V_UNKNOWN_KEEP,
    V_WATCH,
    judge_row,
)


def test_all_empty_never_kill():
    """事故复现：250 款全空曾被 judge 判成 250 kill。"""
    assert judge_row({}) == V_PENDING
    assert judge_row({"t20_orders": "", "t20_exposure": ""}) == V_PENDING
    assert judge_row({"t20_orders": None, "t20_exposure": None}) == V_PENDING


def test_zero_orders_without_exposure_is_unknown_keep():
    """明确零单但曝光不可得 → 保留，不 kill。"""
    assert judge_row({"t20_orders": "0"}) == V_UNKNOWN_KEEP
    assert judge_row({"t20_orders": 0, "t7_exposure": ""}) == V_UNKNOWN_KEEP


def test_zero_orders_with_exposure_evidence():
    row = {"t20_orders": "0", "t20_exposure": "0"}
    assert judge_row(row) == V_KILL
    row = {"t20_orders": "0", "t20_exposure": "150"}
    assert judge_row(row) == V_NURTURE
    row = {"t7_orders": "0", "t7_exposure": "20"}
    assert judge_row(row) == V_WATCH


def test_orders_win_over_exposure():
    assert judge_row({"t7_orders": "1", "t7_exposure": "0"}) == V_SCALE
    assert judge_row({"t20_orders": "2", "t20_exposure": ""}) == V_SCALE


def test_exposure_alone_never_decides():
    """曝光有值但订单空 → 不能培养/观察/ kill，只能是待回流。"""
    assert judge_row({"t7_exposure": "500"}) == V_PENDING
    assert judge_row({"t20_exposure": "0"}) == V_PENDING


def test_string_numbers_and_comma():
    assert judge_row({"t20_orders": "1,200"}) == V_PENDING  # 逗号不被 _num 接受→当缺数据，不猜
    assert judge_row({"t20_orders": "1.0"}) == V_SCALE


if __name__ == "__main__":
    pytest.main([__file__])
