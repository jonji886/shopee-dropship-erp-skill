#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
backflow.py — Shopee 轻出海 T+7/T+20 数据回流台账（2026-11-12 新增，移植 tiktok backflow 哲学）

背景：Shopee 链路 Step6 只统计发布成功率，发布之后的真实曝光/点击/转化没有任何回环，
"铺完就不管"是零出单后无法归因的直接原因。本脚本把回流纪律代码化：

  sync  从 publish_logs.csv（erp_api_client.py logs 输出）自动登记新发布成功品，
        计算 T+7 / T+20 复查日（按发布日期 +N 自然日）。
  due   列出到期/逾期未填数据的商品；有逾期 → 退出码 1。
  mark  人工从 Shopee 轻出海后台（商品表现/生命周期看板）抄录数据后回填：
        --stage t7 --exposure N --clicks N --orders N（t20 另有 --refund-rate）
  judge 按阈值判定 kill / 培养 / 放大 / 观察，写 verdict 列。
  stats 判定分布 + 各清单（赢家/待下架）+ 官方新卖家激励 KPI 对齐。
  index / index-due / index-stats（2026-11-19 新增，移植 tiktok 破零三闸之「入池体检」）：
        上架满 48h 强制体检——后台近 7 天曝光 + （可选）核心词搜索能否搜到本款。
        判定 POOLED / POOLED_LOW_EXPOSURE / PARTIAL_INDEX / NOT_POOLED / UNKNOWN。
        依据：出单是结果，入池是唯一能控的过程指标；224 品零出单 + 241 款从未回流
        的根因之一是"没入池也不知道"。未入池 → 换主图强制重收录（skill 原有 T+7
        规则提前到 T+2）。

数据来源（人工，无接口）：Shopee 轻出海卖家后台 → 商品表现/商品生命周期看板。
本脚本不联网；台账为 CSV（UTF-8-BOM，Excel 可直接开）。

判定阈值（默认，selection-rules 第七节奏口径可改文件顶部常量）：
  T+2  入池体检：曝光 < 100 或搜不到 → NOT_POOLED → 换主图强制重收录，48h 后复验
  T+20 有成交        → 放大（进第二批方向池）
  T+20 无曝光无转化  → kill（下架换品，off_shelf.py 流程）
  T+7 曝光≥100 无单  → 培养（改主图/调价后观察 T+20；Hero 档候选）
  T+7 曝光<100       → 观察（可能未入池，等 T+20；连续两周期仍 <100 建议换主图强制重收录）
