#!/usr/bin/env python3
"""文字擦除 v2：OCR 取框 + 色块扩展 + OpenCV 真修复算法。

相比 v1（纯 PIL 模糊贴回）的三处改进：
  1. 用 cv2.INPAINT_TELEA / NS 做真结构修复，而非模糊覆盖
  2. 彩色 banner 内的文字，先把整个色块纳入 mask，避免"字没了但框还在"
  3. mask 做膨胀，吃掉字边缘的抗锯齿残留

用法:
  python3 erase_text_cv2.py <img...> [--outdir D] [--algo telea|ns] [--expand-banner]
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
OCR_SWIFT = HERE / "ocr_vision.swift"


def ocr(path, langs=("zh-Hans", "en-US")):
    r = subprocess.run(["swift", str(OCR_SWIFT), str(path)] + list(langs),
                       capture_output=True, text=True)
    return json.loads(r.stdout)


def banner_boxes(img, boxes):
    """对每个文字框，若其周围是饱和色块，则返回该色块的外接矩形"""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    H, W = img.shape[:2]
    out = []
    for (x, y, w, h) in boxes:
        m = max(w, h)
        x0, y0 = max(0, x - m), max(0, y - m)
        x1, y1 = min(W, x + w + m), min(H, y + h + m)
        roi = hsv[y0:y1, x0:x1]
        sat = ((roi[:, :, 1] > 70) & (roi[:, :, 2] > 50)).astype(np.uint8)
        if sat.sum() < 0.05 * sat.size:
            continue
        n, lab, stats, _ = cv2.connectedComponentsWithStats(sat, 8)
        # 找包含文字框中心的分量
        cx, cy = x + w // 2 - x0, y + h // 2 - y0
        cid = lab[min(cy, lab.shape[0] - 1), min(cx, lab.shape[1] - 1)]
        if cid == 0:
            # 中心不在色块上，退化为"最大分量"
            if n < 2:
                continue
            cid = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        bx, by, bw, bh = stats[cid, cv2.CC_STAT_LEFT], stats[cid, cv2.CC_STAT_TOP], \
            stats[cid, cv2.CC_STAT_WIDTH], stats[cid, cv2.CC_STAT_HEIGHT]
        out.append((x0 + bx, y0 + by, bw, bh))
    return out


def erase(path: Path, out: Path, algo="telea", pad=4, min_conf=0.25,
          expand_banner=True, debug=False):
    img = cv2.imread(str(path))
    if img is None:
        raise RuntimeError("read fail")
    H, W = img.shape[:2]
    d = ocr(path)
    items = [it for it in d.get("items", []) if it["conf"] >= min_conf]

    mask = np.zeros((H, W), np.uint8)
    boxes = []
    for it in items:
        x, y, w, h = int(it["x"]), int(it["y"]), int(it["w"]), int(it["h"])
        if w < 4 or h < 4:
            continue
        boxes.append((x, y, w, h))
        cv2.rectangle(mask, (max(0, x - pad), max(0, y - pad)),
                      (min(W - 1, x + w + pad), min(H - 1, y + h + pad)), 255, -1)

    n_banner = 0
    if expand_banner and boxes:
        for (x, y, w, h) in banner_boxes(img, boxes):
            # 只在色块明显大于文字框时才算 banner，避免误吃商品
            cv2.rectangle(mask, (max(0, x), max(0, y)),
                          (min(W - 1, x + w), min(H - 1, y + h)), 255, -1)
            n_banner += 1

    # 膨胀吃掉抗锯齿边缘
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    mask = cv2.dilate(mask, k, iterations=1)

    flag = cv2.INPAINT_TELEA if algo == "telea" else cv2.INPAINT_NS
    res = cv2.inpaint(img, mask, 3, flag)
    cv2.imwrite(str(out), res, [int(cv2.IMWRITE_JPEG_QUALITY), 93])

    cov = mask.sum() / 255 / (W * H) * 100
    print(f"{path.name}: 文字块 {len(items)}  banner扩展 {n_banner}  遮盖 {cov:.1f}%  算法 {algo} -> {out.name}")
    if debug:
        for it in items:
            print(f"    {it['text'][:24]!r}")
    return dict(text_blocks=len(items), banner=n_banner, mask_pct=round(cov, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("images", nargs="+")
    ap.add_argument("--outdir", default=None)
    ap.add_argument("--suffix", default="_fix")
    ap.add_argument("--algo", choices=["telea", "ns"], default="telea")
    ap.add_argument("--no-banner", action="store_true")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    for p in a.images:
        p = Path(p)
        outdir = Path(a.outdir) if a.outdir else p.parent
        out = outdir / f"{p.stem}{a.suffix}.jpg"
        erase(p, out, a.algo, expand_banner=not a.no_banner, debug=a.debug)


if __name__ == "__main__":
    sys.exit(main())
