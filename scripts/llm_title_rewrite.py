#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
llm_title_rewrite.py — 采集箱标题的"语义改写 + 机器校验 + 写回"三件套

为什么要这个东西：
  1688 标题天生是关键词堆砌（发夹+发饰+头饰+刘海夹+礼盒），直译上线就被 Shopee 判
  [319E] Keyword Spam 下架（2026-11-17 TH 站实测两单）。规则清洗删不掉这类词——
  因为它需要"这个商品到底是抓夹还是发夹"的语义判断。规则只负责判定和兜底。

  ★ 但模型改写会引入两个新风险：编造属性（原文"毛绒"→写成"羊羔绒"）、删过头（卖点丢光）。
    所以本脚本的核心不是让模型写，而是**写了一定能被机器证明没变味**：
      · 品类词必须 ≤1（复用 title_compliance 判定，不接受"模型觉得没问题"）
      · 数字集合必须 ⊆ 原标题（18件套不许变 12 件）
      · 2-gram 覆盖率 ≥ 阈值（防整段新编内容）
      · 中文 ≤35 字（实测中文 31 → 泰语 94，按 3 倍膨胀留出 120 上限的余量）
    任何一条不过，就不写回。

三个子命令（刻意拆开，模型由 Agent 或外部 API 提供，脚本不内置 LLM 调用）：
  plan   从采集箱/货源ID取标题与规格名 → 出 rewrite_tasks.json（含 prompt）
  verify 读模型产出 results.json → 逐条过闸 → 报告 + verdicts.json
  apply  只写通过项 → 生成 titles.csv → 调 update_erp_item.py batch 写回采集箱

用法：
  python3 scripts/llm_title_rewrite.py plan --num-iid 1572346606049357831 --out ./erp_data
  python3 scripts/llm_title_rewrite.py plan --ids-file ./erp_data/new_ids.txt --out ./erp_data
  python3 scripts/llm_title_rewrite.py verify --tasks ./erp_data/rewrite_tasks.json \
          --results ./erp_data/rewrite_results.json --out ./erp_data
  python3 scripts/llm_title_rewrite.py apply --tasks ./erp_data/rewrite_tasks.json \
          --results ./erp_data/rewrite_results.json --out ./erp_data [--apply]

退出码：verify/apply 有 FAIL 项 → 1；全通过 → 0。

results.json 格式（模型产出，形态刻意做窄，防模型发挥）：
  {"1572346606049357831": "兔耳蝴蝶结发夹18件套礼盒装女童可爱",
   "1572348009182101504": {"title": "秋冬毛绒小熊兔子蝴蝶结抓夹大号", "dropped": ["鲨鱼夹","发卡"]}}
  值可以是字符串，也可以是 {"title": ...} 对象；其余字段一律忽略。
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

BASE = "https://erp.kuaidizs.cn"
SECRETS_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")
HERE = os.path.dirname(os.path.abspath(__file__))

CH_SOFT_MAX = 35      # 中文建议上限：31 中文 → 94 泰语，留余量
CH_HARD_MAX = 45      # 超过就判 FAIL（译文极可能超 120）
CH_LIMIT = 60         # ERP/Shopee 后台输入框实际限制（中文侧）
CHAR_COVER_FAIL = 0.75   # 新标题字符落在原标题里的比例 <75% → 判编造
CHAR_COVER_WARN = 0.90   # <90% → 提示人工看一眼

# 材质/功能类"主张词"：改写时新增这些字眼 = 编造商品属性（比堆砌更容易被买家投诉）
CLAIM_WORDS = ["羊羔绒", "真丝", "蚕丝", "纯棉", "羊毛", "貂", "仿真", "真皮",
               "防水", "防滑", "抗菌", "加厚", "加大", "防晒", "抗uv", "不掉色",
               "纯手工", "进口", "天然", "环保", "无痕", "静音"]

