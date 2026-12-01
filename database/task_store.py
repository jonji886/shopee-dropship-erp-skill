#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
task_store.py — SQLite 发布任务台账（2026-11-30 企业级改造 Phase 3）

替换 CSV published_ledger（CODE_AUDIT.md R3/R8）：事务、业务唯一约束、并发安全、
中断恢复。原 CSV 保留兼容（import-csv 一次性迁移，带备份与重复导入保护），
原 published_ledger.py 不删除——旧命令继续可用（过渡期双轨）。

表结构（任务书第五步）：
  listing_tasks   任务主表：UNIQUE(offer_id, shop_id, site_id) 防同品并发重复提交
  repair_records  修复记录：快照/diff/风险/审批/验证 五态
  task_events     事件流：任何状态变化/接口调用结果 append-only，可按 task_id 还原链路

用法（CLI）：
  python3 database/task_store.py init
  python3 database/task_store.py import-csv aibuy_data/published_offers.csv
  python3 database/task_store.py check --offers 123,456      # OCCUPIED/FREE（对齐旧台账口径）
  python3 database/task_store.py get --task-id T...
  python3 database/task_store.py events --task-id T...
  python3 database/task_store.py stats

库默认路径 ~/.workbuddy/secrets/shopee_listing.sqlite（用户数据，不进 Git）。
"""
import argparse
import datetime
import json
import os
import shutil
import sqlite3
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
from state_machine import (ALL_STATES, TERMINAL, TransitionError,  # noqa: E402
                           validate_transition)

DEFAULT_DB = os.environ.get("PUBLISHED_LEDGER_DB") or os.path.expanduser(
    "~/.workbuddy/secrets/shopee_listing.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS listing_tasks (
  task_id      TEXT PRIMARY KEY,
  offer_id     TEXT NOT NULL,
  item_id      TEXT,                 -- ERP numIid
  shop_id      TEXT NOT NULL DEFAULT '',
  site_id      TEXT NOT NULL DEFAULT '',
  status       TEXT NOT NULL DEFAULT 'PENDING',
  title        TEXT DEFAULT '',
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  retry_count  INTEGER NOT NULL DEFAULT 0,
  last_error   TEXT DEFAULT '',
  -- 失败闭环四元组（2026-12-01 新增）：原文 → 归因 → 动作 → 结果
  -- 这四列是 eval 集与「一次修复成功率」的唯一数据源，别在别处再存一份
  raw_reason   TEXT DEFAULT '',     -- 平台/ERP 返回的失败原文（未截断，最大 2000 字）
  root_cause   TEXT DEFAULT '',     -- rules/failure_taxonomy.toml 的 category id
  action       TEXT DEFAULT '',     -- 分类表里的动作码，如 ROTATE_ERPCODE
  outcome      TEXT DEFAULT '',     -- PENDING/FIXED/RETRIED_OK/DISCARDED/ESCALATED
  UNIQUE(offer_id, shop_id, site_id)
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON listing_tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_offer ON listing_tasks(offer_id);

CREATE TABLE IF NOT EXISTS repair_records (
  repair_id           TEXT PRIMARY KEY,
  task_id             TEXT NOT NULL REFERENCES listing_tasks(task_id),
  repair_mode         TEXT NOT NULL,
  original_snapshot   TEXT NOT NULL,   -- 快照文件路径（不内嵌大 JSON / 不含认证）
  repair_diff         TEXT,            -- diff 文件路径
  risk_level          TEXT NOT NULL,
  approval_status     TEXT NOT NULL DEFAULT 'not_required',  -- not_required/pending/approved/rejected
  verification_status TEXT NOT NULL DEFAULT 'pending',       -- pending/passed/failed
  created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_repairs_task ON repair_records(task_id);

CREATE TABLE IF NOT EXISTS task_events (
  event_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id    TEXT NOT NULL REFERENCES listing_tasks(task_id),
  event_type TEXT NOT NULL,            -- created/transition/api_result/repair_*/note
  event_data TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON task_events(task_id);
"""

