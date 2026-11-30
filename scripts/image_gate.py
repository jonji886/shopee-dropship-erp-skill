#!/usr/bin/env python3
"""商品主图闸门：在选品/采集阶段判断一张图能不能直接上架。

三个判据（全部本地计算，零 API 成本）：
  1. 中文残留  —— 目标市场非中文，主图出现汉字基本等于零点击
  2. B2B 话术  —— 「定制/批发/源头/厂家/代发/量大」对零售买家是反向信号，翻译也没用
  3. 文字占比  —— 文字面积超过阈值说明是设计图/海报，不是商品图

输出 PASS / FIX / REJECT 三档，可批量导出 CSV 做选品台账。

用法:
  python3 image_gate.py <图片或目录...> [--csv out.csv] [--min-conf 0.25]
"""
import argparse
import csv
import json
import re
import subprocess
import sys
import warnings
from pathlib import Path

from PIL import Image

warnings.filterwarnings("ignore", category=DeprecationWarning)

HERE = Path(__file__).resolve().parent
OCR_SWIFT = HERE / "ocr_vision.swift"
IMG_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

CJK = re.compile(r"[\u4e00-\u9fff]")
# 批发/OEM 话术：出现即判定为"错的话"，不是"看不懂的话"
B2B_WORDS = ["定制", "批发", "源头", "厂家", "工厂", "代发", "现货", "量大",
             "详聊", "加盟", "贴标", "一件代发", "起批", "拿货", "供货",
             "OEM", "ODM", "MOQ", "wholesale", "bulk order"]
# 品牌/侵权高风险词（出现时提示人工确认，不自动判死）
BRAND_WORDS = ["HELLO KITTY", "DISNEY", "MARVEL", "SANRIO", "POKEMON",
               "NARUTO", "BT21", "LINE FRIENDS", "KUROMI", "MY MELODY"]


def ocr(path: Path):
    r = subprocess.run(["swift", str(OCR_SWIFT), str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[:200])
    return json.loads(r.stdout)


def whiteness(path: Path, n=160):
    im = Image.open(path).convert("RGB").resize((n, n))
    px = list(im.getdata())
    total = len(px)
    white = sum(1 for r, g, b in px if r > 230 and g > 230 and b > 230) / total

    def band(box):
        d = list(im.crop(box).getdata())
        return sum(1 for r, g, b in d if r > 225 and g > 225 and b > 225) / max(1, len(d))

    edge = (band((0, 0, n, int(n * .08))) + band((0, n - int(n * .08), n, n)) +
            band((0, 0, int(n * .08), n)) + band((n - int(n * .08), 0, n, n))) / 4
    return round(white, 3), round(edge, 3)


def judge(path: Path, min_conf=0.25, text_limit=6.0):
    d = ocr(path)
    W, H = d["width"], d["height"]
    items = [x for x in d.get("items", []) if x["conf"] >= min_conf]
    text = " ".join(x["text"] for x in items)
    area_pct = sum(x["w"] * x["h"] for x in items) / max(1, W * H) * 100

    cjk_chars = len(CJK.findall(text))
    b2b = [w for w in B2B_WORDS if w.lower() in text.lower()]
    brand = [w for w in BRAND_WORDS if w.upper() in text.upper()]
    white, edge = whiteness(path)

    reasons = []
    verdict = "PASS"

    if cjk_chars > 0:
        verdict = "REJECT"
        reasons.append(f"含中文{cjk_chars}字")
    if b2b:
        verdict = "REJECT"
        reasons.append("批发话术:" + "/".join(b2b[:3]))
    if area_pct > text_limit:
        verdict = "REJECT" if verdict == "REJECT" else "FIX"
        reasons.append(f"文字占比{area_pct:.1f}%")
    if brand:
        reasons.append("品牌风险:" + "/".join(brand[:2]))

    if verdict == "PASS" and edge < 0.55 and white < 0.4:
        reasons.append("非白底(可作副图)")

    return dict(file=str(path), verdict=verdict,
                text_blocks=len(items), text_area_pct=round(area_pct, 1),
                cjk=cjk_chars, b2b=",".join(b2b), brand=",".join(brand),
                white=white, edge_white=edge,
                ocr_text=text[:120], reasons=";".join(reasons))


def collect(paths):
    out = []
    for p in paths:
        p = Path(p)
        out += [p] if p.is_file() else sorted(
            q for q in p.rglob("*") if q.suffix.lower() in IMG_EXT)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--csv", default=None)
    ap.add_argument("--min-conf", type=float, default=0.25)
    ap.add_argument("--text-limit", type=float, default=6.0)
    a = ap.parse_args()

    files = collect(a.paths)
    if not files:
        print("没有找到图片")
        return 1

    rows = []
    print(f"{'判定':<8}{'文字%':>6}{'汉字':>5}{'白度':>6}  文件")
    print("-" * 78)
    for f in files:
        try:
            r = judge(f, a.min_conf, a.text_limit)
        except Exception as e:
            print(f"{'ERR':<8}{'':>6}{'':>5}{'':>6}  {f.name}  {e}")
            continue
        rows.append(r)
        print(f"{r['verdict']:<8}{r['text_area_pct']:>6.1f}{r['cjk']:>5}{r['edge_white']:>6.2f}  {f.name}  {r['reasons'][:40]}")

    if rows:
        n = len(rows)
        for v in ("PASS", "FIX", "REJECT"):
            c = sum(1 for r in rows if r["verdict"] == v)
            print(f"\n{v}: {c}/{n} = {c/n*100:.0f}%", end="")
        print()
    if a.csv:
        with open(a.csv, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
        print(f"已导出 {a.csv}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
