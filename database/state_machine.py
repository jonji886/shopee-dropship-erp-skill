#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
state_machine.py — 铺货任务状态机（2026-11-30 企业级改造 Phase 3）

状态口径对齐 SKILL.md「状态口径（不可混算）」与任务书第五步：

  PENDING          已入台账待采集/待提交
  SUBMITTING       distribute/collect 请求已发出，响应未确认（含超时未知态入口）
  SUBMITTED        接口已接受，但尚未在 logs 见到新 taskId（≠成功，防 success≠建任务）
  PROCESSING       logs 出现任务，中间态（发布中/审核中，不计成功）
  PUBLISHED        终态成功——**必须有站点级依据**（verify_publish 全站/有效成功）
  PARTIAL_FAILED   部分站点失败（必须记录失败站点列表，写入 listing_tasks.last_error 与事件）
  FAILED           终态失败（整品失败或全站点失败，必须带归因）
  RECOVERY_PENDING 写请求超时/状态未知，等待对账（禁止盲目重提）
  RECOVERING       正在走恢复链（查 logs→修复→重发）
  RECOVERED        恢复成功——必须经修复后验证 PASS + 终态确认
  MANUAL_REVIEW    人工审核位（未知错误默认落此，必须留原因）

硬规则：
  - 只允许下表声明的转换；违规抛 TransitionError。
  - PUBLISHED/RECOVERED 的进入需 by="verify" 证据参数（代码层强制传参）。
  - MANUAL_REVIEW 必须带 reason。
  - 终态（PUBLISHED/FAILED）不允许回跳（重开走新 task_id，与 republish-fresh 语义一致）。
"""


class TransitionError(RuntimeError):
    pass


PENDING = "PENDING"
SUBMITTING = "SUBMITTING"
SUBMITTED = "SUBMITTED"
PROCESSING = "PROCESSING"
PUBLISHED = "PUBLISHED"
PARTIAL_FAILED = "PARTIAL_FAILED"
FAILED = "FAILED"
RECOVERY_PENDING = "RECOVERY_PENDING"
RECOVERING = "RECOVERING"
RECOVERED = "RECOVERED"
MANUAL_REVIEW = "MANUAL_REVIEW"

ALL_STATES = {PENDING, SUBMITTING, SUBMITTED, PROCESSING, PUBLISHED, PARTIAL_FAILED,
              FAILED, RECOVERY_PENDING, RECOVERING, RECOVERED, MANUAL_REVIEW}
TERMINAL = {PUBLISHED, FAILED, RECOVERED}

# from -> {to, ...}
TRANSITIONS = {
    PENDING: {SUBMITTING, MANUAL_REVIEW},
    SUBMITTING: {SUBMITTED, RECOVERY_PENDING, FAILED, MANUAL_REVIEW},
    SUBMITTED: {PROCESSING, RECOVERY_PENDING, FAILED, MANUAL_REVIEW},
    PROCESSING: {PUBLISHED, PARTIAL_FAILED, FAILED, RECOVERY_PENDING, MANUAL_REVIEW},
    PARTIAL_FAILED: {SUBMITTING, RECOVERING, MANUAL_REVIEW},   # 补站重提 / 进恢复
    RECOVERY_PENDING: {RECOVERING, MANUAL_REVIEW},             # 对账后二选一
    RECOVERING: {RECOVERED, FAILED, MANUAL_REVIEW},
    MANUAL_REVIEW: {RECOVERING, FAILED, SUBMITTING},           # 人工放行重提/判定失败/进恢复
    # 终态无出边：重开用新任务
    PUBLISHED: set(),
    FAILED: set(),
    RECOVERED: set(),
}

# 进入需要证据参数的状态
_NEEDS_EVIDENCE = {PUBLISHED, RECOVERED}


def can_transition(src, dst):
    return dst in TRANSITIONS.get(src, set())


def validate_transition(src, dst, reason=None, evidence=None):
    """校验状态转换。违规抛 TransitionError。
    evidence: PUBLISHED/RECOVERED 必须提供（如 verify_publish 的 acceptance 摘要 dict/str）。"""
    if src not in ALL_STATES or dst not in ALL_STATES:
        raise TransitionError(f"未知状态: {src} -> {dst}")
    if not can_transition(src, dst):
        raise TransitionError(f"非法转换: {src} -> {dst}（允许: {sorted(TRANSITIONS[src]) or '终态，不可出'}）")
    if dst in _NEEDS_EVIDENCE and not evidence:
        raise TransitionError(f"进入 {dst} 必须有终态依据 evidence（PUBLISHED=站点级验收；RECOVERED=修复后验证+终态确认）")
    if dst == MANUAL_REVIEW and not reason:
        raise TransitionError("进入 MANUAL_REVIEW 必须写明原因")
    return True
