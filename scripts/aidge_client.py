#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Aidge（阿里云电商经营助手）图片处理客户端 —— 纯标准库，POP V3 签名（ACS3-HMAC-SHA256）。

凭证：环境变量 AIDGE_ACCESS_KEY_ID/AIDGE_ACCESS_KEY_SECRET
     或 ~/.workbuddy/secrets/aidge_access_key_id / aidge_access_key_secret（600）
Endpoint: aidge.cn-beijing.aliyuncs.com  API 版本: 2026-04-28

命令：
  test                       # 连通性自检（用官方示例图跑一次抠图，0.002元或吃免费额度）
  matting --url <图URL> [--out <本地保存路径>] [--bg WHITE_BACKGROUND|TRANSPARENT] [--size 1000x1000]
  remove  --url <图URL> [--out <本地保存路径>] [--non-object 1,2,3,4] [--object 1,2,3,4] [--texts "词1,词2"]
  batch   --file <urls.txt>  # 批量抠图（串行，QPS=5 内置1.2s间隔），结果清单落 json

说明：
- 结果图 URL 为 OSS 签名链接（约7天有效），--out 时下载到本地；批量建议尽快落盘。
- 计费仅成功调用：抠图 ¥0.002/张、消除 ¥0.025/张（刊例，2026-11 文档）；首开有免费额度。
- 错误码 FreeQuotaExhausted = 免费额度用尽且开了"用完即停"，去控制台关或购包。
"""
import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.request
import urllib.error
import uuid
from datetime import datetime, timezone

HOST = "aidge.cn-beijing.aliyuncs.com"
API_VERSION = "2026-04-28"
SECRETS_DIR = os.path.expanduser("~/.workbuddy/secrets")
SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(SKILL_DIR, ".env")


def _load_dotenv():
    """极简 .env 解析（纯标准库）：KEY=VALUE，# 注释，已存在的真实环境变量优先。"""
    if not os.path.exists(ENV_FILE):
        return
    with open(ENV_FILE) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k, v = k.strip(), v.strip().strip('"').strip("'")
            if k and k not in os.environ:
                os.environ[k] = v


_load_dotenv()


def load_key(name):
    # 优先级：真实环境变量 > .env（已在上面并入 environ，但区分不了来源，故先查 environ 即可）> secrets 文件
    v = os.environ.get("AIDGE_" + name.upper())
    if v:
        return v.strip()
    p = os.path.join(SECRETS_DIR, "aidge_" + name)
    if os.path.exists(p):
        with open(p) as f:
            s = f.read().strip()
        if s:
            return s
    sys.exit("[aidge] 缺少凭证 aidge_%s：写入 %s 或设置环境变量 AIDGE_%s" % (name, SECRETS_DIR, name.upper()))


