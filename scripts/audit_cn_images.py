#!/usr/bin/env python3
"""增量审计：下载 ERP 商品描述图/主图并用本地 Vision OCR 统计中文。
中途可安全中断重跑，结果写入 erp_data/desc_ocr_audit.json。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

AUDIT = os.path.join(ROOT, "erp_data", "desc_img_audit.json")
OUT = os.path.join(ROOT, "erp_data", "desc_ocr_audit.json")
TMP = "/tmp/audit"
os.makedirs(TMP, exist_ok=True)


def dl(u, p):
    if os.path.exists(p) and os.path.getsize(p) > 2000:
        return True
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://detail.1688.com/"})
        open(p, "wb").write(urllib.request.urlopen(req, timeout=30).read())
        return True
    except Exception as e:
        print("  DL_ERR", os.path.basename(p), str(e)[:60], flush=True)
        return False


def ocr(p):
    try:
        r = subprocess.run(["swift", os.path.join(ROOT, "scripts", "ocr_vision.swift"), p],
                           capture_output=True, text=True, timeout=120)
        j = json.loads(r.stdout)
        # 兼容两种字段：lines / items
        arr = j.get("items") or j.get("lines") or []
        return " ".join(str(t.get("text", "")) for t in arr)
    except Exception as e:
        print("  OCR_ERR", os.path.basename(p), str(e)[:60], flush=True)
        return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-per-item", type=int, default=5)
    ap.add_argument("--main", action="store_true", help="同时审计主图")
    a = ap.parse_args()

    d = json.load(open(AUDIT))
    res = json.load(open(OUT)) if os.path.exists(OUT) else {}
    for sid, v in d.items():
        stat = res.get(sid, {"desc_n": len(v["desc_imgs"]), "desc_checked": 0,
                             "desc_cn": 0, "main_checked": 0, "main_cn": 0,
                             "desc_samples": [], "main_samples": []})
        stat["desc_n"] = len(v["desc_imgs"])
        for i, u in enumerate(v["desc_imgs"][:a.max_per_item]):
            key = f"d{i}"
            if stat.get("seen_" + key):
                continue
            p = os.path.join(TMP, f"{sid}_{key}.jpg")
            if not dl(u, p):
                continue
            t = ocr(p)
            stat["seen_" + key] = 1
            stat["desc_checked"] += 1
            n = len(re.findall(r"[\u4e00-\u9fff]", t))
            if n > 0:
                stat["desc_cn"] += 1
                if len(stat["desc_samples"]) < 3:
                    stat["desc_samples"].append(t[:80])
            time.sleep(0.3)
        if a.main:
            for i, u in enumerate(v["main_imgs"][:a.max_per_item]):
                key = f"m{i}"
                if stat.get("seen_" + key):
                    continue
                p = os.path.join(TMP, f"{sid}_{key}.jpg")
                if not dl(u, p):
                    continue
                t = ocr(p)
                stat["seen_" + key] = 1
                stat["main_checked"] += 1
                if re.search(r"[\u4e00-\u9fff]", t):
                    stat["main_cn"] += 1
                    if len(stat["main_samples"]) < 3:
                        stat["main_samples"].append(t[:80])
                time.sleep(0.3)
        res[sid] = stat
        json.dump(res, open(OUT, "w"), ensure_ascii=False, indent=1)
        print(f"{sid}: 描述图 {stat['desc_checked']}/{stat['desc_n']} 抽检, 带中文 {stat['desc_cn']}"
              f" | 主图 {stat['main_checked']} 抽检, 带中文 {stat['main_cn']}"
              f" | {stat.get('desc_samples', [''])[0][:40] if stat.get('desc_samples') else ''}", flush=True)


if __name__ == "__main__":
    main()
