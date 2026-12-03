#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""人工铺货耗时的解析式估算（KLM / GOMS），替代「让 AI 模拟人工点页面」这种伪测量。

为什么不用 Agent 去"模拟人工"计时：
  Agent 驱动浏览器点一遍，量到的是「Agent 的思考间隔 + 页面延迟」，
  既不是人类的肌肉/认知时间，也不是自动化的接口耗时，两边都不可比。
  真正可复现、可被第三方复核的做法是 KLM：把 UI 路径拆成原子操作
  （K 击键 / P 指向 / B 点击 / H 换手 / M 心智准备 / R 系统响应），
  乘上 1980 年 CACM 论文的公开系数求和。误差约 ±21%，可接受且可审计。

由此得到的结论也要按用途分开：
  - 自动化耗时 = 接口实测（verify_publish / publish_logs 的 wall clock）
  - 人工耗时 = 本模型的 KLM 预测（tier=INFERRED，不是实测）
  - 厂商口径 = benchmarks/industry_baseline.json（tier=THIRD_PARTY_ONLY）
三者不可相减。

用法：
  python3 scripts/manual_baseline_model.py                 # 两种方法对比 + 分摊到 500 款
  python3 scripts/manual_baseline_model.py --json          # 机器可读（refresh 用）
  python3 scripts/manual_baseline_model.py --r-scale 1.5    # 页面更慢时做敏感性分析
  python3 scripts/manual_baseline_model.py --checklist      # 输出无写入的 UI 点检清单

退出码：0 正常；2 模型文件缺失或非法。
"""
import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL = os.path.join(ROOT, "benchmarks", "manual_task_model.json")
OPS = ("K", "P", "B", "H", "M")


def load_model(path=MODEL):
    if not os.path.exists(path):
        raise SystemExit(f"找不到任务模型：{path}")
    m = json.load(open(path, encoding="utf-8"))
    for k in ("K", "P", "B", "H", "M"):
        if k not in m["constants"]:
            raise SystemExit(f"模型缺少系数 {k}")
    return m


def step_time(step, consts, r_scale=1.0):
    t = 0.0
    for op in OPS:
        t += float(step.get(op) or 0) * float(consts[op])
    t += float(step.get("R") or 0) * r_scale
    return t


def method_result(method, model, r_scale=1.0):
    consts = model["constants"]
    per_batch = sum(step_time(s, consts, r_scale) for s in method.get("per_batch") or [])
    per_sku_steps = [(s, step_time(s, consts, r_scale)) for s in method.get("per_sku") or []]
    per_sku = sum(t for _, t in per_sku_steps)
    batch = max(1, int(method.get("batch_size") or 1))
    each = per_batch / batch + per_sku
    assumed = sum(1 for s in (method.get("per_sku") or []) if s.get("source") == "ASSUMED")
    wait = sum(float(s.get("R") or 0) * r_scale for s in (method.get("per_sku") or []) + (method.get("per_batch") or [])) / batch
    return {
        "id": method["id"],
        "name": method["name"],
        "batch_size": batch,
        "seconds_per_sku": round(each, 2),
        "minutes_per_sku": round(each / 60, 2),
        "lo": round(each * (1 - model["rmse"]) / 60, 2),
        "hi": round(each * (1 + model["rmse"]) / 60, 2),
        "wait_share": round(wait / each, 3) if each else 0,
        "assumed_steps": assumed,
        "steps": [{"name": s["name"], "seconds": round(t, 2), "source": s.get("source", "?")} for s, t in per_sku_steps],
    }


def cmd_checklist(model):
    print("UI 点检清单（只读到采集箱/发布记录页，禁止点「开始铺货」）：\n")
    for method in model["methods"]:
        print(f"[{method['id']}] {method['name']}")
        for step in (method.get("per_batch") or []) + (method.get("per_sku") or []):
            flag = {"DOCUMENTED": "已确认", "ASSUMED": "待校准"}.get(step.get("source"), "?")
            ops = " ".join(f"{o}{step[o]}" for o in OPS if step.get(o))
            print(f"  - [{flag}] {step['name']}  → {ops} R={step.get('R', 0)}")
        print()
    print("校准方式：逐屏截图数控件、用秒表记页面加载 R，把实测 R 用 --r-scale 或直接改模型 JSON 写回。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="人工铺货耗时 KLM 估算")
    ap.add_argument("--json", action="store_true", help="输出机器可读结果")
    ap.add_argument("--r-scale", type=float, default=1.0, help="系统响应灵敏度（1.5 = 页面慢 50%%）")
    ap.add_argument("--checklist", action="store_true", help="打印无写入的 UI 点检清单")
    ap.add_argument("--targets", default="100,500", help="分摊目标款数，逗号分隔")
    args = ap.parse_args()

    model = load_model()
    if args.checklist:
        return cmd_checklist(model)

    results = [method_result(m, model, args.r_scale) for m in model["methods"]]
    targets = [int(x) for x in args.targets.split(",") if x.strip().isdigit()]

    if args.json:
        print(json.dumps({
            "scope": model["scope"],
            "rmse": model["rmse"],
            "r_scale": args.r_scale,
            "methods": results,
            "targets": {str(t): {r["id"]: round(r["minutes_per_sku"] * t / 60, 2) for r in results} for t in targets},
        }, ensure_ascii=False, indent=2))
        return 0

    print("人工铺货耗时（KLM 解析估算，非实测）")
    print(f"作用域：{model['scope']}\n")
    print(f"{'方法':<34}{'分钟/款':<10}{'±21% 区间':<18}{'等待占比':<10}{'假设步骤'}")
    for r in results:
        # 3.11 不允许 f-string 内层复用外层同款引号，先算好再格式化
        span = f"{r['lo']} ~ {r['hi']}"
        wait = f"{r['wait_share']:.0%}"
        print(f"{r['name'][:32]:<34}{r['minutes_per_sku']:<10}{span:<18}{wait:<10}{r['assumed_steps']}")
    print("\n分摊到整批（小时）：")
    print(f"{'目标款数':<10}" + "".join(f"{r['id']:<16}" for r in results))
    for t in targets:
        print(f"{t:<10}" + "".join(f"{r['minutes_per_sku'] * t / 60:<16.1f}" for r in results))
    print("\n分步拆解（逐个搜索法）：")
    for s in results[0]["steps"]:
        print(f"  {s['seconds']:>6.2f}s  [{s['source']:<10}] {s['name']}")
    print("\n注意：这是模型估算（tier=INFERRED），要变成实测必须有人真跑一次并计时（scripts/timing_baseline.py）。")
    print("     也不得与「30-60 分钟/款」类厂商口径相减——作用域不同。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