# 旧台账状态 → 状态机口径（迁移归一，CODE_AUDIT R8）
_LEGACY_STATUS_MAP = {
    "submitted": "SUBMITTED", "已提交": "SUBMITTED", "审核中": "PROCESSING",
    "发布中": "PROCESSING", "排队中": "PROCESSING", "examine": "PROCESSING",
    "processing": "PROCESSING", "发布成功": "PUBLISHED", "success": "PUBLISHED",
    "发布失败": "FAILED", "fail": "FAILED", "failed": "FAILED",
}
# 「占用」语义（对齐旧 published_ledger.check：任意非失败态都算占用）
OCCUPIED_STATES = {"PENDING", "SUBMITTING", "SUBMITTED", "PROCESSING",
                   "PUBLISHED", "PARTIAL_FAILED", "RECOVERY_PENDING",
                   "RECOVERING", "RECOVERED", "MANUAL_REVIEW"}


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _try_classify(raw_reason):
    """延迟导入归因模块。

    database/ 不硬依赖 scripts/：归因模块缺失时只记原文、不归因，台账仍可用。
    （宁可少一个字段，也不能让台账写不进去。）
    """
    try:
        scripts_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                   "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from classify_failure import classify
        return classify(raw_reason)
    except Exception:
        return None


class TaskStore:
    def __init__(self, db_path=DEFAULT_DB):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.conn = sqlite3.connect(db_path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self):
        """幂等加列。旧库（有无 raw_reason 的版本）不会因 CREATE TABLE IF NOT EXISTS 而变，
        必须显式 ALTER。先 PRAGMA 查列，缺一个补一个——重复执行安全。"""
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(listing_tasks)")}
        for col, ddl in (("raw_reason", "TEXT DEFAULT ''"),
                         ("root_cause", "TEXT DEFAULT ''"),
                         ("action", "TEXT DEFAULT ''"),
                         ("outcome", "TEXT DEFAULT ''")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE listing_tasks ADD COLUMN {col} {ddl}")
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_tasks_root_cause ON listing_tasks(root_cause)")

    def close(self):
        self.conn.close()

    # ---------- 任务 ----------
    def create_task(self, offer_id, shop_id="", site_id="", item_id=None, title="",
                    task_id=None):
        """建任务。同 (offer_id, shop_id, site_id) 已存在 → 返回既有行（幂等，
        不覆盖已有状态——任务书「不得覆盖已有有效数据」）。"""
        tid = task_id or ("task_" + uuid.uuid4().hex[:12])
        try:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO listing_tasks(task_id,offer_id,item_id,shop_id,site_id,"
                    "status,title,created_at,updated_at) VALUES(?,?,?,?,?,'PENDING',?,?,?)",
                    (tid, str(offer_id), item_id, str(shop_id), str(site_id), title, now(), now()))
                self._event(tid, "created", {"offer_id": str(offer_id), "shop_id": str(shop_id),
                                             "site_id": str(site_id)})
                return {"task_id": tid, "status": "PENDING", "existing": False}
        except sqlite3.IntegrityError:
            row = self.conn.execute(
                "SELECT * FROM listing_tasks WHERE offer_id=? AND shop_id=? AND site_id=?",
                (str(offer_id), str(shop_id), str(site_id))).fetchone()
            return dict(row) | {"existing": True}

    def get_task(self, task_id):
        row = self.conn.execute("SELECT * FROM listing_tasks WHERE task_id=?",
                                (task_id,)).fetchone()
        return dict(row) if row else None

    def find_by_offer(self, offer_id):
        rows = self.conn.execute("SELECT * FROM listing_tasks WHERE offer_id=?",
                                 (str(offer_id),)).fetchall()
        return [dict(r) for r in rows]

    def transition(self, task_id, to_status, reason=None, evidence=None,
                   error_type=None, error_code=None):
        """状态转换（事务内：改主表 + 追加事件）。违规抛 TransitionError。"""
        with self.conn:
            row = self.conn.execute("SELECT * FROM listing_tasks WHERE task_id=?",
                                    (task_id,)).fetchone()
            if not row:
                raise KeyError(f"task 不存在: {task_id}")
            src = row["status"]
            validate_transition(src, to_status, reason=reason, evidence=evidence)
            self.conn.execute(
                "UPDATE listing_tasks SET status=?, updated_at=?, last_error=? WHERE task_id=?",
                (to_status, now(), (reason or "")[:500] if to_status in
                 ("FAILED", "PARTIAL_FAILED", "MANUAL_REVIEW", "RECOVERY_PENDING")
                 else row["last_error"] or "", task_id))
            self._event(task_id, "transition",
                        {"from": src, "to": to_status, "reason": reason,
                         "evidence": evidence if isinstance(evidence, (dict, str, type(None))) else str(evidence),
                         "error_type": error_type, "error_code": error_code})
        return {"task_id": task_id, "from": src, "to": to_status}

    def bump_retry(self, task_id):
        with self.conn:
            self.conn.execute(
                "UPDATE listing_tasks SET retry_count=retry_count+1, updated_at=? WHERE task_id=?",
                (now(), task_id))
            cur = self.conn.execute("SELECT retry_count FROM listing_tasks WHERE task_id=?",
                                    (task_id,)).fetchone()
        return cur["retry_count"] if cur else None

    # ---------- 修复记录 ----------
    def record_repair(self, task_id, repair_mode, snapshot_path, diff_path=None,
                      risk_level="medium", approval_status="not_required"):
        rid = "rep_" + uuid.uuid4().hex[:12]
        with self.conn:
            self.conn.execute(
                "INSERT INTO repair_records(repair_id,task_id,repair_mode,original_snapshot,"
                "repair_diff,risk_level,approval_status,verification_status,created_at) "
                "VALUES(?,?,?,?,?,?,?, 'pending', ?)",
                (rid, task_id, repair_mode, snapshot_path, diff_path, risk_level,
                 approval_status, now()))
            self._event(task_id, "repair_recorded", {"repair_id": rid, "mode": repair_mode,
                                                     "risk_level": risk_level,
                                                     "approval_status": approval_status})
        return rid

    def set_repair_verification(self, repair_id, passed, errors=None):
        with self.conn:
            row = self.conn.execute("SELECT task_id FROM repair_records WHERE repair_id=?",
                                    (repair_id,)).fetchone()
            if not row:
                raise KeyError(repair_id)
            self.conn.execute("UPDATE repair_records SET verification_status=? WHERE repair_id=?",
                              ("passed" if passed else "failed", repair_id))
            self._event(row["task_id"], "repair_verified",
                        {"repair_id": repair_id, "passed": bool(passed), "errors": errors or []})

    # ---------- 事件 ----------
    def _event(self, task_id, event_type, data):
        self.conn.execute(
            "INSERT INTO task_events(task_id,event_type,event_data,created_at) VALUES(?,?,?,?)",
            (task_id, event_type, json.dumps(data, ensure_ascii=False, default=str), now()))

    def log_event(self, task_id, event_type, data=None):
        with self.conn:
            self._event(task_id, event_type, data or {})

    def events(self, task_id):
        rows = self.conn.execute(
            "SELECT * FROM task_events WHERE task_id=? ORDER BY event_id", (task_id,)).fetchall()
        return [dict(r) for r in rows]

    # ---------- 占用查询（兼容旧台账 check 语义） ----------
    def occupied_offers(self, offer_ids):
        marks = ",".join("?" * len(offer_ids))
        placeholders_states = ",".join("?" * len(OCCUPIED_STATES))
        rows = self.conn.execute(
            f"SELECT DISTINCT offer_id FROM listing_tasks WHERE offer_id IN ({marks}) "
            f"AND status IN ({placeholders_states})",
            list(map(str, offer_ids)) + list(OCCUPIED_STATES)).fetchall()
        occ = {r["offer_id"] for r in rows}
        return sorted(occ), [o for o in offer_ids if str(o) not in occ]

    def stats(self):
        rows = self.conn.execute(
            "SELECT status, COUNT(*) n FROM listing_tasks GROUP BY status").fetchall()
        return {r["status"]: r["n"] for r in rows}

    # ---------- 失败闭环（原文 → 归因 → 动作 → 结果） ----------
    def record_failure(self, task_id, raw_reason, root_cause=None, action=None):
        """落失败原文并归因。

        归因失败不阻断：**原文本身就是资产**，分类可以事后补跑。反过来（有归因没原文）
        才是灾难——你永远无法回头验证归因对不对。
        """
        if root_cause is None or action is None:
            v = _try_classify(raw_reason)
            if v:
                root_cause = root_cause or v["category"]
                action = action or v["action"]
        root_cause = root_cause or ""
        action = action or ""
        with self.conn:
            self.conn.execute(
                "UPDATE listing_tasks SET raw_reason=?, root_cause=?, action=?, updated_at=? "
                "WHERE task_id=?",
                ((raw_reason or "")[:2000], root_cause, action, now(), task_id))
            self._event(task_id, "failure_classified",
                        {"root_cause": root_cause, "action": action,
                         "raw_reason": (raw_reason or "")[:200]})
        return {"task_id": task_id, "root_cause": root_cause, "action": action}

    def set_outcome(self, task_id, outcome):
        """处置结果。取值固定，因为下游要拿它算「一次修复成功率」。"""
        allowed = {"PENDING", "FIXED", "RETRIED_OK", "DISCARDED", "ESCALATED"}
        if outcome not in allowed:
            raise ValueError(f"outcome 非法 {outcome!r}，允许 {sorted(allowed)}")
        with self.conn:
            self.conn.execute(
                "UPDATE listing_tasks SET outcome=?, updated_at=? WHERE task_id=?",
                (outcome, now(), task_id))
            self._event(task_id, "outcome_set", {"outcome": outcome})
        return {"task_id": task_id, "outcome": outcome}

    def failure_stats(self):
        """失败归因分布 + 一次修复成功率。

        口径（写死，避免不同人算出不同数）：
          classified      有 root_cause 的任务数
          unclassified    有 raw_reason 但 root_cause 为空（归因失败，说明规则有洞）
          fix_rate        在 classified 里 outcome in (RETRIED_OK, FIXED) 的占比
                          —— 分母是「已归因」，不是「全部失败」，因为没归因的谈不上修
        """
        total = self.conn.execute(
            "SELECT COUNT(*) n FROM listing_tasks WHERE raw_reason!=''").fetchone()["n"]
        rows = self.conn.execute(
            "SELECT root_cause, action, outcome, COUNT(*) n FROM listing_tasks "
            "WHERE raw_reason!='' GROUP BY root_cause, action, outcome").fetchall()
        by_cause: dict[str, dict] = {}
        for r in rows:
            c = r["root_cause"] or "(unclassified)"
            d = by_cause.setdefault(c, {"n": 0, "action": r["action"] or "", "outcomes": {}})
            d["n"] += r["n"]
            if r["outcome"]:
                d["outcomes"][r["outcome"]] = d["outcomes"].get(r["outcome"], 0) + r["n"]
        classified = sum(d["n"] for k, d in by_cause.items() if k != "(unclassified)")
        fixed = sum(d["outcomes"].get(k, 0) for d in by_cause.values()
                    for k in ("RETRIED_OK", "FIXED"))
        return {
            "failed_total": total,
            "classified": classified,
            "unclassified": total - classified,
            "unclassified_rate": round((total - classified) / total, 4) if total else None,
            "fix_rate": round(fixed / classified, 4) if classified else None,
            "by_cause": dict(sorted(by_cause.items(), key=lambda kv: -kv[1]["n"])),
        }

    def export_failure_cases(self, out_path):
        """把台账里的失败样本导成 eval/*.jsonl，可直接并入评测集。

        相同原文合并累加 weight——这正是 eval 集的 weight 该有的来源（真实频次），
        而不是手填。归因未命中的会以 expect 留空导出，逼着人去补规则。
        """
        import json as _json
        rows = self.conn.execute(
            "SELECT raw_reason, root_cause, action, COUNT(*) n FROM listing_tasks "
            "WHERE raw_reason!='' GROUP BY raw_reason, root_cause, action "
            "ORDER BY n DESC").fetchall()
        lines, seen = [], {}
        for r in rows:
            raw = (r["raw_reason"] or "").strip()
            if not raw:
                continue
            key = raw
            if key in seen:
                seen[key]["weight"] += r["n"]
                continue
            rc = r["root_cause"] or ""
            if not rc:
                note = "归因为空，需人工补规则后回填 expect"
            elif rc == "PLATFORM_REJECT":
                note = "落兜底：确无原因，或规则未覆盖——两种情况处置不同，需人工确认"
            else:
                note = ""
            seen[key] = {
                "id": f"L{len(seen) + 1:03d}",
                "set": "ledger",
                "raw": raw,
                "expect": rc,
                "weight": r["n"],
                "source": "task_store 台账导出",
                "tier": "VERIFIED",
                "note": note,
            }
            lines.append(seen[key])
        with open(out_path, "w", encoding="utf-8") as f:
            for c in lines:
                f.write(_json.dumps(c, ensure_ascii=False) + "\n")
        return {"out": out_path, "cases": len(lines),
                "unclassified": sum(1 for c in lines if not c["expect"])}

    # ---------- CSV 迁移（一次性、备份、防重） ----------
    def import_csv(self, csv_path, dry_run=False):
        """导入旧 published_offers.csv。
        防重：先记 import marker 事件；(offer_id,shop,site) 已存在则跳过不覆盖。
        备份：导入前复制源 csv 到 db 目录。"""
        if not os.path.exists(csv_path):
            raise FileNotFoundError(csv_path)
        import csv as _csv
        if not dry_run:
            bak = os.path.join(os.path.dirname(self.db_path),
                               os.path.basename(csv_path) + ".bak_" + time_stamp())
            shutil.copy2(csv_path, bak)
        else:
            bak = None
        with open(csv_path, newline="", encoding="utf-8-sig") as f:
            rows = [r for r in _csv.DictReader(f) if (r.get("offerId") or "").strip()]
        inserted, skipped, mapped_bad = [], [], []
        for r in rows:
            offer = r["offerId"].strip().replace("\ufeff", "")
            raw_status = (r.get("status") or "submitted").strip()
            status = _LEGACY_STATUS_MAP.get(raw_status.lower(), _LEGACY_STATUS_MAP.get(raw_status))
            if status is None:
                # 复合状态（如「已提交-审核中」）按中间态归一
                if any(k in raw_status for k in ("审核中", "发布中", "排队中", "处理中")):
                    status = "PROCESSING"
            if status is None:
                mapped_bad.append((offer, raw_status))
                status = "MANUAL_REVIEW"  # 不可识别状态保守进人工
            shop = (r.get("shop") or "").strip()
            site = (r.get("site") or "").strip()
            if dry_run:
                exists = self.conn.execute(
                    "SELECT 1 FROM listing_tasks WHERE offer_id=? AND shop_id=? AND site_id=?",
                    (offer, shop, site)).fetchone()
                (skipped if exists else inserted).append(offer)
                continue
            with self.conn:
                cur = self.conn.execute(
                    "INSERT OR IGNORE INTO listing_tasks(task_id,offer_id,item_id,shop_id,"
                    "site_id,status,title,created_at,updated_at,last_error) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    ("task_legacy_" + uuid.uuid4().hex[:10], offer, None, shop, site,
                     status, r.get("title", "") or "",
                     r.get("submitted_at") or now(), now(),
                     f"CSV 迁移原状态: {raw_status}" if status == "MANUAL_REVIEW" else ""))
                if cur.rowcount:
                    inserted.append(offer)
                    tid = self.conn.execute("SELECT task_id FROM listing_tasks WHERE offer_id=? "
                                            "AND shop_id=? AND site_id=?",
                                            (offer, shop, site)).fetchone()["task_id"]
                    self._event(tid, "migrated_from_csv", {"src": os.path.basename(csv_path),
                                                            "raw_status": raw_status})
                else:
                    skipped.append(offer)
        return {"backup": bak, "inserted": len(inserted), "skipped_existing": len(skipped),
                "unknown_status_to_manual": mapped_bad, "dry_run": dry_run}


