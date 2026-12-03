#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Failure Recovery Agent 接口闸门单测：Schema 校验、AI 降级拦截、审批强制、
未知错误→MANUAL_REVIEW、白名单动作映射。"""
import pytest
from recovery_guard import execute_plan, plan_to_command, validate_plan


def plan(**kw):
    base = {"task_id": "task_1", "diagnosis": "价差>3倍", "confidence": 0.9,
            "repair_action": "REPAIR_PRICE_CAP", "risk_level": "high",
            "requires_approval": True, "verification_rules": ["price_ratio"],
            "retry_allowed": False}
    base.update(kw)
    return base


def test_valid_plan_passes():
    ok, errs = validate_plan(plan())
    assert ok and errs == []


def test_missing_field_rejected():
    p = plan()
    del p["confidence"]
    ok, errs = validate_plan(p)
    assert not ok and "confidence" in errs[0]


def test_action_whitelist():
    ok, errs = validate_plan(plan(repair_action="CALL_ANY_ERP_API"))
    assert not ok and "白名单" in "".join(errs)


def test_ai_cannot_downgrade_risk():
    """AI 把 price_cap 谎报 low → 校验失败并归一为 high。"""
    p = plan(risk_level="low")
    ok, errs = validate_plan(p)
    assert not ok
    assert any("无权降级" in e for e in errs)


def test_high_risk_must_require_approval():
    ok, errs = validate_plan(plan(requires_approval=False))
    assert not ok and any("requires_approval" in e for e in errs)


def test_execute_blocked_without_approve():
    ok, msg = execute_plan(plan(), approve=False, ids=("1", "2"))
    assert not ok and "人工确认" in msg
    # confidence 高不等于授权
    ok, msg = execute_plan(plan(confidence=0.999), approve=False, ids=("1", "2"))
    assert not ok


def test_execute_allowed_with_approve_and_command_mapping():
    ok, payload = execute_plan(plan(), approve=True, ids=("999", "E1"))
    assert ok
    import json
    d = json.loads(payload)
    assert d["executed"] and "repair_erp_item.py" in " ".join(d["command"])
    assert "--mode" in d["command"] and "price_cap" in d["command"]
    assert "--approve" not in d["command"]  # 命令模板不自动带 approve（由人工入口控制）


def test_low_risk_no_approve_needed():
    ok, _ = execute_plan(plan(repair_action="REPAIR_FILL_PIC", risk_level="low",
                              requires_approval=False), approve=False, ids=("9", "E"))
    assert ok


def test_manual_review_terminal_action():
    ok, payload = execute_plan(plan(repair_action="MANUAL_REVIEW", risk_level="low",
                                    requires_approval=False, retry_allowed=False))
    assert ok
    import json
    assert json.loads(payload)["executed"] is False


def test_command_needs_ids_for_repair():
    with pytest.raises(ValueError):
        plan_to_command(plan(), ids=None)
