#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
eval_classify.py — 归因质量评测（这是本项目唯一能证明「系统在变好」的指标源）

指标口径（每个都要能复现，所以写死在这里）：
  accuracy           按样本条数计的正确率（每条等价，不管线上出现频次）
  weighted_accuracy  按 weight 加权（weight = 该文本形态在真实记录中的出现次数）
                     —— 这个才是「线上会踩到的概率」，比 accuracy 更接近真实体验
  fallback_rate      落兜底类 PLATFORM_REJECT 的占比 = 未收录率。越低越好，
                     但注意：FP 不是越少越好——空原因本来就该落兜底，硬压会变成乱归因
  action_coverage    命中且动作码非 MANUAL_TRIAGE 的占比（能自动处置的比例）

刻意分成两个集合，因为它们的证明力完全不同：
  core     真实出现过的失败原文。但与规则同源编写，**存在自证偏差**：
           它只能证明「规则实现符合设计意图」，不能证明「规则设计正确」。
  perturb  对 core 做噪声扰动（站点前缀/request_id/全角空格/词序打乱）。
           这部分是真正没被规则设计时参考过的，失败项会原样列出来当已知短板。

用法：
  python3 scripts/eval_classify.py                       # 打印报告
  python3 scripts/eval_classify.py --md eval/report.md   # 同时写 markdown
  python3 scripts/eval_classify.py --min-core 0.95       # 门槛（CI 用），不达标退出 1

退出码：0=达标；1=未达标；2=数据集错误。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))

from classify_failure import FALLBACK_ID, classify  # noqa: E402
from rules_loader import RulesError, load_taxonomy  # noqa: E402

DEFAULT_CASES = ROOT / "eval" / "failure_cases.jsonl"


def load_cases(path: Path) -> list[dict]:
    if not path.exists():
        raise SystemExit(f"[eval] 数据集不存在：{path}")
    cases = []
    for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            c = json.loads(line)
        except json.JSONDecodeError as e:
            raise SystemExit(f"[eval] 第 {ln} 行不是合法 JSON：{e}")
        for f in ("id", "raw", "expect", "weight", "set"):
            if f not in c:
                raise SystemExit(f"[eval] 第 {ln} 行缺字段 {f}")
        cases.append(c)
    return cases


def evaluate(cases: list[dict], cats: list[dict]) -> dict:
    rows = []
    for c in cases:
        v = classify(c["raw"], cats)
        rows.append({
            **c,
            "got": v["category"],
            "action": v["action"],
            "severity": v["severity"],
            "matched": v["matched_fingerprint"],
            "correct": v["category"] == c["expect"],
        })

    def block(sel: list[dict]) -> dict:
        total = len(sel)
        if not total:
            return {"n": 0}
        correct = [r for r in sel if r["correct"]]
        wsum = sum(r["weight"] for r in sel)
        wok = sum(r["weight"] for r in correct)
        fb = [r for r in sel if r["got"] == FALLBACK_ID]
        # 兜底的正确用法：本来就没原因可归。冤枉的兜底 = 有 expect 却被丢进兜底
        fb_ok = [r for r in fb if r["expect"] == FALLBACK_ID]
        act_ok = [r for r in correct if r["action"] != "MANUAL_TRIAGE"]
        return {
            "n": total,
            "accuracy": round(len(correct) / total, 4),
            "weighted_accuracy": round(wok / wsum, 4) if wsum else None,
            "weight_sum": wsum,
            "fallback_rate": round(len(fb) / total, 4),
            "fallback_unfair": len(fb) - len(fb_ok),
            "action_coverage": round(len(act_ok) / total, 4),
            "wrong": [{"id": r["id"], "expect": r["expect"], "got": r["got"],
                       "raw": r["raw"][:80], "set": r["set"]} for r in sel if not r["correct"]],
        }

    by_set: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_set[r["set"]].append(r)

    conf: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        if not r["correct"]:
            conf[r["expect"]][r["got"]] += 1

    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "dataset": str(DEFAULT_CASES.relative_to(ROOT)),
        "overall": block(rows),
        "by_set": {k: block(v) for k, v in by_set.items()},
        "confusion": {k: dict(v) for k, v in conf.items()},
        "categories_in_rules": [c["id"] for c in cats],
        "unused_categories": sorted(
            set(c["id"] for c in cats) - set(r["expect"] for r in rows) - {FALLBACK_ID}
        ),
    }


