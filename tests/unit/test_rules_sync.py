# -*- coding: utf-8 -*-
"""规则配置的契约测试。

保护的是「配置漂移」这一类故障：有人在 toml 里改错顺序、把顶层键写进 [redline]、
或者新增动作码却忘了在 classify_failure.ACTIONS 里给实现——这些都不会报错，
只会让某个品静默漏过拦截。这里把它们变成红灯。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from rules_loader import RulesError, load_redline, load_taxonomy  # noqa: E402


def test_redline_groups_intact():
    r = load_redline()
    assert len(r["redline"]) == 7
    ip = r["redline"]["IP联名/卡通形象"]
    for w in ("哆啦A梦", "迪士尼", "Hello Kitty", "联名"):
        assert w in ip, f"IP 红线丢了 {w}"
    assert len(r["spec_2d"]) >= 20


def test_toplevel_keys_not_leaked_into_redline():
    """TOML 里 [redline] 之后的键会被并表。spec_2d 若被当成红线组，
    整类卷材/管材商品会被误杀。"""
    r = load_redline()
    for k in ("spec_2d", "packaging", "auto_parts", "junk_words", "junk_prefix_only"):
        assert k not in r["redline"], f"{k} 被并进 redline 表了"


def test_translate_sku_must_precede_title():
    """『选项名称翻译失败』含『名称翻译失败』子串，SKU 规则必须在前，
    否则所有 SKU 翻译失败都会被误判成标题问题（处置完全相反）。"""
    ids = [c["id"] for c in load_taxonomy()]
    assert ids.index("TRANSLATE_SKU") < ids.index("TRANSLATE_TITLE")


def test_fallback_is_last_and_empty():
    cats = load_taxonomy()
    assert cats[-1]["id"] == "PLATFORM_REJECT"
    assert cats[-1]["fingerprints"] == []
    for c in cats[:-1]:
        assert c["fingerprints"], f"{c['id']} 没有指纹会吞掉后面所有规则"


def test_every_action_has_implementation():
    """分类表里每个 action 都必须能在 ACTIONS 找到，否则命中后无处可去。"""
    from classify_failure import ACTIONS
    for c in load_taxonomy():
        assert c["action"] in ACTIONS, f"{c['id']} 的动作 {c['action']} 未实现"


def test_invalid_severity_rejected(tmp_path):
    p = tmp_path / "bad.toml"
    p.write_text(
        '[[category]]\nid = "X"\nlabel = "x"\nseverity = "随便写"\n'
        'action = "DISCARD_OFFER"\nfingerprints = ["abc"]\n', encoding="utf-8")
    with pytest.raises(RulesError, match="severity"):
        load_taxonomy(p, use_cache=False)


def test_wide_fingerprint_ordering_rejected(tmp_path):
    """前面的指纹若是后面某条的子串，说明写得太宽会抢先命中——必须报错。"""
    p = tmp_path / "order.toml"
    p.write_text(
        '[[category]]\nid = "A"\nlabel = "a"\nseverity = "可重试"\n'
        'action = "DISCARD_OFFER"\nplaybook = "x"\nfingerprints = ["图片"]\n\n'
        '[[category]]\nid = "B"\nlabel = "b"\nseverity = "可重试"\n'
        'action = "DISCARD_OFFER"\nplaybook = "x"\nfingerprints = ["图片数量不等于"]\n',
        encoding="utf-8")
    with pytest.raises(RulesError, match="顺序错误"):
        load_taxonomy(p, use_cache=False)


def test_missing_file_raises_not_silent(tmp_path):
    with pytest.raises(RulesError, match="不存在"):
        load_redline(tmp_path / "nope.toml", use_cache=False)