def sign_request(action, body_dict, timeout=35):
    """阿里云 POP V3 签名，POST + JSON body。"""
    ak = load_key("access_key_id")
    sk = load_key("access_key_secret")
    body = json.dumps(body_dict, ensure_ascii=False).encode("utf-8")
    payload_hash = hashlib.sha256(body).hexdigest()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    nonce = uuid.uuid4().hex

    headers = {
        "host": HOST,
        "x-acs-action": action,
        "x-acs-version": API_VERSION,
        "x-acs-date": now,
        "x-acs-signature-nonce": nonce,
        "x-acs-content-sha256": payload_hash,
        "content-type": "application/json; charset=utf-8",
    }
    signed_keys = sorted(headers)
    canonical_headers = "".join("%s:%s\n" % (k, headers[k]) for k in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join(["POST", "/", "", canonical_headers, signed_headers, payload_hash])
    hashed_cr = hashlib.sha256(canonical_request.encode()).hexdigest()
    string_to_sign = "ACS3-HMAC-SHA256\n" + hashed_cr
    signature = hmac.new(sk.encode(), string_to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = "ACS3-HMAC-SHA256 Credential=%s,SignedHeaders=%s,Signature=%s" % (
        ak, signed_headers, signature)

    req = urllib.request.Request("https://%s/" % HOST, data=body, method="POST")
    for k, v in headers.items():
        req.add_header("x-acs-action" if k == "action" else k, v)
    # host 头由 urllib 管理，去掉避免重复
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {"Code": "HTTP%s" % e.code, "Message": raw[:500], "Success": False}


def download(url, path):
    try:
        urllib.request.urlretrieve(url, path)
        return path
    except Exception as e:
        return "下载失败: %s" % e


def parse_elems(s):
    return [int(x) for x in s.split(",") if x.strip()] if s else None


def cmd_matting(args):
    body = {"ImageUrl": args.url, "BackGroundType": args.bg or "WHITE_BACKGROUND"}
    if args.size:
        w, h = args.size.lower().split("x")
        body["TargetWidth"], body["TargetHeight"] = int(w), int(h)
    r = sign_request("ImageMatting", body)
    return handle_result(r, args.out, "matting")


def cmd_remove(args):
    if not (args.object or args.non_object or args.texts or args.images or args.mask or args.position):
        sys.exit("[aidge] remove 至少指定一个消除对象参数（--object/--non-object/--texts/--images/--mask/--position）")
    body = {"ImageUrl": args.url}
    if args.object:
        body["ObjectRemoveElements"] = parse_elems(args.object)
    if args.non_object:
        body["NonObjectRemoveElements"] = parse_elems(args.non_object)
    if args.texts:
        body["UserText"] = [t for t in args.texts.split(",") if t.strip()]
    if args.images:
        body["UserImage"] = [t for t in args.images.split(",") if t.strip()]
    if args.mask:
        body["Mask"] = args.mask
    if args.position:
        body["Position"] = args.position
    r = sign_request("ImageRemove", body)
    return handle_result(r, args.out, "remove")


def handle_result(r, out, tag):
    if r.get("Success") or r.get("Code") == "success":
        d = r.get("Data", {})
        img = d.get("ImageUrl")
        print("[ok] %s Score=%s Size=%sx%s Usage=%s" % (
            tag, d.get("Score", "-"), d.get("Width", "?"), d.get("Height", "?"), d.get("UsageMap")))
        print("[img] %s" % img)
        if out and img:
            print("[saved] %s" % download(img, out))
        return 0
    print("[fail] Code=%s Message=%s RequestId=%s" % (r.get("Code"), r.get("Message"), r.get("RequestId")))
    return 1


def cmd_test(args):
    print("[test] 用官方文档示例图跑智能抠图（白底 800x800）…")
    body = {"ImageUrl": "https://sc02.alicdn.com/kf/H09364d2c7fc942e685d3b0f656261b24Q.png",
            "BackGroundType": "WHITE_BACKGROUND", "TargetWidth": 800, "TargetHeight": 800}
    r = sign_request("ImageMatting", body)
    return handle_result(r, None, "matting/test")


def cmd_batch(args):
    urls = [l.strip() for l in open(args.file) if l.strip() and not l.startswith("#")]
    out_json = args.out_json or "aidge_data/batch_%s.json" % time.strftime("%Y%m%d_%H%M%S")
    os.makedirs(os.path.dirname(os.path.expanduser(out_json)) or ".", exist_ok=True)
    results = []
    ok = fail = 0
    for i, u in enumerate(urls, 1):
        body = {"ImageUrl": u, "BackGroundType": "WHITE_BACKGROUND", "TargetWidth": 1000, "TargetHeight": 1000}
        r = sign_request("ImageMatting", body)
        good = bool(r.get("Success") or r.get("Code") == "success")
        ok, fail = ok + good, fail + (not good)
        results.append({"url": u, "ok": good,
                        "result_url": (r.get("Data") or {}).get("ImageUrl"),
                        "error": None if good else r.get("Code"),
                        "message": None if good else r.get("Message")})
        print("[%d/%d] %s %s" % (i, len(urls), "ok " if good else "FAIL", u[:80]))
        if i < len(urls):
            time.sleep(1.2)  # QPS=5 限流保护
    with open(out_json, "w") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print("[done] 成功 %d 失败 %d → %s" % (ok, fail, out_json))
    return 0 if fail == 0 else 2


def main():
    ap = argparse.ArgumentParser(description="Aidge 图片处理客户端")
    sp = ap.add_subparsers(dest="cmd", required=True)
    sp.add_parser("test").set_defaults(fn=cmd_test)
    m = sp.add_parser("matting")
    m.add_argument("--url", required=True)
    m.add_argument("--out")
    m.add_argument("--bg", choices=["WHITE_BACKGROUND", "TRANSPARENT"])
    m.add_argument("--size", help="如 1000x1000")
    m.set_defaults(fn=cmd_matting)
    rm = sp.add_parser("remove")
    rm.add_argument("--url", required=True)
    rm.add_argument("--out")
    rm.add_argument("--object", help="主体上消除元素: 1=透明字块,2=特定名称,3=文字,4=牛皮癣")
    rm.add_argument("--non-object", help="非主体消除元素，同上枚举")
    rm.add_argument("--texts", help='指定消除文字，逗号分隔')
    rm.add_argument("--images", help="指定消除图片元素URL，逗号分隔")
    rm.add_argument("--mask")
    rm.add_argument("--position")
    rm.set_defaults(fn=cmd_remove)
    b = sp.add_parser("batch")
    b.add_argument("--file", required=True, help="每行一个图片URL")
    b.add_argument("--out-json")
    b.set_defaults(fn=cmd_batch)
    args = ap.parse_args()
    sys.exit(args.fn(args) or 0)


if __name__ == "__main__":
    main()
