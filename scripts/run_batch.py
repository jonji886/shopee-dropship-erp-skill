#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_batch.py — Shopee 轻出海铺货全链路编排（2026-11-26 提效改造 P2）

把此前靠 Agent 手工串 20+ 次 Bash 调用的链路固化成一个脚本，每段自动打时间戳，
失败自动重试/换候选，最后直接输出「整体 + 分段」耗时表，可对标基线 28:38。

落实的提效项（见各脚本内注释）：
  P0-1 统一 erp_http 707 退避 + fix_stock 去回读
  P0-2 verify_publish --wait 轮询终止态（替代外层 sleep 300）
  P1-1 preselect 约束前移 + img_grade URL 账本去重
  P1-2 prepublish_guard --only 增量复检 + ERP picUrl 打标账本复用
  P2   本脚本：全链路编排 + 自动计时 + 换候选自愈

用法：
  # 只跑到定稿（不写 ERP，安全验证链路）；锚点默认 auto 从 --demand-kw 快照实算
  python3 scripts/run_batch.py --count 10 --keywords "kw1,kw2" \
      --demand-kw hairclip --site MY --dry-run
  # 实铺 10 个（写操作，需显式 --yes）
  python3 scripts/run_batch.py --count 10 --keywords "kw1,kw2" \
      --demand-kw personnails --site MY --must-contain "穿戴甲,美甲,甲片" --yes
  # 手填锚点（不推荐；note 会标"手动"，须人工对来源负责）
  python3 scripts/run_batch.py ... --anchor 12.5

口径与局限（必须如实写进报告）：
  - Step1 需求数据复用 --demand-kw 指定的存量 LinkFox JSON（VERIFIED 快照），
    脚本内不调 LinkFox MCP；新取数需由 Agent 在对话里调 MCP 后落盘。
  - 主图 IP/拼图目检不由脚本自动判定：脚本生成 contact.png 并标 manual_review_pending，
    由 Agent 在对话里看图复核；标题红线词过滤只能挡文字，挡不住图片里的 IP 形象。
  - 写操作（collect/distribute）必须 --yes，否则 dry-run。
