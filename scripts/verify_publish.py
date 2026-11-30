#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按“新发布任务”验收 Shopee 轻出海逐站状态（只读）。

为什么不用 erp_api_client.py sites 直接验收重发：同一货源ID会同时命中新旧任务，
按货源ID汇总会把旧任务失败算到新品上。本脚本限定时间窗，并可按 platformItemId 精确锁定。

用法：
  python3 verify_publish.py --ids 123,456 --start "2026-11-13 00:00:00" --out ./erp_data
  python3 verify_publish.py --ids-file ./ids.txt --start "2026-11-13 00:00:00" \
      --platform-map ./new_platform_ids.json --out ./erp_data
  # 提效：轮询等待回填，全部终止即停（替代外层固定 sleep 300）
  python3 verify_publish.py --ids-file ./ids.txt --start "..." --wait \
      --poll-interval 30 --timeout 600 --out ./erp_data

platform-map 支持 {"货源ID":"platformItemId"}，或 verify 输出的 items 列表。
输出：<out>/verify_时间戳/{acceptance.csv,acceptance.json,publish_logs.json}
退出码：0=全部站点成功；1=有明确失败；2=仍待审核/回填或尚无新任务。
"""
import argparse
import csv
import json
import os
import sys
import time
from types import SimpleNamespace

import erp_api_client as client

TERMINAL_TOP = {"success", "fail"}
# 2026-11-26 提效改造：终止态集合。PENDING / NO_SITE_STATUS / NO_TASK 需继续轮询。
TERMINAL_ACCEPT = {
    "ALL_SITES_SUCCESS", "PARTIAL_SITES_SUCCESS", "TOP_LEVEL_FAILED", "ALL_SITES_FAILED",
}


def _systemic_failure(items):
    """站点级系统性失败判定（可选提前退出）：已回填站点状态的品中，
    全部都有失败且失败站点+归因完全一致（如批2 的 20 个全 VN 翻译失败）。
    有任一品全站成功则不判定，避免误杀。"""
    with_sites = [it for it in items if it.get("site_total", 0) > 0]
    if len(with_sites) < max(2, int(len(items) * 0.8)):
        return False
    sigs = set()
    for it in with_sites:
        fails = tuple(sorted(f"{s['site']}:{s.get('category')}" for s in it.get("failed_sites", [])))
        if not fails:
            return False
        sigs.add(fails)
    return len(sigs) == 1


def read_ids(args):
    ids = []
    if args.ids:
        ids.extend(x.strip() for x in args.ids.split(",") if x.strip())
    if args.ids_file:
        with open(args.ids_file, encoding="utf-8-sig") as f:
            ids.extend(line.strip() for line in f if line.strip())
    return list(dict.fromkeys(ids))


def read_platform_map(path):
    if not path:
        return {}
    data = json.load(open(path, encoding="utf-8-sig"))
    if isinstance(data, dict) and "items" not in data:
        return {str(k): str(v) for k, v in data.items() if v}
    rows = data.get("items", []) if isinstance(data, dict) else data
    out = {}
    for row in rows or []:
        sid = row.get("source_id") or row.get("货源ID")
        pid = row.get("platform_item_id") or row.get("platformItemId") or row.get("新平台商品ID")
        if sid and pid:
            out[str(sid)] = str(pid)
    return out


def source_id(rec):
    ext = rec.get("extInfo") or {}
    return str(rec.get("itemId") or ext.get("ITEM_SOURCE_NUM_IID") or "")


def rec_sort_key(rec):
    stamp = str(rec.get("createTime") or rec.get("publishTime") or "")
    try:
        task = int(rec.get("taskId") or 0)
    except (TypeError, ValueError):
        task = 0
    return stamp, task


def fetch_logs(source_ids, start, end, token_args):
    records, seen = [], set()
    page = 1
    while page <= 50:
        body = {
            "pageNo": page, "pageSize": 100,
            "startTime": start, "endTime": end,
            "fromPlatformList": ["1688"], "toPlatformList": ["shopees"],
            "fromItemIdList": source_ids,
        }
        data = client._post("/item/distribute/queryLogs", body, token_args)
        rows = data.get("list") or []
        for rec in rows:
            key = (str(rec.get("taskId") or ""), str(rec.get("createTime") or ""),
                   str(rec.get("platformItemId") or ""))
            if key not in seen:
                seen.add(key)
                records.append(rec)
        if not rows or page * 100 >= int(data.get("total") or 0):
            break
        page += 1
    return records


def extract_sites(rec):
    ext = rec.get("extInfo") or {}
    sites = rec.get("sitePublishStatusList") or []
    if not sites:
        try:
            sites = json.loads(ext.get("CROSS_MULTINATIONAL_DISTRIBUTION_RESULT") or "[]")
        except (TypeError, ValueError):
            sites = []
    return [{
        "site": str(s.get("siteCode") or s.get("siteName") or s.get("site") or s.get("region") or ""),
        "status": str(s.get("status") or "").upper(),
        "reason": str(s.get("failReason") or s.get("error") or ""),
    } for s in sites]


def classify_reason(reason):
    text = reason or ""
    if "另一产品重复" in text or "duplicate" in text.lower():
        return "DUPLICATE_PRODUCT"
    if "规格选项名称重复" in text or "唯一名称" in text:
        return "VARIANT_NAME_COLLISION"
    if "translate" in text.lower() or "翻译" in text:
        return "TRANSLATE_FAILED"
    return "OTHER"


def accept_one(sid, records, expected_pid=""):
    candidates = [r for r in records if source_id(r) == sid]
    if expected_pid:
        candidates = [r for r in candidates if str(r.get("platformItemId") or "") == expected_pid]
    base = {"source_id": sid, "expected_platform_item_id": expected_pid}
    if not candidates:
        return dict(base, acceptance="NO_TASK", top_status="", task_id="", platform_item_id="",
                    site_success=0, site_total=0, failed_sites=[], pending_sites=[],
                    note="时间窗内无新任务；提交已久时按静默去重排查，勿把 distribute success 当入队证明")
    rec = sorted(candidates, key=rec_sort_key)[-1]
    top = str(rec.get("status") or "").lower()
    sites = extract_sites(rec)
    failed = [s for s in sites if s["status"] == "FAILED"]
    pending = [s for s in sites if s["status"] not in {"SUCCESS", "FAILED"}]
    for s in failed:
        s["category"] = classify_reason(s["reason"])
    result = dict(base, top_status=top, task_id=str(rec.get("taskId") or ""),
                  platform_item_id=str(rec.get("platformItemId") or ""),
                  title=str(rec.get("title") or rec.get("fromTitle") or ""),
                  site_success=sum(s["status"] == "SUCCESS" for s in sites), site_total=len(sites),
                  failed_sites=failed, pending_sites=pending)
    if top == "fail":
        result["acceptance"] = "TOP_LEVEL_FAILED"
    elif failed:
        result["acceptance"] = "PARTIAL_SITES_SUCCESS" if result["site_success"] else "ALL_SITES_FAILED"
    elif top in {"processing", "examine"} or pending:
        result["acceptance"] = "PENDING"
    elif top == "success" and sites and result["site_success"] == len(sites):
        result["acceptance"] = "ALL_SITES_SUCCESS"
    else:
        result["acceptance"] = "NO_SITE_STATUS"
        result["note"] = "顶层 success 但站点状态未回填，不算全站成功；5–10 分钟后复查"
    return result


def write_reports(run_dir, records, items, wait_meta=None):
    os.makedirs(run_dir, exist_ok=True)
    with open(os.path.join(run_dir, "publish_logs.json"), "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=1)
    with open(os.path.join(run_dir, "acceptance.json"), "w", encoding="utf-8") as f:
        json.dump({"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "wait_meta": wait_meta or {}, "items": items}, f,
                  ensure_ascii=False, indent=1)
    fields = ["货源ID", "任务ID", "平台商品ID", "顶层状态", "站点成功数", "站点总数", "验收结论", "失败站点及原因"]
    with open(os.path.join(run_dir, "acceptance.csv"), "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for it in items:
            writer.writerow({
                "货源ID": it["source_id"], "任务ID": it.get("task_id", ""),
                "平台商品ID": it.get("platform_item_id", ""), "顶层状态": it.get("top_status", ""),
                "站点成功数": it.get("site_success", 0), "站点总数": it.get("site_total", 0),
                "验收结论": it["acceptance"],
                "失败站点及原因": "；".join(f"{s['site']}:{s['category']}:{s['reason']}" for s in it.get("failed_sites", [])),
            })


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", default="")
    ap.add_argument("--ids-file", default="")
    ap.add_argument("--start", required=True, help="新任务时间窗起点；必传，避免混入旧任务")
    ap.add_argument("--end", default=time.strftime("%Y-%m-%d %H:%M:%S"))
    ap.add_argument("--platform-map", default="", help="可选：货源ID→新platformItemId，精确验收")
    ap.add_argument("--out", default="erp_data")
    ap.add_argument("--run-name", default=time.strftime("verify_%Y%m%d_%H%M%S"))
    ap.add_argument("--wait", action="store_true",
                    help="轮询等待站点状态回填，全部进入终止态即停（替代外层固定 sleep 300）")
    ap.add_argument("--poll-interval", type=int, default=30, help="轮询间隔秒，默认 30")
    ap.add_argument("--timeout", type=int, default=600, help="最长等待秒，默认 600")
    ap.add_argument("--systemic-exit", action="store_true",
                    help="已回填品全部同一站点/原因失败时提前退出（默认关，保守）")
    args = ap.parse_args()
    ids = read_ids(args)
    if not ids:
        ap.error("需要 --ids 或 --ids-file")
    token_args = SimpleNamespace(token="", out=args.out)
    client.ensure_token(token_args)
    pid_map = read_platform_map(args.platform_map)

    # 2026-11-26 提效改造：本脚本原本没有任何等待逻辑，外层 Bash 硬编码 sleep 300
    # 白等 5 分钟。改为按终止态轮询，回填完立即出报告；wait_meta 记录每个品
    # 首次进入终止态的秒数，用于实测真实回填窗口（下一批可据此调小 timeout）。
    t0 = time.time()
    polls = 0
    first_terminal = {}
    records, items, pending = [], [], []
    while True:
        polls += 1
        end = time.strftime("%Y-%m-%d %H:%M:%S") if args.wait else args.end
        records = fetch_logs(ids, args.start, end, token_args)
        items = [accept_one(sid, records, pid_map.get(sid, "")) for sid in ids]
        now = time.time()
        for it in items:
            if it["acceptance"] in TERMINAL_ACCEPT and it["source_id"] not in first_terminal:
                first_terminal[it["source_id"]] = round(now - t0, 1)
        pending = [it for it in items if it["acceptance"] not in TERMINAL_ACCEPT]
        elapsed = now - t0
        if not args.wait or not pending or elapsed >= args.timeout:
            if args.wait:
                print(f"[wait] 结束：第 {polls} 轮，{len(items) - len(pending)}/{len(items)} 已终止，"
                      f"耗时 {elapsed:.1f}s", flush=True)
            break
        if args.systemic_exit and _systemic_failure(items):
            print(f"[wait] 站点级系统性失败，提前退出（第 {polls} 轮，{elapsed:.1f}s）", flush=True)
            break
        print(f"[wait] 第 {polls} 轮：{len(items) - len(pending)}/{len(items)} 已终止，"
              f"{args.poll_interval}s 后复查", flush=True)
        time.sleep(args.poll_interval)

    wait_meta = {
        "enabled": bool(args.wait), "polls": polls,
        "elapsed_seconds": round(time.time() - t0, 1),
        "first_terminal_seconds": first_terminal,
        "timed_out": bool(args.wait and pending and (time.time() - t0) >= args.timeout),
    }
    run_dir = os.path.join(args.out, args.run_name)
    write_reports(run_dir, records, items, wait_meta)
    for it in items:
        print(f"{it['source_id']} | {it['acceptance']} | {it.get('site_success', 0)}/{it.get('site_total', 0)} | {it.get('platform_item_id', '')}")
    print("报告:", os.path.abspath(run_dir))
    hard = {"TOP_LEVEL_FAILED", "PARTIAL_SITES_SUCCESS", "ALL_SITES_FAILED"}
    if any(it["acceptance"] in hard for it in items):
        return 1
    if any(it["acceptance"] != "ALL_SITES_SUCCESS" for it in items):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
