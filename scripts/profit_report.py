#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""轻出海利润/出单报表（只读接口）

用途：拿"我自己出了几单、卖了多少、成本多少"的真实数据，替代需要人工抄的
Shopee 轻出海后台看板。回答的是"我的店有没有单"，不是"这个品在市场上卖不卖得动"。

接口来源：快递助手ERP跨境版前端 1.5.1 静态包实证
  POST /aftersale/queryDailyProfitReport
  body: pageNo/pageSize/startTime/endTime/queryTimeType/multiShopS

关键参数（实测踩坑）：
  - queryTimeType: 1=付款 2=发货 3=结束。1 在跨境域返回 data=null，用 2 或 3。
  - 店铺参数必须叫 multiShopS: [{platform:"shopees", sellerId:"<轻出海商户店 sellerId>"}]
    用 shopList / shopIdList / platformShopS 一律报"平台店铺不能为空"。
  - 必须带 appType:3 头，否则打到国内数据域。

口径警告：
  - 返回 complete=false 表示报表完整性未被后端确认，此时全 0 不能单独当"零出单"铁证，
    要与 ERP 界面「跨境-报表-销售毛利报表」同区间显示交叉核对。
  - 仅读，不写，不改任何数据。

用法：
  python3 scripts/profit_report.py --start 2026-09-01 --end 2026-11-16 --out ./erp_data
  python3 scripts/profit_report.py --seller-id 179168699243081 --months 3
  python3 scripts/profit_report.py --all-shops          # 逐店跑（含站点授权店）