"""
import argparse, csv, datetime, json, os, sys

T7, T20 = 7, 20
EXPOSURE_POD = 100       # T+7 入池检查线
INDEX_CHECK_HOURS = 48   # 入池体检时点：上架后 48h（tiktok 同口径）

LEDGER_FIELDS = [
    "source_id", "title", "publish_time", "shop",
    "t7_due", "t20_due",
    "t7_exposure", "t7_clicks", "t7_orders",
    "t20_exposure", "t20_clicks", "t20_orders", "t20_refund_rate",
    "verdict", "judged_at", "note",
]

# 入池体检单独落一张表：每条要记「哪个站、搜的什么词、搜没搜到、后台曝光」，
# 与 backflow.csv 的数值回填是两件事，混在一起会互相覆盖（tiktok 同教训）。
INDEX_CSV = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "erp_data", "index_check.csv")
INDEX_HEADER = [
    "source_id", "site", "shop", "title", "publish_date", "checked_at",
    "account_type", "keywords", "found", "exposure_7d", "verdict", "action", "note",
]


def _load(ledger):
    if not os.path.exists(ledger):
        return []
    return list(csv.DictReader(open(ledger, encoding="utf-8-sig")))


def _save(ledger, rows):
    os.makedirs(os.path.dirname(ledger) or ".", exist_ok=True)
    with open(ledger, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LEDGER_FIELDS})


def _date(s):
    try:
        return datetime.datetime.strptime(str(s)[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


def cmd_sync(a):
    logs = list(csv.DictReader(open(a.logs, encoding="utf-8-sig")))
    rows = _load(a.ledger)
    have = {r["source_id"] for r in rows}
    added = 0
    for lg in logs:
        if lg.get("状态") != "success":
            continue
        sid = str(lg.get("货源ID") or "").strip()
        if not sid or sid in have:
            continue
        pub = _date(lg.get("发布时间"))
        if pub is None:
            continue
        rows.append({
            "source_id": sid, "title": lg.get("标题", ""), "publish_time": str(lg.get("发布时间") or "")[:10],
            "shop": lg.get("店铺", ""),
            "t7_due": str(pub + datetime.timedelta(days=T7)),
            "t20_due": str(pub + datetime.timedelta(days=T20)),
        })
        added += 1
    _save(a.ledger, rows)
    print(f"[sync] 新登记 {added} 款，台账累计 {len(rows)} 款 -> {a.ledger}")


def cmd_due(a):
    rows = _load(a.ledger)
    today = datetime.date.today()
    due7, due20, overdue = [], [], []
    for r in rows:
        if r.get("t7_exposure"):
            continue
        d = _date(r.get("t7_due"))
        if d and d <= today:
            (overdue if d < today else due7).append(r)
        d2 = _date(r.get("t20_due"))
        if not r.get("t20_exposure") and d2 and d2 < today:
            overdue.append(r)
    if due7:
        print(f"T+7 今日到期 {len(due7)} 款:")
        for r in due7:
            print(f"  {r['source_id']} | {r['title'][:36]} | 发布 {r['publish_time']}")
    if due20:
        print(f"T+20 今日到期 {len(due20)} 款（此前已排除T+7已填）")
    if overdue:
        print(f"逾期未填 {len(overdue)} 款:")
        for r in overdue:
            print(f"  {r['source_id']} | {r['title'][:36]} | t7_due={r.get('t7_due')} t20_due={r.get('t20_due')}")
        print("→ 去 Shopee 轻出海后台商品表现看板抄曝光/点击/成交，跑 mark 回填")
        sys.exit(1)
    if not (due7 or due20 or overdue):
        print("[due] 无到期/逾期项")


def cmd_mark(a):
    rows = _load(a.ledger)
    hit = [r for r in rows if r["source_id"] == str(a.source_id)]
    if not hit:
        sys.exit(f"[mark] 台账无此货源ID: {a.source_id}（先 sync）")
    r = hit[0]
    stage = a.stage
    for key in ("exposure", "clicks", "orders"):
        val = getattr(a, key)
        if val is not None:
            r[f"{stage}_{key}"] = str(val)
    if a.refund_rate is not None:
        r[f"{stage}_refund_rate"] = str(a.refund_rate)
    _save(a.ledger, rows)
    print(f"[mark] {a.source_id} {stage}: 曝光={r.get(f'{stage}_exposure')} "
          f"点击={r.get(f'{stage}_clicks')} 成交={r.get(f'{stage}_orders')}")


def cmd_judge(a):
    rows = _load(a.ledger)
    today = str(datetime.date.today())
    scale, kill, nurture, watch, pending = [], [], [], [], []
    for r in rows:
        t20o, t20e = r.get("t20_orders"), r.get("t20_exposure")
        t7e, t7o = r.get("t7_exposure"), r.get("t7_orders")
        if t20o and int(float(t20o)) > 0:
            r["verdict"], r["judged_at"] = "放大", today
            scale.append(r)
        elif t20e is not None and t20o is not None and int(float(t20o or 0)) == 0:
            if not t20e or int(float(t20e)) == 0:
                r["verdict"], r["judged_at"] = "kill", today
                kill.append(r)
            else:
                r["verdict"], r["judged_at"] = "培养", today
                nurture.append(r)
        elif t7o and int(float(t7o)) > 0:
            r["verdict"], r["judged_at"] = "放大", today
            scale.append(r)
        elif t7e is not None:
            if int(float(t7e)) >= EXPOSURE_POD:
                r["verdict"], r["judged_at"] = "培养", today
                nurture.append(r)
            else:
                r["verdict"], r["judged_at"] = "观察", today
                watch.append(r)
        else:
            r["verdict"] = r.get("verdict") or "待回流"
            pending.append(r)
    _save(a.ledger, rows)
    for name, lst in (("放大", scale), ("培养", nurture), ("kill(下架换品)", kill),
                      ("观察", watch), ("待回流", pending)):
        if lst:
            print(f"{name} {len(lst)} 款:")
            for r in lst:
                print(f"  {r['source_id']} | {r['title'][:36]}")


def cmd_stats(a):
    rows = _load(a.ledger)
    from collections import Counter
    c = Counter(r.get("verdict") or "待回流" for r in rows)
    print(f"台账 {len(rows)} 款，判定分布: {dict(c.most_common())}")
    filled7 = sum(1 for r in rows if r.get("t7_exposure"))
    filled20 = sum(1 for r in rows if r.get("t20_exposure"))
    print(f"T+7 已回流 {filled7} 款 / T+20 已回流 {filled20} 款")
    # 官方新卖家激励 KPI 对齐（2026-11-19；预售/未完成率无接口，后台人工抄录）
    idx = _read_index()
    print("\n=== 官方新卖家激励任务对齐（2026-09-01~12-31）===")
    print(f"  任务三·成功发布商品数（目标 500）: 台账累计 {len(rows)} 款（台账=发布成功才登记；"
          f"任务口径为店铺在售数，以后台为准）")
    if idx:
        not_pooled = sum(1 for r in idx if r.get("verdict") == "NOT_POOLED")
        pooled = sum(1 for r in idx if r.get("verdict") in
                     ("POOLED", "POOLED_LOW_EXPOSURE", "PARTIAL_INDEX"))
        total_i = len(idx)
        print(f"  入池率 {100.0 * pooled / total_i:.1f}%（{pooled}/{total_i}，过程指标）"
              f"｜未入池 {not_pooled} 款待换主图重收录")
    else:
        print("  入池体检未开始（erp_data/index_check.csv 无记录）→ 跑 index-due 排期")
    print("  任务五·预售占比<10% / 30天未完成率≤3% / 30天订单>5单: 无接口，"
          "去 Shopee 轻出海后台人工核查（selection-rules 8.4）")


# ────────────────────── 入池体检（2026-11-19，移植 tiktok 破零三闸）──────────────────────

def _read_index():
    if not os.path.exists(INDEX_CSV):
        return []
    return list(csv.DictReader(open(INDEX_CSV, encoding="utf-8-sig")))


def _write_index(rows):
    os.makedirs(os.path.dirname(INDEX_CSV) or ".", exist_ok=True)
    with open(INDEX_CSV, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=INDEX_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in INDEX_HEADER})


def judge_index(found, exposure):
    """入池判定（轻出海口径：后台曝光为主判据，搜词为辅）。"""
    f = str(found or "").strip().lower()
    try:
        e = float(exposure) if str(exposure).strip() != "" else None
    except (TypeError, ValueError):
        e = None
    if f in ("yes", "y", "1", "true", "是", "搜到"):
        if e is not None and e < EXPOSURE_POD:
            return ("POOLED_LOW_EXPOSURE",
                    f"已收录但曝光 {e:g} < {EXPOSURE_POD}：标题词太窄/权重低 → Hero 档候选，"
                    f"Step4.7 补热搜词根，别换品")
        return ("POOLED", "已入池：等 T+7 回流看点击/成交，48h 内别改标题/主图（防重收录清零曝光）")
    if f in ("no", "n", "0", "false", "否", "没搜到"):
        if e is not None and e >= EXPOSURE_POD:
            return ("PARTIAL_INDEX",
                    f"有曝光({e:g})但核心词搜不到：标题与热搜词不匹配 → 只改标题补词根，"
                    f"不要动主图（换主图触发重收录）")
        return ("NOT_POOLED", f"未入池：换主图强制重收录（skill 原 T+7 规则提前到 T+2），48h 后复验")
    # 只填了曝光、没填搜词结果
    if e is not None:
        if e >= EXPOSURE_POD:
            return ("POOLED", f"按后台曝光 {e:g} ≥ {EXPOSURE_POD} 判已入池（搜词结果未记录，建议补 --found）")
        return ("POOLED_LOW_EXPOSURE", f"曝光 {e:g} < {EXPOSURE_POD}：疑未入池或词太窄，"
                                       f"补 --found yes|no 定性（换主图 or 补词根，动作相反别搞错）")
    return ("UNKNOWN", "曝光与搜词结果都没填，入池状态不可判 → 补 --found / --exposure-7d")


def cmd_index(a):
    rows = _load(a.ledger)
    hit = [r for r in rows if r["source_id"] == str(a.source_id)]
    if not hit:
        sys.exit(f"[index] 台账无此货源ID: {a.source_id}（先 sync）")
    src = hit[0]
    verdict, action = judge_index(a.found, a.exposure_7d)
    irows = _read_index()
    row = next((r for r in irows if r.get("source_id") == str(a.source_id)), None)
    if row is None:
        row = {"source_id": str(a.source_id)}
        irows.append(row)
    row.update({
        "site": a.site or "",
        "shop": src.get("shop", ""),
        "title": (src.get("title") or "")[:80],
        "publish_date": src.get("publish_time", ""),
        "checked_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "account_type": a.account or "fresh",
        "keywords": a.keyword or "",
        "found": a.found or "",
        "exposure_7d": "" if a.exposure_7d is None else a.exposure_7d,
        "verdict": verdict,
        "action": action,
        "note": a.note or "",
    })
    _write_index(irows)
    print(f"[index] {a.source_id} → {verdict}")
    print(f"[index] 动作：{action}")


def cmd_index_due(a):
    """上架满 48h 还没做入池体检的款——到期强制触发入口（退出码 1 = 有逾期）。"""
    rows = _load(a.ledger)
    if not rows:
        print("[index-due] 台账为空，先 python3 scripts/backflow.py sync")
        return
    today = datetime.date.today()
    checked = {str(r.get("source_id")) for r in _read_index() if str(r.get("verdict") or "")}
    pending, overdue, no_date = [], [], []
    for r in rows:
        sid = str(r.get("source_id") or "")
        pub = _date(r.get("publish_time"))
        if pub is None:
            no_date.append(r)
            continue
        age_days = (today - pub).days
        if age_days * 24 < INDEX_CHECK_HOURS:
            continue
        if sid in checked:
            continue
        item = (sid, r.get("shop") or "-", (r.get("title") or "")[:28], str(pub), age_days)
        (overdue if age_days * 24 >= INDEX_CHECK_HOURS + 24 else pending).append(item)
    print(f"=== 入池体检到期（今天 {today}，体检时点=上架后 {INDEX_CHECK_HOURS}h）===")
    if not pending and not overdue:
        print("无待检项。")
    for tag, items in (("逾期未检", overdue), ("刚到期待检", pending)):
        if not items:
            continue
        print(f"\n【{tag}】{len(items)} 项")
        print(f"  {'货源ID':<19} {'店铺':<10} {'上架日':<11} {'已挂':<5} 标题")
        for sid, shop, title, pub, age in sorted(items, key=lambda x: x[3]):
            print(f"  {sid:<19} {shop:<10} {pub:<11} {age:>3}天  {title}")
    if no_date:
        print(f"\n! {len(no_date)} 款缺 publish_time，无法排期（sync 后台账应有；手工补）")
    if pending or overdue:
        print("\n体检方法（轻出海口径，两条都要记）：")
        print("  1) Shopee 轻出海卖家后台 → 商品表现/生命周期看板 → 近 7 天曝光（主判据）")
        print("  2) 核心词搜索能否搜到本款：LinkFox youying 按词搜（积分计费、不翻页、单站单词，"
              "注意新品零销量按 sold 排序搜不到属正常，判读看有没有该 listing 而非排名）")
        print("  回填：python3 scripts/backflow.py index --source-id <id> --site my "
              "--found yes|no --keyword '<词>' --exposure-7d <数>")
    if overdue:
        print(f"\n❌ 逾期 = 错过入池判定窗口（曝光<{EXPOSURE_POD} 即该换主图重收录）")
        sys.exit(1)


def cmd_index_stats(a):
    rows = _read_index()
    if not rows:
        sys.exit(f"[index-stats] 还没有体检记录（{INDEX_CSV}）")
    from collections import Counter
    c = Counter(r.get("verdict") or "未判定" for r in rows)
    total = len(rows)
    pooled = sum(c.get(k, 0) for k in ("POOLED", "POOLED_LOW_EXPOSURE", "PARTIAL_INDEX"))
    print(f"=== 入池体检分布（共 {total} 款）===")
    for k, n in c.most_common():
        print(f"  {k:<22} {n}")
    print(f"\n入池率 {100.0 * pooled / total:.1f}%（含「收录但曝光低/词不匹配」；"
          f"真正可判死的未入池 {c.get('NOT_POOLED', 0)} 款）")
    if c.get("NOT_POOLED"):
        print("\n【待换主图强制重收录】")
        for r in rows:
            if r.get("verdict") == "NOT_POOLED":
                print(f"  {r.get('source_id')} | {r.get('site') or '-'} | {(r.get('title') or '')[:34]}")


def main():
    global INDEX_CSV
    ap = argparse.ArgumentParser(description="Shopee 轻出海 T+7/T+20 数据回流台账 + 入池体检")
    ap.add_argument("--ledger", default="erp_data/backflow.csv")
    ap.add_argument("--index-csv", default=INDEX_CSV, help="入池体检表路径（默认 erp_data/index_check.csv）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync"); s.add_argument("--logs", default="erp_data/publish_logs.csv")
    sub.add_parser("due")
    m = sub.add_parser("mark")
    m.add_argument("--source-id", required=True)
    m.add_argument("--stage", required=True, choices=["t7", "t20"])
    m.add_argument("--exposure", type=int)
    m.add_argument("--clicks", type=int)
    m.add_argument("--orders", type=int)
    m.add_argument("--refund-rate", type=float)
    sub.add_parser("judge")
    sub.add_parser("stats")
    i = sub.add_parser("index", help="单款入池体检回填（48h 强制）")
    i.add_argument("--source-id", required=True)
    i.add_argument("--site", help="站点（my/ph/th/vn/br/mx/tw，搜词验证用）")
    i.add_argument("--found", help="核心词搜索结果 yes|no")
    i.add_argument("--keyword", help="搜的核心词（记录用）")
    i.add_argument("--exposure-7d", help="后台商品表现近 7 天曝光（主判据）")
    i.add_argument("--account", default="fresh", help="搜索账号类型（默认 fresh 陌生账号）")
    i.add_argument("--note", default="")
    sub.add_parser("index-due", help="上架满 48h 未体检清单（退出码 1 = 逾期）")
    sub.add_parser("index-stats", help="入池率分布 + 待换主图清单")
    a = ap.parse_args()
    INDEX_CSV = a.index_csv
    {"sync": cmd_sync, "due": cmd_due, "mark": cmd_mark, "judge": cmd_judge,
     "stats": cmd_stats, "index": cmd_index, "index-due": cmd_index_due,
     "index-stats": cmd_index_stats}[a.cmd](a)


if __name__ == "__main__":
    main()
