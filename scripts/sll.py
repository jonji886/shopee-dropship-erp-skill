#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sll.py — 单一入口（Single entrypoint）

为什么要有这个：本仓库有 58 个脚本，每个都自带 argparse。对作者本人够用，对**接手的人**
是一场灾难——他需要先读 SKILL.md 才知道「先跑哪个、参数从哪来」。企业级交付的第一个门槛
就是「一个命令能说清自己在做什么」。

设计取舍：本文件**只做路由，不做业务**。
  - 用 subprocess 透传，参数原样交给原脚本，退出码原样返回；
  - 不重新实现、不二次解析参数 → 原脚本行为零变化，也就不可能因为加 CLI 而引入回归。
  - 想知道某子命令怎么用：sll <cmd> --help 会透传给底层脚本。

用法：
  python3 scripts/sll.py list
  python3 scripts/sll.py guard --ids-file erp_data/ids.txt
  python3 scripts/sll.py demo --case ip-redline
  python3 scripts/sll.py eval --md eval/report.md

约定：所有子命令的退出码语义与底层脚本一致（0 成功 / 1 业务拦截 / 2 鉴权 / 3 未归因 / 4 接口错误）。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
DATABASE = ROOT / "database"
PY = sys.executable

# name -> (脚本相对路径, 说明, 固定前置参数)
COMMANDS: dict[str, tuple[list[str], str]] = {
    # ---- 读：选品与需求（只读，零写风险）
    "select":   ([str(SCRIPTS / "select_gate.py")], "选品硬闸：红线/价差/需求/结算价（collect 前）"),
    "demand":   ([str(SCRIPTS / "demand_filter.py")], "需求侧过滤：按站内真实销量筛候选"),
    "scan":     ([str(SCRIPTS / "market_scan.py")], "站内市场扫描"),
    # ---- 读：ERP 数据
    "collect":  ([str(SCRIPTS / "erp_api_client.py"), "collect"], "链接采集进 ERP 采集箱（写）"),
    "items":    ([str(SCRIPTS / "erp_api_client.py"), "items"], "查采集箱/在售商品"),
    "logs":     ([str(SCRIPTS / "erp_api_client.py"), "logs"], "查发布记录（含失败原文）"),
    "shops":    ([str(SCRIPTS / "erp_api_client.py"), "shops"], "查店铺与站点"),
    # ---- 闸：发布前拦截（本项目的核心）
    "guard":    ([str(SCRIPTS / "prepublish_guard.py")], "发布前硬闸：10 道 FAIL 拦截"),
    # ---- 写：提交与修复
    "publish":  ([str(SCRIPTS / "erp_api_client.py"), "distribute"], "铺货到轻出海（写，需 dry-run 先行）"),
    "repair":   ([str(SCRIPTS / "repair_erp_item.py")], "按模式修商品结构（unify_pic/single_tier/fix_imgs）"),
    "rename":   ([str(SCRIPTS / "fix_sku_names.py")], "规格名加唯一后缀（治机翻撞名）"),
    "title":    ([str(SCRIPTS / "clean_title.py")], "剔除平台名与行话前缀"),
    "stock":    ([str(SCRIPTS / "fix_stock.py")], "修正越界库存"),
    # ---- 验：结果核对
    "verify":   ([str(SCRIPTS / "verify_publish.py")], "逐站验收（ALL_SITES_SUCCESS 才算过）"),
    "imgcheck": ([str(SCRIPTS / "erp_api_client.py"), "imgcheck"], "主图批量体检"),
    # ---- 归因与度量
    "classify": ([str(SCRIPTS / "classify_failure.py")], "失败原文 → 动作码"),
    "eval":     ([str(SCRIPTS / "eval_classify.py")], "归因质量评测（准确率/未收录率）"),
    "report":   ([str(SCRIPTS / "metrics.py")], "结果指标：write/check/refresh"),
    "rules":    ([str(SCRIPTS / "rules_loader.py")], "规则配置校验"),
    "ledger":   ([str(DATABASE / "task_store.py")], "任务台账：stats/fail/failstats/export-eval"),
    # ---- 运维
    "doctor":   ([str(SCRIPTS / "health_check.py")], "开工体检：token/接口/环境"),
    "demo":     ([str(SCRIPTS / "demo_offline.py")], "离线回放演示（零网络零凭证）"),
}


def _usage() -> None:
    print("sll — Shopee 轻出海铺货可靠性流水线\n")
    print("用法：python3 scripts/sll.py <命令> [参数...]    （<命令> --help 看底层参数）\n")
    groups = [
        ("选品（只读）", ["select", "demand", "scan"]),
        ("ERP 数据", ["collect", "items", "logs", "shops"]),
        ("发布前拦截", ["guard"]),
        ("提交与修复（写）", ["publish", "repair", "rename", "title", "stock"]),
        ("验收", ["verify", "imgcheck"]),
        ("归因与度量", ["classify", "eval", "report", "rules", "ledger"]),
        ("运维", ["doctor", "demo"]),
    ]
    for title, names in groups:
        print(f"{title}:")
        for n in names:
            print(f"  {n:<10} {COMMANDS[n][1]}")
        print()
    print("推荐起手：python3 scripts/sll.py doctor && python3 scripts/sll.py demo --case ip-redline")


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help", "help", "list"):
        _usage()
        return 0

    name, rest = argv[0], argv[1:]
    if name not in COMMANDS:
        near = [k for k in COMMANDS if k.startswith(name[:2])]
        print(f"[sll] 未知命令 {name!r}", file=sys.stderr)
        if near:
            print(f"[sll] 你是不是要：{' / '.join(near)}", file=sys.stderr)
        print("[sll] 运行 sll list 看全部命令", file=sys.stderr)
        return 64

    prefix, _desc = COMMANDS[name]
    script = prefix[0]
    if not os.path.exists(script):
        print(f"[sll] 脚本不存在：{script}", file=sys.stderr)
        return 66

    cmd = [PY, script, *prefix[1:], *rest]
    # 只在 stderr 打一行可复现的命令，不污染业务输出（业务输出可能被管道解析）
    print("[sll] " + " ".join(
        os.path.relpath(c, ROOT) if os.path.sep in c else c for c in cmd[1:]
    ), file=sys.stderr)

    try:
        proc = subprocess.run(cmd, cwd=str(ROOT))
    except KeyboardInterrupt:
        return 130
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
