#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工 vs 自动化铺货计时器：把「人工基线」从口头回忆变成可复现数据。

背景：README 的 ROI 缺一块关键拼图——不做这个工具，人工铺同样一批货要多久。
行业公开口径从 78 秒到 60 分钟相差 46 倍（见 benchmarks/industry_baseline.json），
拿来当基线等于自欺；唯一可信的基线是自己测，且必须能复现。

用法（人工那条链路要在 ERP 页面里手动点，不要用脚本）：
  python3 scripts/timing_baseline.py start --mode manual --sku 5 --note "1688→轻出海，含翻译"
  ... 手工把 5 款铺完 ...
  python3 scripts/timing_baseline.py stop
  python3 scripts/timing_baseline.py start --mode auto --sku 5 --note "run_batch --yes"
  python3 scripts/timing_baseline.py stop
  python3 scripts/timing_baseline.py report

输出：benchmarks/manual_timing.jsonl（一行一次计时，不含 token / 店铺名）
口径纪律：
  - 同一货源清单、同一账号、同一时段对比，否则结论无效；
  - 样本 <3 款不出结论（report 会直接警告）；
  - 计时含等待平台返回的时间，报告里必须写明「含审核等待」。
"""
import argparse
import datetime as dt
import json
import os
import statistics
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "benchmarks")
JSONL = os.path.join(OUT_DIR, "manual_timing.jsonl")
OPEN = os.path.join(OUT_DIR, ".timing_open.json")
MODES = ("manual", "auto")


def _now():
    return dt.datetime.now().astimezone()


def cmd_start(args):
    if os.path.exists(OPEN):
        print(f"已有一个未结束的计时：{open(OPEN, encoding='utf-8').read()}，先 stop 再 start", file=sys.stderr)
        return 2
    if args.sku <= 0:
        print("--sku 必须为正整数", file=sys.stderr)
        return 2
    rec = {
        "mode": args.mode,
        "sku": args.sku,
        "note": (args.note or "")[:200],
        "started_at": _now().isoformat(timespec="seconds"),
        "started_ts": _now().timestamp(),
    }
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(OPEN, "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)
    print(f"计时开始：mode={rec['mode']} sku={rec['sku']} at {rec['started_at']}")
    return 0


def cmd_stop(args):
    if not os.path.exists(OPEN):
        print("没有进行中的计时，先 start", file=sys.stderr)
        return 2
    rec = json.load(open(OPEN, encoding="utf-8"))
    end = _now()
    minutes = round((end.timestamp() - rec["started_ts"]) / 60.0, 2)
    rec.update(
        ended_at=end.isoformat(timespec="seconds"),
        minutes=minutes,
        minutes_per_sku=round(minutes / rec["sku"], 2),
        note=(args.note or rec.get("note") or "")[:200],
    )
    rec.pop("started_ts", None)
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(JSONL, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    os.remove(OPEN)
    print(f"已记录：{rec['mode']} {rec['sku']} 款 {minutes} 分钟（{rec['minutes_per_sku']} 分钟/款）")
    print(f"→ {os.path.relpath(JSONL, ROOT)}")
    return 0


def cmd_report(args):
    if not os.path.exists(JSONL):
        print("还没有计时数据。先 start/stop 记一次。")
        return 0
    rows = [json.loads(l) for l in open(JSONL, encoding="utf-8") if l.strip()]
    by_mode = {}
    for r in rows:
        by_mode.setdefault(r["mode"], []).append(r)
    print(f"计时样本：{len(rows)} 次\n")
    print(f"{'模式':<8}{'次数':<6}{'款数合计':<10}{'分钟/款中位数':<16}{'区间':<18}")
    for mode in MODES:
        rs = by_mode.get(mode) or []
        if not rs:
            print(f"{mode:<8}{0:<6}{'-':<10}{'—':<16}{'—':<18}")
            continue
        per = [r["minutes_per_sku"] for r in rs]
        skus = sum(r["sku"] for r in rs)
        lo, hi = min(per), max(per)
        print(f"{mode:<8}{len(rs):<6}{skus:<10}{statistics.median(per):<16.2f}{f'{lo:.2f} ~ {hi:.2f}':<18}")
    for mode, rs in by_mode.items():
        if sum(r["sku"] for r in rs) < 3:
            print(f"\n⚠️ {mode} 样本不足 3 款，不出结论（README 不得引用）")
    if "manual" in by_mode and "auto" in by_mode:
        m = statistics.median([r["minutes_per_sku"] for r in by_mode["manual"]])
        a = statistics.median([r["minutes_per_sku"] for r in by_mode["auto"]])
        if a > 0:
            print(f"\n同口径对比：人工 {m:.2f} 分钟/款 vs 自动 {a:.2f} 分钟/款（{m / a:.1f}×）。")
            print("写进 README 时须同时写明：样本量、是否含审核等待、测于何时。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="人工/自动铺货计时器")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("--mode", choices=MODES, required=True)
    s.add_argument("--sku", type=int, required=True)
    s.add_argument("--note", default="")
    s.set_defaults(func=cmd_start)
    e = sub.add_parser("stop")
    e.add_argument("--note", default="")
    e.set_defaults(func=cmd_stop)
    sub.add_parser("report").set_defaults(func=cmd_report)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
