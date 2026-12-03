#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""up_shelf.py — Shopee 轻出海批量「上架」（off_shelf_api 的反向）

背景：2026-12-01 线上商品标题批量整改后，被下架的商品需要恢复上架。
ERP「批量修改」菜单里有「批量上架」入口，对应同一接口 `itemBatchUpDownShelf`，
ops 取 `UP_SHELF`（推断值，首次运行会打印接口原文返回，如报 ops 非法则从 UI 抓真实值）。

用法：
  python3 up_shelf.py --ids-file ids.txt --seller <sellerId>            # 预检
  python3 up_shelf.py --ids-file ids.txt --seller <sellerId> --execute  # 执行
"""
import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from off_shelf_api import api_post, submit as _down_submit, wait_done, fetch_onsale, load_token  # noqa: E402

OPS = "UP_SHELF"


def fetch_instock(token, seller_id):
    """拉已下架列表（approveStatus=instock），结构同 onsale。"""
    rows, page = [], 1
    while True:
        body = {"platformList": ["shopees"], "sellerIdList": [str(seller_id)],
                "pageNo": page, "pageSize": 100, "itemType": 1, "approveStatus": "instock"}
        r = api_post("/bhd/item/sysItem/listOfItemRelationPlatformItemView", body, token)
        data = r.get("data") or {}
        lst = data.get("list") or []
        rows.extend(lst)
        if len(lst) < 100 or page > 100:
            break
        page += 1
        time.sleep(0.5)
    return rows


def submit_up(token, seller_id, num_iids):
    body = {"list": [{"numIid": str(n), "sellerId": str(seller_id), "platform": "shopees"}
                     for n in num_iids],
            "ops": OPS}
    return api_post("/item/item/itemBatchUpDownShelf", body, token)


def main():
    ap = argparse.ArgumentParser(description="Shopee轻出海批量上架（接口版）")
    ap.add_argument("--ids", help="numIid 逗号分隔")
    ap.add_argument("--ids-file", help="每行一个 numIid")
    ap.add_argument("--csv", help="从 CSV 取列")
    ap.add_argument("--col", default="erp_numIid")
    ap.add_argument("--seller", required=True)
    ap.add_argument("--batch", type=int, default=40)
    ap.add_argument("--timeout", type=int, default=480)
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args()

    ids = []
    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    elif args.ids_file:
        with open(args.ids_file, encoding="utf-8-sig") as f:
            ids = [l.strip().split(",")[0] for l in f if l.strip().split(",")[0].isdigit()]
    elif args.csv:
        with open(args.csv, encoding="utf-8-sig") as f:
            ids = [str(r[args.col]).strip() for r in csv.DictReader(f) if str(r.get(args.col, "")).strip().isdigit()]
    else:
        sys.exit("ERROR: 需要 --ids / --ids-file / --csv")
    ids = list(dict.fromkeys(ids))
    token = load_token()

    print("[1/3] 拉已下架列表 ...")
    instock = fetch_instock(token, args.seller)
    parked = {str(x.get("numIid")) for x in instock}
    print(f"  已下架 {len(instock)} 条（去重 {len(parked)}）")

    targets = [i for i in ids if i in parked]
    print(f"[2/3] 目标 {len(ids)} → 可上架 {len(targets)}，不在已下架 {len(ids) - len(targets)}")
    if not targets:
        print("没有可上架目标，退出。")
        return
    if not args.execute:
        print("\n[3/3] 预检模式（未上架）。加 --execute 执行。")
        for i in targets[:20]:
            t = next((x for x in instock if str(x.get("numIid")) == i), {})
            print(f"  {i} | {(t.get('title') or '')[:50]}")
        return

    print(f"\n[3/3] 开始上架，共 {len(targets)}，每批 {args.batch}")
    results = {}
    for n in range(0, len(targets), args.batch):
        chunk = targets[n:n + args.batch]
        print(f"\n  批次 {n // args.batch + 1}: 提交 {len(chunk)} 个")
        r = submit_up(token, args.seller, chunk)
        print(f"    返回: {json.dumps(r, ensure_ascii=False)[:300]}")
        cache_key = (r.get("data") or {}).get("cacheKey") or (r.get("data") or {}).get("asyncCode")
        if cache_key:
            wait_done(token, cache_key, timeout=args.timeout)
        time.sleep(2)

    now = {str(x.get("numIid")) for x in fetch_onsale(token, args.seller)}
    ok = [i for i in targets if i in now]
    print(f"\n=== 汇总 ===\n  确认上架 {len(ok)}/{len(targets)}")
    if args.out:
        json.dump({"ok": ok, "fail": [i for i in targets if i not in now]},
                  open(args.out, "w"), ensure_ascii=False, indent=1)
        print(f"  明细 -> {args.out}")


if __name__ == "__main__":
    main()
