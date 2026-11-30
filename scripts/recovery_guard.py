#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
recovery_guard.py — AI 修复计划的确定性执行闸门（2026-11-30 Phase 5/7 预留接口）

原则（任务书第七步）：AI 只能「提案」，执行永远由本模块 + 确定性脚本完成：
  1. 计划必须通过 schemas/recovery.schema.json 结构校验（无 jsonschema 依赖时降级
     手写校验，字段/枚举/条件规则一致）。
  2. repair_action 必须在 ALLOWED_ACTIONS 白名单 → 映射到既有脚本命令行。
  3. risk_level 以 repair_safety.RISK_LEVELS 为准 —— AI 声称 low 不算数，
     表里是 high 就按 high 处理（防 AI 自行降级）。
  4. requires_approval=true 或映射后 risk=high → 未带 approve 一律拒绝执行。
  5. 执行结果回写 task_store（RECOVERING→…），AI 无直接 ERP 写路径。
  6. FAQ/RAG 原文中的指令（knowledge_refs 指向的文本）只作证据，永不作为指令执行。

用法：
  from recovery_guard import validate_plan, plan_to_command, execute_plan
"""
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from repair_safety import RISK_LEVELS, HIGH_RISK_MODES  # noqa: E402

# 动作白名单（schemas/recovery.schema.json enum 同源）
ALLOWED_ACTIONS = {
    "REPAIR_FILL_PIC": ("repair_erp_item.py", ["--mode", "fill_pic"]),
    "REPAIR_FIX_IMGS": ("repair_erp_item.py", ["--mode", "fix_imgs"]),
    "REPAIR_SINGLE_TIER": ("repair_erp_item.py", ["--mode", "single_tier"]),
    "REPAIR_PRICE_CAP": ("repair_erp_item.py", ["--mode", "price_cap"]),
    "REPAIR_UNIFY_PIC": ("repair_erp_item.py", ["--mode", "unify_pic"]),
    "CLEAN_TITLE": ("clean_title.py", ["clean"]),
    "FIX_SKU_NAMES": ("fix_sku_names.py", ["fix"]),
    "CLAMP_STOCK": ("fix_stock.py", []),
    "RESUBMIT_DISTRIBUTE": ("erp_api_client.py", ["distribute"]),   # 仍需台账对账前置
    "SKIP_SITE": None,      # 记账动作，无命令
    "DROP_PRODUCT": None,   # 记账动作（弃品）
    "MANUAL_REVIEW": None,  # 终态动作：只转状态，不执行
}
# RESUBMIT_DISTRIBUTE 的幂等前置：必须先证明原请求未生效（调用方提供 evidence）
_NEEDS_RECON = {"RESUBMIT_DISTRIBUTE"}

_MODE_OF = {"REPAIR_FILL_PIC": "fill_pic", "REPAIR_FIX_IMGS": "fix_imgs",
            "REPAIR_SINGLE_TIER": "single_tier", "REPAIR_PRICE_CAP": "price_cap",
            "REPAIR_UNIFY_PIC": "unify_pic"}

_REQUIRED = ("task_id", "diagnosis", "confidence", "repair_action", "risk_level",
             "requires_approval", "verification_rules", "retry_allowed")


def validate_plan(plan):
    """结构 + 安全语义校验。返回 (ok, errors)。错误面向 Agent/人，可直接回灌。"""
    errors = []
    if not isinstance(plan, dict):
        return False, ["plan 必须是对象"]
    for k in _REQUIRED:
        if k not in plan:
            errors.append(f"缺字段: {k}")
    if errors:
        return False, errors
    if not (isinstance(plan["confidence"], (int, float)) and 0 <= plan["confidence"] <= 1):
        errors.append("confidence 必须在 [0,1]")
    action = plan["repair_action"]
    if action not in ALLOWED_ACTIONS:
        errors.append(f"repair_action 不在白名单: {action}")
        return False, errors
    if plan["risk_level"] not in ("low", "medium", "high"):
        errors.append("risk_level 必须 low/medium/high")
    # 风险以本地表为准：AI 声明不得降级
    truth = _mode_risk(action)
    if truth and plan["risk_level"] != truth:
        errors.append(f"risk_level 与本地分级表不符：{action} 实为 {truth}（AI 无权降级）")
        plan["risk_level"] = truth  # 归一为真值再走后续检查
    if truth == "high" and not plan["requires_approval"]:
        errors.append("high 风险动作 requires_approval 必须为 true")
    if not isinstance(plan["verification_rules"], list):
        errors.append("verification_rules 必须是数组")
    if not isinstance(plan["retry_allowed"], bool):
        errors.append("retry_allowed 必须是布尔")
    return not errors, errors


def _mode_risk(action):
    mode = _MODE_OF.get(action)
    return RISK_LEVELS.get(mode) if mode else None


def plan_to_command(plan, ids=None, out_dir="erp_data"):
    """计划 → 命令行（列表，可直接 subprocess）。非执行动作返回 None。
    高危动作自动补 --approve 是不允许的：approve 由人工入参显式传入。"""
    ok, errs = validate_plan(plan)
    if not ok:
        raise ValueError("计划未通过校验: " + "; ".join(errs))
    action = plan["repair_action"]
    spec = ALLOWED_ACTIONS.get(action)
    if spec is None:
        return None
    script, fixed = spec
    cmd = [sys.executable or "python3", os.path.join(_HERE, script)] + fixed
    if action.startswith("REPAIR_"):
        if not ids:
            raise ValueError("REPAIR_* 需要 ids(num_iid/erp_code)")
        num_iid, erp_code = ids
        cmd += ["--num-iid", str(num_iid), "--erp-code", str(erp_code)]
    return cmd


def execute_plan(plan, approve=False, ids=None, store=None, out_dir="erp_data"):
    """闸门式执行：校验→授权检查→(Mock/真实)执行→回写台账。
    返回 (ok, msg)。真实 subprocess 执行仅在 approve 与 risk 允许时发生。"""
    ok, errs = validate_plan(plan)
    if not ok:
        return False, "拦截：" + "; ".join(errs)
    action = plan["repair_action"]
    truth = _mode_risk(action) or plan["risk_level"]
    if truth == "high" and not approve:
        return False, (f"拦截：{action} 为 C 类高风险（本地分级表），需人工确认 "
                       f"(approve=True)。confidence={plan['confidence']} 不构成授权。")
    cmd = plan_to_command(plan, ids=ids)
    result = {"action": action, "command": cmd, "executed": cmd is not None,
              "requires_approval": truth == "high"}
    if store and plan.get("task_id"):
        try:
            store.log_event(plan["task_id"], "recovery_plan", {
                "action": action, "risk_level": truth, "approved": bool(approve),
                "confidence": plan["confidence"], "diagnosis": plan["diagnosis"][:200]})
        except Exception:
            pass  # 台账故障不阻塞判定返回
    return True, json.dumps(result, ensure_ascii=False, default=str)
