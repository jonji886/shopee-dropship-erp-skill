#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TaskStore 单测：重复商品/并发写入/状态更新/CSV导入/重复导入/异常中断恢复。"""
import csv
import os
import threading

import pytest
from state_machine import TransitionError
from task_store import TaskStore


@pytest.fixture
def store(tmp_path):
    s = TaskStore(str(tmp_path / "t.sqlite"))
    yield s
    s.close()


def make_legacy_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["offerId", "rankId", "title", "submitted_at", "shop", "status", "site"])
        for r in rows:
            w.writerow(r)


# ---------- 唯一约束 / 重复商品 ----------
def test_duplicate_offer_idempotent(store):
    a = store.create_task("O1", "s1", "MY")
    b = store.create_task("O1", "s1", "MY")
    assert a["task_id"] == b["task_id"] and b["existing"]


def test_same_offer_different_site_allowed(store):
    a = store.create_task("O1", "s1", "MY")
    b = store.create_task("O1", "s1", "PH")
    assert a["task_id"] != b["task_id"]


def test_existing_row_not_overwritten(store):
    t = store.create_task("O1", "s1", "")["task_id"]
    store.transition(t, "SUBMITTING")
    again = store.create_task("O1", "s1", "", title="新标题")
    assert again["existing"] and store.get_task(t)["status"] == "SUBMITTING"


# ---------- 状态更新 ----------
def test_transition_and_events(store):
    t = store.create_task("O2")["task_id"]
    store.transition(t, "SUBMITTING")
    store.transition(t, "SUBMITTED", reason="accepted")
    with pytest.raises(TransitionError):
        store.transition(t, "PUBLISHED", reason="no evidence")
    evs = store.events(t)
    assert [e["event_type"] for e in evs] == ["created", "transition", "transition"]


def test_transition_illegal_rejected_atomically(store):
    t = store.create_task("O3")["task_id"]
    with pytest.raises(TransitionError):
        store.transition(t, "PUBLISHED", evidence="x")  # PENDING→PUBLISHED 非法
    assert store.get_task(t)["status"] == "PENDING"  # 未半改


def test_partial_failed_records_sites(store):
    t = store.create_task("O4")["task_id"]
    store.transition(t, "SUBMITTING")
    store.transition(t, "SUBMITTED")
    store.transition(t, "PROCESSING")
    store.transition(t, "PARTIAL_FAILED", reason="VN:fail,PH:fail")
    assert store.get_task(t)["status"] == "PARTIAL_FAILED"
    assert "VN" in store.get_task(t)["last_error"]  # 失败站点必须留痕


def test_retry_count(store):
    t = store.create_task("O5")["task_id"]
    store.bump_retry(t)
    store.bump_retry(t)
    assert store.get_task(t)["retry_count"] == 2


# ---------- 占用口径 ----------
def test_occupied_semantics(store):
    t1 = store.create_task("O10")["task_id"]
    store.create_task("O11")  # 不 transition：保持 CREATED 即占用态
    store.transition(t1, "SUBMITTING")
    store.transition(t1, "FAILED", reason="整品失败")
    occ, free = store.occupied_offers(["O10", "O11", "O12"])
    assert occ == ["O11"] and sorted(free) == ["O10", "O12"]  # FAILED 不占用（可重提）


# ---------- CSV 导入 / 重复导入 / 备份 ----------
def test_csv_import_and_reimport(store, tmp_path):
    src = str(tmp_path / "legacy.csv")
    make_legacy_csv(src, [
        ["A1", "", "t1", "2026-10-01 00:00:00", "shop", "submitted", ""],
        ["A2", "", "t2", "2026-10-02 00:00:00", "shop", "发布成功", ""],
        ["A3", "", "t3", "2026-10-03 00:00:00", "shop", "已提交-审核中", ""],
    ])
    r1 = store.import_csv(src)
    assert r1["inserted"] == 3 and r1["backup"] and os.path.exists(r1["backup"])
    r2 = store.import_csv(src)
    assert r2["inserted"] == 0 and r2["skipped_existing"] == 3  # 防重复导入
    st = store.stats()
    assert st.get("SUBMITTED") == 1 and st.get("PUBLISHED") == 1 and st.get("PROCESSING") == 1


def test_csv_import_dry_run(store, tmp_path):
    src = str(tmp_path / "l.csv")
    make_legacy_csv(src, [["B1", "", "", "", "", "submitted", ""]])
    r = store.import_csv(src, dry_run=True)
    assert r["inserted"] == 1 and store.stats() == {}  # 未写库
    assert r["backup"] is None


# ---------- 修复记录 ----------
def test_repair_record_lifecycle(store):
    t = store.create_task("O20")["task_id"]
    rid = store.record_repair(t, "price_cap", "/tmp/s.json", "/tmp/d.json", "high", "approved")
    store.set_repair_verification(rid, True)
    row = store.conn.execute("SELECT * FROM repair_records WHERE repair_id=?", (rid,)).fetchone()
    assert row["verification_status"] == "passed"
    types = [e["event_type"] for e in store.events(t)]
    assert "repair_recorded" in types and "repair_verified" in types


# ---------- 异常中断恢复 ----------
def test_interrupted_write_leaves_consistent_state(tmp_path):
    """模拟：transition 事务中途抛错 → 状态不变（SQLite 事务原子性）。"""
    s = TaskStore(str(tmp_path / "i.sqlite"))
    t = s.create_task("O30")["task_id"]
    s.transition(t, "SUBMITTING")
    try:
        with s.conn:
            s.conn.execute("UPDATE listing_tasks SET status='SUBMITTED' WHERE task_id=?", (t,))
            raise RuntimeError("模拟进程中断")
    except RuntimeError:
        pass
    assert s.get_task(t)["status"] == "SUBMITTING"  # 事务回滚
    s.close()


def test_concurrent_writers_unique_constraint(tmp_path):
    """两进程/线程并发提交同一 offer：仅一条任务，无双写。"""
    path = str(tmp_path / "c.sqlite")
    results = []

    def worker():
        st = TaskStore(path)
        try:
            r = st.create_task("RACE", "s", "MY")
            results.append((r["task_id"], r.get("existing", False)))
        finally:
            st.close()

    ts = [threading.Thread(target=worker) for _ in range(8)]
    [x.start() for x in ts]
    [x.join() for x in ts]
    s = TaskStore(path)
    n = s.conn.execute("SELECT COUNT(*) c FROM listing_tasks WHERE offer_id='RACE'").fetchone()["c"]
    assert n == 1, results
    assert len({tid for tid, _ in results}) == 1  # 全部指回同一 task_id
    s.close()
