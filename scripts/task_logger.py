#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
task_logger.py — 任务级结构化日志（2026-11-30 企业级改造 Phase 4）

要求（任务书第六步）：
  - JSONL 格式，一行一事件；字段固定：timestamp/task_id/event/item_id/shop_id/
    site_id/status/duration_ms/error_type/retry_count（其余放 extra）。
  - 敏感脱敏：JWT 形态串、qnquerystring/Cookie/Authorization 值、密码字段 —— 全部打码
    （复用 erp_client.sanitize，避免两套脱敏实现漂移）。
  - 按 task_id 可还原完整执行链路：文件按日滚动 logs/run-YYYYMMDD.jsonl；
    tail --task-id 过滤即可拿到该任务全链路。
  - 不记录完整商品个人信息/客户信息：值长度截断（默认 300 字符），调用方自觉不放
    整包 DTO（本模块只兜底打码与截断，不做字段级业务过滤）。

用法：
  from task_logger import TaskLogger
  log = TaskLogger(task_id="task_x", out_dir="logs", extra={"item_id": "123"})
  log.event("repair_completed", duration_ms=1234, status="PUBLISHED")
  log.close()

CLI：
  python3 scripts/task_logger.py tail --task-id task_x [--file logs/run-20261130.jsonl]
"""
import argparse
import json
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from erp_client import sanitize  # noqa: E402

BASE_FIELDS = ("task_id", "event", "item_id", "shop_id", "site_id", "status",
               "duration_ms", "error_type", "retry_count")
_SENS_KEYS = re.compile(r"(token|cookie|password|secret|qnquerystring|authorization)", re.I)


class TaskLogger:
    def __init__(self, task_id=None, out_dir="logs", extra=None, quiet=False):
        self.task_id = task_id
        self.out_dir = out_dir
        self.quiet = quiet
        self.base = {"task_id": task_id}
        for k, v in (extra or {}).items():
            if k in BASE_FIELDS:
                self.base[k] = v
        self._fp = None

    def _file(self):
        if self._fp is None:
            os.makedirs(self.out_dir, exist_ok=True)
            path = os.path.join(self.out_dir, f"run-{time.strftime('%Y%m%d')}.jsonl")
            self._fp = open(path, "a", encoding="utf-8")
        return self._fp

    def event(self, event, **kw):
        rec = {"timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        rec.update({k: v for k, v in self.base.items() if v is not None})
        rec["event"] = event
        for k, v in kw.items():
            if v is None:
                continue
            if _SENS_KEYS.search(k):
                v = "[REDACTED]"
            elif isinstance(v, str):
                v = sanitize(v, 300)
            elif isinstance(v, (dict, list)):
                v = _deep_sanitize(v)
            rec[k] = v
        line = json.dumps(rec, ensure_ascii=False, default=str)
        self._file().write(line + "\n")
        self._file().flush()  # 崩溃安全：逐行落盘（低频任务日志，性能可接受）
        if not self.quiet:
            print(f"[task_log] {event} {rec.get('status','')}".rstrip(), file=sys.stderr)
        return rec

    def child(self, **kw):
        """同 task_id 下派生字段（如 per-item logger）。"""
        return TaskLogger(task_id=kw.pop("task_id", self.task_id), out_dir=self.out_dir,
                          extra={**{k: self.base.get(k) for k in BASE_FIELDS}, **kw},
                          quiet=self.quiet)

    def close(self):
        if self._fp:
            self._fp.close()
            self._fp = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def _deep_sanitize(obj):
    if isinstance(obj, dict):
        return {k: ("[REDACTED]" if _SENS_KEYS.search(k) else _deep_sanitize(v))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_deep_sanitize(x) for x in obj]
    if isinstance(obj, str):
        return sanitize(obj, 300)
    return obj


def tail(task_id, path=None, out_dir="logs"):
    files = [path] if path else sorted(
        os.path.join(out_dir, f) for f in os.listdir(out_dir)
        if f.endswith(".jsonl")) if os.path.isdir(out_dir) else []
    rows = []
    for fp in files:
        if not os.path.exists(fp):
            continue
        with open(fp, encoding="utf-8") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if r.get("task_id") == task_id:
                    rows.append(r)
    return rows


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tail")
    t.add_argument("--task-id", required=True)
    t.add_argument("--file", default="")
    t.add_argument("--out-dir", default="logs")
    a = p.parse_args()
    for r in tail(a.task_id, a.file or None, a.out_dir):
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
