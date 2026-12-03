#!/usr/bin/env python3
"""从本机 Chrome 的 Session Storage 自动提取快递助手跨境版的登录 JWT。

原理：
  ERP 前端把 JWT 存在 sessionStorage.qnquerystring，接口鉴权头就叫 qnquerystring。
  Chrome 会把 sessionStorage 持久化到 LevelDB（Session Storage 目录），
  但 .ldb 文件用 snappy 压缩、字符串用 UTF-16LE 编码，所以直接 grep 必然失败
  （erp_api_client.py 旧的 _scan_chrome_storage 用裸 regex，正是踩这个坑）。
  本脚本解析 LevelDB block（含 snappy 解压）取出完整明文。

用法（shopee-light-listing 版）：
  python3 erp_token_grab.py            # 打印 token 及有效期
  python3 erp_token_grab.py --save     # 写入 ~/.workbuddy/secrets/erp_qnquerystring（erp_api_client 直读）
  python3 erp_token_grab.py --check    # 顺带验证接口鉴权

前提：Chrome 处于登录状态（页面开着或曾开过 ERP）。
token 过期后：重新登录一次 ERP，再跑本脚本即可，无需手工复制。
2026-11-19 移植自 tiktok-light-listing（同一 ERP、同一 qnquerystring JWT 机制，实测可用）。
"""
import argparse
import base64
import glob
import json
import os
import re
import struct
import sys
import time
import urllib.request

CHROME_USER_DATA = os.path.expanduser("~/Library/Application Support/Google/Chrome")
CHROME_BASE = os.path.join(CHROME_USER_DATA, "Default")  # 兼容旧引用
SESSION_DIRS = [os.path.join(CHROME_BASE, "Session Storage")]
# 2026-12-01 实测：ERP 前端把 JWT 挪到了 localStorage 的 templateUserToken 键
# （Local Storage/leveldb，erp.kuaidizs.cn 命名空间），sessionStorage 的
# qnquerystring 已不再写入。两条链路都扫，取到的都是同一个 qnquerystring 头值。
LOCAL_DIRS = [os.path.join(CHROME_BASE, "Local Storage", "leveldb")]
TOKEN_KEY = "qnquerystring"
LOCAL_TOKEN_KEY = "templateUserToken"
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


def profile_bases():
    """所有 Chrome profile（Default + Profile *），不写死只扫 Default。"""
    bases = [CHROME_BASE]
    for p in sorted(glob.glob(os.path.join(CHROME_USER_DATA, "Profile *"))):
        if os.path.isdir(p) and p not in bases:
            bases.append(p)
    return [b for b in bases if os.path.isdir(b)]


def store_dirs():
    """所有 profile 的 Session Storage + Local Storage/leveldb。"""
    out = []
    for base in profile_bases():
        out.append(os.path.join(base, "Session Storage"))
        out.append(os.path.join(base, "Local Storage", "leveldb"))
    return out
# shopee 版落位：erp_api_client.py 的 secrets 直读路径（600，不随 skill 同步/提交）
TOKEN_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")
BASE_URL = "https://erpg.kuaidizs.cn"  # --check 鉴权探活用的 erpg 域（tiktok 侧实测组合）

try:
    import cramjam
    def snappy_decompress(b):
        return bytes(cramjam.snappy.decompress_raw(b))
except Exception:                                    # pragma: no cover
    def snappy_decompress(b):
        raise RuntimeError("缺少 cramjam：pip install cramjam")


# ---------------------------------------------------------------- LevelDB 解析
def read_varint(buf, pos):
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ValueError("varint 越界")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint 过长")


def parse_block_entries(block):
    if len(block) < 4:
        return []
    num_restarts = struct.unpack("<I", block[-4:])[0]
    if num_restarts == 0 or num_restarts * 4 + 4 > len(block):
        return []
    end = len(block) - 4 - num_restarts * 4
    pos, last_key, out = 0, b"", []
    while pos < end:
        try:
            shared, pos = read_varint(block, pos)
            unshared, pos = read_varint(block, pos)
            vlen, pos = read_varint(block, pos)
        except ValueError:
            break
        if pos + unshared + vlen > len(block):
            break
        key = last_key[:shared] + block[pos:pos + unshared]
        pos += unshared
        value = block[pos:pos + vlen]
        pos += vlen
        last_key = key
        out.append((key, value))
    return out


def read_block(raw, off, size):
    if off + size + 5 > len(raw):
        return None
    payload = raw[off:off + size]
    ctype = raw[off + size]
    if ctype == 0:
        return payload
    if ctype == 1:
        try:
            return snappy_decompress(payload)
        except Exception:
            return None
    return None


def iter_ldb_kv(path):
    raw = open(path, "rb").read()
    if len(raw) < 48:
        return
    foot = raw[-48:]
    if struct.unpack("<Q", foot[-8:])[0] != 0xdb4775248b80fb57:
        return
    try:
        _, p = read_varint(foot, 0)
        _, p = read_varint(foot, p)
        idx_off, p = read_varint(foot, p)
        idx_size, p = read_varint(foot, p)
    except ValueError:
        return
    index = read_block(raw, idx_off, idx_size)
    if index is None:
        return
    for _k, v in parse_block_entries(index):
        try:
            off, q = read_varint(v, 0)
            size, q = read_varint(v, q)
        except ValueError:
            continue
        data = read_block(raw, off, size)
        if data is None:
            continue
        for k, val in parse_block_entries(data):
            yield k, val