def render_md(rep: dict, min_core: float) -> str:
    o, core, per = rep["overall"], rep["by_set"].get("core", {}), rep["by_set"].get("perturb", {})
    ok = (core.get("accuracy") or 0) >= min_core
    lines = [
        "# 归因质量评测报告（自动生成，勿手改）",
        "",
        f"- 生成时间：{rep['generated_at']}",
        f"- 数据集：`{rep['dataset']}`",
        f"- 门槛（core accuracy ≥ {min_core:.0%}）：**{'PASS' if ok else 'FAIL'}**",
        "",
        "## 指标",
        "",
        "| 集合 | 条数 | accuracy | weighted accuracy | 未收录率 | 冤枉兜底 | 动作可执行率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, b in (("core（实测原文）", core), ("perturb（噪声扰动）", per), ("overall", o)):
        if not b.get("n"):
            continue
        wa = b.get("weighted_accuracy")
        lines.append(
            f"| {name} | {b['n']} | {b['accuracy']:.1%} | "
            f"{'—' if wa is None else f'{wa:.1%}'} | {b['fallback_rate']:.1%} | "
            f"{b['fallback_unfair']} | {b['action_coverage']:.1%} |"
        )

    lines += [
        "",
        "## 偏差声明（必须随报告一起看）",
        "",
        "- `core` 集与 `rules/failure_taxonomy.toml` **同源编写**，属自证：",
        "  它证明「实现符合设计意图」，**不证明「分类设计正确」**。",
        "- 真正的泛化能力看 `perturb` 那一列。它比 core 低多少，就是子串匹配的真实代价。",
        "- 未收录率不追求 0：空原因本来就应该落兜底，硬压会变成乱归因（比不归因危险）。",
        "",
    ]

    wrong = (per.get("wrong") or []) + (core.get("wrong") or [])
    if wrong:
        lines += ["## 失败用例（已知短板，按需修）", "",
                  "| 集合 | id | 期望 | 实际 | 原文 |", "|---|---|---|---|---|"]
        for w in wrong:
            lines.append(f"| {w['set']} | {w['id']} | {w['expect']} | {w['got']} | `{w['raw']}` |")
        lines.append("")
    if rep["unused_categories"]:
        lines += [f"> 规则里存在但评测集未覆盖的类别：{', '.join(rep['unused_categories'])}"
                  "（说明规则超前于数据，或该类型近期没再出现）", ""]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="归因质量评测")
    ap.add_argument("--cases", default=str(DEFAULT_CASES))
    ap.add_argument("--md", help="把 markdown 报告写到该路径")
    ap.add_argument("--json", help="把原始指标写到该路径")
    ap.add_argument("--min-core", type=float, default=0.95, help="core accuracy 门槛，默认 0.95")
    a = ap.parse_args()

    try:
        cats = load_taxonomy()
    except RulesError as e:
        print(f"[eval] 规则加载失败：{e}", file=sys.stderr)
        return 2

    rep = evaluate(load_cases(Path(a.cases)), cats)
    md = render_md(rep, a.min_core)
    print(md)

    if a.md:
        Path(a.md).parent.mkdir(parents=True, exist_ok=True)
        Path(a.md).write_text(md, encoding="utf-8")
        print(f"[eval] markdown → {a.md}")
    if a.json:
        Path(a.json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.json).write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[eval] json → {a.json}")

    core_acc = rep["by_set"].get("core", {}).get("accuracy") or 0
    return 0 if core_acc >= a.min_core else 1


if __name__ == "__main__":
    sys.exit(main())
