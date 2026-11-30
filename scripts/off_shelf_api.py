#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
off_shelf_api.py — Shopee 轻出海批量下架（接口版，含排队容忍与状态验收）

为什么要有这个脚本：下架的坑不在接口本身，在"怎么判断成功"。
  · 提交返回 success:true 只代表入队，不代表已下架
  · progress=0 持续数分钟是排队，不是失败（实测 16 行约 3 分钟、34 行约 4 分钟）
  · 重复提交会返回 "上次操作还未结束,请勿重复提交"（并发保护，不是错误）
  · cacheKey 按用户固定复用，不能凭它判断是否新建任务
  · 唯一可信验收 = 重拉 approveStatus=onsale 的列表，看目标 numIid 是否消失
细节见 references/off-shelf.md 第 5 / 5.1 节。

输入：ERP 在线行的 numIid（不是货源ID、不是 outerId）

用法：
  # 1) 预检（默认，只读）：拉在线列表，报告哪些 ID 可下架、哪些不在售
  python3 scripts/off_shelf_api.py --ids-file ./to_off.txt
  python3 scripts/off_shelf_api.py --csv ./50品下架清单.csv --col erp_numIid

  # 2) 真下架（写操作，必须显式 --execute）
  python3 scripts/off_shelf_api.py --ids-file ./to_off.txt --execute
  python3 scripts/off_shelf_api.py --ids-file ./to_off.txt --execute --batch 30 --timeout 600