def time_stamp():
    return datetime.datetime.now().strftime("%Y%m%d_%H%M%S")


def main():
    p = argparse.ArgumentParser(description="SQLite 发布任务台账")
    p.add_argument("--db", default=DEFAULT_DB)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    ic = sub.add_parser("import-csv")
    ic.add_argument("csv_path")
    ic.add_argument("--dry-run", action="store_true")
    ch = sub.add_parser("check")
    ch.add_argument("--offers", required=True, help="offerId 逗号分隔")
    g = sub.add_parser("get")
    g.add_argument("--task-id", required=True)
    ev = sub.add_parser("events")
    ev.add_argument("--task-id", required=True)
    tr = sub.add_parser("transition")
    tr.add_argument("--task-id", required=True)
    tr.add_argument("--to", required=True, choices=sorted(ALL_STATES))
    tr.add_argument("--reason", default=None)
    tr.add_argument("--evidence", default=None, help="PUBLISHED/RECOVERED 必填的终态依据")
    st = sub.add_parser("stats")
    fa = sub.add_parser("fail", help="落失败原文并归因")
    fa.add_argument("--task-id", required=True)
    fa.add_argument("--reason", required=True)
    fa.add_argument("--root-cause", default=None, help="不传则自动归因")
    fa.add_argument("--action", default=None)
    oc = sub.add_parser("outcome", help="记录处置结果")
    oc.add_argument("--task-id", required=True)
    oc.add_argument("--outcome", required=True,
                    choices=["PENDING", "FIXED", "RETRIED_OK", "DISCARDED", "ESCALATED"])
    sub.add_parser("failstats", help="失败归因分布 + 一次修复成功率")
    ee = sub.add_parser("export-eval", help="导出失败样本为 eval jsonl")
    ee.add_argument("--out", required=True)
    a = p.parse_args()
    store = TaskStore(a.db)
    if a.cmd == "init":
        print(f"OK 已初始化 {a.db}")
    elif a.cmd == "import-csv":
        print(json.dumps(store.import_csv(a.csv_path, dry_run=a.dry_run), ensure_ascii=False, indent=1))
    elif a.cmd == "check":
        ids = [x.strip() for x in a.offers.split(",") if x.strip()]
        occ, free = store.occupied_offers(ids)
        print("OCCUPIED=" + ",".join(occ))
        print("FREE=" + ",".join(free))
    elif a.cmd == "get":
        t = store.get_task(a.task_id)
        print(json.dumps(t, ensure_ascii=False, indent=1) if t else "NOT_FOUND")
    elif a.cmd == "events":
        for e in store.events(a.task_id):
            print(f"{e['created_at']} {e['event_type']}: {e['event_data']}")
    elif a.cmd == "transition":
        try:
            r = store.transition(a.task_id, a.to, reason=a.reason, evidence=a.evidence)
            print("OK", r)
        except TransitionError as e:
            print("BLOCKED", e)
            sys.exit(1)
    elif a.cmd == "stats":
        print(json.dumps(store.stats(), ensure_ascii=False))
    elif a.cmd == "fail":
        print(json.dumps(store.record_failure(a.task_id, a.reason,
                                              root_cause=a.root_cause, action=a.action),
                         ensure_ascii=False, indent=1))
    elif a.cmd == "outcome":
        print(json.dumps(store.set_outcome(a.task_id, a.outcome), ensure_ascii=False))
    elif a.cmd == "failstats":
        print(json.dumps(store.failure_stats(), ensure_ascii=False, indent=1))
    elif a.cmd == "export-eval":
        print(json.dumps(store.export_failure_cases(a.out), ensure_ascii=False, indent=1))
    store.close()


if __name__ == "__main__":
    main()
