#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
classify_failure.py — 失败原文 → 可执行动作（确定性判定，不用 LLM、不检索）

为什么不是 RAG：实测 47 条失败的原文只收敛到个位数文本形态，归因是 f(文本) → 动作 的
确定性映射。向量检索在这里只会引入不可断言的随机性，而且判定结果会直接驱动写操作。

匹配语义（decide-once）：
  按 rules/failure_taxonomy.toml 的书写顺序，第一条 fingerprint 命中即返回，不做多标签。
  因此规则文件的顺序是契约——改顺序等于改行为，必须跑 eval。

动作码 → 执行脚本映射见 ACTIONS。归因只是第一步，能不能长出动作才是价值所在。

用法：
  python3 scripts/classify_failure.py --text "发布失败：名称翻译失败"
  python3 scripts/classify_failure.py --file errs.txt        # 一行一条
  python3 scripts/classify_failure.py --json '{"a":"..."}'   # 批量
  python3 scripts/classify_failure.py --list                 # 打印完整分类表

退出码：0=全部已归类；3=存在落兜底（未归因）的条目。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rules_loader import RulesError, load_taxonomy  # noqa: E402

# 动作码 → 现实世界要跑什么。空字符串=没有自动化动作，只能人工。
ACTIONS: dict[str, dict] = {
    "ROTATE_ERPCODE": {
        "kind": "write",
        "cmd": "python3 scripts/update_erp_item.py update --num-iid <id> --erp-code <offerId>-2",
        "precheck": "python3 scripts/erp_api_client.py logs --ids <offerId>  # 已有 success 就不要重提",
        "note": "每换一次码会再占位，轮换不能无限继续",
    },
    "RESET_STOCK_SOURCE": {
        "kind": "config",
        "cmd": "铺货设置改回「使用商品来源」（接口不传 publishConfig）",
        "precheck": "python3 scripts/prepublish_guard.py --ids <id>  # 关卡3 可事前拦",
        "note": "",
    },
    "DISCARD_OFFER": {
        "kind": "none",
        "cmd": "",
        "precheck": "",
        "note": "弃品，换同品类 offer。不要试图在 ERP 里逐个删 SKU 硬救",
    },
    "REPAIR_SKU_STRUCT": {
        "kind": "write",
        "cmd": "python3 scripts/repair_erp_item.py --ids <id> --mode single_tier|unify_pic",
        "precheck": "python3 scripts/fix_sku_names.py --ids <id> --unique-suffix  # 撞名先改",
        "note": "unify_pic 优先于重建变体结构（重建实测 5~6 轮仍失败）",
    },
    "RECOLLECT_OR_SWAP": {
        "kind": "write",
        "cmd": "python3 scripts/repair_erp_item.py --ids <id> --mode fix_imgs",
        "precheck": "python3 scripts/prepublish_guard.py --ids <id>  # 关卡2 查主图",
        "note": "描述图/详情图重采幂等不刷新，只能换同款 offer",
    },
    "FILL_ATTR_OR_DISCARD": {
        "kind": "manual",
        "cmd": "",
        "precheck": "",
        "note": "BR「注册ID」无真实资质勿伪造；SKU=0 直接换有变体 offer",
    },
    "RENAME_SKU": {
        "kind": "write",
        "cmd": "python3 scripts/fix_sku_names.py --ids <id> --unique-suffix",
        "precheck": "",
        "note": "单站点失败其余站成功可不处理",
    },
    "SHORTEN_TITLE": {
        "kind": "write",
        "cmd": "python3 scripts/llm_title_rewrite.py --ids <id> --max-len 45",
        "precheck": "python3 scripts/clean_title.py clean-all --out ./erp_data",
        "note": "VN 站高发；改采集箱标题不影响已发布线上标题",
    },
    "IGNORE_SITE": {
        "kind": "none",
        "cmd": "",
        "precheck": "",
        "note": "单站点失败≠整品失败，其余站点成功即算该品成功",
    },
    "MANUAL_TRIAGE": {
        "kind": "manual",
        "cmd": "",
        "precheck": "",
        "note": "接口没给原因，打开 ERP 发布记录页看站点级状态；勿盲目重提",
    },
}