退出码：0 = 全部目标已确认下架；1 = 有残留或参数/接口异常。
"""
import argparse
import csv
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from off_shelf import load_token, api_post  # noqa: E402

PAGE_SIZE = 100
DEFAULT_SELLER = os.environ.get("ERP_SELLER_ID", "")


def fetch_onsale(token, seller_id, approve="onsale"):
    """拉全量在线行。结束条件只用本页条数，不信 total（实测会返回 0 / 偏大 / 偏小）。"""
    rows, page = [], 1
    while True:
        body = {"platformList": ["shopees"], "sellerIdList": [seller_id],
                "pageNo": page, "pageSize": PAGE_SIZE, "itemType": 1,
                "approveStatus": approve}
        r = api_post("/bhd/item/sysItem/listOfItemRelationPlatformItemView", body, token)
        if not r.get("success"):
            raise RuntimeError(f"拉列表失败({approve}): {r.get('errorMessage')}")
        lst = (r.get("data") or {}).get("list") or []
        if not lst:
            break
        rows.extend(lst)
        if len(lst) < PAGE_SIZE:
            break
        page += 1
        if page > 100:
            raise RuntimeError("分页超过 100 页，疑似接口异常，已中止")
        time.sleep(0.5)
    return rows


def submit(token, seller_id, num_iids):
    body = {"list": [{"numIid": str(n), "sellerId": str(seller_id), "platform": "shopees"}
                     for n in num_iids],
            "ops": "DOWN_SHELF"}
    return api_post("/item/item/itemBatchUpDownShelf", body, token)


def wait_done(token, cache_key, timeout=480, interval=15):
    """轮询到 progress=100。progress=0 属正常排队，不判失败。"""
    waited = 0
    last = None
    while waited < timeout:
        time.sleep(interval)
        waited += interval
        p = api_post("/item/async/getProgress", {"asyncCode": cache_key}, token)
        d = p.get("data") or {}
        prog = d.get("progress")
        if str(prog) != str(last):
            print(f"    progress={prog}（{waited}s）", flush=True)
            last = prog
        if str(prog) == "100":
            res = d.get("result") or {}
            return True, res
    return False, {}


def main():
    ap = argparse.ArgumentParser(description="Shopee轻出海批量下架（接口版）")
    ap.add_argument("--ids", help="numIid 逗号分隔")
    ap.add_argument("--ids-file", help="每行一个 numIid（支持 CSV 首列）")
    ap.add_argument("--csv", help="从 CSV 取列")
    ap.add_argument("--col", default="erp_numIid", help="CSV 列名，默认 erp_numIid")
    ap.add_argument("--seller", default=DEFAULT_SELLER, help="轻出海商户店 sellerId")
    ap.add_argument("--batch", type=int, default=40, help="每批提交数量，默认 40")
    ap.add_argument("--timeout", type=int, default=480, help="单批最长等待秒数，默认 480")
    ap.add_argument("--execute", action="store_true", help="真正提交下架（默认仅预检）")
    ap.add_argument("--out", help="结果 JSON 路径")
    args = ap.parse_args()

    if not args.seller:
        print("ERROR: 缺 --seller（轻出海商户店 sellerId）或环境变量 ERP_SELLER_ID", file=sys.stderr)
        sys.exit(1)

    ids = []
    if args.ids:
        ids = [x.strip() for x in args.ids.split(",") if x.strip()]
    elif args.ids_file:
        with open(args.ids_file, encoding="utf-8-sig") as f:
            for line in f:
                v = line.strip().split(",")[0].strip()
                if v and not v.lower().startswith(("erp_numiid", "numiid", "序号")):
                    if v.isdigit():
                        ids.append(v)
    elif args.csv:
        with open(args.csv, encoding="utf-8-sig") as f:
            ids = [str(r[args.col]).strip() for r in csv.DictReader(f) if str(r.get(args.col, "")).strip().isdigit()]
    else:
        print("ERROR: 需要 --ids / --ids-file / --csv 之一", file=sys.stderr)
        sys.exit(1)

    ids = list(dict.fromkeys(ids))  # 去重保序
    token = load_token()

    print(f"[1/3] 拉当前在线列表 ...")
    onsale = fetch_onsale(token, args.seller)
    live = {str(x.get("numIid")) for x in onsale}
    print(f"  在线 {len(onsale)} 条（去重后 numIid {len(live)} 个）")

    targets = [i for i in ids if i in live]
    absent = [i for i in ids if i not in live]
    print(f"[2/3] 目标 {len(ids)} 个 → 在售可下架 {len(targets)}，不在售跳过 {len(absent)}")
    if absent:
        print(f"  跳过: {','.join(absent[:10])}{' ...' if len(absent) > 10 else ''}")
    if not targets:
        print("没有可下架的目标，退出。")
        sys.exit(0)

    if not args.execute:
        print("\n[3/3] 预检模式（未下架）。确认无误后加 --execute 执行。")
        for i in targets[:20]:
            t = next((x for x in onsale if str(x.get("numIid")) == i), {})
            print(f"  {i} | {str(t.get('itemTitle') or t.get('title') or '')[:50]}")
        if len(targets) > 20:
            print(f"  ... 共 {len(targets)} 个")
        sys.exit(0)

    print(f"\n[3/3] 开始下架，共 {len(targets)} 个，每批 {args.batch}")
    results = {}
    for bi in range(0, len(targets), args.batch):
        chunk = targets[bi:bi + args.batch]
        no = bi // args.batch + 1
        print(f"\n  批次 {no}: 提交 {len(chunk)} 个")
        r = submit(token, args.seller, chunk)
        ck = (r.get("data") or {}).get("cacheKey")
        if not ck:
            msg = r.get("errorMessage") or ""
            if "还未结束" in msg:
                print(f"    ⚠ 上一任务仍在跑（{msg}），等 60s 后不重投，直接进入验收")
                time.sleep(60)
            else:
                print(f"    ✗ 提交失败: {msg}，本批跳过")
                for c in chunk:
                    results[c] = "submit_failed"
                continue
        else:
            ok, res = wait_done(token, ck, timeout=args.timeout)
            print(f"    批结果: success={res.get('successSize')} fail={res.get('failSize')}" if ok
                  else f"    ⚠ 轮询超时，转状态验收")
        # 每批都用真实状态验收，不看 successSize
        now = {str(x.get("numIid")) for x in fetch_onsale(token, args.seller)}
        for c in chunk:
            results[c] = "offshelved" if c not in now else "still_onsale"
        print(f"    验收: 已下架 {sum(1 for c in chunk if results[c]=='offshelved')}/{len(chunk)}")

    final = {str(x.get("numIid")) for x in fetch_onsale(token, args.seller)}
    done = [k for k, v in results.items() if v == "offshelved"]
    left = [k for k in targets if k in final]
    print(f"\n=== 汇总 ===")
    print(f"  在线总数: {len(onsale)} → {len(final)}")
    print(f"  确认下架: {len(done)} / 目标 {len(targets)}")
    if left:
        print(f"  仍在售 {len(left)}: {','.join(left[:10])}")

    if args.out:
        json.dump({"before": len(onsale), "after": len(final), "results": results,
                   "still_onsale": left, "absent": absent},
                  open(args.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"  结果写入 {args.out}")

    sys.exit(0 if not left else 1)


if __name__ == "__main__":
    main()
