#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
off_shelf.py — Shopee轻出海商品批量下架工具

用途：批量下架ERP中已上架的Shopee轻出海商品（来源价过低、价格倒挂、零出单等）。

流程：
  1. 读取待下架货源ID列表（文件或命令行参数）
  2. 调用queryLogs接口拉取发布记录，建立 货源ID → platformItemId 映射
  3. 输出platformItemId列表（JSON格式），供浏览器UI操作使用

用法：
  python3 off_shelf.py --ids 537121808435,616863986230          # 命令行传ID
  python3 off_shelf.py --ids-file ./to_remove.txt                 # 从文件读取（每行一个）
  python3 off_shelf.py --ids-file ./to_remove.txt --out ./off_shelf_result.json

输出：
  --out 指定的JSON文件，格式：
  {
    "matched": {"货源ID": "platformItemId", ...},
    "unmatched": ["货源ID1", "货源ID2", ...],
    "platform_ids": ["pid1", "pid2", ...]
  }

后续操作：
  拿到platform_ids后，通过browser_use在ERP在线商品页逐个搜索商品ID→勾选→批量下架。
  关键注意事项见 references/off-shelf.md。

注意：
  - 下架API（POST /item/item/itemBatchUpDownShelf）参数格式未完全搞通，
    试了ops数组各种字段组合都返回500系统异常，目前只能通过UI操作。
  - UI操作每个商品约15-20秒，批量44个约需10-15分钟。
"""
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error

BASE = "https://erp.kuaidizs.cn"
TOKEN_FILE = os.path.join(os.path.dirname(__file__), "erp_token.txt")
SECRETS_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")


def load_token():
    env = os.environ.get("ERP_QNQUERYSTRING") or os.environ.get("ERP_TOKEN")
    if env:
        return env.strip()
    if os.path.exists(SECRETS_FILE):
        with open(SECRETS_FILE, encoding="utf-8") as f:
            return f.read().strip()
    if os.path.exists(TOKEN_FILE):
        with open(TOKEN_FILE, encoding="utf-8") as f:
            return f.read().strip()
    print("ERROR: 找不到token，请先运行 erp_api_client.py token set --token <JWT>", file=sys.stderr)
    sys.exit(1)


def api_post(path, body, token):
    url = BASE + path
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("appType", "3")
    req.add_header("qnquerystring", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"success": False, "errorMessage": f"HTTP {e.code}", "data": None}
    except Exception as e:
        return {"success": False, "errorMessage": str(e), "data": None}


def build_mapping(token, source_ids):
    """从queryLogs拉取成功发布记录，建立货源ID→platformItemId映射"""
    all_items = []
    page = 1
    # 时间范围：最近1个月（接口限制≤31天）
    end = time.strftime("%Y-%m-%d 23:59:59")
    start = time.strftime("%Y-%m-%d 00:00:00", time.localtime(time.time() - 30 * 86400))

    while True:
        body = {
            "pageNo": page, "pageSize": 100,
            "startTime": start, "endTime": end,
            "fromPlatformList": ["1688"],
            "toPlatformList": ["shopees"],
            "status": "success"
        }
        result = api_post("/item/distribute/queryLogs", body, token)
        if not result.get("success"):
            print(f"ERROR: queryLogs失败: {result.get('errorMessage')}", file=sys.stderr)
            sys.exit(1)
        data = result.get("data", {}) or {}
        lst = data.get("list", [])
        total = data.get("total", 0)
        all_items.extend(lst)
        print(f"  拉取发布记录 第{page}页: {len(lst)}条，累计{len(all_items)}/{total}")
        if len(all_items) >= total or not lst:
            break
        page += 1
        time.sleep(1)

    mapping = {}
    for item in all_items:
        sid = str(item.get("itemId", ""))
        pid = str(item.get("platformItemId", ""))
        if sid and pid:
            mapping[sid] = pid
    return mapping


def main():
    ap = argparse.ArgumentParser(description="Shopee轻出海批量下架工具")
    ap.add_argument("--ids", help="待下架货源ID，逗号分隔")
    ap.add_argument("--ids-file", help="从文件读取货源ID（每行一个）")
    ap.add_argument("--out", default="./off_shelf_result.json", help="输出JSON文件路径")
    args = ap.parse_args()

    source_ids = []
    if args.ids:
        source_ids = [s.strip() for s in args.ids.split(",") if s.strip()]
    elif args.ids_file:
        with open(args.ids_file) as f:
            source_ids = [line.strip() for line in f if line.strip()]
    else:
        ap.error("请提供 --ids 或 --ids-file")

    print(f"待下架货源ID: {len(source_ids)} 个")

    token = load_token()
    print("拉取发布记录，建立映射...")
    mapping = build_mapping(token, source_ids)
    print(f"映射表: {len(mapping)} 个货源ID → platformItemId")

    matched = {}
    unmatched = []
    for sid in source_ids:
        if sid in mapping:
            matched[sid] = mapping[sid]
        else:
            unmatched.append(sid)

    result = {
        "matched": matched,
        "unmatched": unmatched,
        "platform_ids": list(matched.values())
    }

    with open(args.out, "w") as f:
        json.dump(result, f, indent=2, ensure_ascii=False)

    print(f"\n匹配成功: {len(matched)} 个")
    print(f"未匹配: {len(unmatched)} 个")
    if unmatched:
        print(f"未匹配ID: {unmatched[:10]}")
    print(f"\nplatformItemId列表（共{len(matched)}个）:")
    print(result["platform_ids"])
    print(f"\n结果已保存到: {args.out}")
    print(f"\n下一步：通过browser_use在ERP在线商品页逐个搜索商品ID→勾选→批量下架")


if __name__ == "__main__":
    main()
