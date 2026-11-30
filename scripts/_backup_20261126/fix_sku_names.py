#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_sku_names.py — 采集箱 SKU 规格名精简去重（2026-11-12 新增）

治两类站点级发布失败（2026-11 实测 157 个站点失败中的主因）：
  1. 「规格选项名称重复。请使用唯一名称。」（BR/MX/VN 等小语种站 85+ 站）
     根因：1688 规格名又长又同构（如「可调手腕绳【360°旋转·经典黑】不锈钢夹片」，
     30 个 SKU 共享长前缀），机翻到葡/西/越语后超出选项名长度限制被截断，
     译文撞名 → 平台判「规格选项名称重复」。
  2. 「Option name translate failed」（VN 常见）
     根因：选项名过长导致翻译服务失败。

修复策略（保持 vid 一一对应，两处同步改）：
  a. skuPropertyList[].propertyValueInfoList[].valueName
  b. skus[].skuAttributesList[].vName
  生成「短且唯一」的规格名：剥公共前后缀 → 去装饰符（【】·°等）→ 压空格 →
  仍重复则追加序号；上限 SKU_NAME_MAX 字符。
  若中文名已唯一但机翻后仍撞名，使用 --unique-suffix 给所有规格名加稳定数字前缀，
  避免翻译截断后重名；仅复发时启用，不默认损害可读性。

用法：
  python3 fix_sku_names.py fix --num-iid <ERP内部ID> [--dry-run]
  python3 fix_sku_names.py fix --source-ids <货源ID逗号分隔> [--dry-run]   # 自动经 items 接口映射 numIid
  python3 fix_sku_names.py fix-all --fails-csv <sites_summary.csv> [--dry-run]
      # 从 sites_summary.csv 里筛「规格选项名称重复 / Option name translate failed」的商品批量修

退出码：0=全部成功/无需修；1=有失败（逐条看 stderr）。

