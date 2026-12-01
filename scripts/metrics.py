#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指标真源工具：metrics.json 是唯一真源，README 的结果表由本脚本渲染与校验。

为什么要有这个脚本：
  项目里的数字（测试数、站点成功率、耗时、成本）会被写进 README / SKILL.md / docs，
  人肉维护必然漂移（已发生过：README 一处 94、一处 104，实际 104）。
  这里把「数字从哪来」变成可执行的规则，让文档与产物的不一致在 pytest 里就红掉，
  而不是等到面试官或客户跑一遍才发现。

子命令：
  render            打印渲染后的结果表
  write             把结果表写回 README（marker 之间），其它内容不动
  check             一致性闸门：证据存在 / 陈旧数字 / 数字断言 / 渲染块一致 / 章节结构
  refresh [--apply] 从实际产物重算派生指标（pytest 数、验收结果、回流覆盖、台账快照）

用法：
  python3 scripts/metrics.py check
  python3 scripts/metrics.py write
  python3 scripts/metrics.py refresh --apply && python3 scripts/metrics.py write

退出码：0 通过；1 有不一致（check）；2 用法或文件缺失。
"""
import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
METRICS_PATH = os.path.join(ROOT, "metrics.json")
BEGIN = "<!-- METRICS:BEGIN -->"
END = "<!-- METRICS:END -->"
LINT_TARGETS = ["README.md", "SKILL.md", "docs/TESTING.md"]


# ---------------------------------------------------------------- 基础
def load(path=METRICS_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(data, path=METRICS_PATH):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _cell(text):
    """表格单元格转义：竖线与换行会破坏 markdown 表。"""
    return str(text).replace("|", "\\|").replace("\n", " ").strip()


def _tier_badge(tier):
    return {
        "VERIFIED": "VERIFIED",
        "ARCHIVED_SUMMARY": "ARCHIVED",
        "THIRD_PARTY_ONLY": "3RD-PARTY",
        "INFERRED": "INFERRED",
        "UNKNOWN": "UNKNOWN",
    }.get(tier, tier or "-")


# ---------------------------------------------------------------- 渲染
def render_block(data):
    lines = [BEGIN, ""]
    cols = data["render"]["columns"]
    for group in data["render"]["groups"]:
        rows = []
        for mid in group["ids"]:
            m = data["metrics"].get(mid)
            if not m:
                raise KeyError(f"metrics.json 缺少指标 {mid}（render.groups 引用）")
            rows.append([
                m.get("display_label") or m["label"],
                m.get("display") or "-",
                m.get("n") or "-",
                m.get("method") or "-",
                _tier_badge(m.get("tier")),
                m.get("measured_at") or "-",
            ])
        lines.append(f"**{group['name']}**")
        lines.append("")
        lines.append("| " + " | ".join(cols) + " |")
        lines.append("|" + "|".join(["---"] * len(cols)) + "|")
        for r in rows:
            lines.append("| " + " | ".join(_cell(c) for c in r) + " |")
        lines.append("")
    lines.append("_本表由 `python3 scripts/metrics.py write` 从 `metrics.json` 生成，手改会被 `check` 判红。_")
    lines.append("")
    lines.append(END)
    return "\n".join(lines)


def replace_block(text, block):
    if BEGIN not in text or END not in text:
        raise SystemExit(f"文档缺少 marker：{BEGIN} ... {END}")
    head, rest = text.split(BEGIN, 1)
    _, tail = rest.split(END, 1)
    return head + block + tail


# ---------------------------------------------------------------- 校验
def check_evidence(data, problems):
    for mid, m in data["metrics"].items():
        for ev in m.get("evidence") or []:
            if not ev or "（" in ev:
                continue  # 非路径型证据（说明性文字），跳过
            path = os.path.expanduser(ev)
            if not os.path.isabs(path):
                path = os.path.join(ROOT, path)
            if not os.path.exists(path):
                problems.append(f"[evidence] {mid}: 证据不存在 → {ev}")
            elif os.path.isfile(path) and os.path.getsize(path) == 0:
                problems.append(f"[evidence] {mid}: 证据文件为空 → {ev}")


def check_forbidden(data, problems):
    for target in LINT_TARGETS:
        path = os.path.join(ROOT, target)
        if not os.path.exists(path):
            continue
        text = open(path, encoding="utf-8").read()
        for rule in data["doc_lint"]["forbidden"]:
            for m in re.finditer(rule["pattern"], text):
                line = text[: m.start()].count("\n") + 1
                problems.append(f"[forbidden] {target}:{line} 命中 `{m.group(0)}` — {rule['why']}")


def check_assertions(data, problems):
    for target in LINT_TARGETS:
        path = os.path.join(ROOT, target)
        if not os.path.exists(path):
            continue
        text = open(path, encoding="utf-8").read()
        for rule in data["doc_lint"]["assertions"]:
            expected = data["metrics"][rule["metric"]]["value"]
            for m in re.finditer(rule["pattern"], text):
                got = int(m.group(1))
                if got != expected:
                    line = text[: m.start()].count("\n") + 1
                    problems.append(
                        f"[assert] {target}:{line} 写的是 {got}，metrics.json={expected} — {rule['why']}"
                    )
    # 渲染块内的数字也必须等于真源（防手改表）
    for mid, m in data["metrics"].items():
        pass


def check_render(data, problems):
    path = os.path.join(ROOT, "README.md")
    text = open(path, encoding="utf-8").read()
    if BEGIN not in text:
        problems.append("[render] README 缺少 METRICS 区块")
        return
    current = BEGIN + text.split(BEGIN, 1)[1].split(END, 1)[0] + END
    expected = render_block(data)
    if current.strip() != expected.strip():
        problems.append("[render] README 结果表与 metrics.json 渲染结果不一致 → 跑 `python3 scripts/metrics.py write`")


def check_structure(data, problems):
    path = os.path.join(ROOT, "README.md")
    text = open(path, encoding="utf-8").read()
    for h in data["doc_lint"].get("required_headings") or []:
        if not re.search(r"^##\s+" + re.escape(h), text, re.M):
            problems.append(f"[structure] README 缺少章节 `## {h}`")


def cmd_check(args):
    data = load()
    problems = []
    check_evidence(data, problems)
    check_forbidden(data, problems)
    check_assertions(data, problems)
    check_render(data, problems)
    check_structure(data, problems)
    if problems:
        print("文档/指标一致性检查：FAIL")
        for p in problems:
            print("  - " + p)
        return 1
    n = len(data["metrics"])
    print(f"文档/指标一致性检查：PASS（{n} 项指标，{len(LINT_TARGETS)} 个入口文档）")
    return 0


def cmd_render(args):
    print(render_block(load()))
    return 0


def cmd_write(args):
    data = load()
    path = os.path.join(ROOT, "README.md")
    text = open(path, encoding="utf-8").read()
    open(path, "w", encoding="utf-8").write(replace_block(text, render_block(data)))
    print(f"已写入 {path}（区块 {BEGIN} … {END}）")
    return 0


# ---------------------------------------------------------------- 重算派生指标
def _run(cmd, cwd=ROOT, env=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def recompute(data):
    """从实际产物重算可自动化的指标，返回 {id: (旧值, 新值)} 供 diff。"""
    changes = {}
    metrics = data["metrics"]

    # 1. 测试数：真跑一次，避免"文档说 N，实际 M"
    # TMPDIR 指向项目内：部分受限环境（容器/沙箱）对系统 tmp 的 mkdir 会抛
    # FileExistsError/EIO，pytest 建 session 临时根目录时就会挂。CI 上无副作用。
    _tmp = os.path.join(ROOT, ".pytest_tmp")
    os.makedirs(_tmp, exist_ok=True)
    _env = dict(os.environ, TMPDIR=_tmp)
    code, out = _run([sys.executable, "-m", "pytest", "-q", "--basetemp=.pytest_tmp/metrics"],
                     env=_env)
    m = re.search(r"(\d+) passed", out)
    if code == 0 and m:
        new = int(m.group(1))
        old = metrics["test_count"]["value"]
        metrics["test_count"].update(value=new, display=f"{new} passed", n=str(new))
        changes["test_count"] = (old, new)
    else:
        changes["test_count"] = (metrics["test_count"]["value"], "pytest 未全绿，保持原值")

    # 2. 端到端验收：汇总所有 erp_data/verify_e2e_* 批次
    import glob

    batches = []
    for path in sorted(glob.glob(os.path.join(ROOT, "erp_data", "verify_e2e_*", "acceptance.json"))):
        try:
            d = json.load(open(path, encoding="utf-8"))
        except Exception:
            continue
        items = d.get("items") or []
        ok = sum(1 for it in items if it.get("acceptance") == "ALL_SITES_SUCCESS")
        sites = sum(int(it.get("site_total") or 0) for it in items)
        sites_ok = sum(int(it.get("site_success") or 0) for it in items)
        batches.append({
            "path": path, "items": len(items), "items_ok": ok,
            "sites": sites, "sites_ok": sites_ok, "wait": d.get("wait_meta") or {},
        })
    if batches:
        n_items = sum(b["items"] for b in batches)
        n_sites = sum(b["sites"] for b in batches)
        n_sites_ok = sum(b["sites_ok"] for b in batches)
        rate = round(n_sites_ok / n_sites, 4) if n_sites else 0
        old = metrics["e2e_site_success"]["value"]
        metrics["e2e_site_success"].update(
            value=rate,
            display=f"{n_sites_ok}/{n_sites} 站点（{rate:.0%}）",
            n=f"{n_items} SKU × {n_sites // n_items if n_items else 0} 站点（{len(batches)} 批）",
        )
        changes["e2e_site_success"] = (old, rate)

        # 耗时取样本量最大的那批
        main = max(batches, key=lambda b: b["items"])
        first = main["wait"].get("first_terminal_seconds") or {}
        if first:
            v = min(first.values())
            old = metrics["e2e_first_terminal"]["value"]
            metrics["e2e_first_terminal"].update(value=v, display=f"{v} s", n=f"{main['items']} SKU（该批）")
            changes["e2e_first_terminal"] = (old, v)
        if main["wait"].get("elapsed_seconds"):
            v = main["wait"]["elapsed_seconds"]
            old = metrics["e2e_all_terminal"]["value"]
            metrics["e2e_all_terminal"].update(value=v, display=f"{v} s", n=f"{main['items']} SKU（该批）")
            changes["e2e_all_terminal"] = (old, v)

    # 3. 下游数据覆盖：回流表有多少行真的填了曝光/订单
    bf = os.path.join(ROOT, "erp_data", "backflow.csv")
    if os.path.exists(bf):
        import csv

        rows = list(csv.DictReader(open(bf, encoding="utf-8-sig")))
        filled = sum(1 for r in rows if (r.get("t7_exposure") or "").strip() or (r.get("t20_orders") or "").strip())
        rate = round(filled / len(rows), 4) if rows else 0
        old = metrics["downstream_coverage"]["value"]
        metrics["downstream_coverage"].update(
            value=rate,
            display=f"{filled}/{len(rows)} 条（{rate:.0%}）",
            n=f"{len(rows)} 条已发布记录",
        )
        changes["downstream_coverage"] = (old, rate)

    # 4. 人工耗时 KLM 模型（INFERRED）：模型改了，指标必须跟着变
    model_script = os.path.join(ROOT, "scripts", "manual_baseline_model.py")
    if os.path.exists(model_script):
        code, out = _run([sys.executable, model_script, "--json"])
        if code == 0 and "{" in out:
            try:
                res = json.loads(out[out.index("{"): out.rindex("}") + 1])
                slow = max(res["methods"], key=lambda m: m["seconds_per_sku"])
                v = round(slow["minutes_per_sku"], 2)
                old = metrics["manual_baseline_klm"]["value"]
                metrics["manual_baseline_klm"].update(
                    value=v,
                    display=f"≈ {v} 分钟/款",
                    n=f"500 款 ≈ {v * 500 / 60:.1f} 小时",
                )
                changes["manual_baseline_klm"] = (old, v)
            except (ValueError, KeyError):
                pass

    # 5. 台账快照
    store = os.path.join(ROOT, "database", "task_store.py")
    if os.path.exists(store):
        code, out = _run([sys.executable, store, "stats"])
        if code == 0 and "{" in out:
            try:
                stats = json.loads(out[out.index("{"): out.rindex("}") + 1])
            except ValueError:
                stats = None
            if stats:
                total = sum(stats.values())
                order = ["PUBLISHED", "SUBMITTED", "MANUAL_REVIEW", "PROCESSING", "FAILED"]
                parts = [f"{k} {stats[k]}" for k in order if k in stats]
                metrics["ledger_tasks"].update(display=" / ".join(parts), n=str(total))
                changes["ledger_tasks"] = ("快照", total)
    return changes


def cmd_refresh(args):
    data = load()
    changes = recompute(data)
    print("重算结果：")
    for k, (old, new) in changes.items():
        flag = "" if old == new else "  ← 变化"
        print(f"  {k:24s} {old} → {new}{flag}")
    if args.apply:
        data["updated_at"] = __import__("datetime").date.today().isoformat()
        save(data)
        print("\n已写回 metrics.json；记得跑 `python3 scripts/metrics.py write` 再渲染 README。")
    else:
        print("\n（dry-run，未写入。加 --apply 落盘）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="指标真源工具（render/write/check/refresh）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("render").set_defaults(func=cmd_render)
    sub.add_parser("write").set_defaults(func=cmd_write)
    sub.add_parser("check").set_defaults(func=cmd_check)
    p = sub.add_parser("refresh")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_refresh)
    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
