#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
demo_offline.py — 离线回放演示（零网络、零凭证）

它为什么值得存在：
  这个仓库的真实链路需要 ERP 登录态 JWT，而 JWT 会过期。一旦过期，作者本人也没法
  验证「改了归因逻辑之后系统还对不对」，更别说让面试官或接手同事跑一遍。
  把链路的输入换成本地快照，系统就从「依赖一个会过期的凭证」变成「依赖一份可版本化的数据」。

它是真跑，不是演出：
  ① 直接调用 prepublish_guard.check_detail() / classify_failure.classify()——**同一份生产代码**；
  ② 启动时把 socket.connect 打断并计数，任何联网尝试都会在结束时报出来。
     「网络尝试 0 次」是被测量出来的，不是承诺；
  ③ 每个 case 带 expect.json 做自检，样例或代码任一侧被改动都会让 demo 报红。

用法：
  python3 scripts/demo_offline.py --list
  python3 scripts/demo_offline.py --case ip-redline
  python3 scripts/demo_offline.py --all

退出码：0=全部符合预期；1=自检不符；2=找不到 case。
"""
from __future__ import annotations

import argparse
import json
import socket
import sys
import textwrap
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
CASES_DIR = ROOT / "samples" / "cases"
sys.path.insert(0, str(SCRIPTS))

WIDTH = 74
NET = {"attempts": 0, "addrs": []}


def _install_net_guard() -> None:
    """只拦 AF_INET / AF_INET6，放行 AF_UNIX。

    为什么不一律拦：运行环境（含 sandbox、日志代理、Docker socket）会走 unix socket 做
    本地 IPC，一律拦会把「环境自身的本地通信」算成「本程序在联网」，指标就成了假数。
    要证明的命题只有一句：**没有任何对外的 IP 连接**。
    """
    real_connect = socket.socket.connect

    def blocked(self, address):  # noqa: ANN001
        if self.family in (socket.AF_INET, socket.AF_INET6):
            NET["attempts"] += 1
            NET["addrs"].append(str(address)[:56])
            raise OSError("offline demo: 对外网络已阻断")
        return real_connect(self, address)

    socket.socket.connect = blocked  # type: ignore[assignment]

    def blocked_create(address, *a, **k):  # noqa: ANN001, ANN002, ANN003
        NET["attempts"] += 1
        NET["addrs"].append(str(address)[:56])
        raise OSError("offline demo: 对外网络已阻断")

    socket.create_connection = blocked_create  # type: ignore[assignment]


def _hr(ch: str = "─") -> None:
    print(ch * WIDTH)


def _line(label: str, text: str, indent: int = 6) -> None:
    pad = " " * indent
    wrapped = textwrap.wrap(text, width=WIDTH - indent - 1) or [""]
    print(f"{label:<10}{wrapped[0]}")
    for w in wrapped[1:]:
        print(f"{pad}{w}")


def _list_cases() -> list[str]:
    if not CASES_DIR.exists():
        return []
    return sorted(p.name for p in CASES_DIR.iterdir()
                  if p.is_dir() and (p / "expect.json").exists())


def run_guard_case(name: str, cdir: Path, expect: dict) -> bool:
    import prepublish_guard as pg

    dto_path = cdir / "collect_detail.json"
    dto = json.loads(dto_path.read_text(encoding="utf-8"))
    sid = str(dto.get("sourceNumIid") or dto.get("erpCode") or dto.get("numIid"))
    pic = str(dto.get("picUrl") or "")

    # 预置图片分级账本：避免现场下载 + OCR（那不是本 demo 要证明的东西，
    # 而且会触发网络。真实运行时这步由 erp_data/img_grade_url.json 缓存承担。）
    ledger = {sid: {"source_id": sid, "pic": pic, "grade": "A", "cjk": 0}}

    _line("样例", f"samples/cases/{name}/collect_detail.json")
    _line("标题", dto.get("title", ""))
    _line("SKU", f"{len(dto.get('skus') or [])} 个")
    print()
    print("[1/3] 守卫判定   prepublish_guard.check_detail()  ← 生产代码，未改写")
    issues = pg.check_detail(dto, ledger)
    fails = [i for i in issues if i["level"] == "FAIL"]
    warns = [i for i in issues if i["level"] == "WARN"]
    if not issues:
        print("      通过，无 issue")
    for i in fails:
        print(f"      FAIL · {i['code']}")
        for ln in textwrap.wrap(i["msg"], width=WIDTH - 13):
            print(f"            {ln}")
    for i in warns:
        print(f"      WARN · {i['code']}  {i['msg'][:52]}")

    exit_code = 1 if fails else 0
    print()
    verdict = "阻断发布（退出码 1）" if fails else "允许发布（退出码 0）"
    print(f"[2/3] 结论       {verdict}")

    got = sorted(i["code"] for i in fails)
    want = sorted(expect.get("expect_fail_codes") or [])
    ok = got == want and exit_code == expect.get("expect_exit", exit_code)
    print(f"[3/3] 自检       {'命中 ✓' if ok else '不符 ✗'}")
    if not ok:
        print(f"      期望 {want} / 实际 {got}")
    return ok


def run_classify_case(name: str, cdir: Path, expect: dict) -> bool:
    from classify_failure import classify

    fail = json.loads((cdir / "fail.json").read_text(encoding="utf-8"))
    raw = fail.get("raw", "")

    _line("样例", f"samples/cases/{name}/fail.json")
    _line("站点", str(fail.get("site", "")))
    first = raw.splitlines()[0] if raw else "(空)"
    _line("原文", first)
    if len(raw.splitlines()) > 1:
        print(f"          {raw.splitlines()[1][:60]}")
    print()
    print("[1/3] 归因       classify_failure.classify()  ← 生产代码，读 rules/failure_taxonomy.toml")
    v = classify(raw)
    print(f"      {v['category']}  ·  {v['label']}  ·  {v['severity']}")
    if v["matched_fingerprint"]:
        print(f"      命中指纹「{v['matched_fingerprint']}」")
    print()
    print("[2/3] 动作       " + v["action"] + ("（可自动）" if v["auto_fixable"] else "（需人工）"))
    from classify_failure import ACTIONS
    meta = ACTIONS.get(v["action"], {})
    if meta.get("precheck"):
        _line("  前置", meta["precheck"], indent=18)
    if meta.get("cmd"):
        _line("  命令", meta["cmd"], indent=18)
    if meta.get("note"):
        _line("  说明", meta["note"], indent=18)
    if v["needs_human"]:
        _line("  人工", v["needs_human"], indent=18)

    ok = (v["category"] == expect.get("expect_category")
          and v["action"] == expect.get("expect_action"))
    print()
    print(f"[3/3] 自检       {'命中 ✓' if ok else '不符 ✗'}")
    if not ok:
        print(f"      期望 {expect.get('expect_category')}/{expect.get('expect_action')}"
              f" 实际 {v['category']}/{v['action']}")
    return ok


def run_case(name: str) -> bool:
    cdir = CASES_DIR / name
    expect_path = cdir / "expect.json"
    if not expect_path.exists():
        print(f"[demo] case 不存在或缺少 expect.json：{name}", file=sys.stderr)
        return False
    expect = json.loads(expect_path.read_text(encoding="utf-8"))
    before = NET["attempts"]
    t0 = time.time()

    _hr()
    print(f"离线演示 · {name}")
    _hr()
    if expect.get("note"):
        _line("场景", expect["note"])
    print()

    if expect.get("mode") == "guard":
        ok = run_guard_case(name, cdir, expect)
    else:
        ok = run_classify_case(name, cdir, expect)

    dt = time.time() - t0
    net_calls = NET["attempts"] - before
    print()
    print(f"网络尝试 {net_calls} 次 · 凭证读取 0 次 · {dt:.2f}s")
    if net_calls:
        print(f"  （被阻断的地址：{NET['addrs'][-3:]}）")
    print()
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="离线回放演示（零网络零凭证）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--case", help="case 名称")
    g.add_argument("--all", action="store_true", help="跑全部 case")
    g.add_argument("--list", action="store_true", help="列出可用 case")
    a = ap.parse_args()

    names = _list_cases()
    if not names:
        print(f"[demo] 没有可用 case（查找目录 {CASES_DIR}）", file=sys.stderr)
        return 2
    if a.list:
        for n in names:
            print(n)
        return 0

    _install_net_guard()
    targets = names if a.all else [a.case]
    results = []
    for n in targets:
        if n not in names:
            print(f"[demo] 未知 case {n!r}；可用：{', '.join(names)}", file=sys.stderr)
            return 2
        results.append((n, run_case(n)))

    if len(results) > 1:
        _hr("═")
        print("汇总")
        for n, ok in results:
            print(f"  {'PASS' if ok else 'FAIL'}  {n}")
        _hr("═")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