token 来源：环境变量 ERP_TOKEN > ~/.workbuddy/secrets/erp_qnquerystring > scripts/erp_token.txt
"""
import argparse, csv, json, os, re, sys, time, urllib.request, urllib.error

BASE = "https://erp.kuaidizs.cn"
MIN_INTERVAL = 2.0          # queryDetail 连续调用会静默限流，间隔≥2s（同 clean_title.py 实测）
RETRY_WAIT = 3.0
SKU_NAME_MAX = 20           # 精简后规格名上限（字符）；给机翻留余量
_last = [0.0]

SECRETS_FILE = os.path.expanduser("~/.workbuddy/secrets/erp_qnquerystring")
TOKEN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "erp_token.txt")


def _token():
    t = os.environ.get("ERP_TOKEN")
    if t:
        return t.strip()
    if os.path.exists(SECRETS_FILE):
        return open(SECRETS_FILE).read().strip()
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE).read().strip()
    sys.exit("[fix-sku] 找不到 token：设置 ERP_TOKEN 或登录后写入 secrets")


def post(path, body):
    now = time.time()
    wait = MIN_INTERVAL - (now - _last[0])
    if wait > 0:
        time.sleep(wait)
    _last[0] = time.time()
    req = urllib.request.Request(BASE + path, data=json.dumps(body, ensure_ascii=False).encode(), method="POST")
    req.add_header("Content-Type", "application/json;charset=UTF-8")
    req.add_header("qnquerystring", _token())
    req.add_header("appType", "3")
    try:
        r = urllib.request.urlopen(req, timeout=30)
        return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def query_detail(num_iid):
    st, resp = post("/item/center/queryDetailByNumIid", {"numIid": num_iid})
    if st != 200 or not (resp.get("data") or {}):
        return None
    return resp["data"]


def resolve_num_iids(source_ids):
    """货源ID(1688 offerId) → numIid(ERP内部ID)，经采集箱分页查询。"""
    num_iids, remain = {}, [str(s) for s in source_ids]
    page = 1
    while remain and page <= 20:
        st, resp = post("/item/center/queryErpItemListPage", {"pageNo": page, "pageSize": 100})
        if st != 200 or not resp.get("success"):
            break
        data = resp.get("data") or {}
        lst = data.get("list") or []
        if not lst:
            break
        for it in lst:
            sid = str(it.get("platNumIid") or "")
            if sid in remain:
                num_iids[sid] = str(it.get("numIid") or "")
                remain.remove(sid)
        if len(num_iids) >= (data.get("total") or 0):
            break
        page += 1
    return num_iids, remain


# ------------------------- 规格名精简核心 -------------------------

_DECOR = re.compile(r"[【】\[\]（）()·•・|｜/\\,，、:：;；\-–—+*&^%$#@!?！？。.~`'\"]")
_SPACE = re.compile(r"[ \t　]+")


def _common_affixes(names):
    if not names:
        return "", ""
    prefix = names[0]
    for n in names[1:]:
        while not n.startswith(prefix) and prefix:
            prefix = prefix[:-1]
    suffix = names[0]
    for n in names[1:]:
        while not n.endswith(suffix) and suffix:
            suffix = suffix[1:]
    # 前后缀不能吃掉整个名字
    if len(prefix) >= min(len(n) for n in names):
        prefix = ""
    if len(suffix) >= min(len(n) for n in names):
        suffix = ""
    return prefix, suffix


def shorten_names(names, unique_suffix=False):
    """输入原始 valueName 列表，输出等长新名字列表：短、唯一、≤SKU_NAME_MAX 字符。
    unique_suffix=True 时加 01/02... 数字前缀，防止不同中文被翻成同一小语种词。"""
    prefix, suffix = _common_affixes(names)
    cores = []
    for n in names:
        c = n
        if prefix and c.startswith(prefix):
            c = c[len(prefix):]
        if suffix and c.endswith(suffix):
            c = c[: len(c) - len(suffix)]
        c = _DECOR.sub(" ", c)
        c = _SPACE.sub(" ", c).strip()
        cores.append(c or n)
    # 二次剥公共前后缀（剥掉装饰符后可能又暴露公共段）
    p2, s2 = _common_affixes(cores)
    if p2 or s2:
        cores = [
            (c[len(p2):] if p2 and c.startswith(p2) else c)
            for c in cores
        ]
        cores = [
            (c[: len(c) - len(s2)] if s2 and c.endswith(s2) and len(c) - len(s2) > 0 else c)
            for c in cores
        ]
    # 去重：同名（去空格归一化口径，与 prepublish_guard/Shopee 校验一致）追加序号
    seen, out = {}, []
    for c in cores:
        key = re.sub(r"\s+", "", c).lower()
        if key in seen:
            seen[key] += 1
            c = f"{c[:SKU_NAME_MAX-3]} {seen[key]:02d}"
        else:
            seen[key] = 0
        out.append(c[:SKU_NAME_MAX])
    # 截断也可能制造新重名，再按最终输出做一次硬去重。
    deduped, used = [], set()
    for name in out:
        candidate = name[:SKU_NAME_MAX]
        serial = 2
        while re.sub(r"\s+", "", candidate).lower() in used:
            suffix = f" {serial:02d}"
            candidate = name[:SKU_NAME_MAX-len(suffix)] + suffix
            serial += 1
        used.add(re.sub(r"\s+", "", candidate).lower())
        deduped.append(candidate)
    out = deduped
    if unique_suffix:
        width = max(2, len(str(len(out))))
        with_prefix = []
        for index, name in enumerate(out, 1):
            prefix = f"{index:0{width}d} "
            with_prefix.append(prefix + name[:SKU_NAME_MAX-len(prefix)])
        return with_prefix
    return out


def plan_fix(dto, unique_suffix=False):
    """返回 (是否有改动, {vid: 新名}, 说明)。只动规格名，不动价格/库存/图。"""
    renames = {}
    for prop in (dto.get("skuPropertyList") or []):
        vals = prop.get("propertyValueInfoList") or []
        names = [str(v.get("valueName") or "") for v in vals]
        if len(names) < 2:
            continue
        new_names = shorten_names(names, unique_suffix=unique_suffix)
        for v, old, new in zip(vals, names, new_names):
            if old != new:
                renames[str(v.get("valueId") or "")] = new
    return bool(renames), renames


def apply_fix(dto, renames):
    n = 0
    for prop in (dto.get("skuPropertyList") or []):
        for v in (prop.get("propertyValueInfoList") or []):
            new = renames.get(str(v.get("valueId") or ""))
            if new and v.get("valueName") != new:
                v["valueName"] = new
                n += 1
    for s in (dto.get("skus") or []):
        for a in (s.get("skuAttributesList") or []):
            new = renames.get(str(a.get("vid") or ""))
            if new and a.get("vName") != new:
                a["vName"] = new
                n += 1
    return n


def fix_one(num_iid, dry_run=False, unique_suffix=False):
    dto = query_detail(num_iid)
    if dto is None:
        return {"numIid": num_iid, "ok": False, "msg": "详情拉取失败"}
    changed, renames = plan_fix(dto, unique_suffix=unique_suffix)
    if not changed:
        return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": True,
                "changed": False, "msg": "规格名已短且唯一，无需修"}
    sample = list(renames.items())[:3]
    if dry_run:
        return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": True,
                "changed": True, "renames": renames, "msg": f"dry-run，需改 {len(renames)} 个规格名，样例 {sample}"}
    apply_fix(dto, renames)
    st, resp = post("/item/center/updateErpItemByNumIid",
                    {"numIid": num_iid, "erpItemUpdateDTO": dto})
    if st != 200 or not resp.get("success"):
        return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": False,
                "changed": True, "msg": f"update失败: {json.dumps(resp, ensure_ascii=False)[:200]}"}
    time.sleep(2)
    chk = query_detail(num_iid)
    if chk is None:
        return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": False,
                "changed": True, "msg": "提交成功但回读失败"}
    _, chk_renames = plan_fix(chk, unique_suffix=unique_suffix)
    if chk_renames:
        return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": False,
                "changed": True, "msg": f"回读仍有 {len(chk_renames)} 个待改（写未生效）"}
    return {"numIid": num_iid, "erpCode": dto.get("erpCode"), "ok": True,
            "changed": True, "renames": renames, "msg": f"ok，改写 {len(renames)} 个规格名"}


def main():
    ap = argparse.ArgumentParser(description="采集箱 SKU 规格名精简去重")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fix")
    f.add_argument("--num-iid")
    f.add_argument("--source-ids")
    f.add_argument("--dry-run", action="store_true")
    f.add_argument("--unique-suffix", action="store_true", help="全部规格名加数字前缀，治机翻后撞名复发")
    fa = sub.add_parser("fix-all")
    fa.add_argument("--fails-csv", required=True, help="sites_summary.csv（erp_api_client.py sites 输出）")
    fa.add_argument("--dry-run", action="store_true")
    fa.add_argument("--unique-suffix", action="store_true", help="全部规格名加数字前缀，治机翻后撞名复发")
    a = ap.parse_args()

    if a.cmd == "fix":
        if a.num_iid:
            targets = [str(a.num_iid)]
        elif a.source_ids:
            sids = [s.strip() for s in a.source_ids.split(",") if s.strip()]
            mapping, miss = resolve_num_iids(sids)
            if miss:
                print(f"[warn] {len(miss)} 个货源ID不在采集箱: {miss}", file=sys.stderr)
            targets = list(mapping.values())
        else:
            ap.error("需要 --num-iid 或 --source-ids")
    else:
        rows = list(csv.DictReader(open(a.fails_csv, encoding="utf-8-sig")))
        sids = [r["货源ID"] for r in rows
                if ("规格选项名称重复" in (r.get("失败原因") or "")
                    or "Option name tra" in (r.get("失败原因") or ""))]
        print(f"[fix-all] 命中规格名问题的商品 {len(sids)} 款（规格名重复/选项名翻译失败）")
        mapping, miss = resolve_num_iids(sids)
        if miss:
            print(f"[warn] {len(miss)} 个货源ID不在采集箱: {miss}", file=sys.stderr)
        targets = list(mapping.values())

    results, fail_n = [], 0
    for i, nid in enumerate(targets, 1):
        r = fix_one(nid, dry_run=a.dry_run, unique_suffix=a.unique_suffix)
        results.append(r)
        flag = "OK " if r.get("ok") else "FAIL"
        if not r.get("ok"):
            fail_n += 1
        print(f"[{i}/{len(targets)}] {flag} {r.get('numIid')} {r.get('erpCode','')} | {r.get('msg','')}"
              + (f" | {list(r['renames'].items())[:2]}" if r.get("renames") else ""))
    print(f"\n完成: {len(targets)} 款，失败 {fail_n} 款"
          f"{' (dry-run 未写入)' if getattr(a, 'dry_run', False) else ''}")
    sys.exit(1 if fail_n else 0)


if __name__ == "__main__":
    main()