"""
import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable
ERP_DATA = ROOT / "erp_data"
AIBUY = ROOT / "aibuy_data"

# 与 select_gate 结算价模板一致
SETTLE_RATE, SETTLE_ABS, MARKUP = 1.5, 3.0, 8.0  # 与 select_gate 同源（×1.5+3 实测校准）


class Timer:
    """按阶段累加计时（同名阶段多轮替换会自动合并），同时写 timing.log。"""

    def __init__(self, run_dir):
        run_dir.mkdir(parents=True, exist_ok=True)
        self.log = run_dir / "timing.log"
        self.spans = {}
        self.order = []
        self.t0 = time.time()
        self.t_last = time.time()
        self.log.write_text("", encoding="utf-8")

    @contextmanager
    def phase(self, name):
        t = time.time()
        if name not in self.order:
            self.order.append(name)
        print("\n" + "=" * 64 + f"\n[阶段] {name}  {time.strftime('%H:%M:%S')}", flush=True)
        yield
        dt = time.time() - t
        self.spans[name] = self.spans.get(name, 0) + dt
        with open(self.log, "a", encoding="utf-8") as f:
            f.write(f"{name}\t{dt:.1f}\t{time.strftime('%H:%M:%S')}\n")
        print(f"[阶段] {name} 完成 {dt:.1f}s", flush=True)

    def table(self):
        total = sum(self.spans.values())
        wall = time.time() - self.t0
        lines = [f"整体耗时: {int(total) // 60}分{int(total) % 60:02d}秒"
                 f"（阶段累计 {total:.1f}s / 墙钟 {wall:.1f}s）", ""]
        for n in self.order:
            s = self.spans[n]
            pct = (s / total * 100) if total else 0
            lines.append(f"  {n:28s} {int(s) // 60}分{int(s) % 60:02d}秒  ({s:.1f}s, {pct:.0f}%)")
        return "\n".join(lines)


def run(cmd, label, check=True, allow=(0,)):
    """跑子进程，打印 rc/耗时/尾部输出；失败按 check 决定抛出。"""
    t = time.time()
    r = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    dt = time.time() - t
    out = (r.stdout or "").strip().splitlines()
    err = (r.stderr or "").strip().splitlines()
    print(f"  └ {label}: rc={r.returncode} {dt:.1f}s", flush=True)
    for line in out[-3:]:
        print("     " + line[:180], flush=True)
    if r.returncode not in allow:
        for line in (out[-12:] + err[-6:]):
            print("     ! " + line[:180], flush=True)
        if check:
            raise RuntimeError(f"{label} 失败 rc={r.returncode}")
    return r


def jload(p, default=None):
    try:
        return json.load(open(p, encoding="utf-8-sig"))
    except Exception:
        return default if default is not None else {}


def task_store():
    """T2 task_id 贯通：台账句柄。故障返回 None，绝不阻塞编排主链（与 erp_api_client 口径一致）。"""
    try:
        db_dir = str(ROOT / "database")
        if db_dir not in sys.path:
            sys.path.insert(0, db_dir)
        from task_store import TaskStore
        return TaskStore()
    except Exception as e:
        print(f"  [task_id] 台账不可用（不阻塞）: {e}")
        return None


def resolve_task_id(store, offer_id):
    """按货源ID取最新任务（同 offer 多次建单时取最后一条）。"""
    if not store:
        return None
    try:
        rows = store.find_by_offer(offer_id)
        return rows[-1]["task_id"] if rows else None
    except Exception:
        return None


def write_selection_csv(rows, path, anchor, category, note):
    fields = ["offerId", "title", "priceLow", "priceHigh", "category", "note",
              "imageUrl", "collage", "domestic_front_price", "opp_rmb_price"]
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for o in rows:
            w.writerow({
                "offerId": o["offerId"], "title": o["title"],
                "priceLow": o["price"], "priceHigh": o["price"],
                "category": category, "note": note,
                "imageUrl": o["img"], "collage": 0,
                "domestic_front_price": "", "opp_rmb_price": anchor,
            })


def download_contact(rows, run_dir):
    """生成主图目检拼图（人工复核用，不阻塞脚本）。"""
    img_dir = run_dir / "imgs"
    img_dir.mkdir(parents=True, exist_ok=True)
    ok = []
    for o in rows:
        p = img_dir / (o["offerId"] + ".jpg")
        try:
            req = urllib.request.Request(o["img"], headers={
                "User-Agent": "Mozilla/5.0", "Referer": "https://detail.1688.com/"})
            p.write_bytes(urllib.request.urlopen(req, timeout=20).read())
            ok.append(o)
        except Exception as e:
            print(f"  [拼图] 下载失败 {o['offerId']}: {e}")
    if not ok:
        return ""
    try:
        from PIL import Image, ImageDraw
        cell, cols = 300, 5
        rows_n = (len(ok) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * cell, rows_n * (cell + 22)), "white")
        d = ImageDraw.Draw(sheet)
        for i, o in enumerate(ok):
            im = Image.open(img_dir / (o["offerId"] + ".jpg")).convert("RGB")
            im.thumbnail((cell - 8, cell - 8))
            x, y = (i % cols) * cell, (i // cols) * (cell + 22)
            sheet.paste(im, (x + 4, y + 20))
            d.text((x + 4, y + 3), f"{i + 1}. {o['offerId']}", fill="black")
        out = img_dir / "contact.png"
        sheet.save(out)
        return str(out)
    except Exception as e:
        print(f"  [拼图] 生成失败: {e}")
        return ""


def shared_goods_map():
    """读 items 对账 CSV → {货源ID: {numIid, title, pic}}。"""
    m = {}
    p = ERP_DATA / "shared_goods.csv"
    if not p.exists():
        return m
    for r in csv.DictReader(open(p, encoding="utf-8-sig")):
        m[(r.get("货源ID") or "").strip()] = {
            "numIid": (r.get("ERP内部ID") or "").strip(),
            "title": (r.get("标题") or "").strip(),
            "pic": (r.get("图片") or "").strip(),
        }
    return m


def guard(ids, only=None, label="发布闸门"):
    cmd = [PY, "scripts/prepublish_guard.py", "--source-ids", ",".join(ids),
           "--out", "./erp_data"]
    if only:
        cmd += ["--only", ",".join(only)]
    run(cmd, label, check=False, allow=(0, 1))
    return jload(ERP_DATA / "prepublish_guard_report.json", [])


def fails_of(report):
    out = {}
    for r in report:
        if r.get("ok"):
            continue
        codes = [i["code"] for i in r.get("issues", []) if i.get("level") == "FAIL"]
        if codes:
            out[r["sourceId"]] = codes
    return out


def main():
    ap = argparse.ArgumentParser(description="Shopee 轻出海铺货全链路编排（自动计时）")
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--keywords", required=True, help="本批 1688 检索关键词，逗号分隔")
    ap.add_argument("--anchor", default="auto",
                    help="结算价竞争力锚点（CNY）。默认 auto=用 market_anchor.py 按 --demand-kw "
                         "的 LinkFox 快照实算（销量加权中位×实时汇率）。2026-12-03 前的旧默认 "
                         "25.67 是穿戴甲单类目手填常量被全批复用，比真实市场高 4.5 倍，"
                         "导致价格闸恒 PASS——禁止再拿一个常量走全批。显式传数值仅在"
                         "note 写明来源时允许")
    ap.add_argument("--site", default="MY", help="锚点市场站点码（auto 模式用于过滤快照币种）")
    ap.add_argument("--band", default="",
                    help="锚点价格带（当地币，形如 '8,15'）：套装/礼盒策略必须用！"
                         "全量中位被单件红海主导（发饰 RM2.52），单件货源在本模板下"
                         "数学上进不去该价位；用 band 锚点必须同时 --must-contain 锁死"
                         "套装形态，否则单件品被套装档锚点假通过（重演橡皮图章）")
    ap.add_argument("--must-contain", default="穿戴甲,美甲,甲片",
                    help="预筛核心词，把池子锁死在目标形态")
    ap.add_argument("--category", default="美妆个护-穿戴甲")
    ap.add_argument("--demand-kw", default="pressonnails",
                    help="Step1 需求打分用的 linkfox_*.json 文件名关键词；留空跳过")
    ap.add_argument("--exclude", default="",
                    help="人工目检后要排除的 offerId（逗号分隔），透传给 preselect")
    ap.add_argument("--pages", type=int, default=1, help="每个关键词的 1688 检索页数（默认 1）")
    ap.add_argument("--reuse-search", action="store_true",
                    help="复用已有 aibuy_data/kw_*.csv，不重新检索（快速重跑用）")
    ap.add_argument("--category-map", default="",
                    help="distribute 必填：货源ID -> {categoryIds,categoryNames} 的 JSON 文件")
    ap.add_argument("--category-default", default="",
                    help="全批同一类目时的快捷写法：'1,2,3|手机配件,手机壳,保护套'；"
                         "会生成 '*' 通配映射文件，省去逐款填 ID")
    ap.add_argument("--yes", action="store_true", help="确认执行写操作（collect/distribute）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只跑到定稿+选品闸门，不写 ERP")
    ap.add_argument("--max-replace-rounds", type=int, default=2)
    ap.add_argument("--poll-interval", type=int, default=20)
    ap.add_argument("--verify-timeout", type=int, default=600)
    ap.add_argument("--run-id", default=time.strftime("run_%Y%m%d_%H%M%S"))
    a = ap.parse_args()

    run_dir = ERP_DATA / a.run_id
    timer = Timer(run_dir)
    keywords = [x.strip() for x in a.keywords.split(",") if x.strip()]
    # ---------- 锚点解析（2026-12-03 修橡皮图章 bug）----------
    # 旧行为：--anchor 一个常量写进全批每行 opp_rmb_price（默认 25.67=穿戴甲锚点
    # 被发饰批复用，高估 4.5 倍 → 闸门B 恒 PASS）。新行为：默认 auto，按
    # --demand-kw 的 LinkFox 快照经 market_anchor.py 实算（销量加权中位×实时汇率）。
    anchor_src = ""
    # 防橡皮图章复发：band 锚点=套装/礼盒高价档，若不配 must-contain 锁形态，
    # 单件货源（本模板数学上进不去该价位）会被套装档锚点假通过——正是 12-01 事故翻版
    if str(a.band).strip() and not str(a.must_contain).strip():
        print("[FATAL] --band 锚点必须同时传 --must-contain（锁死套装/礼盒形态），"
              "否则单件品会以套装档锚点假通过价格闸（橡皮图章）。")
        return 2
    if str(a.anchor).strip().lower() in ("", "auto"):
        if not a.demand_kw:
            print("[FATAL] --anchor auto 需要 --demand-kw 指定 LinkFox 快照关键词"
                  "（demand_data/linkfox_*<kw>*.json）；确需手填请显式传 --anchor <数值>"
                  " 并在 note 写明来源")
            return 2
        mcmd = [PY, "scripts/market_anchor.py", "--kw", a.demand_kw,
                "--site", a.site, "--json"]
        if str(a.band).strip():
            mcmd += ["--band", str(a.band).strip()]
        ma = run(mcmd, "market_anchor", check=False, allow=(0, 1))
        try:
            mres = json.loads((ma.stdout or "").strip())
        except Exception:
            mres = {}
        if not mres.get("anchor_cny"):
            print("[FATAL] 锚点实算失败：%s\n  → 先取数落盘 demand_data/linkfox_*.json "
                  "或显式 --anchor（note 须写明来源）"
                  % (mres.get("error") or ma.stdout or "无输出"))
            return 2
        # band 策略：档上限才是"商品允许卖到的价"，用中位推 max_price 会误杀
        # 档内中高价真套装（12-03 dry-run 实测 ¥7.8 18件套被毙）。无 band 用中位。
        hi = mres.get("anchor_hi_cny")
        a.anchor = float(hi or mres["anchor_cny"])
        anchor_src = ("auto:LinkFox快照 %s %s=%s,%s¥%.2f(%s),%s"
                      % (",".join(mres.get("files", []))[:60], a.site,
                         mres.get("fx_source", "?")[:36],
                         "档上限" if hi else "加权中位", a.anchor,
                         str(a.band or "").strip() or "全量",
                         mres.get("method", "?")[:24]))
    else:
        a.anchor = float(a.anchor)
        anchor_src = "手动锚点（须人工对来源负责）"
    max_price = (a.anchor - SETTLE_ABS - MARKUP) / SETTLE_RATE
    note = (f"锚点¥{a.anchor:.2f}|{anchor_src[:120]}|markup8未验证|run_batch {a.run_id}")
    result = {"run_id": a.run_id, "count": a.count, "anchor": a.anchor,
              "anchor_source": anchor_src, "site": a.site,
              "max_price": round(max_price, 2), "keywords": keywords,
              "dry_run": a.dry_run or not a.yes}
    store = task_store()  # T2：台账句柄，None 时 task_id 链路整体降级不阻塞

    # ---------- 开工体检 ----------
    with timer.phase("开工体检"):
        run([PY, "scripts/health_check.py"], "health_check", check=False, allow=(0, 1, 2))

    # ---------- Step1 需求侧打分 ----------
    with timer.phase("Step1 需求打分"):
        evidence = {"source": "未取数"}
        if a.demand_kw:
            run([PY, "scripts/linkfox_demand.py", "--kw", a.demand_kw,
                     "--strategy", "volume", "--topn", "12",
                     "--out", f"./demand_data/lf_{a.run_id}"],
                    "linkfox_demand", check=False, allow=(0, 1))
            # 直接从原始 JSON 统计中国跨境份额（VERIFIED 数据，不依赖打分输出）
            import glob
            files = glob.glob(str(ROOT / "demand_data" / f"*{a.demand_kw}*.json"))
            if files:
                d = jload(files[0], {})
                ps = d.get("products") or d.get("data", {}).get("products") or []
                cn = [p for p in ps if "China" in str(p.get("shopLocation", ""))
                      or "中国" in str(p.get("shopLocation", ""))]
                evidence = {"source": os.path.basename(files[0]),
                            "pool": len(ps), "cn_cross_border": len(cn),
                            "statement": "THIRD_PARTY_ONLY：LinkFox 第三方快照，非当期页面可访问性证明"}
        result["demand_evidence"] = evidence
        print("  需求证据:", json.dumps(evidence, ensure_ascii=False))

    # ---------- Step2 检索 ----------
    with timer.phase("Step2 1688检索"):
        if a.reuse_search:
            print("  --reuse-search：复用已有 kw_*.csv，跳过检索")
        else:
            for kw in keywords:
                run([PY, "scripts/aibuy_rank_client.py", "search", "--keyword", kw,
                     "--pages", str(a.pages), "--out", "./aibuy_data"], f"search:{kw}",
                    check=False, allow=(0, 1))

    # ---------- Step2 预筛（约束前移） ----------
    with timer.phase("Step2 预筛(约束前移)"):
        pcmd = [PY, "scripts/preselect.py", "--keywords", a.keywords,
                "--anchor", str(a.anchor), "--max-price", str(round(max_price, 2)),
                "--must-contain", a.must_contain, "--out", "./erp_data"]
        if a.exclude:
            pcmd += ["--exclude", a.exclude]
        run(pcmd, "preselect", check=False, allow=(0, 2))
        pool = jload(ERP_DATA / "preselect_pool.json", [])

    # ---------- Step2 打标（URL 账本去重） ----------
    with timer.phase("Step2 主图打标"):
        run([PY, "scripts/img_grade.py", "urls",
             "--file", "./erp_data/preselect_urls.txt", "--out", "./erp_data"],
            "img_grade urls", check=False, allow=(0, 2))
        ledger = jload(ERP_DATA / "img_grade_url.json", {})
        clean = []
        for o in pool:
            g = (ledger.get(o["img"]) or ledger.get(o["img"].split("?")[0]) or {}).get("grade")
            o["grade"] = g or "?"
            if g != "D":
                clean.append(o)
        # 稳定排序：A/B 级主图优先（C 级含英文/大段文字，促销字风险高），
        # 同级内保留 preselect 的销量降序（Python sort 稳定）。
        grade_rank = {"A": 0, "B": 1, "C": 2, "?": 3}
        clean.sort(key=lambda o: grade_rank.get(o["grade"], 3))
        print(f"  合规池 {len(pool)} → 非D级 {len(clean)}（A/B 优先）")

    # ---------- Step2 定稿 + 拼图 ----------
    with timer.phase("Step2 定稿+目检拼图"):
        sel = clean[:a.count]
        # 2026-12-01：替补池按目标数 30% 预留（原固定 12）。MY50 实测首轮 22 款被
        # prepublish_guard 拦下需换品，12 不够导致候选池挖尽停在 40 款。
        spare_n = max(12, (a.count * 3 + 9) // 10)  # ceil(count*0.3)，整数运算
        spare = clean[a.count:a.count + spare_n]
        if len(sel) < a.count:
            print(f"  ⚠ 非D级候选仅 {len(sel)} 条 < 目标 {a.count}，本批按实际数量铺")
        csv_path = run_dir / "selection.csv"
        write_selection_csv(sel, str(csv_path), a.anchor, a.category, note)
        contact = download_contact(sel, run_dir)
        result["contact_sheet"] = contact
        result["manual_review_pending"] = True
        result["selected"] = [o["offerId"] for o in sel]
        print(f"  定稿 {len(sel)} 条，替补池 {len(spare)} 条；拼图: {contact or '生成失败'}")

    # ---------- 选品闸门 ----------
    with timer.phase("选品闸门"):
        run([PY, "scripts/select_gate.py", "--csv", str(csv_path.relative_to(ROOT))],
            "select_gate", check=True)

    if a.dry_run or not a.yes:
        print("\n[DRY-RUN] 未传 --yes，链路到选品闸门为止，未执行任何写操作。")
        result["timing"] = timer.table()
        json.dump(result, open(run_dir / "report.json", "w", encoding="utf-8"),
                  ensure_ascii=False, indent=2)
        print("\n" + timer.table())
        print("报告:", run_dir / "report.json")
        return 0

    # ---------- 发布链路（含换候选自愈） ----------
    current = [o for o in sel]
    by_id = {o["offerId"]: o for o in clean}
    changed = {o["offerId"] for o in current}
    final_report = []
    publish_start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 60))

    for rnd in range(a.max_replace_rounds + 1):
        ids = [o["offerId"] for o in current]
        print(f"\n########## 发布轮次 {rnd + 1}：{len(ids)} 个，本轮新增/变更 {len(changed)} ##########")

        with timer.phase("Step3 去重+采集"):
            chk = run([PY, "scripts/published_ledger.py", "check", "--ids", ",".join(ids)],
                      "ledger check", check=False)
            occupied = []
            for line in (chk.stdout or "").splitlines():
                if line.startswith("OCCUPIED="):
                    occupied = [x for x in line.split("=", 1)[1].split(",") if x]
            if occupied:
                print(f"  ⚠ 台账占用，替换为替补: {occupied}")
                for oid in occupied:
                    if spare:
                        rep = spare.pop(0)
                        current = [rep if o["offerId"] == oid else o for o in current]
                        by_id[rep["offerId"]] = rep
                        changed.add(rep["offerId"])
                        changed.discard(oid)
                ids = [o["offerId"] for o in current]
            run([PY, "scripts/erp_api_client.py", "collect", "--ids", ",".join(ids),
                 "--out", "./erp_data"], "collect", check=False)

        with timer.phase("Step4 对账+ERP图打标"):
            run([PY, "scripts/erp_api_client.py", "items", "--ids", ",".join(ids),
                 "--out", "./erp_data"], "items", check=False)
            sg = shared_goods_map()
            erp_urls = [v["pic"] for k, v in sg.items() if k in ids and v["pic"].startswith("http")]
            up = run_dir / "erp_pic_urls.txt"
            up.write_text("\n".join(dict.fromkeys(erp_urls)) + "\n", encoding="utf-8")
            if erp_urls:
                run([PY, "scripts/img_grade.py", "urls", "--file", str(up.relative_to(ROOT)),
                     "--out", "./erp_data"], "img_grade ERP picUrl", check=False, allow=(0, 2))
            print(f"  对账 {len(sg)} 条；ERP 主图打标 {len(set(erp_urls))} 张")

        with timer.phase("Step5 发布闸门首检"):
            report = guard(ids, only=None if rnd == 0 else sorted(changed),
                           label=f"首检(轮{rnd + 1})")
            bad = fails_of(report)

        with timer.phase("Step5 自动修复"):
            repaired, unfixable = set(), {}
            for sid, codes in bad.items():
                info = sg.get(sid, {})
                nid, title = info.get("numIid", ""), info.get("title", "")
                if not nid:
                    unfixable[sid] = codes + ["no_numIid"]
                    continue
                for c in codes:
                    if c == "price_spread":
                        # price_cap 属 C 类：本编排链写操作已由用户 --yes 授权，故显式 --approve
                        cmd = [PY, "scripts/repair_erp_item.py", "--num-iid", nid,
                               "--erp-code", sid, "--mode", "price_cap", "--keep-title", title,
                               "--approve"]
                        # T2：该货源若已有台账任务（此前 distribute 建过单），透传 task_id 进 JSONL 链
                        tid = resolve_task_id(store, sid)
                        if tid:
                            cmd += ["--task-id", tid]
                        run(cmd, f"price_cap {sid}", check=False)
                        repaired.add(sid)
                    elif c in ("name_dup", "name_too_long"):
                        run([PY, "scripts/fix_sku_names.py", "fix", "--num-iid", nid],
                            f"fix_sku_names {sid}", check=False)
                        repaired.add(sid)
                    elif c == "title_junk":
                        run([PY, "scripts/clean_title.py", "clean", "--num-iid", nid],
                            f"clean_title {sid}", check=False)
                        repaired.add(sid)
                    elif c == "stock_range":
                        repaired.add(sid)  # 由下面库存归一统一处理
                    else:
                        unfixable[sid] = codes
                        break
            print(f"  可修复 {len(repaired)} 条，不可修待换 {len(unfixable)} 条: {list(unfixable)}")

        with timer.phase("Step5 库存归一"):
            run([PY, "scripts/fix_stock.py", "--source-ids", ",".join(ids)],
                "fix_stock 批量", check=False, allow=(0, 1))

        with timer.phase("Step5 增量复检"):
            recheck = sorted(repaired | changed)
            if recheck:
                final_report = guard(ids, only=recheck, label="增量复检")
            else:
                final_report = report
            still_bad = fails_of(final_report)
            # 复检新暴露的不可修项，合并进换候选清单
            for sid, codes in still_bad.items():
                if any(c not in ("stock_range",) for c in codes):
                    unfixable.setdefault(sid, codes)

        if not unfixable:
            print(f"  轮次 {rnd + 1} 全部通过")
            break

        # 换候选：不可修的品从替补池取新 offer 替换
        if rnd >= a.max_replace_rounds or not spare:
            print(f"  ⚠ 达到最大替换轮次或替补耗尽，剩余不可修品剔除不凑数: {list(unfixable)}")
            current = [o for o in current if o["offerId"] not in unfixable]
            ids = [o["offerId"] for o in current]
            final_report = guard(ids, label="剔除后终检") if ids else []
            break
        replacements = []
        for sid in list(unfixable):
            if not spare:
                break
            rep = spare.pop(0)
            replacements.append(rep)
            current = [rep if o["offerId"] == sid else o for o in current]
            by_id[rep["offerId"]] = rep
        changed = {o["offerId"] for o in replacements}
        write_selection_csv(current, str(csv_path), a.anchor, a.category, note)
        run([PY, "scripts/select_gate.py", "--csv", str(csv_path.relative_to(ROOT))],
            "select_gate(替补)", check=False)
        print(f"  替换 {len(replacements)} 条 → 进入轮次 {rnd + 2}")

    ids = [o["offerId"] for o in current]
    result["final_ids"] = ids
    result["guard_report"] = [
        {"offerId": r.get("sourceId"), "ok": r.get("ok"),
         "fails": [i["code"] for i in r.get("issues", []) if i.get("level") == "FAIL"]}
        for r in final_report]

    if not ids:
        print("无可用商品，终止")
        return 2

    # ---------- 铺货提交 ----------
    # 2026-12-03：distribute 新增 --category-map 必填闸，编排链必须透传，
    # 否则整批在最后一步 sys.exit（此前 run_batch 未传，纪律规定的唯一入口被自己打死）。
    cat_map = a.category_map
    if not cat_map and a.category_default:
        if "|" not in a.category_default:
            print("--category-default 格式应为 '类目ID链|类目名称链'，含 | 分隔")
            return 2
        cids, cnames = a.category_default.split("|", 1)
        os.makedirs("./erp_data", exist_ok=True)
        cat_map = "./erp_data/category_map_default.json"
        with open(cat_map, "w", encoding="utf-8") as f:
            json.dump({"*": {"categoryIds": cids.strip(), "categoryNames": cnames.strip()}},
                      f, ensure_ascii=False)
    if not cat_map:
        print("[run_batch] 缺少 --category-map / --category-default："
              "distribute 已 fail-closed 拒绝空类目铺货（Wrong Product Category 降权）。"
              "先在 ERP 铺货弹窗选定叶子类目，再传映射文件；或全批同类目时用 --category-default。")
        return 2
    with timer.phase("Step5 铺货提交"):
        run([PY, "scripts/erp_api_client.py", "distribute", "--ids", ",".join(ids),
             "--category-map", cat_map, "--out", "./erp_data"], "distribute", check=False)

    # ---------- T2 task_id 贯通：distribute 已建/重开台账任务，按货源反查并续写 JSONL ----------
    from task_logger import TaskLogger
    task_ids = {i: resolve_task_id(store, i) for i in ids}
    result["task_ids"] = {k: v for k, v in task_ids.items() if v}
    tlogs = {}
    for i, tid in task_ids.items():
        if not tid:
            continue
        lg = TaskLogger(task_id=tid, out_dir=str(ERP_DATA / "logs"), quiet=True,
                        extra={"item_id": i})
        lg.event("batch_submitted", run_id=a.run_id, status="SUBMITTED")
        tlogs[i] = lg
    linked = sum(1 for v in task_ids.values() if v)
    print(f"  task_id 贯通: {linked}/{len(ids)}（台账 events + erp_data/logs/run-*.jsonl 双链路）")

    # ---------- 轮询验收（替代固定 sleep 300） ----------
    with timer.phase("Step6 逐站验收(轮询)"):
        run([PY, "scripts/verify_publish.py", "--ids", ",".join(ids),
                 "--start", publish_start, "--wait",
                 "--poll-interval", str(a.poll_interval),
                 "--timeout", str(a.verify_timeout),
                 "--systemic-exit", "--run-name", f"verify_{a.run_id}",
                 "--out", "./erp_data"],
                "verify_publish --wait", check=False, allow=(0, 1, 2))
        import glob
        vf = sorted(glob.glob(str(ERP_DATA / f"verify_{a.run_id}" / "acceptance.json")))
        acc = jload(vf[0], {}) if vf else {}
        items = acc.get("items", [])
        result["wait_meta"] = acc.get("wait_meta", {})
        result["acceptance"] = [
            {"offerId": it.get("source_id"), "verdict": it.get("acceptance"),
             "sites": f"{it.get('site_success', 0)}/{it.get('site_total', 0)}",
             "failed": [f"{s.get('site')}:{s.get('category')}" for s in it.get("failed_sites", [])]}
            for it in items]
        from collections import Counter
        print("  验收分布:", dict(Counter(it.get("acceptance") for it in items)))
        for it in items:  # T2：验收结果续写 JSONL（status=终态判定）
            lg = tlogs.get(str(it.get("source_id")))
            if lg:
                lg.event("verified", status=str(it.get("acceptance", "")),
                         sites=f"{it.get('site_success', 0)}/{it.get('site_total', 0)}",
                         failed=[f"{s.get('site')}:{s.get('category')}"
                                 for s in it.get("failed_sites", [])])

    # ---------- 台账 + 回流 ----------
    with timer.phase("台账+回流"):
        run([PY, "scripts/erp_api_client.py", "logs", "--months", "1",
             "--ids", ",".join(ids), "--out", "./erp_data"], "logs 刷新", check=False)
        verdict = {it.get("source_id"): it for it in result.get("acceptance", [])}
        for o in current:
            oid = o["offerId"]
            it = verdict.get(oid, {})
            v = it.get("verdict", "")
            st = "发布成功" if v == "ALL_SITES_SUCCESS" else (
                f"部分成功{it.get('sites', '')}" if v == "PARTIAL_SITES_SUCCESS" else "已提交")
            run([PY, "scripts/published_ledger.py", "append", "--ids", oid,
                 "--title", f"{a.run_id}:" + o["title"][:18],
                 "--shop", "jingshan轻出海商户店", "--status", st],
                f"ledger {oid}", check=False)
            lg = tlogs.get(oid)
            if lg:  # T2：台账回写事件进 JSONL，链路尾闭合
                lg.event("ledger_updated", status=st, run_id=a.run_id)
        run([PY, "scripts/backflow.py", "sync", "--logs", "./erp_data/publish_logs.csv"],
            "backflow sync", check=False)

    for lg in tlogs.values():
        lg.close()

    result["timing"] = timer.table()
    result["timing_spans"] = {k: round(v, 1) for k, v in timer.spans.items()}
    result["wall_seconds"] = round(time.time() - timer.t0, 1)
    json.dump(result, open(run_dir / "report.json", "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print("\n" + "=" * 64)
    print(timer.table())
    print("\n报告:", run_dir / "report.json")
    print("拼图:", result.get("contact_sheet", ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
