# -*- coding: utf-8 -*-
"""文档/指标一致性闸门（不靠人记，靠这条测试）。

背景：README 曾出现同一指标两处不同（94 vs 104），SKILL.md 还留着已废弃的定价模板。
本测试把这些不一致变成 pytest 失败，任何人改文档/改代码都能立刻看到。

规则来源：metrics.json → doc_lint。
"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts"))
import metrics as M  # noqa: E402

TIERS = {"VERIFIED", "ARCHIVED_SUMMARY", "THIRD_PARTY_ONLY", "INFERRED", "UNKNOWN"}


@pytest.fixture(scope="module")
def data():
    return M.load()


def test_metrics_schema(data):
    """每个指标都必须能说出：值、口径、证据等级、出处。缺一个就不许存在。"""
    problems = []
    for mid, m in data["metrics"].items():
        for field in ("label", "display", "method", "tier", "evidence"):
            if not m.get(field):
                problems.append(f"{mid}: 缺 {field}")
        if m.get("tier") not in TIERS:
            problems.append(f"{mid}: tier={m.get('tier')} 不在 {sorted(TIERS)}")
        if not m.get("evidence"):
            problems.append(f"{mid}: 没有 evidence，数字无从复核")
    listed = {i for g in data["render"]["groups"] for i in g["ids"]}
    missing = set(data["metrics"]) - listed
    if missing:
        problems.append(f"指标未进 render.groups（会从 README 消失）：{sorted(missing)}")
    ghost = listed - set(data["metrics"])
    if ghost:
        problems.append(f"render.groups 引用了不存在的指标：{sorted(ghost)}")
    assert not problems, "metrics.json 结构不合规：\n" + "\n".join(problems)


def test_evidence_files_exist(data):
    problems = []
    M.check_evidence(data, problems)
    assert not problems, "证据缺失：\n" + "\n".join(problems)


def test_no_stale_numbers(data):
    """陈旧数字黑名单：改完数不更新文档，这里直接红。"""
    problems = []
    M.check_forbidden(data, problems)
    assert not problems, "文档里还有陈旧/错误数字：\n" + "\n".join(problems)


def test_numeric_assertions_match_metrics(data):
    problems = []
    M.check_assertions(data, problems)
    assert not problems, "文档数字与 metrics.json 不一致：\n" + "\n".join(problems)


def test_readme_result_block_not_hand_edited(data):
    problems = []
    M.check_render(data, problems)
    assert not problems, "README 结果表被手改或未重渲染：\n" + "\n".join(problems)


def test_readme_keeps_value_first_structure(data):
    """README 必须保持「结果/问题/方案/边界…」结构——防止又退回纯操作手册。"""
    problems = []
    M.check_structure(data, problems)
    assert not problems, "\n".join(problems)


def test_industry_benchmark_has_source():
    """行业口径必须有 URL 与可信层级，禁止出现无出处的耗时数字。"""
    path = os.path.join(M.ROOT, "benchmarks", "industry_baseline.json")
    bench = json.load(open(path, encoding="utf-8"))
    problems = []
    for b in bench["benchmarks"]:
        if not b.get("url"):
            problems.append(f"{b.get('id')}: 缺 url")
        if b.get("tier") not in TIERS:
            problems.append(f"{b.get('id')}: tier 非法")
        has_value = any(k for k in b if k.startswith("value_"))
        if b.get("tier") != "UNKNOWN" and not has_value:
            problems.append(f"{b.get('id')}: 非 UNKNOWN 却没有数值")
        if b.get("tier") == "UNKNOWN" and b.get("value_minutes") is not None:
            problems.append(f"{b.get('id')}: 标 UNKNOWN 却给了数值")
    assert not problems, "行业基准表不合规：\n" + "\n".join(problems)
