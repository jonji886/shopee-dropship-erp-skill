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
    # 2026-12-01 从 7 组增至 8 组（VN Chanel/BPPB 事故）；
    # 2026-12-03 增至 9 组：新增「标题营销/时效/风格词」（2024新款/ins风/韩国网红）。
    assert len(r["redline"]) == 9
    ip = r["redline"]["IP联名/卡通形象"]
    for w in ("哆啦A梦", "迪士尼", "Hello Kitty", "联名"):
        assert w in ip, f"IP 红线丢了 {w}"
    # 2026-12-03 BR 站侵权警告：缩写/别名同样按 IP 处理，缺失就会从 SKU 名漏进线上
    for w in ("KT", "Kitty", "轻松熊", "克罗心", "水冰月", "美少女战士"):
        assert w in ip, f"BR 事故后补的 IP 别名丢了 {w}"
    assert len(r["spec_2d"]) >= 20


def test_brand_redline_has_counterfeits_and_style_borrow():
    """品牌闸的契约：大牌名与「X风/同款」借势写法都必须拦。
    依据：2026-12-01 VN 站「Phong Cách Chanel」被判 BPPB（假冒），
    原词表只有 6 个冷门牌，Chanel 完整穿过三道闸。"""
    r = load_redline()["redline"]
    brands = r["品牌名"]
    for w in ("Chanel", "香奈儿", "Gucci", "Dior", "爱马仕"):
        assert w in brands, f"品牌名红线丢了 {w}"
    style = r["品牌风格借势"]
    for w in ("小香风", "同款", "高仿", "双C", "CHA"):
        assert w in style, f"品牌借势红线丢了 {w}"


def test_title_hype_words_blocked_before_publish():
    """2026-12-03：营销/时效/风格词必须在选品闸、标题闸、发布闸三处同时 FAIL。

    用户点名的「2024新款 / ins风 / 韩国网红」若只降到 WARN，会穿过前置闸上线，
    改线上标题要动 7 站且平台不回滚违规定级——必须前置硬拦。
    """
    import prepublish_guard as pg
    import title_compliance as tc
    from rules_loader import TITLE_HYPE_GROUPS, redline_text_hits

    group = TITLE_HYPE_GROUPS[0]
    r = load_redline()["redline"]
    for w in ("热销", "新款", "ins风", "韩国网红", "高级感"):
        assert w in r[group], f"营销/时效/风格词表丢了 {w}"

    text = "2024新款 ins风 韩国网红 高级感 珍珠发夹"
    assert group in redline_text_hits(text, groups=TITLE_HYPE_GROUPS)

    verdict, issues, _ = tc.check_title(text, "zh")
    assert verdict == "FAIL"
    assert any(i["code"] == "TITLE_HYPE" and i["level"] == "FAIL" for i in issues), issues

    guard_issues = pg.check_detail({"title": text, "skus": [], "skuPropertyList": []})
    assert any(i["code"] == "title_hype" and i["level"] == "FAIL" for i in guard_issues), guard_issues


def test_clean_title_removes_hype_words():
    """清洗要真删词，不能只靠后置闸 FAIL——否则每次都要人工改。"""
    import clean_title as ct
    new, removed = ct.clean_title("2024新款 ins风 韩国网红 珍珠发夹8件套")
    assert "2024" not in new and "新款" not in new
    assert "ins" not in new and "韩国" not in new
    assert "珍珠发夹8件套" in new
    assert any("新款" in str(w) for w in removed)


def test_ip_brand_hits_shared_by_title_sku_ocr():
    """2026-12-03 BR 事故回归：三组红线在标题/SKU/主图 OCR 三处必须同口径。"""
    from rules_loader import redline_text_hits
    for text, expected in (
        ("羽毛发夹小香风5件套", "品牌风格借势"),
        ("E38黑皮kitty", "IP联名/卡通形象"),
        ("爱马仕橙,Phone 18 Pro", "品牌名"),
        ("网红同款 小熊毛绒抓夹", "品牌风格借势"),
    ):
        hits = redline_text_hits(text)
        assert expected in hits, f"{text!r} 没命中 {expected}: {hits}"


def test_title_compliance_blocks_redline_in_sku_names():
    """标题干净但 SKU 名藏 IP/品牌词 → 标题闸也必须 FAIL（不能只靠 prepublish_guard）。"""
    import title_compliance as tc
    verdict, issues, _ = tc.check_title("羽毛发夹6件套小熊款", "zh")
    assert verdict == "PASS"
    sku_issues = tc.check_skus(["J1-3#小香风5件套", "E38黑皮kitty"])
    assert any(i["code"] == "SKU_REDLINE" and i["level"] == "FAIL" for i in sku_issues), sku_issues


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
