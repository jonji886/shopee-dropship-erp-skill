#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rules_loader.py — 规则配置加载器（唯一入口）

设计约束：
  - 零第三方依赖：用标准库 tomllib（Python >= 3.11）。不用 YAML 是为了避免引入 pyyaml。
  - 加载失败不静默：缺文件/字段缺失直接抛 RulesError，绝不用「默认空表」兜底——
    一条规则静默失效，等于拦不住的品被发出去，比报错严重得多。
  - 保序：tomllib 解析 [[category]] 得到的 list 保持书写顺序，分类器依赖这个顺序做 decide-once。

用法：
  from rules_loader import load_taxonomy, load_redline
  cats = load_taxonomy()          # list[dict]，按优先级排序
  red  = load_redline()           # {"redline": {组名: [词]}, "spec_2d": [...], ...}

CLI：
  python3 scripts/rules_loader.py check     # 校验并打印摘要（CI 用）
  python3 scripts/rules_loader.py dump      # 输出 JSON 便于比对
"""
from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

RULES_DIR = Path(__file__).resolve().parent.parent / "rules"
TAXONOMY_FILE = RULES_DIR / "failure_taxonomy.toml"
REDLINE_FILE = RULES_DIR / "redline.toml"

REQUIRED_CATEGORY_FIELDS = ("id", "label", "severity", "action", "fingerprints")
VALID_SEVERITY = {"整品失败", "单站点", "可重试", "可忽略"}
VALID_RISK = {"A", "B", "C"}

_cache: dict[str, object] = {}


class RulesError(RuntimeError):
    """规则配置不合法。调用方应视为启动失败，不要吞异常继续跑。"""


def _load_toml(path: Path) -> dict:
    if not path.exists():
        raise RulesError(f"规则文件不存在：{path}")
    try:
        with path.open("rb") as f:
            return tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise RulesError(f"规则文件语法错误 {path.name}: {e}") from e


def load_taxonomy(path: Path | str | None = None, *, use_cache: bool = True) -> list[dict]:
    """返回按优先级排序的分类规则列表。第一条 fingerprint 命中即返回。"""
    key = f"taxonomy:{path or TAXONOMY_FILE}"
    if use_cache and key in _cache:
        return _cache[key]  # type: ignore[return-value]

    p = Path(path) if path else TAXONOMY_FILE
    data = _load_toml(p)
    cats = data.get("category")
    if not isinstance(cats, list) or not cats:
        raise RulesError(f"{p.name}: 缺少 [[category]] 段")

    seen: set[str] = set()
    for i, c in enumerate(cats):
        missing = [f for f in REQUIRED_CATEGORY_FIELDS if f not in c]
        if missing:
            raise RulesError(f"{p.name}: 第 {i + 1} 条 category 缺字段 {missing}")
        cid = c["id"]
        if cid in seen:
            raise RulesError(f"{p.name}: category id 重复 {cid!r}（台账靠它做唯一键）")
        seen.add(cid)
        if c["severity"] not in VALID_SEVERITY:
            raise RulesError(f"{p.name}: {cid} severity 非法 {c['severity']!r}，允许 {sorted(VALID_SEVERITY)}")
        if c.get("risk", "A") not in VALID_RISK:
            raise RulesError(f"{p.name}: {cid} risk 非法 {c['risk']!r}")
        fps = c["fingerprints"]
        if not isinstance(fps, list):
            raise RulesError(f"{p.name}: {cid} fingerprints 必须是数组")
        # 允许且仅允许最后一条为空（兜底类）
        if not fps and i != len(cats) - 1:
            raise RulesError(f"{p.name}: {cid} 没有 fingerprint 却不是最后一条，会吞掉后面所有规则")
        if c.get("action") and not c.get("auto_fixable") and not c.get("needs_human") and not c.get("playbook"):
            raise RulesError(f"{p.name}: {cid} 不可自动修复，但既无 needs_human 也无 playbook，命中后无处置说明")

    # 特异性检查：若前一条的 fingerprint 是后一条的子串，说明前一条写得太宽，
    # 会把本该归后一条的文本也吃掉（例 "图片" 在前会吞掉 "图片数量不等于层级变体选项"）。
    for i, a in enumerate(cats):
        for fp_a in a["fingerprints"]:
            for b in cats[i + 1:]:
                for fp_b in b["fingerprints"]:
                    if fp_a != fp_b and fp_a in fp_b:
                        raise RulesError(
                            f"{p.name}: 顺序错误 —— {a['id']}.{fp_a!r} 是 {b['id']}.{fp_b!r} 的子串，"
                            f"太宽会抢先命中；把 {b['id']} 上移，或把 {fp_a!r} 写具体"
                        )

    _cache[key] = cats
    return cats


def load_redline(path: Path | str | None = None, *, use_cache: bool = True) -> dict:
    key = f"redline:{path or REDLINE_FILE}"
    if use_cache and key in _cache:
        return _cache[key]  # type: ignore[return-value]

    p = Path(path) if path else REDLINE_FILE
    data = _load_toml(p)
    if not isinstance(data.get("redline"), dict) or not data["redline"]:
        raise RulesError(f"{p.name}: 缺少 [redline] 段")
    # TOML 陷阱：写在 [redline] 之后的顶层键会被并入该表。这里显式拦下，
    # 否则 spec_2d 之类的词表会被当成红线组，造成整类商品误杀。
    reserved = {"spec_2d", "packaging", "auto_parts", "junk_words",
                "junk_prefix_only", "version", "updated_at"}
    leaked = reserved & set(data["redline"])
    if leaked:
        raise RulesError(
            f"{p.name}: 顶层键 {sorted(leaked)} 被写进了 [redline] 段。"
            f"TOML 要求顶层键在第一个 [table] 之前，请上移。"
        )
    for group, words in data["redline"].items():
        if not isinstance(words, list) or not words:
            raise RulesError(f"{p.name}: redline 组 {group!r} 为空")
        if not all(isinstance(w, str) for w in words):
            raise RulesError(f"{p.name}: redline 组 {group!r} 含非字符串词条")
    _cache[key] = data
    return data


# 风险等级最高的三组：标题/SKU/主图 OCR 命中即 FAIL。
# 与「液体化工/带电/食品」等品类禁入分开——那些由 select_gate 在选品期判，
# 这里三组是知识产权/假冒，贯穿全链路三处闸门，单一真源避免口径漂移。
IP_BRAND_GROUPS = ("IP联名/卡通形象", "品牌名", "品牌风格借势")

# 标题营销/时效/风格词同样是判定型红线（2026-12-03 新增）：
# 选品闸扫全部 redline 组，标题闸/发布闸必须显式带上这一组，避免口径漂移。
TITLE_HYPE_GROUPS = ("标题营销/时效/风格词",)


def redline_text_hits(text: str, groups=None) -> dict[str, list[str]]:
    """扫描文本里的 IP/品牌/借势词，返回 {组名: [命中词]}。

    2026-12-03 BR 侵权警告后统一：select_gate / title_compliance /
    prepublish_guard 共用这一份匹配逻辑，避免「选品闸认识 KT，标题闸不认识」。
    """
    s = str(text or "").lower()
    if not s:
        return {}
    groups = groups or IP_BRAND_GROUPS
    rules = load_redline().get("redline", {})
    out: dict[str, list[str]] = {}
    for g in groups:
        hit = sorted({w for w in rules.get(g, []) if w and w.lower() in s})
        if hit:
            out[g] = hit
    return out


def summary() -> dict:
    cats = load_taxonomy()
    red = load_redline()
    return {
        "taxonomy_categories": len(cats),
        "taxonomy_fingerprints": sum(len(c["fingerprints"]) for c in cats),
        "auto_fixable": sum(1 for c in cats if c.get("auto_fixable")),
        "needs_human": sum(1 for c in cats if not c.get("auto_fixable")),
        "redline_groups": len(red["redline"]),
        "redline_words": sum(len(v) for v in red["redline"].values()),
        "spec_2d_words": len(red.get("spec_2d", [])),
        "junk_words": len(red.get("junk_words", [])),
        "title_hype_words": len(red["redline"].get(TITLE_HYPE_GROUPS[0], [])),
        "categories": [c["id"] for c in cats],
    }


def main() -> int:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    try:
        if cmd == "dump":
            print(json.dumps({"taxonomy": load_taxonomy(), "redline": load_redline()},
                             ensure_ascii=False, indent=1))
            return 0
        s = summary()
        print("[rules] OK")
        for k, v in s.items():
            print(f"  {k}: {v}")
        return 0
    except RulesError as e:
        print(f"[rules] FAIL: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
