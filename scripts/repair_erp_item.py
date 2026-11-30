#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
repair_erp_item.py — 采集箱商品结构修复（2026-11-30 企业级改造 Phase 2 加固版）

模式与旧版一致：single_tier / fill_pic / price_cap / fix_imgs / unify_pic
（旧版逐 mode 行为与风险审计结论见 docs/CODE_AUDIT.md 第 5 节）。

新增安全约束（任务书 4.1-4.5）：
  --dry-run      拉详情→跑修复→输出拟修改字段/前后差异/风险等级/验证结果，**不调写接口**
  风险分级       fill_pic=A 低风险；fix_imgs/title=B 中风险；
                 single_tier/price_cap/unify_pic=C 高风险——默认拒绝，须 --approve 人工确认
  修复前快照     原始 DTO 落 erp_data/repair_snapshots/（剔除认证字段，不覆盖历史）
  repair_diff    拟修改字段 diff 落 <out>/repair_diff_<numIid>_<时间>.json
  修复后验证     独立业务校验（validate_repair），API success ≠ 修复成功；
                 验证不通过 → 非零退出并提示回滚路径（快照在手，update 回写快照可恢复）

用法：
  python3 repair_erp_item.py --num-iid <ID> --erp-code <code> --mode fix_imgs --dry-run
  python3 repair_erp_item.py --num-iid <ID> --erp-code <code> --mode single_tier --approve
