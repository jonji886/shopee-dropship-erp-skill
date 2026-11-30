#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""JSONL 任务日志单测：格式/字段/脱敏/task_id 链路还原。"""
import json
import os
import base64
import time

from task_logger import TaskLogger, tail


def jwt_like():
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).decode().rstrip("=")
    return f"{b64({'alg':'HS256'})}.{b64({'exp':9999999999})}.{'A'*40}"


def test_jsonl_fields_and_chain(tmp_path):
    with TaskLogger(task_id="task_a", out_dir=str(tmp_path), quiet=True,
                    extra={"item_id": "I1", "shop_id": "S1", "site_id": "MY"}) as log:
        log.event("collect_submitted", status="SUBMITTED", duration_ms=120)
        log.event("repair_completed", status="PROCESSING", retry_count=1)
        log.event("publish_verified", status="PUBLISHED")
    fp = os.path.join(str(tmp_path), os.listdir(str(tmp_path))[0])
    lines = [json.loads(x) for x in open(fp, encoding="utf-8")]
    assert len(lines) == 3
    assert all(l["task_id"] == "task_a" and l["item_id"] == "I1" for l in lines)
    assert [l["event"] for l in lines] == ["collect_submitted", "repair_completed",
                                           "publish_verified"]
    assert lines[0]["duration_ms"] == 120
    assert lines[1]["retry_count"] == 1


def test_sanitize_in_log(tmp_path):
    secret = jwt_like()
    with TaskLogger(task_id="task_b", out_dir=str(tmp_path), quiet=True) as log:
        log.event("api_error", error_message=f"fail with {secret}",
                  token=secret, cookie="abc=1")
    fp = os.path.join(str(tmp_path), os.listdir(str(tmp_path))[0])
    raw = open(fp, encoding="utf-8").read()
    assert secret not in raw
    assert "[REDACTED" in raw


def test_nested_dict_redacted(tmp_path):
    secret = jwt_like()
    with TaskLogger(task_id="task_c", out_dir=str(tmp_path), quiet=True) as log:
        log.event("resp", payload={"data": {"x": secret}, "qnquerystring": "zzz"})
    fp = os.path.join(str(tmp_path), os.listdir(str(tmp_path))[0])
    raw = open(fp, encoding="utf-8").read()
    assert secret not in raw and "zzz" not in raw


def test_tail_by_task_id(tmp_path):
    for tid in ("task_x", "task_y"):
        with TaskLogger(task_id=tid, out_dir=str(tmp_path), quiet=True) as log:
            log.event("created")
            log.event("done")
    rows = tail("task_x", out_dir=str(tmp_path))
    assert len(rows) == 2 and all(r["task_id"] == "task_x" for r in rows)
