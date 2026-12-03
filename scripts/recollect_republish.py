#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除公共采集箱旧身份后的安全重采重发流水线。

硬前置：每个货源ID在采集箱必须“不存在”。若旧身份仍在立即中止，防止 collect 幂等复用旧
numIid、distribute 返回 success 却被静默去重。UI 删除方法见 references/republish-fresh.md。

默认仅预检（只读）；显式 --execute 才执行 collect/修复/distribute 写操作。
流程：预检旧身份不存在 → collect → 取新 numIid → 标题/规格名/价差/库存修复 →
      逐品 guard（报告不覆盖）→ 仅 distribute PASS 项 → 输出 verify_publish 验收命令。

用法：
  python3 recollect_republish.py --ids 123,456 --out ./erp_data                 # 只读预检
  python3 recollect_republish.py --ids 123,456 --out ./erp_data --execute       # 真实重发
  python3 recollect_republish.py --ids-file ./ids.txt --unique-suffix --execute # 翻译撞名复发时

退出码：0=流程提交完成（仍须 verify_publish 验收）；1=有阻断/失败；2=预检发现旧身份。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace

import erp_api_client as client
from task_logger import TaskLogger  # T2：task_id 贯通（JSONL 链路日志）

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(SCRIPT_DIR)
_store_cache = []


def get_store():
    """台账句柄（懒加载）。故障返回 None，task_id 链路降级不阻塞重发主流程。"""
    if not _store_cache:
        try:
            db_dir = os.path.join(_ROOT, "database")
            if db_dir not in sys.path:
                sys.path.insert(0, db_dir)
            from task_store import TaskStore
            _store_cache.append(TaskStore())
        except Exception as e:
            print(f"[警告] 任务台账不可用（task_id 链路降级，不阻塞）: {e}", file=sys.stderr)
            _store_cache.append(None)
    return _store_cache[0]


def lookup_task_id(source_id):
    """按货源ID反查最新台账任务；distribute 前可能不存在（返回 None），属正常。"""
    store = get_store()
    if not store:
        return None
    try:
        rows = store.find_by_offer(source_id)
        return rows[-1]["task_id"] if rows else None
    except Exception:
        return None


def task_log(source_id, out_dir, event, **kw):
    """按货源反查 task_id 并写一条 JSONL 事件；无任务时静默跳过。"""
    tid = lookup_task_id(source_id)
    if not tid:
        return None
    lg = TaskLogger(task_id=tid, out_dir=out_dir, quiet=True, extra={"item_id": str(source_id)})
    lg.event(event, **kw)
    lg.close()
    return tid


def read_ids(args):
    ids = []
    if args.ids:
        ids += [x.strip() for x in args.ids.split(",") if x.strip()]
    if args.ids_file:
        with open(args.ids_file, encoding="utf-8-sig") as f:
            ids += [line.strip() for line in f if line.strip()]
    return list(dict.fromkeys(ids))


def query_identity(source_id, api_args):
    data = client._post("/item/center/queryErpItemListPage", {
        "pageNo": 1, "pageSize": 10, "platNumIidList": [source_id],
    }, api_args)
    rows = [x for x in (data.get("list") or []) if str(x.get("platNumIid") or "") == source_id]
    return rows[0] if rows else None


def run_step(args, env):
    proc = subprocess.run(args, cwd=SCRIPT_DIR, env=env, text=True, capture_output=True, timeout=240)
    output = (proc.stdout + proc.stderr).strip()
    if output:
        print("   ", output[-500:].replace("\n", "\n    "), flush=True)
    return proc.returncode, output


