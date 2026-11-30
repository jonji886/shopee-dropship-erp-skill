#!/usr/bin/env python3
"""文字擦除器：用 macOS Vision OCR 取文字框，再用纯 PIL 做局部填充。

两种填充策略：
  flat —— 文字框四周像素方差小（纯色/白底），直接用中位色填平，质量最好
  smear—— 背景有纹理/渐变，取框外一圈做高斯模糊后贴回，只覆盖文字区域

用法:
  python3 erase_text.py <img> [--out out.jpg] [--pad 6] [--lang zh-Hans en-US] [--debug]
"""
import argparse
import json
import statistics
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageFilter

HERE = Path(__file__).resolve().parent
OCR_SWIFT = HERE / "ocr_vision.swift"


def ocr(path: Path, langs):
    cmd = ["swift", str(OCR_SWIFT), str(path)] + list(langs)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ocr failed: {r.stderr[:300]}")
    return json.loads(r.stdout)


def ring_stats(im, box, pad):
    """取文字框外扩后的环带像素统计"""
    W, H = im.size
    x, y, w, h = box
    outer = (max(0, x - pad), max(0, y - pad), min(W, x + w + pad), min(H, y + h + pad))
    inner = (max(0, x), max(0, y), min(W, x + w), min(H, y + h))
    px = []
    for yy in range(outer[1], outer[3]):
        for xx in range(outer[0], outer[2]):
            if inner[0] <= xx < inner[2] and inner[1] <= yy < inner[3]:
                continue
            px.append(im.getpixel((xx, yy)))
    if not px:
        return None
    rs = [p[0] for p in px]
    gs = [p[1] for p in px]
    bs = [p[2] for p in px]
    std = max(statistics.pstdev(rs), statistics.pstdev(gs), statistics.pstdev(bs))
    med = (int(statistics.median(rs)), int(statistics.median(gs)), int(statistics.median(bs)))
    return med, std, len(px)


def erase(path: Path, out: Path, pad=6, langs=("zh-Hans", "en-US"),
          flat_std=14.0, debug=False, min_conf=0.25):
    im = Image.open(path).convert("RGB")
    W, H = im.size
    data = ocr(path, langs)
    items = [it for it in data.get("items", []) if it["conf"] >= min_conf]

    report = []
    for it in items:
        x, y, w, h = int(it["x"]), int(it["y"]), int(it["w"]), int(it["h"])
        if w < 4 or h < 4:
            continue
        st = ring_stats(im, (x, y, w, h), pad)
        if not st:
            continue
        med, std, n = st
        gx0, gy0 = max(0, x - pad // 2), max(0, y - pad // 2)
        gx1, gy1 = min(W, x + w + pad // 2), min(H, y + h + pad // 2)

        if std < flat_std:
            # 纯色底：直接填平
            im.paste(Image.new("RGB", (gx1 - gx0, gy1 - gy0), med), (gx0, gy0))
            mode = "flat"
        else:
            # 有纹理：外扩后模糊，只把内框区域贴回
            m = max(w, h)
            ex = min(W, max(0, x - m)), min(H, max(0, y - m))
            ex_box = (ex[0], ex[1], min(W, x + w + m), min(H, y + h + m))
            patch = im.crop(ex_box).filter(ImageFilter.GaussianBlur(m / 2.2))
            # 裁剪出对应内框在 patch 里的位置
            inner = (gx0 - ex_box[0], gy0 - ex_box[1],
                     gx1 - ex_box[0], gy1 - ex_box[1])
            im.paste(patch.crop(inner), (gx0, gy0))
            mode = "smear"

        report.append(dict(text=it["text"], conf=round(it["conf"], 2),
                           box=[x, y, w, h], mode=mode, std=round(std, 1)))

    im.save(out, quality=92)
    if debug:
        for r in report:
            print(f"  {r['mode']:<6} std={r['std']:>5} {r['text'][:24]!r}")
    flat = sum(1 for r in report if r["mode"] == "flat")
    print(f"{path.name}: 擦除 {len(report)} 块 (flat={flat} smear={len(report)-flat}) -> {out}")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("--out", default=None)
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--pad", type=int, default=6)
    ap.add_argument("--flat-std", type=float, default=14.0)
    ap.add_argument("--lang", nargs="+", default=["zh-Hans", "en-US"])
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()

    for p in a.images:
        p = Path(p)
        if a.out:
            out = Path(a.out)
        else:
            d = Path(a.outdir) if a.outdir else p.parent
            out = d / f"{p.stem}_clean.jpg"
        erase(p, out, a.pad, tuple(a.lang), a.flat_std, a.debug)


if __name__ == "__main__":
    sys.exit(main())