退出码：0=成功且验证通过；1=验证失败/写失败；2=风险拦截未批准；3=数据拉取失败
"""
import json, os, sys, time, urllib.request

BASE = "https://erp.kuaidizs.cn"

# 2026-11-30 企业级改造 Phase 1：token/请求收口（写接口超时不重放）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from erp_auth import get_token  # noqa: E402
from erp_client import get_default_client, make_erp_post  # noqa: E402
from repair_safety import (RISK_LEVELS, repair_plan, validate_repair, risk_gate,  # noqa: E402
                           make_snapshot, save_snapshot)


def _token():
    return get_token()


post = make_erp_post(get_default_client(min_interval=1.2))

def query_detail(num_iid):
    st, resp = post("/item/center/queryDetailByNumIid", {"numIid": num_iid})
    if st != 200 or not (resp.get("data") or {}):
        print(f"[warn] queryDetail {num_iid}: {json.dumps(resp, ensure_ascii=False)[:200]}",
              file=sys.stderr)
        return None
    return resp["data"]


def _jpeg_size(data):
    """从 JPEG 字节流解析宽高（找 SOF0/SOF2 段）"""
    i = 2
    n = len(data)
    while i + 9 < n:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i+1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
            h = (data[i+5] << 8) | data[i+6]
            w = (data[i+7] << 8) | data[i+8]
            return w, h
        seg_len = (data[i+2] << 8) | data[i+3]
        i += 2 + seg_len
    return None


def _img_ratio(url):
    """下载图片头部解析宽高比；失败返回 None（不拦截）"""
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-65535"})
        with urllib.request.urlopen(req, timeout=15) as r:
            head = r.read(65536)
        w, h = _jpeg_size(head)
        if w and h and h > 0:
            return w / h
    except Exception:
        pass
    return None


def _get_dto(num_iid):
    """queryDetail 返回体既可能是 DTO 本身也可能包了一层 erpItemUpdateDTO。"""
    d = query_detail(num_iid)
    if not d:
        return None
    return d.get("erpItemUpdateDTO") or d


def repair(num_iid, erp_code, mode, keep_title=None, dry_run=False,
           approve=False, out_dir="erp_data"):
    """带安全约束的修复主流程。返回 (ok, msg, report)。"""
    report = {"num_iid": str(num_iid), "erp_code": erp_code, "repair_mode": mode,
              "risk_level": RISK_LEVELS.get(mode, "medium"), "dry_run": dry_run,
              "approved": approve, "changes": [], "validation": None,
              "snapshot": None, "submitted": False}

    allowed, gate_msg = risk_gate(mode, approve or dry_run)
    report["gate"] = gate_msg
    if not allowed:
        return False, f"高风险拦截：{gate_msg}", report  # 调用方按退出码 2 处理
    # dry-run 对 C 类放行只算 diff（不写），但明确标注仍需审批
    if dry_run and report["risk_level"] == "high":
        report["requires_approval"] = True

    dto = _get_dto(num_iid)
    if dto is None:
        return False, "详情拉取失败", report
    before = json.loads(json.dumps(dto, ensure_ascii=False))  # 独立副本供验证对比

    new_dto, changes, notes = repair_plan(mode, dto, img_ratio_fn=_img_ratio,
                                          keep_title=keep_title)
    report["changes"] = changes
    report["notes"] = notes
    if not changes and mode != "fill_pic":
        return True, f"无需修改（{'；'.join(notes) or 'diff 为空'}）", report

    snap, _digest = make_snapshot(num_iid, mode, before,
                                  reason=f"repair {mode} ({'dry-run' if dry_run else 'apply'})")
    snap_path = save_snapshot(snap, out_dir)
    report["snapshot"] = snap_path

    ts = time.strftime("%Y%m%d_%H%M%S")
    diff_path = os.path.join(out_dir, f"repair_diff_{num_iid}_{ts}.json")
    diff = {"item_id": str(num_iid), "offer_id": erp_code, "repair_mode": mode,
            "risk_level": report["risk_level"], "dry_run": dry_run,
            "requires_approval": report["risk_level"] == "high",
            "approved": approve, "changes": changes, "created_at": ts}
    os.makedirs(out_dir, exist_ok=True)
    with open(diff_path, "w", encoding="utf-8") as f:
        json.dump(diff, f, ensure_ascii=False, indent=1)
    report["diff"] = diff_path

    if dry_run:
        report["validation"] = validate_repair(mode, before, new_dto)
        v = report["validation"]
        return v["passed"], ("DRY-RUN 未写接口；拟改 %d 处；验证 %s%s" %
                             (len(changes), "PASS" if v["passed"] else "FAIL",
                              "" if v["passed"] else " → " + "; ".join(v["errors"][:3]))), report

    st, resp = post("/item/center/updateErpItemByNumIid",
                    {"numIid": num_iid, "erpItemUpdateDTO": new_dto})
    if resp.get("_recovery_required"):
        # 写请求超时：服务端可能已保存——回读判定实际状态，绝不盲目重提交
        time.sleep(3)
        chk = _get_dto(num_iid)
        state = "已生效" if chk and json.dumps(chk, ensure_ascii=False, sort_keys=True) != json.dumps(before, ensure_ascii=False, sort_keys=True) else "未生效或无法判定"
        return False, (f"写请求超时（服务端状态未知），回读判定：{state}。"
                       f"不要直接重跑——确认未生效后手动重试；快照 {snap_path}"), report
    if st != 200 or not resp.get("success"):
        return False, json.dumps(resp, ensure_ascii=False)[:300], report
    report["submitted"] = True

    time.sleep(2)
    after = _get_dto(num_iid)
    if not after:
        return False, "提交成功但回读失败（修复结果未验证，禁止进入发布）", report
    report["validation"] = validate_repair(mode, before, after)
    v = report["validation"]
    if not v["passed"]:
        return False, ("已提交但修复后验证 FAIL → %s；回滚：用快照 original_dto 走 update_erp_item "
                       "整包回写（%s）" % ("; ".join(v["errors"][:3]), snap_path)), report
    return True, f"ok（修改 {len(changes)} 处，验证 PASS，快照 {snap_path}）", report


def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--num-iid", required=True)
    p.add_argument("--erp-code", required=True)
    p.add_argument("--mode", required=True, choices=["single_tier", "fill_pic", "price_cap", "fix_imgs", "unify_pic"])
    p.add_argument("--keep-title", default=None)
    p.add_argument("--dry-run", action="store_true", help="只算 diff 与验证，不调写接口")
    p.add_argument("--approve", action="store_true", help="高风险（C类）修复的人工批准位")
    p.add_argument("--out", default="erp_data")
    p.add_argument("--task-id", default=None, help="关联台账任务，写 JSONL 链路日志")
    a = p.parse_args()
    logger = None
    if a.task_id:
        from task_logger import TaskLogger
        logger = TaskLogger(task_id=a.task_id, out_dir=os.path.join(a.out, "logs"),
                            quiet=True, extra={"item_id": a.num_iid})
    ok, msg, report = repair(a.num_iid, a.erp_code, a.mode, a.keep_title,
                             dry_run=a.dry_run, approve=a.approve, out_dir=a.out)
    if logger:
        logger.event("repair_completed", status="DRY_RUN" if a.dry_run else
                     ("PASS" if ok else "FAIL"), error_type=None if ok else "REPAIR_FAIL",
                     repair_mode=a.mode, risk_level=report.get("risk_level"))
        logger.close()
    print(("OK " if ok else "FAIL"), a.num_iid, a.erp_code, a.mode,
          f"[{report['risk_level']}]", "|", msg)
    v = report.get("validation")
    if v:
        for c in v["checks"]:
            print(f"   - {c['name']}: {'PASS' if c['passed'] else 'FAIL'}"
                  + ("" if c["passed"] else f" {c.get('detail','')}"))
    if ok:
        rc = 0
    elif "高风险拦截" in msg:
        rc = 2
    elif "详情拉取失败" in msg:
        rc = 3
    else:
        rc = 1
    sys.exit(rc)


if __name__ == "__main__":
    main()
