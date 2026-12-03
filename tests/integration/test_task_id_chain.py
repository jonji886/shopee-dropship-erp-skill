#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""T2 集成：task_id 编排层贯通——「台账 events + JSONL 双链路都能还原完整执行链路」。

test_full_chain_both_links_restorable：
  SQLite 侧 created→transition×2（distribute 建单原语）；JSONL 侧带 --task-id 实跑
  repair_erp_item.main（mock 网络）产生 repair_completed，再补 batch_submitted/verified。
  断言两条链路各自按 task_id 可完整还原、顺序正确、无 token 泄漏。
test_resolve_latest / test_recollect_lookup_and_log：
  run_batch.resolve_task_id 与 recollect_republish.lookup_task_id/task_log 的行为契约
  （取最新任务、无台账安全降级、事件落盘）。"""
import json
import os
import sys

import pytest
from task_store import TaskStore

FIXTURE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__)))), "tests", "fixtures", "sample_product.json")


def test_full_chain_both_links_restorable(tmp_path, monkeypatch):
    # 1) 台账侧：与 cmd_distribute 相同原语（建单→SUBMITTING→SUBMITTED）
    store = TaskStore(str(tmp_path / "chain.sqlite"))
    tid = store.create_task("O9", shop_id="S9", item_id="N9", title="fixture")["task_id"]
    store.transition(tid, "SUBMITTING", reason="distribute 提交前建单")
    store.transition(tid, "SUBMITTED", reason="batchPublish 请求已接受")

    # 2) 修复侧：repair_erp_item.main --task-id 全流程（mock post/回读，零网络）
    import repair_erp_item as R
    dto = json.load(open(FIXTURE, encoding="utf-8"))
    monkeypatch.setattr(R, "post", lambda path, body: (200, {"success": True}))
    monkeypatch.setattr(R, "query_detail", lambda nid: json.loads(json.dumps(dto)))
    monkeypatch.setattr(R.time, "sleep", lambda x: None)
    out = str(tmp_path / "erp_data")
    monkeypatch.setattr(sys, "argv", ["repair_erp_item.py",
                                      "--num-iid", str(dto["numIid"]),
                                      "--erp-code", str(dto["erpCode"]),
                                      "--mode", "price_cap", "--approve",
                                      "--out", out, "--task-id", tid])
    with pytest.raises(SystemExit) as ex:
        R.main()
    assert ex.value.code == 0, "fixture 价差合规，price_cap apply+验证应成功"

    # 3) 验收/提交侧：与 run_batch（batch_submitted/verified）同动作
    from task_logger import TaskLogger, tail
    with TaskLogger(task_id=tid, out_dir=os.path.join(out, "logs"), quiet=True,
                    extra={"item_id": "O9"}) as lg:
        lg.event("batch_submitted", run_id="run_t2", status="SUBMITTED")
        lg.event("verified", status="ALL_SITES_SUCCESS", sites="7/7")

    # 断言链1：SQLite events 按序可还原 created→transition→transition
    evs = [e["event_type"] for e in store.events(tid)]
    assert evs == ["created", "transition", "transition"]
    st = store.get_task(tid)
    assert st["status"] == "SUBMITTED"

    # 断言链2：JSONL 按 task_id tail 可还原 repair→submitted→verified
    rows = tail(tid, out_dir=os.path.join(out, "logs"))
    names = [r["event"] for r in rows]
    assert names == ["repair_completed", "batch_submitted", "verified"]
    assert all(r["task_id"] == tid and r.get("item_id") for r in rows)
    assert rows[0]["repair_mode"] == "price_cap" and rows[0]["status"] == "PASS"
    assert rows[2]["status"] == "ALL_SITES_SUCCESS"
    # 双链关联面：JSONL 里的 item/offer 与台账一致
    assert store.find_by_offer("O9")[-1]["task_id"] == tid
    # 脱敏红线：任何一行不得含 JWT 形态串
    raw = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    assert "eyJ" not in raw
    store.close()


def test_resolve_task_id_helpers(tmp_path):
    import run_batch as RB
    assert RB.resolve_task_id(None, "O1") is None      # 台账不可用：安全降级
    store = TaskStore(str(tmp_path / "r.sqlite"))
    assert RB.resolve_task_id(store, "O1") is None     # 无任务：None 而非异常
    store.create_task("O1", shop_id="S")  # 旧任务：多条并存场景的另一半
    t2 = store.create_task("O1", shop_id="S2")["task_id"]
    assert RB.resolve_task_id(store, "O1") == t2       # 多条取最新
    store.close()


def test_recollect_lookup_and_log(tmp_path, monkeypatch):
    import recollect_republish as RR

    class FakeStore:
        def find_by_offer(self, oid):
            return [{"task_id": "task_fake"}] if oid == "O1" else []

    monkeypatch.setattr(RR, "_store_cache", [FakeStore()])
    assert RR.lookup_task_id("O1") == "task_fake"
    assert RR.lookup_task_id("O2") is None

    logs_dir = str(tmp_path / "logs")
    tid = RR.task_log("O1", logs_dir, "republish_submitted", run="rep_x", status="SUBMITTED")
    assert tid == "task_fake"
    assert RR.task_log("O2", logs_dir, "republish_submitted") is None  # 无任务静默跳过
    from task_logger import tail
    rows = tail("task_fake", out_dir=logs_dir)
    assert rows and rows[0]["event"] == "republish_submitted"


def test_ledger_append_offer_level_dedup(tmp_path, monkeypatch, capsys):
    """E2E 实测发现的重复建单回归锁：distribute 已按 sellerId 建任务后，
    published_ledger append（店名口径）必须按 offer 级跳过，不得再建第二条（旧 CSV 语义）。"""
    from types import SimpleNamespace

    import published_ledger as PL
    store = TaskStore(str(tmp_path / "dup.sqlite"))
    monkeypatch.setattr(PL, "_store", lambda: store)
    monkeypatch.delenv("PUBLISHED_LEDGER_CSV", raising=False)

    a = lambda ids, shop: SimpleNamespace(ids=ids, shop=shop, site="", title="t",
                                          rank_id="", status="已提交", ledger="")
    store.create_task("O5", shop_id="179168699243081")   # distribute 建的单（sellerId 口径）
    PL.cmd_append(a("O5", "jingshan轻出海商户店"))        # 编排链尾部 append（店名口径）
    out = capsys.readouterr().out
    assert "APPENDED=" in out and "APPENDED=O5" not in out
    assert len(store.find_by_offer("O5")) == 1            # 不再虚增 stats
    PL.cmd_append(a("O6", "jingshan轻出海商户店"))        # 新品正常入账
    assert "APPENDED=O6" in capsys.readouterr().out
    t6 = store.find_by_offer("O6")[-1]
    assert t6["status"] == "SUBMITTED" and len(store.find_by_offer("O6")) == 1
    store.close()
