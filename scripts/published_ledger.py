#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本地已发清单台账（shopee-light-listing Step4.5 去重检查用，纯标准库）。

用途：跨次/跨天记录已提交铺货的 1688 offerId，避免同一链接重复上架。
与 ERP「发布记录」比对互补：发布记录只覆盖近期翻页，本台账持久保存全部历史。

**2026-11-30 企业级改造 Phase 3**：存储升级为 SQLite（database/task_store.py，
事务 + UNIQUE(offer_id,shop,site) 唯一约束 + 事件流），**CLI 契约不变**——
check/append/status/list 与输出行格式（OCCUPIED=/FREE=/APPENDED=）完全兼容旧调用方
（run_batch.py、SKILL.md 流程）。首次运行自动一次性导入旧 CSV（导入前备份源文件，
重复导入被唯一约束跳过；旧 CSV 从此只读留存）。--csv 环境变量 PUBLISHED_LEDGER_CSV=1
可强制回退旧 CSV 行为（应急回滚通道）。

子命令：
  check   --ids 681683584352,xxx   输出已在台账中（占用）的 offerId；未占用的放行
  append  --ids 681683584352 --rank-id R --title "标题" --shop "店铺" --site MY --status submitted
  status  --ids 681683584352 --status 发布成功   更新已有记录的终态
  list                              列出台账全部记录

