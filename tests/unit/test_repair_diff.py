#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""repair_diff 单测：diff 结构契约（字段/风险/dry_run 标记/无敏感信息）。"""
import json
import os

import pytest
from repair_safety import make_snapshot, repair_plan, save_snapshot


@pytest.fixture
def dto():
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                     "tests", "fixtures", "sample_product.json")
    return json.load(open(p, encoding="utf-8"))


def test_diff_structure_contract(dto):
    new, changes, _ = repair_plan("single_tier", dto)
    assert len(changes) == 1
    c = changes[0]
    assert {"field", "before", "after", "reason"} <= set(c)
    assert c["field"].startswith("skus")


def test_diff_no_sensitive(dto):
    dto["operatorName"] = "13800000000"
    dto["itemLink"] = "https://erp.kuaidizs.cn/x?secret=abc"
    snap, _ = make_snapshot("1", "fix_imgs", dto)
    save_snapshot(snap, "/tmp/_diff_test")
    blob = json.dumps(snap, ensure_ascii=False)
    assert "13800000000" not in blob and "secret=abc" not in blob


def test_price_cap_diff_lists_removed_skus(dto):
    for s, p in zip(dto["skus"], ["1.0", "1.1", "99.0"]):
        s["price"] = p
    _new, changes, _ = repair_plan("price_cap", dto)
    assert changes[0]["removed_skus"]
    assert changes[0]["removed_skus"][0]["price"] == 99.0