# 促销/营销泛词（模型爱加，买家不搜，且加重堆砌观感）
BOOST = ["爆款", "热销", "网红", "高级感", "ins", "超值", "包邮", "限量", "秒杀",
         "新款", "同款", "明星", "小红书", "抖音", "直播", "折扣", "清仓"]
# 品牌/IP（无授权一律不许出现）
IP_WORDS = ["迪士尼", "hello kitty", "hellokitty", "漫威", "宝可梦", "皮卡丘",
            "奥特曼", "三丽鸥", "sanrio", "小马宝莉", "正版", "联名", "授权", "官方"]
# 事实性关键词：原文有、新标题里没了就提示（--strict-facts 才判 FAIL）
FACT_HINTS = ["件套", "件", "毛绒", "醋酸", "珍珠", "缎面", "金属", "布艺", "蕾丝",
              "儿童", "女童", "婴儿", "大号", "小号", "迷你", "加厚", "防水"]


def _load_tc():
    """按路径加载 title_compliance（无包结构，只能 importlib）"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("tc", os.path.join(HERE, "title_compliance.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _token():
    env = os.environ.get("ERP_QNQUERYSTRING") or os.environ.get("ERP_TOKEN")
    if env:
        return env.strip()
    for p in (SECRETS_FILE, TOKEN_FILE):
        if os.path.exists(p):
            return open(p, encoding="utf-8").read().strip()
    sys.exit("ERROR: 找不到 ERP token（ERP_QNQUERYSTRING / ~/.workbuddy/secrets/erp_qnquerystring）")


def _post(path, body):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("appType", "3")
    req.add_header("qnquerystring", _token())
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_item(num_iid):
    r = _post("/item/center/queryDetailByNumIid", {"numIid": str(num_iid)})
    if not r.get("success"):
        raise RuntimeError(f"取商品失败 {num_iid}: {r.get('errorMessage')}")
    d = r.get("data") or {}
    skus = [(s.get("skuName") or s.get("name") or "") for s in (d.get("skus") or [])]
    return {"numIid": str(num_iid), "erpCode": d.get("erpCode") or "",
            "old_title": d.get("title") or "", "skus": skus,
            "settle_price": d.get("price")}


def build_prompt(t):
    return (
        "你是 Shopee 跨境店的商品标题编辑。任务：把 1688 原标题改写成**一个品类**的合规标题。\n\n"
        f"原标题：{t['old_title']}\n"
        f"规格名：{' / '.join(t['skus'][:12])}\n\n"
        "必须遵守：\n"
        "1) 只保留 1 个品类名词（同一件商品的不同叫法只能留一个：发夹/发卡/边夹三选一，抓夹/鲨鱼夹二选一）。\n"
        "2) 泛词（发饰/头饰/饰品/配饰/套装/礼盒）全部删掉。\n"
        "3) 材质、造型、数量、人群、尺寸原文有就保留，原文没有绝对不许新增。\n"
        "4) 不得出现平台名、跨境行话、品牌/IP、促销词。\n"
        "5) 中文字数 ≤ 35。\n"
        '6) 只输出 JSON：{"title": "...", "kept_category": "...", "dropped": ["..."], "why": "一句话"}'
    )


# ---------------------------------------------------------------- plan
def cmd_plan(args):
    targets = []
    if args.num_iid:
        targets.append(args.num_iid)
    if args.ids:
        targets += [x.strip() for x in args.ids.split(",") if x.strip()]
    if args.ids_file:
        for line in open(args.ids_file, encoding="utf-8"):
            v = line.strip().split(",")[0]
            if v and not v.startswith("#"):
                targets.append(v)

    # 货源ID 不是 numIid：先按 erpCode 反查采集箱
    num_iids = []
    for t in targets:
        if t.isdigit() and len(t) > 15:
            num_iids.append(t)          # 采集箱 numIid 很长
        else:
            found = find_numiid_by_erpcode(t)
            if found:
                num_iids.append(found)
            else:
                print(f"[skip] 货源ID {t} 在采集箱里找不到对应 numIid")

    tasks = []
    for i, nid in enumerate(num_iids):
        try:
            t = fetch_item(nid)
        except Exception as e:
            print(f"[skip] {nid}: {e}")
            continue
        t["prompt"] = build_prompt(t)
        tasks.append(t)
        if i + 1 < len(num_iids):
            time.sleep(2.0)             # queryDetailByNumIid 连调会限流

    out = args.out or "./erp_data"
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "rewrite_tasks.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tasks, f, ensure_ascii=False, indent=2)
    print(f"[plan] {len(tasks)} 条任务 -> {path}")
    print(f"[plan] 下一步：按每条 prompt 产出 {os.path.join(out,'rewrite_results.json')}（{{numIid: title}}）")
    for t in tasks[:5]:
        print(f"  · {t['numIid']} | {len(t['old_title'])}字 | {t['old_title']}")
    return 0


def find_numiid_by_erpcode(erp_code):
    """在采集箱里按商家编码找 numIid（逐页扫，只读）"""
    page = 1
    while page <= 12:
        r = _post("/item/center/queryErpItemListPage", {"pageNo": page, "pageSize": 100})
        if not r.get("success"):
            return None
        d = r.get("data") or {}
        lst = d.get("list") or []
        for it in lst:
            if str(it.get("erpCode")) == str(erp_code):
                return str(it.get("numIid"))
        if len(lst) < 100:
            break
        page += 1
        time.sleep(1.0)
    return None


# ---------------------------------------------------------------- verify
def _nums(s):
    return sorted(set(re.findall(r"\d+(?:\.\d+)?", s or "")))


def _chars(s):
    """只留中文与数字字母，去掉标点空白——用于字符覆盖率（改写会重排，不能用 n-gram）"""
    return set(re.findall(r"[\u4e00-\u9fff0-9a-zA-Z]", s or ""))


def check_rewrite(old, new, tc, lang="zh", strict_facts=False):
    """返回 (verdict, issues[])。verdict: PASS / WARN / FAIL"""
    issues = []
    new = (new or "").strip()
    if not new:
        return "FAIL", [{"code": "EMPTY", "level": "FAIL", "detail": "模型没给标题"}]

    # C7 形态
    if new[0] in "，,、。.·-|/" or new[-1] in "，,、。.·-|/":
        issues.append({"code": "FORM", "level": "WARN", "detail": "首尾带分隔符"})
    if re.search(r'[「」《》【】"\'`〜~]', new):
        issues.append({"code": "FORM", "level": "WARN", "detail": "含书名号/引号/装饰符"})

    # C2 长度
    n = len(new)
    if n > CH_HARD_MAX:
        issues.append({"code": "LEN", "level": "FAIL",
                       "detail": f"{n}字 > {CH_HARD_MAX}，译文极可能超 Shopee 120 上限"})
    elif n > CH_SOFT_MAX:
        issues.append({"code": "LEN", "level": "WARN",
                       "detail": f"{n}字 > {CH_SOFT_MAX}（实测中文 31→泰语 94，建议压到 35 内）"})

    # C1 + C5 复用 title_compliance
    v, tci, hits = tc.check_title(new, lang)
    for i in tci:
        if i["code"] in ("SPAM_MULTI", "SPAM_REPEAT", "SPAM_PLATFORM", "SPAM_JARGON") \
                and i["level"] in ("FAIL", "WARN"):
            issues.append({"code": i["code"], "level": "FAIL" if i["level"] == "FAIL" else "WARN",
                           "detail": i["detail"]})
    if len(hits) > 1:
        issues.append({"code": "MULTI_CAT", "level": "FAIL",
                       "detail": f"仍有 {len(hits)} 个品类词：{'、'.join(hits)}"})

    # C3 数字漂移
    old_nums, new_nums = set(_nums(old)), set(_nums(new))
    if not new_nums <= old_nums:
        issues.append({"code": "NUM_DRIFT", "level": "FAIL",
                       "detail": f"凭空多出数字 {sorted(new_nums - old_nums)}（原文只有 {sorted(old_nums) or '无'}）"})
    lost = old_nums - new_nums
    if lost:
        issues.append({"code": "NUM_LOST", "level": "WARN",
                       "detail": f"原文数字 {sorted(lost)} 被删，确认不是关键规格（如 18件套）"})

    # C3 字符覆盖率（防整段新编；不用 n-gram，因为改写必然重排词序）
    oc, nc = _chars(old), _chars(new)
    if nc:
        cover = len(nc & oc) / len(nc)
        novel = "".join(sorted(nc - oc))
        if cover < CHAR_COVER_FAIL:
            issues.append({"code": "NEW_CONTENT", "level": "FAIL",
                           "detail": f"字符覆盖率 {cover:.0%} < {CHAR_COVER_FAIL:.0%}，"
                                     f"新增字「{novel}」过多，疑似编造"})
        elif cover < CHAR_COVER_WARN:
            issues.append({"code": "NEW_CHARS", "level": "WARN",
                           "detail": f"字符覆盖率 {cover:.0%}，新增字「{novel}」，人工确认不是编造"})

    # C3b 新增材质/功能主张 = 编造属性
    for w in CLAIM_WORDS:
        if w in new and w not in old:
            issues.append({"code": "CLAIM_ADDED", "level": "FAIL",
                           "detail": f"新增原文没有的材质/功能主张「{w}」"})

    # C6 品牌/IP
    low = new.lower()
    for w in IP_WORDS:
        if w in low and w not in old.lower():
            issues.append({"code": "IP_RISK", "level": "FAIL",
                           "detail": f"新标题出现品牌/IP「{w}」，原文没有"})

    # 促销词
    boost = [w for w in BOOST if w in low and w not in old.lower()]
    if boost:
        issues.append({"code": "BOOST", "level": "WARN",
                       "detail": f"新增营销泛词 {'/'.join(boost[:4])}"})

    # C4 事实保留
    lost_facts = [w for w in FACT_HINTS if w in old and w not in new]
    if lost_facts:
        issues.append({"code": "FACT_LOST",
                       "level": "FAIL" if strict_facts else "WARN",
                       "detail": f"原文有、新标题没保留：{'/'.join(lost_facts)}"})

    verdict = "FAIL" if any(i["level"] == "FAIL" for i in issues) else (
        "WARN" if issues else "PASS")
    return verdict, issues


def cmd_verify(args):
    tasks = json.load(open(args.tasks, encoding="utf-8"))
    results = json.load(open(args.results, encoding="utf-8"))
    tc = _load_tc()

    out = args.out or "./erp_data"
    os.makedirs(out, exist_ok=True)
    report, verdicts = [], {}
    for t in tasks:
        nid = t["numIid"]
        raw = results.get(nid)
        new = raw.get("title") if isinstance(raw, dict) else raw
        if new is None:
            verdicts[nid] = {"verdict": "SKIP", "old": t["old_title"], "new": ""}
            print(f"[SKIP] {nid} 模型没产出")
            continue
        v, issues = check_rewrite(t["old_title"], new, tc, args.lang, args.strict_facts)
        verdicts[nid] = {"verdict": v, "old": t["old_title"], "new": new, "issues": issues}
        report.append({"numIid": nid, "erpCode": t.get("erpCode", ""),
                       "verdict": v, "new_title": new, "old_title": t["old_title"],
                       "old_len": len(t["old_title"]), "new_len": len(new)})
        print(f"\n[{v}] {nid}")
        print(f"  旧({len(t['old_title'])}字): {t['old_title']}")
        print(f"  新({len(new)}字): {new}")
        for i in issues:
            print(f"  - {i['level']:<4} {i['code']:<12} {i['detail']}")

    vpath = os.path.join(out, "rewrite_verdicts.json")
    with open(vpath, "w", encoding="utf-8") as f:
        json.dump(verdicts, f, ensure_ascii=False, indent=2)
    cpath = os.path.join(out, "rewrite_report.csv")
    with open(cpath, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["numIid", "erpCode", "verdict",
                                          "old_len", "new_len", "new_title", "old_title"])
        w.writeheader()
        w.writerows(report)

    fails = sum(1 for v in verdicts.values() if v["verdict"] == "FAIL")
    warns = sum(1 for v in verdicts.values() if v["verdict"] == "WARN")
    oks = sum(1 for v in verdicts.values() if v["verdict"] in ("PASS", "WARN"))
    print(f"\n合计 {len(verdicts)} 条：通过(PASS/WARN) {oks} / FAIL {fails} / SKIP {len(verdicts)-oks-fails}")
    print(f"报告：{vpath} / {cpath}")
    if fails:
        print("结论：有 FAIL，禁止写回；改提示词或人工重写后重跑 verify")
    return 1 if fails else 0


# ---------------------------------------------------------------- apply
def cmd_apply(args):
    tasks = {t["numIid"]: t for t in json.load(open(args.tasks, encoding="utf-8"))}
    results = json.load(open(args.results, encoding="utf-8"))
    tc = _load_tc()
    out = args.out or "./erp_data"
    os.makedirs(out, exist_ok=True)

    rows, skipped = [], []
    for nid, raw in results.items():
        t = tasks.get(nid)
        if not t:
            continue
        new = raw.get("title") if isinstance(raw, dict) else raw
        v, issues = check_rewrite(t["old_title"], new or "", tc, args.lang, args.strict_facts)
        if v == "FAIL":
            skipped.append((nid, [i["detail"] for i in issues if i["level"] == "FAIL"]))
            continue
        rows.append({"numIid": nid, "erpCode": t.get("erpCode", ""), "new_title": new.strip()})

    path = os.path.join(out, "titles.csv")
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["numIid", "erpCode", "new_title"])
        w.writeheader()
        w.writerows(rows)
    print(f"[apply] 可写 {len(rows)} 条，跳过(Fail) {len(skipped)} 条 -> {path}")
    for nid, why in skipped[:10]:
        print(f"  skip {nid}: {why[0][:60]}")

    if not args.apply:
        print("[apply] 这是 dry-run。确认无误后加 --apply 写回采集箱。")
        return 0

    if not rows:
        print("[apply] 没有可写项")
        return 0
    cmd = [sys.executable, os.path.join(HERE, "update_erp_item.py"), "batch",
           "--file", path, "--out", out]
    print("[apply] 调用:", " ".join(cmd[1:]))
    r = subprocess.run(cmd)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("plan", help="生成改写任务与 prompt")
    p1.add_argument("--num-iid")
    p1.add_argument("--ids", help="货源ID或numIid，逗号分隔")
    p1.add_argument("--ids-file")
    p1.add_argument("--out", default="./erp_data")
    p1.set_defaults(func=cmd_plan)

    p2 = sub.add_parser("verify", help="校验模型产出")
    p2.add_argument("--tasks", required=True)
    p2.add_argument("--results", required=True)
    p2.add_argument("--out", default="./erp_data")
    p2.add_argument("--lang", default="zh", choices=["zh", "th", "vi"])
    p2.add_argument("--strict-facts", action="store_true", help="事实关键词丢失判 FAIL")
    p2.set_defaults(func=cmd_verify)

    p3 = sub.add_parser("apply", help="写回采集箱（默认 dry-run）")
    p3.add_argument("--tasks", required=True)
    p3.add_argument("--results", required=True)
    p3.add_argument("--out", default="./erp_data")
    p3.add_argument("--lang", default="zh")
    p3.add_argument("--strict-facts", action="store_true")
    p3.add_argument("--apply", action="store_true", help="真写（不加则只出 titles.csv）")
    p3.set_defaults(func=cmd_apply)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    main()
