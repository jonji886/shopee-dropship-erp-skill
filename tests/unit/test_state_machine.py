#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""状态机单测：合法链/非法跳转/终态锁定/证据要求/MANUAL_REVIEW 原因要求。"""
import pytest
from state_machine import (ALL_STATES, TRANSITIONS, TERMINAL, TransitionError,
                           can_transition, validate_transition)


def test_every_state_defined_and_terminal_has_no_exit():
    for s in ALL_STATES:
        assert s in TRANSITIONS
    for t in TERMINAL:
        assert TRANSITIONS[t] == set()


def test_legal_full_chain():
    chain = ["PENDING", "SUBMITTING", "SUBMITTED", "PROCESSING"]
    for src, dst in zip(chain, chain[1:]):
        assert can_transition(src, dst)
    assert can_transition("PROCESSING", "PUBLISHED")


def test_pending_to_published_blocked():
    with pytest.raises(TransitionError):
        validate_transition("PENDING", "PUBLISHED", evidence="x")


def test_published_requires_evidence():
    with pytest.raises(TransitionError):
        validate_transition("PROCESSING", "PUBLISHED", evidence=None)
    assert validate_transition("PROCESSING", "PUBLISHED", evidence={"ok": 1})


def test_recovered_requires_evidence():
    with pytest.raises(TransitionError):
        validate_transition("RECOVERING", "RECOVERED")
    assert validate_transition("RECOVERING", "RECOVERED", evidence="verified")


def test_manual_review_requires_reason():
    with pytest.raises(TransitionError):
        validate_transition("PROCESSING", "MANUAL_REVIEW", reason=None)
    assert validate_transition("PROCESSING", "MANUAL_REVIEW", reason="未知错误码")


def test_terminal_no_go_back():
    with pytest.raises(TransitionError):
        validate_transition("PUBLISHED", "SUBMITTING")
    with pytest.raises(TransitionError):
        validate_transition("FAILED", "MANUAL_REVIEW")


def test_unknown_state_rejected():
    with pytest.raises(TransitionError):
        validate_transition("PENDING", "DONE")


def test_timeout_recovery_path():
    assert can_transition("SUBMITTING", "RECOVERY_PENDING")
    assert can_transition("RECOVERY_PENDING", "RECOVERING")
    assert can_transition("RECOVERY_PENDING", "MANUAL_REVIEW")