状态口径：submitted/审核中/发布中/排队中/发布成功 都视为占用，发布失败可重提（默认仍保留记录，不自动删）。
"""
import argparse
import csv
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIELDS = ["offerId", "rankId", "title", "submitted_at", "shop", "status", "site"]

# 旧中文状态 → 状态机（与 task_store._LEGACY_STATUS_MAP 对齐）
_TO_STATE = {"submitted": "SUBMITTED", "已提交": "SUBMITTED",
             "审核中": "PROCESSING", "发布中": "PROCESSING", "排队中": "PROCESSING",
             "发布成功": "PUBLISHED", "success": "PUBLISHED",
             "发布失败": "FAILED", "failed": "FAILED", "fail": "FAILED"}
_FROM_STATE = {"SUBMITTED": "已提交", "PROCESSING": "审核中", "PUBLISHED": "发布成功",
               "FAILED": "发布失败", "PENDING": "待提交", "SUBMITTING": "提交中",
               "RECOVERY_PENDING": "待恢复", "RECOVERING": "恢复中",
               "RECOVERED": "已恢复", "PARTIAL_FAILED": "部分站点失败",
               "MANUAL_REVIEW": "人工审核"}


def default_ledger():
    return os.path.join("aibuy_data", "published_offers.csv")


# ---------------------------------------------------------------- SQLite 后端
def _store():
    sys.path.insert(0, os.path.join(ROOT, "database"))
    from task_store import TaskStore  # noqa
    s = TaskStore()
    _maybe_import_legacy(s)
    return s


def _maybe_import_legacy(store):
    """一次性迁移：空表 + 存在旧 CSV → import（备份由 task_store 负责）。"""
    cur = store.conn.execute("SELECT COUNT(*) n FROM listing_tasks").fetchone()["n"]
    if cur == 0 and os.path.exists(default_ledger()):
        r = store.import_csv(default_ledger())
        print(f"[ledger] 已从旧 CSV 一次性迁移 {r['inserted']} 条（备份 {r['backup']}）",
              file=sys.stderr)


def _csv_back(args):
    return os.environ.get("PUBLISHED_LEDGER_CSV") == "1"


# ---------------------------------------------------------------- 旧 CSV 通道（应急回滚）
def load(path):
    rows = []
    if os.path.exists(path):
        with open(path, newline="", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r.get("offerId"):
                    rows.append(r)
    return rows


def cmd_check(args):
    ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    if _csv_back(args):
        occupied = {r["offerId"] for r in load(args.ledger)}
        hit = [i for i in ids if i in occupied]
        free = [i for i in ids if i not in occupied]
    else:
        store = _store()
        hit, free = store.occupied_offers(ids)
        hit = [i for i in ids if i in hit]
    print("OCCUPIED=" + ",".join(hit))
    print("FREE=" + ",".join(free))


def cmd_append(args):
    new_ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    if _csv_back(args):
        rows = load(args.ledger)
        existing = {r["offerId"] for r in rows}
        os.makedirs(os.path.dirname(args.ledger) or ".", exist_ok=True)
        new = [oid for oid in new_ids if oid not in existing]
        if new:
            write_header = not os.path.exists(args.ledger)
            with open(args.ledger, "a", newline="", encoding="utf-8") as f:  # 不用 utf-8-sig：防中段 BOM
                w = csv.DictWriter(f, fieldnames=FIELDS)
                if write_header:
                    w.writeheader()
                for oid in new:
                    w.writerow({"offerId": oid, "rankId": args.rank_id or "",
                                "title": args.title or "",
                                "submitted_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                "shop": args.shop or "", "status": args.status or "submitted",
                                "site": args.site or ""})
        print("APPENDED=" + ",".join(new))
        return
    store = _store()
    state = _TO_STATE.get((args.status or "submitted").lower(),
                          _TO_STATE.get(args.status, "SUBMITTED"))
    appended = []
    for oid in new_ids:
        # offer 级唯一（对齐旧 CSV「existing 即跳过」语义）：distribute 已按 sellerId 建单，
        # 若再按店名建一条会产生重复任务、虚增 stats（2026-11-30 E2E 实测发现）。
        if store.find_by_offer(oid):
            continue
        r = store.create_task(oid, shop_id=args.shop or "", site_id=args.site or "",
                              title=args.title or "")
        if not r.get("existing"):
            # 直接按台账语义记状态（PENDING→目标态用事件留痕；迁移语义允许记 note 不强走转换链）
            store.log_event(r["task_id"], "ledger_append",
                            {"status": args.status or "submitted", "rank_id": args.rank_id or ""})
            with store.conn:
                store.conn.execute(
                    "UPDATE listing_tasks SET status=?, title=?, updated_at=? WHERE task_id=?",
                    (state, args.title or "",
                     datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), r["task_id"]))
            appended.append(oid)
    print("APPENDED=" + ",".join(appended))


def cmd_status(args):
    targets = [x.strip() for x in args.ids.split(",") if x.strip()]
    if _csv_back(args):
        rows = load(args.ledger)
        changed = []
        tset = set(targets)
        for r in rows:
            if r["offerId"] in tset:
                r["status"] = args.status
                changed.append(r["offerId"])
        if rows:
            os.makedirs(os.path.dirname(args.ledger) or ".", exist_ok=True)
            tmp = args.ledger + ".tmp"
            with open(tmp, "w", newline="", encoding="utf-8") as f:  # 原子写：临时文件+rename
                w = csv.DictWriter(f, fieldnames=FIELDS)
                w.writeheader()
                w.writerows(rows)
            os.replace(tmp, args.ledger)
        print("STATUS_UPDATED=" + ",".join(changed))
        return
    store = _store()
    state = _TO_STATE.get(args.status.lower(), _TO_STATE.get(args.status))
    changed = []
    for oid in targets:
        for t in store.find_by_offer(oid):
            if state and t["status"] != state:
                with store.conn:
                    store.conn.execute(
                        "UPDATE listing_tasks SET status=?, updated_at=? WHERE task_id=?",
                        (state, datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                         t["task_id"]))
                    store._event(t["task_id"], "ledger_status",
                                 {"from": t["status"], "to": state, "raw": args.status})
            changed.append(oid)
    print("STATUS_UPDATED=" + ",".join(dict.fromkeys(changed)))


def cmd_list(args):
    if _csv_back(args):
        for r in load(args.ledger):
            print(",".join(r.get(k, "") for k in FIELDS))
        return
    store = _store()
    rows = store.conn.execute(
        "SELECT offer_id,title,created_at,shop_id,status,site_id,last_error "
        "FROM listing_tasks ORDER BY created_at").fetchall()
    for r in rows:
        print(",".join([r["offer_id"], "", r["title"] or "", r["created_at"],
                        r["shop_id"] or "", _FROM_STATE.get(r["status"], r["status"]),
                        r["site_id"] or ""]))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--ledger", default=default_ledger())
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check")
    c.add_argument("--ids", required=True)
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("append")
    a.add_argument("--ids", required=True)
    a.add_argument("--rank-id", default="")
    a.add_argument("--title", default="")
    a.add_argument("--shop", default="")
    a.add_argument("--site", default="")
    a.add_argument("--status", default="submitted")
    a.set_defaults(func=cmd_append)

    s = sub.add_parser("status")
    s.add_argument("--ids", required=True)
    s.add_argument("--status", required=True)
    s.set_defaults(func=cmd_status)

    l = sub.add_parser("list")
    l.set_defaults(func=cmd_list)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