FALLBACK_ID = "PLATFORM_REJECT"


class Verdict(dict):
    """分类结果。用 dict 子类是为了直接 json.dumps，不用再转一次。"""

    @property
    def is_fallback(self) -> bool:
        return self["category"] == FALLBACK_ID


def _norm(text: str | None) -> str:
    if not text:
        return ""
    return " ".join(str(text).replace("\u3000", " ").split()).casefold()


def _nospace(s: str) -> str:
    return s.replace(" ", "")


def classify(text: str | None, categories: list[dict] | None = None) -> Verdict:
    """返回唯一判定。永不抛异常：任何输入都会落到兜底类，由调用方决定是否接受。"""
    cats = categories if categories is not None else load_taxonomy()
    raw = "" if text is None else str(text)
    hay = _norm(text)
    hay_ns = _nospace(hay)

    for c in cats:
        fps = c["fingerprints"]
        if not fps:
            return _verdict(c, "", raw)
        if not hay:
            continue
        for fp in fps:
            f = _norm(fp)
            if not f:
                continue
            # 二次尝试：去掉所有空格再比一次。真实日志会出现 "0 - 500000" / "0-500000"
            # 这类纯排版差异，不归一化就会漏判（eval FC207 暴露）。
            if f in hay or _nospace(f) in hay_ns:
                return _verdict(c, fp, raw)
    # 规则表被改坏（没有兜底类）时的最后一道保护
    c = cats[-1]
    return _verdict(c, "", raw)


def _verdict(c: dict, matched: str, raw: str) -> Verdict:
    action = c.get("action", "MANUAL_TRIAGE")
    meta = ACTIONS.get(action, {"kind": "unknown", "cmd": "", "precheck": "", "note": ""})
    return Verdict(
        category=c["id"],
        label=c["label"],
        severity=c["severity"],
        action=action,
        action_kind=meta["kind"],
        action_cmd=meta["cmd"],
        auto_fixable=bool(c.get("auto_fixable", False)),
        risk=c.get("risk", "A"),
        matched_fingerprint=matched,
        playbook=(c.get("playbook") or "").strip(),
        needs_human=c.get("needs_human", ""),
        raw=raw,
    )


def _print_table(cats: list[dict]) -> None:
    print(f"{'#':>2}  {'id':<20} {'severity':<8} {'action':<20} {'auto':<5} {'risk':<4} fps")
    for i, c in enumerate(cats, 1):
        print(f"{i:>2}  {c['id']:<20} {c['severity']:<8} {c.get('action', ''):<20} "
              f"{'Y' if c.get('auto_fixable') else 'N':<5} {c.get('risk', 'A'):<4} "
              f"{len(c['fingerprints'])}")


def main() -> int:
    ap = argparse.ArgumentParser(description="失败原文 → 动作码（确定性分类）")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="单条失败原文")
    g.add_argument("--file", help="每行一条失败原文")
    g.add_argument("--json", help="JSON 对象或数组，值为失败原文")
    g.add_argument("--list", action="store_true", help="打印分类表")
    ap.add_argument("--pretty", action="store_true", help="缩进输出")
    a = ap.parse_args()

    try:
        cats = load_taxonomy()
    except RulesError as e:
        print(f"[classify] 规则加载失败：{e}", file=sys.stderr)
        return 1

    if a.list:
        _print_table(cats)
        return 0

    if a.text is not None:
        v = classify(a.text, cats)
        print(json.dumps(v, ensure_ascii=False, indent=2 if a.pretty else None))
        return 0 if not v.is_fallback else 3

    if a.file:
        items = [ln.strip() for ln in Path(a.file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    else:
        data = json.loads(a.json)
        items = list(data.values()) if isinstance(data, dict) else list(data)

    out = [classify(t, cats) for t in items]
    print(json.dumps(out, ensure_ascii=False, indent=2 if a.pretty else None))
    fallback = sum(1 for v in out if v.is_fallback)
    if fallback:
        print(f"[classify] {fallback}/{len(out)} 条落到兜底 {FALLBACK_ID}，需人工归因后回写规则",
              file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
