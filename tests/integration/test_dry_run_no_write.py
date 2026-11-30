#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""集成回归：repair dry-run 绝不产生写请求（验收标准「Dry-run 不产生真实写请求」）。
monkeypatch 掉模块级 post/query_detail，记录所有调用路径。"""
import json
import os

import pytest

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "tests", "fixtures", "sample_product.json")


@pytest.fixture
def spy(monkeypatch):
    import repair_erp_item as R
    calls = []

    def fake_post(path, body):
        calls.append(path)
        return 200, {"success": True}

    dto = json.load(open(FIXTURE, encoding="utf-8"))
    monkeypatch.setattr(R, "post", fake_post)
    monkeypatch.setattr(R, "query_detail", lambda nid: dto)
    return R, calls, dto


@pytest.mark.parametrize("mode,approve", [
    ("fill_pic", False), ("fix_imgs", False), ("single_tier", True),
    ("price_cap", True), ("unify_pic", True), ("single_tier", False)])
def test_dry_run_no_write(spy, mode, approve, tmp_path):
    R, calls, _dto = spy
    ok, msg, report = R.repair("123", "E1", mode, dry_run=True, approve=approve,
                               out_dir=str(tmp_path))
    assert not any("update" in c or "publish" in c or "collect" in c for c in calls), \
        f"dry-run 出现写调用: {calls}"
    if mode in ("single_tier", "price_cap", "unify_pic") and not approve:
        # 高风险即使 dry-run 也走闸门提示——但本实现允许 dry-run 只读预览
        assert "DRY-RUN" in msg or "拦截" in msg


def test_dry_run_writes_snapshot_and_diff(spy, tmp_path):
    R, _calls, _dto = spy
    ok, msg, report = R.repair("123", "E1", "single_tier", dry_run=True, approve=True,
                               out_dir=str(tmp_path))
    assert ok
    assert report["snapshot"] and os.path.exists(report["snapshot"])
    assert report["diff"] and os.path.exists(report["diff"])
    assert report["submitted"] is False
    diff = json.load(open(report["diff"], encoding="utf-8"))
    assert diff["dry_run"] is True and diff["risk_level"] == "high"
    assert diff["requires_approval"] is True
    snap = json.load(open(report["snapshot"], encoding="utf-8"))
    assert snap["original_dto"]["numIid"] == "1575508551069364224"  # 原始数据未损


def test_apply_writes_once_with_validation(spy, monkeypatch, tmp_path):
    R, calls, dto = spy
    # 提交后回读返回修复后的 DTO（模拟成功）
    state = {"after_submit": False}

    def fake_post(path, body):
        calls.append(path)
        if "update" in path:
            state["after_submit"] = True
        return 200, {"success": True}

    def fake_query(nid):
        import copy
        d = copy.deepcopy(dto)
        if state["after_submit"]:
            for s in d["skus"]:  # 模拟 single_tier 已生效
                s["skuAttributesList"] = [a for a in s["skuAttributesList"]
                                          if str(a.get("pid")) == "1236"]
        return d

    monkeypatch.setattr(R, "post", fake_post)
    monkeypatch.setattr(R, "query_detail", fake_query)
    monkeypatch.setattr(R.time, "sleep", lambda x: None)
    ok, msg, report = R.repair("123", "E1", "single_tier", dry_run=False, approve=True,
                               out_dir=str(tmp_path))
    assert ok, msg
    assert sum(1 for c in calls if "update" in c) == 1
    v = report["validation"]
    assert v["passed"], v["errors"]
