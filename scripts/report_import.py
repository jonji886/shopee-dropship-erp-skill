#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
report_import.py — 把 ERP 跨境版「销售毛利润报表」的数据灌回 backflow 台账（2026-12-03 新增）

为什么需要：Shopee 卖家后台登录受限，曝光/点击不可得；但 ERP 跨境版
`#/cross/report/grossProfit` 有「按订单/按订单商品」维度，含订单数、销量、
订单金额、成本、利润、利润率——比曝光更贴近业务目标。曝光退出判定链，
订单/利润成为唯一决策输入（见 backflow.judge_row）。

用法：
  1) 在 ERP 跨境版打开 #/cross/report/grossProfit，切到「按订单商品」，
     选日期窗（建议覆盖发布日 +20 天），把表格导出/复制成 CSV（或粘贴存 csv）。
  2) 跑：
     python3 scripts/report_import.py --input /path/report.csv --stage t20 --dry-run
     python3 scripts/report_import.py --input /path/report.csv --stage t20

列名容错：按别名匹配中英文表头，缺列只写有的字段，绝不把空值当 0。
匹配顺序：货源ID 精确 → 商品名唯一包含匹配 → 跳过并报告（不猜、不覆盖）。

硬约束：
  - 只写 backflow.csv 里已有的行，不新增行（新发布品仍由 sync 负责）
  - 命中即写 data_source=erp_report
  - 未命中的行不改动，不按标题模糊批量覆盖
"""
import argparse
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

from backflow import _load, _save  # noqa: E402

# 表头别名：按优先级从前往后命中
ALIASES = {
    "source_id": ("货源ID", "商品id", "商品ID", "商品编号", "source_id", "numIid", "itemId", "erpCode"),
    "title": ("商品名称", "商品标题", "商品简称", "title", "itemName", "goodsName"),
    "orders": ("订单数", "支付订单数", "订单量", "成交订单数", "orders", "orderCount"),
    "units": ("销量", "件数", "商品件数", "销售数量", "units", "quantity", "saleNum"),
    "profit": ("利润", "毛利", "商品利润", "profit", "grossProfit"),
    "sales": ("订单金额", "销售额", "销售金额", "sales", "payAmount", "totalAmount"),
}


def _norm(s):
    return str(s or "").replace("\ufeff", "").strip()


def read_rows(path):
    """读 CSV / JSON，返回原始 dict 列表（保留原表头）。"""
    ext = os.path.splitext(path)[1].lower()
    with open(path, encoding="utf-8-sig") as f:
        if ext == ".json":
            data = json.load(f)
            if isinstance(data, dict):
                data = data.get("list") or data.get("data") or data.get("rows") or []
            return [dict(r) for r in data if isinstance(r, dict)]
        return [dict(r) for r in csv.DictReader(f)]


def map_columns(rows):
    """返回 {标准字段: 原表头}；只映射表里真实存在的列。"""
    if not rows:
        return {}
    heads = list(rows[0].keys())
    mapped = {}
    for std, aliases in ALIASES.items():
        for alias in aliases:
            hit = next((h for h in heads if _norm(h).lower() == alias.lower()), None)
            if hit is None:
                # 宽松匹配：表头包含别名（ERP 导出常带后缀）
                hit = next((h for h in heads if alias.lower() in _norm(h).lower()), None)
            if hit:
                mapped[std] = hit
                break
    return mapped


def _num(v):
    if v is None or str(v).strip() in ("", "-", "--"):
        return None
    try:
        return float(str(v).replace(",", "").replace("¥", "").replace("￥", ""))
    except (TypeError, ValueError):
        return None


def cmd_import(a):
    src_rows = read_rows(a.input)
    cols = map_columns(src_rows)
    if not src_rows:
        sys.exit("[import] 输入文件无数据行")
    print(f"[import] 识别列: {cols}")
    if "source_id" not in cols and "title" not in cols:
        sys.exit("[import] 找不到货源ID或商品名称列，无法匹配台账（不猜、不批量覆盖）")

    ledger = _load(a.ledger)
    by_id = {str(r.get("source_id") or "").strip(): r for r in ledger}
    hits, miss, ambiguous = [], [], []

    for raw in src_rows:
        sid = _norm(raw.get(cols["source_id"])) if "source_id" in cols else ""
        r = by_id.get(sid) if sid else None
        if r is None and "title" in cols:
            t = _norm(raw.get(cols["title"]))
            if t:
                cands = [x for x in ledger if t and (t in str(x.get("title") or "") or str(x.get("title") or "") in t)]
                if len(cands) == 1:
                    r = cands[0]
                elif len(cands) > 1:
                    ambiguous.append((sid, t, len(cands)))
        if r is None:
            miss.append((sid, _norm(raw.get(cols.get("title", ""))) if "title" in cols else ""))
            continue

        values = {}
        for std in ("orders", "units", "profit", "sales"):
            if std in cols:
                n = _num(raw.get(cols[std]))
                if n is not None:
                    values[std] = n
        if not values:
            miss.append((sid, "有匹配但无可写数值"))
            continue
        for std, n in values.items():
            r[f"{a.stage}_{std}"] = str(int(n) if std in ("orders", "units") and n.is_integer() else n)
        if a.profit_override is not None:
            r[f"{a.stage}_profit"] = str(a.profit_override)
        r["data_source"] = "erp_report"
        hits.append((r["source_id"], values))

    if not a.dry_run:
        _save(a.ledger, ledger)

    tag = "[dry-run] " if a.dry_run else ""
    print(f"\n{tag}匹配写入 {len(hits)} 款；未匹配 {len(miss)} 款；标题歧义跳过 {len(ambiguous)} 款")
    for sid, t in miss[:15]:
        print(f"  未匹配: {sid or '(无ID)'} | {t[:40]}")
    if len(miss) > 15:
        print(f"  … 另 {len(miss) - 15} 款")
    for sid, t, n in ambiguous[:10]:
        print(f"  歧义跳过: {t[:40]} 命中 {n} 款（请用货源ID精确匹配）")
    if hits:
        print(f"\n示例: {hits[0]}")
    if not a.dry_run and hits:
        print("\n下一步: python3 scripts/backflow.py judge && python3 scripts/backflow.py stats")


def main():
    ap = argparse.ArgumentParser(description="ERP 销售毛利润报表 → backflow 台账导入")
    ap.add_argument("--input", required=True, help="报表导出的 CSV / JSON 路径")
    ap.add_argument("--ledger", default="erp_data/backflow.csv")
    ap.add_argument("--stage", default="t20", choices=["t7", "t20"], help="写入哪个窗口（默认 t20）")
    ap.add_argument("--profit-override", type=float, help="强制覆盖利润值（报表利润列口径不明时用）")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cmd_import(a)


if __name__ == "__main__":
    main()