def clamp_stock(num_iid, api_args):
    dto = client._post("/item/center/queryDetailByNumIid", {"numIid": num_iid}, api_args)
    if not dto:
        raise RuntimeError("详情为空，禁止继续")
    changed = 0
    for sku in dto.get("skus") or []:
        for field in ("quantity", "stock"):
            if field not in sku:
                continue
            try:
                value = int(float(sku.get(field) or 0))
            except (TypeError, ValueError):
                continue
            if value > 500000:
                sku[field] = 499999
                changed += 1
    if changed:
        client._post("/item/center/updateErpItemByNumIid", {
            "numIid": num_iid, "erpItemUpdateDTO": dto,
        }, api_args)
    return changed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--ids", default="")
    ap.add_argument("--ids-file", default="")
    ap.add_argument("--out", default="erp_data")
    ap.add_argument("--run-name", default=time.strftime("republish_%Y%m%d_%H%M%S"))
    ap.add_argument("--shop", default="", help="可选轻出海商户店 sellerId")
    ap.add_argument("--category-map", default="",
                    help="distribute 必填：货源ID -> {categoryIds,categoryNames} 的 JSON 文件")
    ap.add_argument("--category-default", default="",
                    help="全批同一类目时的快捷写法：'1,2,3|手机配件,手机壳,保护套'")
    ap.add_argument("--collect-wait", type=int, default=8)
    ap.add_argument("--unique-suffix", action="store_true", help="规格名加稳定数字前缀，仅用于翻译后撞名复发")
    ap.add_argument("--execute", action="store_true", help="执行写操作；缺省仅只读预检")
    args = ap.parse_args()
    ids = read_ids(args)
    if not ids:
        ap.error("需要 --ids 或 --ids-file")
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    api_args = SimpleNamespace(token="", out=args.out)
    token = client.ensure_token(api_args)

    # fail closed：旧采集箱身份存在时绝不 collect/distribute。
    existing = {}
    for sid in ids:
        item = query_identity(sid, api_args)
        if item:
            existing[sid] = {"numIid": str(item.get("numIid") or ""), "claimStatus": item.get("claimStatus")}
    if existing:
        print(json.dumps({"blocked": "OLD_COLLECTION_IDENTITY_EXISTS", "items": existing}, ensure_ascii=False, indent=1))
        print("请先在公共采集箱按货源ID精确搜索、核对行内ID后删除并复查；不要直接重采或重发。")
        return 2
    print(f"预检通过：{len(ids)} 个货源ID均无采集箱旧身份。")
    if not args.execute:
        print("dry-run：未采集、未修改、未铺货。确认后加 --execute。")
        return 0

    run_dir = os.path.abspath(os.path.join(args.out, args.run_name))
    os.makedirs(run_dir, exist_ok=False)
    env = dict(os.environ, ERP_TOKEN=token, ERP_QNQUERYSTRING=token)
    manifest = {"started_at": started_at, "source_ids": ids, "run_dir": run_dir,
                "items": [], "submitted_ids": [], "verification": "PENDING"}
    manifest_path = os.path.join(run_dir, "republish_result.json")

    def save():
        with open(manifest_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=1)

    save()
    collect_data = client._post("/item/center/batchPluginCollectItem", {"itemIdList": ids}, api_args)
    manifest["collect_response"] = collect_data
    save()
    print("collect 已提交；等待采集箱刷新", args.collect_wait, "秒")
    time.sleep(max(0, args.collect_wait))

    logs_dir = os.path.join(os.path.abspath(args.out), "logs")
    for sid in ids:
        row = {"source_id": sid, "steps": {}}
        manifest["items"].append(row)
        lg = None
        try:
            item = query_identity(sid, api_args)
            if not item or not item.get("numIid"):
                raise RuntimeError("重采后未获得新 numIid")
            num_iid = str(item["numIid"])
            row.update(num_iid=num_iid, claim_status=item.get("claimStatus"), title=item.get("title"))
            # T2：反查台账任务（此前 distribute 建过单则有；首铺时为 None，distribute 后补链）
            tid = lookup_task_id(sid)
            if tid:
                row["task_id"] = tid
                lg = TaskLogger(task_id=tid, out_dir=logs_dir, quiet=True,
                                extra={"item_id": sid})
            save()
            steps = [
                ("clean_title", ["python3", "clean_title.py", "clean", "--num-iid", num_iid]),
                ("fix_sku_names", ["python3", "fix_sku_names.py", "fix", "--num-iid", num_iid]
                 + (["--unique-suffix"] if args.unique_suffix else [])),
                # 2026-11-30 Phase 2：price_cap 为 C 类高风险（删SKU压价差）。
                # 本链路已在入口要求用户显式 --execute，视为该批次人工授权，故带 --approve；
                # 单独调用 repair_erp_item.py 时 C 类仍默认拦截。
                # T2：--out 绝对路径（run_step cwd=scripts，避免快照落 scripts/erp_data）；
                # 已有台账任务时透传 --task-id，修复事件进该任务 JSONL 链。
                ("price_cap", ["python3", "repair_erp_item.py", "--num-iid", num_iid,
                               "--erp-code", sid, "--mode", "price_cap", "--approve",
                               "--out", os.path.abspath(args.out)]
                 + (["--task-id", tid] if tid else [])),
            ]
            for name, cmd in steps:
                print(sid, name, flush=True)
                rc, output = run_step(cmd, env)
                row["steps"][name] = {"returncode": rc, "tail": output[-500:]}
                save()
                if rc != 0:
                    raise RuntimeError(name + " 失败，禁止 distribute")
                time.sleep(2)
            row["steps"]["stock_clamp"] = {"changed": clamp_stock(num_iid, api_args)}
            save()
            time.sleep(2)
            if lg:
                lg.event("repairs_done", num_iid=num_iid,
                         steps={k: v["returncode"] for k, v in row["steps"].items()})
            print(sid, "prepublish_guard", flush=True)
            rc, output = run_step(["python3", "prepublish_guard.py", "--source-ids", sid, "--out", run_dir], env)
            generic_report = os.path.join(run_dir, "prepublish_guard_report.json")
            item_report = os.path.join(run_dir, f"guard_{sid}.json")
            if os.path.exists(generic_report):
                shutil.move(generic_report, item_report)
            row["steps"]["guard"] = {"returncode": rc, "report": item_report, "tail": output[-500:]}
            row["guard_passed"] = rc == 0 and os.path.isfile(item_report)
            if rc == 0 and not row["guard_passed"]:
                row["error"] = "guard 返回 0 但报告缺失，按失败阻断"
            if lg:
                lg.event("guard", status="PASS" if row["guard_passed"] else "FAIL",
                         error_type=None if row["guard_passed"] else "GUARD_FAIL")
            save()
        except Exception as exc:
            row["error"] = str(exc)[:500]
            row["guard_passed"] = False
            if lg:
                lg.event("blocked", status="BLOCKED", error_type="RECOLLECT_FAIL",
                         error=str(exc)[:200])
            save()
            print(sid, "BLOCKED:", row["error"], flush=True)
        finally:
            if lg:
                lg.close()

    ok_ids = [x["source_id"] for x in manifest["items"] if x.get("guard_passed")]
    if ok_ids:
        # 2026-12-03：distribute 已 fail-closed 要求 --category-map，编排链必须透传
        cat_map = args.category_map
        if not cat_map and args.category_default:
            if "|" not in args.category_default:
                raise RuntimeError("--category-default 格式应为 '类目ID链|类目名称链'，含 | 分隔")
            cids, cnames = args.category_default.split("|", 1)
            os.makedirs(run_dir, exist_ok=True)
            cat_map = os.path.join(run_dir, "category_map_default.json")
            with open(cat_map, "w", encoding="utf-8") as f:
                json.dump({"*": {"categoryIds": cids.strip(), "categoryNames": cnames.strip()}},
                          f, ensure_ascii=False)
        if not cat_map:
            raise RuntimeError("缺少 --category-map / --category-default：distribute 拒绝空类目铺货；"
                               "先去 ERP 铺货弹窗选叶子类目，或全批同类目用 --category-default")
        cmd = ["python3", "erp_api_client.py", "distribute", "--ids", ",".join(ok_ids),
               "--category-map", cat_map, "--out", run_dir]
        if args.shop:
            cmd += ["--shop", args.shop]
        rc, output = run_step(cmd, env)
        manifest["distribute"] = {"returncode": rc, "tail": output[-1000:],
                                  "meaning": "HTTP success 仅表示请求被接受，不等于新任务已创建"}
        if rc == 0:
            manifest["submitted_ids"] = ok_ids
            # T2：distribute 已为本批建/重开台账任务（created→transition 在台账 events），
            # 补 submitted 事件与 task_id 进 JSONL，首铺（修复期无任务）也能还原完整链路
            for sid in ok_ids:
                t = task_log(sid, logs_dir, "republish_submitted", run=args.run_name,
                             status="SUBMITTED")
                if t:
                    for x in manifest["items"]:
                        if x["source_id"] == sid:
                            x["task_id"] = t
            manifest["task_ids"] = {x["source_id"]: x["task_id"]
                                    for x in manifest["items"] if x.get("task_id")}
        save()
    verify_cmd = (f"python3 {os.path.join(SCRIPT_DIR, 'verify_publish.py')} --ids {','.join(ids)} "
                  f"--start \"{started_at}\" --out {os.path.abspath(args.out)}")
    manifest["verify_command"] = verify_cmd
    save()
    print("提交完成，不等于验收成功。5–10 分钟后执行：\n" + verify_cmd)
    print("manifest:", manifest_path)
    failed = [x["source_id"] for x in manifest["items"] if not x.get("guard_passed")]
    return 1 if failed or not manifest["submitted_ids"] else 0


if __name__ == "__main__":
    sys.exit(main())
