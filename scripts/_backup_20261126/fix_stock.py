#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_stock.py — 把采集箱商品库存统一改成固定值（默认 9999）

为什么需要：1688 来源库存常是百万级（实测 988 万），而 Shopee 限 0–500000。
铺货若沿用"使用商品来源"，会整品失败或站级失败（prepublish_guard 的 stock_range FAIL）。
业务上不需要真实库存——轻出海是出单后采购，库存数字只用于"可售"标记，写 9999 即可。

接口（2026-11-17 实测）：
  POST /item/center/queryDetailByNumIid        拉完整 DTO
  POST /item/center/updateErpItemByNumIid      保存（**必须传完整 DTO**）

关键坑：update 只传最小字段会被后端当"新建商品"（生成新 numIid、原记录不动）。
       本脚本先 query 拉全量 → 改 skus[].quantity → 整包回提交 → 回读验证。

用法：
  python3 scripts/fix_stock.py --source-ids 740236010129 --dry-run
  python3 scripts/fix_stock.py --source-ids a,b,c --stock 9999
  python3 scripts/fix_stock.py --num-iids 1572335432674967552
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from update_erp_item import post  # noqa: E402
from off_shelf import load_token, api_post  # noqa: E402


def source_to_numiid(token, source_ids):
    """货源ID(1688 offerId) → ERP 内部 numIid"""
    r = api_post("/item/center/queryErpItemListPage",
                 {"pageNo": 1, "pageSize": 100, "platNumIidList": [str(x) for x in source_ids]}, token)
    m = {}
    if r.get("success"):
        for it in (r.get("data") or {}).get("list") or []:
            sid = str(it.get("platNumIid") or it.get("erpCode") or "")
            if sid:
                m[sid] = str(it.get("numIid"))
    return m


def get_dto(nid):
    st, r = post("/item/center/queryDetailByNumIid", {"numIid": int(nid)})
    d = r.get("data") or {}
    return d.get("erpItemUpdateDTO") or d


def main():
    ap = argparse.ArgumentParser(description="采集箱库存统一为固定值")
    ap.add_argument("--source-ids", help="1688 货源ID，逗号分隔")
    ap.add_argument("--num-iids", help="ERP 内部 numIid，逗号分隔")
    ap.add_argument("--stock", type=int, default=9999)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    targets = []
    if args.num_iids:
        targets = [x.strip() for x in args.num_iids.split(",") if x.strip()]
    elif args.source_ids:
        token = load_token()
        sids = [x.strip() for x in args.source_ids.split(",") if x.strip()]
        m = source_to_numiid(token, sids)
        for s in sids:
            if s in m:
                targets.append(m[s])
            else:
                print(f"  ! 货源 {s} 未在采集箱找到，跳过")
    else:
        print("ERROR: 需要 --source-ids 或 --num-iids", file=sys.stderr)
        sys.exit(1)

    print(f"目标 {len(targets)} 个，库存将设为 {args.stock}{'（dry-run 不写入）' if args.dry_run else ''}")
    changed, skipped, failed = 0, 0, 0
    for nid in targets:
        dto = get_dto(nid)
        if not dto:
            print(f"  {nid}: 拉详情失败")
            failed += 1
            continue
        skus = dto.get("skus") or []
        before = [s.get("quantity") for s in skus]
        if not skus:
            print(f"  {nid}: 0 个 SKU，无法设库存（需先补规格）")
            failed += 1
            continue
        if all(str(q) == str(args.stock) for q in before):
            print(f"  {nid}: 已是 {args.stock}，跳过")
            skipped += 1
            continue
        for s in skus:
            s["quantity"] = args.stock
        if args.dry_run:
            print(f"  {nid}: [dry] {len(skus)} SKU {before} → {args.stock}")
            changed += 1
            continue
        st, r = post("/item/center/updateErpItemByNumIid",
                     {"numIid": int(nid), "erpItemUpdateDTO": dto})
        if not r.get("success"):
            print(f"  {nid}: ✗ 提交失败 {r.get('errorMessage')}")
            failed += 1
            continue
        time.sleep(1)
        d2 = get_dto(nid)
        after = [s.get("quantity") for s in (d2.get("skus") or [])]
        ok = all(str(q) == str(args.stock) for q in after) and len(after) == len(before)
        print(f"  {nid}: {'✓' if ok else '✗'} {len(after)} SKU {before} → {after}")
        print(f"      标题未被改动: {str(d2.get('title'))[:34]}")
        changed += 1 if ok else 0
        failed += 0 if ok else 1

    print(f"\n完成：变更 {changed}，跳过 {skipped}，失败 {failed}")
    sys.exit(0 if failed == 0 else 1)


if __name__ == "__main__":
    main()