"""
import argparse
import csv
import json
import os
import pathlib
import ssl
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta

BASE = "https://erp.kuaidizs.cn"
TIMEOUT = 30


def get_token():
    tok = os.environ.get("ERP_QNQUERYSTRING", "").strip()
    if tok:
        return tok
    p = pathlib.Path.home() / ".workbuddy" / "secrets" / "erp_qnquerystring"
    if p.exists():
        return p.read_text().strip()
    legacy = pathlib.Path(__file__).parent / "erp_token.txt"
    if legacy.exists():
        return legacy.read_text().strip()
    sys.exit("[err] 找不到 token：设置 ERP_QNQUERYSTRING 或写入 ~/.workbuddy/secrets/erp_qnquerystring")


TOKEN = get_token()


def call(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json;charset=UTF-8",
            "qnquerystring": TOKEN,
            "appType": "3",
            "User-Agent": "Mozilla/5.0",
        },
        method="POST",
    )
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    raw = urllib.request.urlopen(req, timeout=TIMEOUT, context=ctx).read().decode()
    return json.loads(raw)


def get_shops(platform="shopees"):
    rows, page = [], 1
    while True:
        r = call("/index/platformShop/getPlatformShops",
                 {"pageNo": page, "pageSize": 50, "platform": platform})
        lst = ((r.get("data") or {}).get("list")) or []
        rows.extend(lst)
        if len(lst) < 50:
            break
        page += 1
        time.sleep(1.0)
    return rows


def shop_key(s):
    return {
        "platform": s.get("platform") or "shopees",
        "sellerId": str(s.get("sellerId")),
        "sellerNick": s.get("sellerNick"),
        "shopType": s.get("shopType"),
        "region": (s.get("extendInfo") or {}).get("region"),
        "status": s.get("status"),
        "tokenStatus": s.get("tokenStatus"),
        "enableStatus": s.get("enableStatus"),
    }


def query_report(shop, start, end, time_type=3, page_size=30):
    body = {
        "pageNo": 1,
        "pageSize": page_size,
        "startTime": f"{start} 00:00:00",
        "endTime": f"{end} 23:59:59",
        "queryTimeType": time_type,
        "multiShopS": [{"platform": shop["platform"], "sellerId": shop["sellerId"]}],
    }
    r = call("/aftersale/queryDailyProfitReport", body)
    if not r.get("success") and r.get("data") is None:
        return {"_error": r.get("errorMessage") or str(r)[:200]}
    return r.get("data") or {}


FIELDS = [
    ("tidCount", "订单数"),
    ("subOrderCount", "子订单数"),
    ("salesQuantity", "销量"),
    ("income", "销售额"),
    ("payment", "买家实付"),
    ("productCost", "商品成本"),
    ("postCost", "物流成本"),
    ("fee", "平台费用"),
    ("platformServiceFee", "平台服务费"),
    ("otherCost", "其他成本"),
    ("actualCost", "总成本"),
    ("operationGrossProfit", "经营毛利"),
    ("netSalesProfit", "净利"),
    ("netSalesProfitMargin", "净利率%"),
    ("refundAmount", "退款金额"),
    ("complete", "报表完整"),
]


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", help="YYYY-MM-DD")
    ap.add_argument("--end", help="YYYY-MM-DD")
    ap.add_argument("--months", type=int, default=0, help="最近 N 个月（与 --start 二选一）")
    ap.add_argument("--seller-id", default="", help="指定轻出海商户店 sellerId，默认自动取 SHOPEE_MERCHANT")
    ap.add_argument("--all-shops", action="store_true", help="逐店跑全部 shopees 店")
    ap.add_argument("--time-type", type=int, default=3, choices=[1, 2, 3], help="1付款 2发货 3结束")
    ap.add_argument("--out", default="./erp_data")
    args = ap.parse_args()

    today = date.today()
    end = args.end or today.isoformat()
    if args.start:
        start = args.start
    else:
        m = args.months or 3
        start = (today - timedelta(days=30 * m)).isoformat()

    shops = [shop_key(s) for s in get_shops("shopees")]
    if args.seller_id:
        shops = [s for s in shops if s["sellerId"] == str(args.seller_id)]
    elif not args.all_shops:
        merchants = [s for s in shops if s["shopType"] == "SHOPEE_MERCHANT"]
        shops = merchants or shops[:1]

    if not shops:
        sys.exit("[err] 没有匹配的轻出海商户店，检查 --seller-id 或店铺授权状态")

    print(f"[info] 区间 {start} ~ {end}  queryTimeType={args.time_type}")
    outdir = pathlib.Path(args.out)
    outdir.mkdir(parents=True, exist_ok=True)
    rows, total_orders = [], 0

    for s in shops:
        d = query_report(s, start, end, args.time_type)
        if "_error" in d:
            print(f"[err] {s['sellerNick']}: {d['_error']}")
            continue
        row = {k: v for k, v in s.items()}
        for k, _ in FIELDS:
            row[k] = d.get(k)
        row["完整标记"] = "FALSE-需人工核对" if d.get("complete") is False else "ok"
        rows.append(row)
        total_orders += num(d.get("tidCount"))
        print(f"[ok] {s['sellerNick']}: 订单 {d.get('tidCount')} | 销量 {d.get('salesQuantity')} "
              f"| 销售额 {d.get('income')} | 毛利 {d.get('operationGrossProfit')} "
              f"| compete={d.get('complete')}")
        time.sleep(1.0)

    if not rows:
        sys.exit("[err] 全部店铺查询失败，检查 token 是否过期（exp 到期返 703）")

    csv_path = outdir / "profit_report.csv"
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    json_path = outdir / "profit_report.json"
    json_path.write_text(json.dumps({"start": start, "end": end,
                                     "queryTimeType": args.time_type, "shops": rows},
                                    ensure_ascii=False, indent=1), encoding="utf-8")

    print(f"\n[summary] 覆盖店铺 {len(rows)} 家，合计订单 {int(total_orders)}")
    print(f"[out] {csv_path}\n[out] {json_path}")
    if any(r["完整标记"].startswith("FALSE") for r in rows):
        print("[warn] 有店铺 complete=false：全 0 不能单独判定零出单，"
              "需到 ERP「跨境-报表-销售毛利报表」同区间对比一次")
    if total_orders == 0:
        print("[warn] 本区间 0 单。先确认商品是否真的在线（sites 命令查站点级状态），"
              "再谈选品；在线且 0 单才指向选品/价格带问题")


if __name__ == "__main__":
    main()