def iter_log_kv(path):
    raw = open(path, "rb").read()
    BS = 32768
    pending, pos = b"", 0
    while pos + 7 <= len(raw):
        block_off = pos % BS
        if BS - block_off < 7:
            pos += BS - block_off
            continue
        length = struct.unpack("<H", raw[pos + 4:pos + 6])[0]
        rtype = raw[pos + 6]
        data = raw[pos + 7:pos + 7 + length]
        pos += 7 + length
        if rtype == 1:
            rec = data
        elif rtype == 2:
            pending = data
            continue
        elif rtype == 3:
            pending += data
            continue
        elif rtype == 4:
            rec, pending = pending + data, b""
        else:
            continue
        try:
            p = 12
            count = struct.unpack("<I", rec[8:12])[0]
            for _ in range(count):
                if p >= len(rec):
                    break
                p += 1
                klen, p = read_varint(rec, p)
                key = rec[p:p + klen]
                p += klen
                vlen, p = read_varint(rec, p)
                val = rec[p:p + vlen]
                p += vlen
                yield key, val
        except Exception:
            continue


# ---------------------------------------------------------------- token 提取
def decode_value(raw):
    """Chrome 的存储值可能是 UTF-16LE（带 \\x00），也可能是纯 ASCII"""
    if b"\x00" in raw:
        return raw.decode("utf-16-le", "ignore")
    return raw.decode("utf-8", "ignore")


def grab_tokens(src_dirs=None):
    """返回 [(mtime, token), ...]，按新到旧排序。

    两条取法：① 已知键名（qnquerystring / templateUserToken）保持原行为；
    ② 兜底：erp 域名命名空间下任意值里形如 JWT 且 payload 带 iss/userId 的串
    —— 前端再改键名也不会断。是否仍有效由 erp_auth.probe_token 服务端确认。
    """
    src_dirs = src_dirs or store_dirs()
    keys = (TOKEN_KEY.encode(), LOCAL_TOKEN_KEY.encode())
    found = {}
    for d in src_dirs:
        if not os.path.isdir(d):
            continue
        files = glob.glob(os.path.join(d, "*.ldb")) + glob.glob(os.path.join(d, "*.log"))
        for f in files:
            gen = iter_log_kv if f.endswith(".log") else iter_ldb_kv
            try:
                mtime = os.path.getmtime(f)
                for key, val in gen(f):
                    key_hit = any(k in key for k in keys)
                    erp_ns = b"kuaidizs" in key.lower()
                    if not key_hit and not erp_ns:
                        continue
                    # localStorage 的值带 \\x01 编码标志前缀，需剥掉
                    text = decode_value(val).strip().lstrip("\x01").strip()
                    if key_hit and text.startswith("eyJ") and text.count(".") == 2:
                        found[text] = max(found.get(text, 0), mtime)
                        continue
                    if not erp_ns:
                        continue
                    for tok in _JWT_RE.findall(text):
                        pl = jwt_payload(tok)
                        if not pl or (pl.get("iss") != "jwt_auth0" and "userId" not in pl):
                            continue
                        found[tok] = max(found.get(tok, 0), mtime)
            except Exception:
                continue
    return sorted(((m, t) for t, m in found.items()), reverse=True)


def jwt_payload(token):
    try:
        part = token.split(".")[1]
        return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
    except Exception:
        return {}


def call(path, token, body=None):
    data = json.dumps(body or {}).encode()
    req = urllib.request.Request(BASE_URL + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("qnquerystring", token)
    req.add_header("appType", "3")
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--save", action="store_true", help="写入 ~/.workbuddy/secrets/erp_qnquerystring")
    ap.add_argument("--check", action="store_true", help="验证接口鉴权")
    ap.add_argument("--quiet", action="store_true", help="只输出 token 本身")
    args = ap.parse_args()

    tokens = grab_tokens()
    if not tokens:
        print("未在 Chrome 存储中找到 token。请先在浏览器登录 ERP 后台。", file=sys.stderr)
        return 1

    now = time.time()
    alive = []
    for mtime, tok in tokens:
        pl = jwt_payload(tok)
        exp = pl.get("exp", 0)
        if exp > now:
            alive.append((exp, tok, pl))
    alive.sort(key=lambda x: x[0], reverse=True)

    if not alive:
        newest = jwt_payload(tokens[0][1])
        print(
            "找到 token 但已全部过期，最近一条 exp="
            + time.strftime("%Y-%m-%d %H:%M", time.localtime(newest.get("exp", 0)))
            + "。请重新登录 ERP 后再跑一次。",
            file=sys.stderr,
        )
        return 2

    exp, token, pl = alive[0]
    if args.quiet:
        print(token)
        return 0

    print(f"可用 token 数: {len(alive)} / 共 {len(tokens)}")
    print(f"userId : {pl.get('userId')}")
    print(f"exp    : {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(exp))}"
          f"（还有 {(exp - now) / 86400:.1f} 天）")

    if args.check:
        try:
            res = call("/index/aliLP/auth/status", token)
            d = res.get("data") or {}
            print(f"鉴权   : OK | 1688 授权={d.get('authorized')}")
            for a in d.get("authList") or []:
                print(f"         账号 {a.get('accountName')} ({a.get('accountId')}) "
                      f"状态={a.get('authStatusDesc')} 授权到期={a.get('tokenExpireTime')}")
        except Exception as e:
            print(f"鉴权   : 失败 {e}")
            return 3

    if args.save:
        with open(TOKEN_FILE, "w") as f:
            f.write(token)
        os.chmod(TOKEN_FILE, 0o600)
        print(f"已写入 : {TOKEN_FILE}")

    print()
    print(token)
    return 0


if __name__ == "__main__":
    sys.exit(main())
