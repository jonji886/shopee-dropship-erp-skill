#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
erp_api_client.py — 快递助手ERP跨境版 接口客户端（Step3/4/4.5/5/6 用）

链路：Shopee轻出海铺货 Skill 的 ERP 登录态操作，从「浏览器点击」改为「接口直连」。
只读命令：items/logs/shops（低频、个人使用）；collect 为写操作（把 Step2 的 offerId 清单采集进 ERP 采集箱，仅用于用户明确要采集的清单）。

认证（实测）：
  - 请求头必须带  qnquerystring: <JWT token>    （token 登录后写入 sessionStorage/localStorage/Cookie）
  - 请求头必须带  appType: 3                    （跨境/轻出海数据域开关，缺它返回空 list）
  - 不需要 Cookie、无请求签名。错误码 703=token 缺失/失效；707=操作过于频繁（需降频）。

token 获取与刷新（已自动化）：
  - 存储优先级：环境变量 ERP_QNQUERYSTRING → ~/.workbuddy/secrets/erp_qnquerystring（600，不随 skill 同步/提交）→ 旧 scripts/erp_token.txt（首次自动迁移）。
  - 浏览器抓取 JS（在 erp.kuaidizs.cn 页面 Console 执行，或交给 Agent 用浏览器自动化执行）：
      (function(){return sessionStorage.getItem('qnquerystring')||localStorage.getItem('templateUserToken')||'';})()
  - 手动：python3 erp_api_client.py token --set <token>
  - 过期治理：每个命令前置 exp gate；token 缺失/过期即尝试从浏览器（本机落盘扫描 + Agent 浏览器自动化）重新抓取，失败才提示手动登录。

用法：
  python3 erp_api_client.py token --check                     # 校验 token 有效性（含 exp 剩余时长）
  python3 erp_api_client.py token --decode                    # 解码 JWT payload 与过期时间
  python3 erp_api_client.py items [--page N] [--size N] [--unclaimed] [--ids 1,2,3] [--out DIR]
  python3 erp_api_client.py logs  [--months N] [--status success|fail|processing|examine] [--ids 1,2,3] [--out DIR]
  python3 erp_api_client.py sites [--months N] [--ids 1,2,3] [--out DIR]   # 逐站点真监控(提取 sitePublishStatusList，ERP顶层status=success≠各站点成功)
  python3 erp_api_client.py shops [--platform shopees] [--out DIR]   # Step5 铺货前预查店铺
  python3 erp_api_client.py collect --ids 1,2,3 [--out DIR]          # Step3 链接采集（写操作，提交 offerId 清单）
  python3 erp_api_client.py distribute --ids 1,2,3 --category-map categories.json [--shop SELLERID] [--out DIR]  # Step5 铺货提交（写操作，类目映射必填）

输出：每命令在 --out 目录（默认 ./erp_data）写 CSV + JSON。

合规：只读命令不写不提交；collect 为写操作，仅采集用户明确点名的清单、单批 ≤500、不批量抓取、不转售。
接口为未公开内部接口，无 SLA，前端改版会断；报错即回退 references/browser-recipes.md 浏览器流程。
"""
import argparse
import base64
import csv
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error

BASE = "https://erp.kuaidizs.cn"
HEADERS = {
    "Content-Type": "application/json;charset=UTF-8",
    "appType": "3",  # 跨境数据域，缺省返回空
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
}
MIN_INTERVAL = 1.0  # 实测并发触发 707 限流，保持低频
_last_ts = 0.0

# 发布失败原因归因库（与 references/selection-rules.md 第五节一致；顺序=优先级，errorMessage 含任一关键词即命中）
# (关键词列表, 严重度, 处理建议)
_ADVICE_RULES = [
    (("规格之间价格比例不能大于7倍",), "整品失败",
     "SKU规格价差超限（卷材/管材/多尺寸类天然如此）。不要删SKU硬救，直接弃用该品，换同品类单规格offer或换新品类重采；选品阶段按 selection-rules 第一节第9条提前剔除"),
    (("规格选项名称重复", "层变体选项重复"), "单站点",
     "该站点SKU规格名/层变体名重复，仅影响这一个站点；其余站点成功即整品成功。中文原名唯一仍报此错=机翻后撞名，跑 fix_sku_names.py --unique-suffix 重发；单站点可忽略"),
    (("注册ID", "注册ID”属性为必填"), "单站点",
     "BR 站本地强制资质字段（2026-12-01 实测：发饰类 6/7 站成功后 BR 独败）。无真实注册号勿伪造；接受单站点失败或补资质后重提"),
    (("图片数量不等于", "映像数量不等于"), "整品失败",
     "同层级变体图混用（部分选项有图部分没图）。prepublish_guard variant_pic_partial 已前移拦截；修：删占位SKU或补齐变体图后重发"),
    (("最多支持2层tier_variations", "tier_variations"), "可重试",
     "规格层级超过Shopee上限(2层tier_variations)。编辑里删减/合并规格层级到2层内后重提；改不了则弃品换单规格offer"),
    (("映像编号不等于", "全局层选项映像不等于第一层"), "可重试",
     "1688多规格转Shopee时变体映射错乱（某规格选项只在部分SKU存在、组合不完整）。编辑里检查并重建规格变体结构（删空选项、补全组合）后重提；改不动则弃品换规格规整的单规格offer"),
    (("get shop available/channels error 10004", "channels error 10004", "10004"), "可忽略",
     "平台该渠道配置问题，非卖家可修；其余站点成功即整品成功"),
    (("No channel can support",), "单站点",
     "个别站点/渠道不支持该类目或属性；单站点失败≠整品失败，记录被拒站点即可"),
    (("库存须 0-500000", "型号的库存应在", "库存应在0-500000"), "可重试",
     "库存数值超界；改回『使用商品来源』或重填合法库存后重提"),
    (("商品规格属性不能为空",), "可重试",
     "商品缺规格属性。编辑里补充规格属性（颜色/尺寸等）后重提；规格本身缺失则弃品"),
    (("创建item失败",), "可重试",
     "平台创建商品被拒且未给具体原因（袋/包装/印刷类常见：属性或图片不合规）。编辑采集箱商品（补规格属性/换图）后重提；重提仍失败则弃品换同款"),
    (("类目",), "撞红线",
     "类目/品牌/合规驳回，大概率撞红线或品牌；剔除该品，勿重复提交（选品红线判定没过）"),
    (("brand", "品牌"), "撞红线",
     "品牌/合规驳回；剔除该品，勿重复提交"),
    (("sorry.com", "image_url", "图像比率超出限制", "图像极其有限"), "可重试",
     "采集时抓到1688防盗链/占位图（图像高度<32或sorry域，非商品问题）。主图：重采刷新即可；collect幂等不刷新图片数据，重采无效（含描述图类）直接换同款另一offer"),
    (("404", "未找到url"), "可重试",
     "1688旧图已删除/迁移；重新采集取新图；仍404则换同款"),
    (("标题", "图片"), "可重试",
     "标题/图片不合规（含违禁词、侵权图）；改标题/图后重提"),
]


def _advice_for(fail_reason):
    """按失败原因文本匹配归因库，返回 (严重度, 处理建议) 或 None。"""
    if not fail_reason:
        return None
    for kws, level, advice in _ADVICE_RULES:
        for kw in kws:
            if kw in fail_reason:
                return level, advice
    return None

# Token 治理已收口 scripts/erp_auth.py（2026-11-30 企业级改造 Phase 1）：
# 优先级 env ERP_QNQUERYSTRING|ERP_TOKEN → ~/.workbuddy/secrets/erp_qnquerystring → 旧
# scripts/erp_token.txt（自动迁移）。本文件保留同名薄包装，行为与原实现一致。
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from erp_auth import (SECRETS_DIR, SECRETS_FILE as TOKEN_FILE,  # noqa: E402,F401
                      LEGACY_TOKEN_FILE, EXP_BUFFER, decode_jwt, token_remaining,
                      token_state, save_token as _save_token,
                      fmt_remaining as _fmt_rem, TokenError, TokenManager,
                      TokenConflictError, probe_token, browser_candidates)  # noqa: E402

_ACTIVE_TOKEN = None  # gate 解析出的有效 token，本次运行内最高优先级（避免 env 过期 token 遮蔽刷新结果）

_BUY_JS = "(function(){return sessionStorage.getItem('qnquerystring')||localStorage.getItem('templateUserToken')||'';})()"


def _load_token_raw(args):
    if _ACTIVE_TOKEN:  # gate 已解析的有效 token，本次运行内优先
        return _ACTIVE_TOKEN
    tok = getattr(args, "token", None) or ""
    if tok:
        return tok.strip()
    from erp_auth import TokenManager
    tm = TokenManager()
    tok, _src = tm._load_raw()
    return tok


def _scan_chrome_storage():
    """best-effort：从本机 Chrome 的 Local/Session Storage 落盘文件扫 erp 的 JWT（无需启动浏览器）。
    2026-11-19 升级：优先用 erp_token_grab.py 的完整 LevelDB 解析器（snappy 解压 + UTF-16LE 解码；
    旧裸 regex 对 Session Storage 的 UTF-16LE 值和 snappy 压缩 .ldb 必然匹配不到——这正是坑 6 的根因），
    解析器不可用时回退旧 regex。若用户关闭了 ERP 标签页，sessionStorage 可能未落盘，返回 None，
    交由 Agent 浏览器自动化兜底。"""
    # 优先：完整解析器（移植自 tiktok-light-listing，同一 ERP 同一 token 机制）
    try:
        import erp_token_grab
        tokens = erp_token_grab.grab_tokens()
        now = time.time()
        alive = []
        for _mtime, tok in tokens:
            payload, exp = decode_jwt(tok)
            if exp and exp > now and payload and (payload.get("iss") == "jwt_auth0" or "userId" in payload):
                alive.append((exp, tok))
        if alive:
            alive.sort(key=lambda x: x[0], reverse=True)
            return alive[0][1]
        return None
    except Exception:
        pass
    # 回退：旧裸 regex（对 Local Storage 的 UTF-8 .log 有效，对 snappy/UTF-16LE 无效）
    base = os.path.expanduser("~/Library/Application Support/Google/Chrome/Default")
    if not os.path.isdir(base):
        return None
    dirs = [os.path.join(base, "Local Storage/leveldb"), os.path.join(base, "Session Storage")]
    pat = re.compile(rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}")
    now = int(time.time())
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for fn in os.listdir(d):
            if not (fn.endswith(".log") or fn.endswith(".ldb")):
                continue
            try:
                data = open(os.path.join(d, fn), "rb").read()
            except Exception:
                continue
            for m in pat.finditer(data):
                tok = m.group(0).decode("ascii")
                payload, exp = decode_jwt(tok)
                if exp and exp > now and payload and (payload.get("iss") == "jwt_auth0" or "userId" in payload):
                    return tok
    return None


_REFRESH_GUIDE = """[erp] token 缺失或已过期，需要刷新。请任选其一：
  ① 自动（推荐）：让 Agent 用浏览器打开 erp.kuaidizs.cn 并执行
       %s
     取出最新 token 后自动写入 %s。
  ② 手动：浏览器登录 erp.kuaidizs.cn → F12 Console 执行上面那段 JS → 复制输出 →
       python3 erp_api_client.py token --set <token>
  （若浏览器显示登录页，请先登录 ERP 账号，再执行上面任一步。）""" % (_BUY_JS, TOKEN_FILE)


def refresh_from_browser():
    """尝试从浏览器获取最新 token：先本机落盘扫描（无需启动浏览器），失败返回 None。
    Agent 侧会用浏览器自动化（workbuddy-browser-use）兜底执行 _BUY_JS 抓取。"""
    return _scan_chrome_storage()


def ensure_token(args):
    """所有 ERP 命令前置：对账 → exp gate → 服务端探活 → 必要时强制刷新。

    exp 未到不等于服务端仍认。703 时 invalidate + force_refresh，绝不拿同一个
    失效 token 重试；账号冲突直接停下。
    """
    global _ACTIVE_TOKEN
    tm = TokenManager(token=(getattr(args, "token", "") or "").strip(),
                      refresh_hook=refresh_from_browser, verbose=True)
    try:
        tok = tm.get()
    except TokenConflictError as e:
        print(f"[erp][token] 已中止：{e}", file=sys.stderr)
        sys.exit(3)
    except TokenError as e:
        print(str(e), file=sys.stderr)
        sys.exit(2)

    verdict, detail = probe_token(tok)
    if verdict == "invalid":
        print(f"[erp][token] 服务端判定 token 失效（{detail}），强制刷新...", file=sys.stderr)
        tm.invalidate()
        try:
            tok = tm.get(force_refresh=True)
        except TokenError as e:
            print(str(e), file=sys.stderr)
            sys.exit(2)
        verdict2, detail2 = probe_token(tok)
        if verdict2 == "invalid":
            print(f"[erp][token] 刷新后服务端仍拒绝（{detail2}）。请重新登录 ERP。", file=sys.stderr)
            sys.exit(2)
    elif verdict == "unknown":
        # 网络/非鉴权类错误不能据此判定 token 失效，放行由真实请求兜底
        print(f"[erp][token] 探活结果未知（{detail}），继续由业务请求校验", file=sys.stderr)
    _ACTIVE_TOKEN = tok
    return tok


def _now_str():
    import datetime
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# T3（2026-11-30）：写接口判定（与 erp_client.make_erp_post 的 WRITE_HINTS 同口径）
_WRITE_HINTS = ("batchPluginCollectItem", "batchPublish", "updateErpItemByNumIid",
                "itemBatchUpDownShelf", "delete", "add", "save")


def _is_write(path):
    return any(h in path for h in _WRITE_HINTS)


def _post(path, body, args, recovery_ok=False):
    """T3：委托统一 ERPClient —— 读写分离重试/结构化错误/脱敏/token 收口（docs/ERROR_HANDLING.md）。

    原返回契约不变：成功返回 data dict；三参调用点（含 recollect_republish/verify_publish）零改动。
    失败语义：
      - AUTH_EXPIRED/AUTH_FAILED（703/鉴权拒绝）→ 打印刷新指引，sys.exit(2)（唯一保留 exit 的类别）；
      - 写请求超时/707：绝不重放。默认打印「先对账勿重跑」并 exit(4)；
        recovery_ok=True 时返回 {"_recovery_required": True, ...}，由 cmd_collect/
        cmd_distribute 显式处置（台账落 RECOVERY_PENDING + 非零退出）；
      - 其余失败 → 结构化错误消息 exit(4)。
    """
    from erp_client import get_default_client, sanitize
    c = get_default_client(min_interval=MIN_INTERVAL)
    write = _is_write(path)
    r = c.request(path, body, read_only=not write)
    if r.success:
        return r.data or {}
    if r.error_type in ("AUTH_EXPIRED", "AUTH_FAILED"):
        print(_REFRESH_GUIDE)
        sys.exit(2)
    if write and r.recovery_required:
        hint = (f"[erp][写恢复] {path} 请求发出后状态未知（{r.error_type}），服务端可能已接受——"
                "不要直接重跑！先查 logs/items 对账确认实际状态（docs/ERROR_HANDLING.md）")
        if recovery_ok:
            print(hint)
            return {"_recovery_required": True, "_error_type": r.error_type,
                    "_error_message": sanitize(r.error_message, 200)}
        sys.exit(hint)
    sys.exit(f"[erp] 接口错误 {path}: type={r.error_type} code={r.error_code} "
             f"msg={sanitize(r.error_message, 200)}")


def _write_out(args, name, rows, default_dir="erp_data"):
    out_dir = getattr(args, "out", None) or default_dir
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, name + ".csv")
    json_path = os.path.join(out_dir, name + ".json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=1)
    if rows:
        cols = []
        for r in rows:
            for k in r.keys():
                if k not in cols:
                    cols.append(k)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in cols})
    return csv_path, json_path


def _load_category_map(path, ids):
    """加载 distribute 的类目映射，缺失即 fail-closed（2026-12-03 事故修复）。

    ERP 前端「一键批量铺货」会先弹「确认商品类目」，为每个店铺选择类目后才允许提交；
    batchPublish 的 distribItemVos[].categoryIds/categoryNames 必须是该选择结果。
    旧实现写死空数组，Shopee 侧自动归类，实测导致 Wrong Product Category 降权。

    JSON 格式（每个货源ID必填，或用 "*" 给全批默认值）：
      {"945072330682": {"categoryIds": "1,2,3", "categoryNames": "手机配件,手机壳,保护套"},
       "947245899330": {"categoryIds": ["4","5","6"], "categoryNames": ["配饰","发饰","发夹"]}}
    """
    if not path:
        sys.exit("[erp] distribute 拒绝提交：缺少 --category-map。空 categoryIds 会让 Shopee 自动归类，"
                 "已实测触发 Wrong Product Category 搜索降权；必须在 ERP 铺货弹窗选定类目后把映射写成 JSON 传入")
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as e:
        sys.exit(f"[erp] --category-map 读取失败: {e}")
    if not isinstance(raw, dict):
        sys.exit("[erp] --category-map 必须是 JSON 对象（货源ID -> {categoryIds, categoryNames}）")

    def _norm(v):
        if isinstance(v, (list, tuple)):
            v = ",".join(str(x) for x in v if str(x).strip())
        return str(v or "").strip()

    mapping, invalid = {}, []
    for sid in ids:
        e = raw.get(sid, raw.get("*")) or {}
        if not isinstance(e, dict):
            invalid.append(sid)
            continue
        cids, cnames = _norm(e.get("categoryIds")), _norm(e.get("categoryNames"))
        if not cids or not cnames:
            invalid.append(sid)
            continue
        mapping[sid] = {"categoryIds": cids, "categoryNames": cnames}
    if invalid:
        sys.exit("[erp] distribute 拒绝提交：以下货源ID无有效类目映射（categoryIds/categoryNames 均需非空）: "
                 + ",".join(invalid)
                 + "。去 ERP 铺货弹窗「确认商品类目」逐店选到叶子类目，或从 categoryTree 取 ID 后写入映射文件")
    return mapping


def cmd_distribute(args):
    """Step5 铺货提交（写操作）：把采集箱商品铺货到 Shopee 轻出海店铺。

    接口 POST /item/distribute/batchPublish；success 仅表示请求接受，是否建任务须查 logs。
    流程：items 拿 numIid → shops 确认有效店铺 → 构造 distribItemVos 分批(每批4个)提交。
    2026-12-03 起强制 --category-map：禁止空类目提交（Wrong Product Category 降权事故）。
    """
    ids = [i.strip() for i in (args.ids or "").split(",") if i.strip()]
    if not ids:
        sys.exit("[erp] distribute 需要 --ids（货源ID清单，逗号分隔）")
    category_map = _load_category_map(getattr(args, "category_map", ""), ids)
    # 1) 采集箱查 numIid（ERP 内部ID）
    d = _post("/item/center/queryErpItemListPage", {"pageNo": 1, "pageSize": 100, "platNumIidList": ids}, args)
    lst = d.get("list") or []
    num_map = {}  # 货源ID -> numIid
    for it in lst:
        pid = it.get("platNumIid") or it.get("erpCode") or ""
        if pid:
            num_map[str(pid)] = it.get("numIid", "")
    missing = [i for i in ids if i not in num_map]
    if missing:
        sys.exit(f"[erp] 以下货源ID不在采集箱（先跑 collect）：{','.join(missing)}")
    # 2) 店铺预查：浏览器弹窗只显示「轻出海商户店」(shopType=SHOPEE_MERCHANT)，
    #    默认目标必须是商户店；普通站点授权店(无shopType)不参与轻出海铺货
    sd = _post("/index/platformShop/getPlatformShops", {"pageNo": 1, "pageSize": 100, "platform": "shopees"}, args)
    shops = []
    for s in sd.get("list") or []:
        ok = (s.get("status") == 1) and (s.get("tokenStatus") == 1) and (s.get("enableStatus") == 1)
        if ok:
            shops.append({
                "sellerId": s.get("sellerId", ""),
                "sellerNick": s.get("sellerNick", "") or s.get("sellerAbbreviation", "") or "",
                "shopType": s.get("shopType", ""),
            })
    merchants = [s for s in shops if s["shopType"] == "SHOPEE_MERCHANT"]
    if not merchants:
        sys.exit("[erp] 无有效轻出海商户店（shopType=SHOPEE_MERCHANT）。普通站点授权店不能轻出海铺货，先在 ERP 检查商户店授权")
    target = None
    if args.shop:
        for s in shops:
            if str(s["sellerId"]) == str(args.shop):
                target = s
                break
        if not target:
            sys.exit(f"[erp] 指定店铺 {args.shop} 不在有效授权列表")
        if target["shopType"] != "SHOPEE_MERCHANT":
            print(f"[erp][警告] 指定店铺 {target['sellerNick']} 不是轻出海商户店(shopType={target['shopType']})，可能铺货失败")
    else:
        target = merchants[0]
    print(f"[erp] 目标店铺: {target['sellerNick']} (sellerId={target['sellerId']}, 轻出海商户店)")
    # 3) 分批提交（每批4个，与前端一致）
    # 2026-11-30 Phase 3/5：SQLite 台账留痕 + 重复提交拦截（task_store 故障不阻塞主链路）
    store = None
    try:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "database"))
        from task_store import TaskStore
        store = TaskStore()
    except Exception as e:
        print(f"[erp][警告] 任务台账不可用（不影响提交）：{e}", file=sys.stderr)
    force = getattr(args, "force", False)
    task_ids, blocked = {}, []
    if store:
        for i in ids:
            try:
                r = store.create_task(i, shop_id=str(target["sellerId"]), site_id="",
                                      item_id=str(num_map[i]))
                tid = r["task_id"]
                if r.get("existing"):
                    cur = store.get_task(tid)
                    if cur["status"] != "FAILED" and not force:
                        blocked.append((i, tid, cur["status"]))
                        continue
                    store.bump_retry(tid)  # FAILED 重提 / --force：原地重开并留痕
                    store.log_event(tid, "reopened_for_resubmit",
                                    {"from": cur["status"], "force": bool(force)})
                    with store.conn:  # 终态回跳仅限人工重提通道（FAILED→SUBMITTING）
                        store.conn.execute(
                            "UPDATE listing_tasks SET status='SUBMITTING', updated_at=? "
                            "WHERE task_id=?", (_now_str(), tid))
                else:
                    store.transition(tid, "SUBMITTING", reason="distribute 提交前建单")
                task_ids[i] = tid
            except Exception as e:
                print(f"[erp][警告] 台账记录失败 {i}: {e}", file=sys.stderr)
        if blocked:
            for i, tid, stt in blocked:
                print(f"[erp][台账拦截] 货源 {i} 已有任务 {tid} 状态={stt}，跳过提交（确认重发加 --force）")
            ids = [i for i in ids if i not in {b[0] for b in blocked}]
            if not ids:
                sys.exit("[erp] 全部货源被台账拦截（已有非失败任务）。确认重发加 --force")
    vos = [{"itemId": str(num_map[i]), "sourcePlatform": "kdzs_erp", "targetPlatform": "shopees",
            "sourceSellerId": "", "targetSellerId": str(target["sellerId"]),
            "targetSellerNick": target["sellerNick"],
            "categoryIds": category_map[i]["categoryIds"],
            "categoryNames": category_map[i]["categoryNames"]}
           for i in ids]
    batch_rows = []
    total = len(vos)
    for x in range(0, total, 4):
        chunk = vos[x:x + 4]
        body = {"distribItemVos": chunk, "distributionTotalNum": total}
        d2 = _post("/item/distribute/batchPublish", body, args, recovery_ok=True)
        if d2.get("_recovery_required"):
            # T3：写状态未知——本批任务落 RECOVERY_PENDING（占用拦截生效，防盲目重提），
            # 先查 logs 对账是否已建新 taskId，禁止直接重跑 distribute
            for i in ids[x:x + 4]:
                tid = task_ids.get(i)
                if tid and store:
                    try:
                        store.transition(tid, "RECOVERY_PENDING",
                                         reason=f"batchPublish {d2.get('_error_type')}，待对账")
                    except Exception as e:
                        print(f"[erp][警告] RECOVERY_PENDING 落账失败 {i}: {e}", file=sys.stderr)
            print("[erp][distribute写恢复] 先跑 logs --ids 对账（有新 taskId 即已受理，勿重跑）；"
                  "确认未受理后由人工 --force 重开（docs/ERROR_HANDLING.md）")
            sys.exit(4)
        batch_rows.append({"批次": x // 4 + 1, "提交数": len(chunk), "请求接受": d2.get("success", True)})
        if store:
            for i in ids[x:x + 4]:
                tid = task_ids.get(i)
                if tid:
                    try:
                        store.transition(tid, "SUBMITTED", reason="batchPublish 请求已接受")
                    except Exception as e:
                        print(f"[erp][警告] 台账状态更新失败 {i}: {e}", file=sys.stderr)
    csv_path, json_path = _write_out(args, "distribute_result", batch_rows)
    print(f"[erp] 铺货请求已接受: {total} 个商品 → {target['sellerNick']}（不等于已创建新任务）")
    print(f"  明细: CSV {csv_path} / JSON {json_path}")
    if task_ids:
        print(f"  台账: 已建/更新任务 {len(task_ids)} 条（~/.workbuddy/secrets/shopee_listing.sqlite，database/task_store.py events --task-id T 可追溯）")
    print(f"  [提示] 先查 logs 是否出现新 taskId/platformItemId，再用 verify_publish 做逐站验收")


def cmd_token(args):
    if args.action == "set":
        tok = args.token or ""
        if not tok:
            sys.exit("用法: erp_api_client.py token --set <token>")
        _save_token(tok)
        st, rem = token_state(tok)
        print(f"[erp] token 已保存: {TOKEN_FILE} (权限 600)")
        print(f"[erp] 状态={st} 剩余={_fmt_rem(rem)}")
    elif args.action == "check":
        tok = _load_token_raw(args)
        st, rem = token_state(tok)
        print(f"[erp] 当前 token 状态={st} 剩余={_fmt_rem(rem)}")
        if st in ("missing", "expired"):
            print(_REFRESH_GUIDE)
            sys.exit(2)
        d = _post("/index/platformShop/getPlatformShops", {"pageNo": 1, "pageSize": 5}, args)
        print(f"[erp] token 有效，店铺接口响应: total={d.get('total')} rows={len(d.get('list') or [])}")
    elif args.action == "decode":
        tok = _load_token_raw(args)
        payload, exp = decode_jwt(tok)
        if not payload:
            sys.exit("[erp] 无 token 或不是合法 JWT")
        print(json.dumps(payload, ensure_ascii=False, indent=1))
        exp_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exp)) if exp else "?"
        print(f"[erp] exp={exp} ({exp_str} UTC+8) 剩余={_fmt_rem(token_remaining(tok))}")
    elif args.action == "status":
        tm = TokenManager()
        tok, src = tm._load_raw()  # 只查看，不触发自动对账/写盘
        payload, exp = decode_jwt(tok)
        st, rem = token_state(tok)
        exp_str = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exp)) if exp else "?"
        print("[erp] token status")
        print(f"  source        : {src}")
        print(f"  state         : {st} ({_fmt_rem(rem)})")
        print(f"  userId        : {(payload or {}).get('userId', '?')}")
        print(f"  exp           : {exp_str} UTC+8")
        browser = browser_candidates()
        print(f"  browser       : {len(browser)} 个有效 token")
        if browser:
            _bexp, btok, bpayload = browser[0]
            print(f"  browser userId: {bpayload.get('userId', '?')}")
            print(f"  与本地一致    : {'是' if btok == tok else '否（浏览器已更新）'}")
        verdict, detail = probe_token(tok)
        print(f"  服务端探活    : {verdict} ({detail})")
    elif args.action == "sync":
        tm = TokenManager(refresh_hook=refresh_from_browser)
        try:
            tok, note = tm.reconcile_browser(force=True)
        except TokenConflictError as e:
            if not getattr(args, "force", False):
                print(f"[erp] {e}\n确认切换账号请加 --force", file=sys.stderr)
                sys.exit(3)
            browser = browser_candidates()
            if not browser:
                sys.exit("[erp] 浏览器无有效 token，无法强制同步")
            tok = browser[0][1]
            _save_token(tok)
            note = "forced-switch"
        st, rem = token_state(tok)
        print(f"[erp] token sync: {note}")
        print(f"[erp] 状态={st} 剩余={_fmt_rem(rem)}")
        if st in ("missing", "expired"):
            print(_REFRESH_GUIDE)
            sys.exit(2)
    else:
        print("用法: token set --token <token> | check | decode | status | sync [--force]")


def _pick(row, *keys):
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return ""


def cmd_items(args):
    body = {"pageNo": args.page, "pageSize": args.size}
    if args.unclaimed:
        body["claimPlatformList"] = [""]
    if args.ids:
        body["platNumIidList"] = [i.strip() for i in args.ids.split(",") if i.strip()]
    d = _post("/item/center/queryErpItemListPage", body, args)
    lst = d.get("list") or []
    rows = []
    for it in lst:
        src_links = it.get("itemSourceLinks") or []
        rows.append({
            "货源ID": _pick(it, "platNumIid", "erpCode"),
            "ERP内部ID": it.get("numIid", ""),
            "标题": it.get("title", ""),
            "最低价": it.get("priceLow", ""),
            "最高价": it.get("priceTop", ""),
            "来源": it.get("sourceName", ""),
            "认领平台": ",".join(it.get("claimPlatformList") or []),
            "已认领": it.get("claimStatus", ""),
            "采集时间": it.get("gmtCreated", ""),
            "1688链接": (src_links[0].get("sourceLink", "") if src_links else ""),
            "图片": it.get("picUrl", ""),
        })
    csv_path, json_path = _write_out(args, "shared_goods", rows)
    print(f"[erp] 采集箱: total={d.get('total')} 本页={len(rows)}")
    print(f"  CSV : {csv_path}\n  JSON: {json_path}")


def _img_url(x):
    """图片字段既可能是 {"url": ...} 也可能是裸字符串，统一取值。"""
    if isinstance(x, dict):
        return str(x.get("url") or "")
    return str(x or "")


def _load_img_baseline(path):
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f) or {}
    except Exception:
        return {}


def _scan_collection(args):
    """拉采集箱条目（返回 [ {货源ID, numIid, 标题} ]），支持 --ids 或全量翻页。"""
    out = []
    ids = [i.strip() for i in (args.ids or "").split(",") if i.strip()]
    if ids:
        d = _post("/item/center/queryErpItemListPage",
                  {"pageNo": 1, "pageSize": 100, "platNumIidList": ids}, args, retries=3)
        for it in d.get("list") or []:
            out.append({"sid": str(_pick(it, "platNumIid", "erpCode")),
                        "numIid": it.get("numIid", ""),
                        "title": it.get("title", "")})
        return out
    page = 1
    total = None
    while True:
        d = _post("/item/center/queryErpItemListPage", {"pageNo": page, "pageSize": 100},
                  args, retries=3)
        lst = d.get("list") or []
        if not lst:
            break
        for it in lst:
            out.append({"sid": str(_pick(it, "platNumIid", "erpCode")),
                        "numIid": it.get("numIid", ""),
                        "title": it.get("title", "")})
        total = d.get("total") or total
        # total 字段实测不可靠（同一分页可能返回 0 / 偏大 / 偏小，见 off-shelf.md 5.1），
        # 依赖它会提前 break 导致采集数据不全。只用本页条数判断是否到底。
        if len(lst) < 100:
            break
        page += 1
        if page > 200:  # 防死循环
            print(f"[erp] 警告: 分页超过 200 页，可能存在重复返回，已停止（total={total}）")
            break
    return out


def cmd_imgcheck(args):
    """图集完整性巡检（只读）：发现"静默少图"、首图漂移、描述图为空、白底图缺失。

    两种模式：
      --snapshot  记录当前 itemImgs 张数 + 首图 URL 作为基线（采集完成后立刻跑）
      默认（无 --snapshot）  与基线比对 + 绝对阈值检查

    为什么必须自建基线：picUrl 与 itemImgs[0] 在 231/231 条上恒等，
    拿 picUrl 当"源首图"永远比不出差异；而第三方"整图过滤"命中后是静默丢图，
    无提示、无序号区分，只能靠采集前后快照对比发现。
    """
    items = _scan_collection(args)
    if not items:
        sys.exit("[erp] 采集箱无条目（检查 --ids 或登录态）")
    if args.limit and len(items) > args.limit:
        items = items[:args.limit]

    baseline_path = args.baseline or os.path.join(
        getattr(args, "out", None) or "erp_data", "img_baseline.json")
    baseline = _load_img_baseline(baseline_path)
    snapshot = {} if args.snapshot else baseline

    rows = []
    print(f"[erp] imgcheck: {len(items)} 个商品，{'写基线' if args.snapshot else '比对基线'}"
          f"（基线文件 {baseline_path}）")
    for idx, it in enumerate(items, 1):
        if idx % 20 == 0:
            print(f"  ... {idx}/{len(items)}")
        dto = {}
        if it["numIid"] not in ("", None):
            if idx > 1:
                time.sleep(args.interval)  # queryDetailByNumIid 限流比列表接口严，逐条留间隔
            try:
                dto = _post("/item/center/queryDetailByNumIid", {"numIid": it["numIid"]},
                            args, retries=3) or {}
            except SystemExit as e:
                dto = {"__err": str(e)}
                print(f"  [中止] {it['sid']} 详情拉取失败：{e}")

        imgs = [_img_url(x) for x in (dto.get("itemImgs") or [])]
        descs = [_img_url(x) for x in (dto.get("descImageList") or [])]
        bgs = [_img_url(x) for x in (dto.get("whiteBgImageList") or [])]
        n_img, n_desc, n_bg = len(imgs), len(descs), len(bgs)
        first = imgs[0] if imgs else ""

        base = snapshot.get(it["sid"]) or {}
        base_n = base.get("n_img")
        base_first = base.get("first") or ""

        notes, verdict = [], "OK"
        if dto.get("__err"):
            verdict = "ERROR"
            notes.append(f"详情拉取失败: {dto['__err'][:80]}")
        else:
            if n_img == 0:
                verdict = "FAIL"
                notes.append("图集为空（无法铺货）")
            elif n_img < 3:
                verdict = "FAIL"
                notes.append(f"图集仅 {n_img} 张，低于平台下限 3 张")
            if n_desc == 0:
                verdict = "FAIL"
                notes.append("描述图为空（发布必报『商品详情图片不能为空』）")
            if n_img and base_n is not None and n_img < int(base_n):
                if verdict == "OK":
                    verdict = "FAIL"
                notes.append(f"少图 {int(base_n) - n_img} 张（基线 {base_n} → 现 {n_img}），疑似整图过滤")
            if first and base_first and first != base_first:
                if verdict == "OK":
                    verdict = "SUSPECT"
                notes.append("首图与基线不一致（被替换或被过滤后顺位顶上）")
            if n_img < 5 and verdict == "OK":
                verdict = "WARN"
                notes.append(f"图集仅 {n_img} 张，不足 5 张（源图少或已被过滤，需人工核）")
            if base_n is None:
                if verdict == "OK":
                    verdict = "NO_BASELINE"
                notes.append("无基线，无法判断是否静默少图；先跑 --snapshot 再采集对比")

        snapshot[it["sid"]] = {
            "n_img": n_img, "n_desc": n_desc, "n_bg": n_bg, "first": first,
            "title": it["title"][:40],
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        rows.append({
            "货源ID": it["sid"],
            "ERP内部ID": it["numIid"],
            "标题": it["title"][:40],
            "图集张数": n_img,
            "基线张数": base_n if base_n is not None else "",
            "描述图张数": n_desc,
            "白底图张数": n_bg,
            "首图": first,
            "首图变化": "是" if (first and base_first and first != base_first) else "",
            "结论": verdict,
            "明细": "；".join(notes),
        })

    if args.snapshot:
        os.makedirs(os.path.dirname(baseline_path) or ".", exist_ok=True)
        with open(baseline_path, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=1)
        n0 = sum(1 for r in rows if r["图集张数"] < 5)
        print(f"[erp] 基线已写 {baseline_path}：{len(rows)} 条；图集<5张 {n0} 个")
        csv_path, json_path = _write_out(args, "imgcheck_snapshot", rows)
        print(f"  CSV : {csv_path}\n  JSON: {json_path}")
        return

    csv_path, json_path = _write_out(args, "imgcheck_report", rows)
    cnt = {}
    for r in rows:
        cnt[r["结论"]] = cnt.get(r["结论"], 0) + 1
    n_bg0 = sum(1 for r in rows if r["白底图张数"] == 0)
    print("\n[erp] 结论分布: " + "，".join(f"{k}={v}" for k, v in sorted(cnt.items())))
    print(f"[erp] 白底图缺失: {n_bg0}/{len(rows)}（该字段从未被填充则为全量缺失，不算告警）")
    bad = [r for r in rows if r["结论"] in ("FAIL", "SUSPECT")]
    if bad:
        print(f"[erp] 需处理 {len(bad)} 个：")
        for r in bad[:20]:
            print(f"  - {r['货源ID']} [{r['结论']}] {r['明细']}")
        if len(bad) > 20:
            print(f"  ... 其余 {len(bad) - 20} 个见报告")
    print(f"  CSV : {csv_path}\n  JSON: {json_path}")
    if cnt.get("FAIL"):
        sys.exit(1)


def _fetch_log_window(start, end, args, ids):
    """拉一个时间窗口内的全部发布记录（自动翻页）。窗口≤31天（接口限制）。"""
    body = {
        "pageNo": 1,
        "pageSize": 100,
        "startTime": start,
        "endTime": end,
        "fromPlatformList": ["1688"],
        "toPlatformList": ["shopees"],
    }
    if args.status:
        body["status"] = args.status
    if ids:
        body["fromItemIdList"] = ids  # 货源ID(源商品)筛选；toItemIdList 是 Shopee 侧产品ID，勿用
    rows = []
    total = 0
    page = 1
    while True:
        body["pageNo"] = page
        d = _post("/item/distribute/queryLogs", body, args)
        lst = d.get("list") or []
        total = d.get("total", 0)
        for it in lst:
            ext = it.get("extInfo") or {}
            reason = it.get("errorMessage", "") or ""
            # 站点级失败原因合并（errorMessage 为空时从 sitePublishStatusList 提取）
            if not reason:
                site_parts = []
                for sp in (ext.get("sitePublishStatusList") or []):
                    fr = sp.get("failReason") or ""
                    if fr and fr not in site_parts:
                        site_parts.append(fr)
                if site_parts:
                    reason = " | ".join(site_parts)
            rows.append({
                "货源ID": _pick(it, "itemId") or ext.get("ITEM_SOURCE_NUM_IID", ""),
                "状态": it.get("status", ""),
                "标题": _pick(it, "title", "fromTitle"),
                "发布时间": it.get("createTime", ""),
                "店铺": it.get("shopName", ""),
                "平台": it.get("platform", ""),
                "失败原因": reason,
                "任务ID": it.get("taskId", ""),
            })
        if page * 100 >= total or not lst:
            break
        page += 1
        if page > 50:  # 防御：单窗口最多 50 页
            break
    return rows, total


def cmd_logs(args):
    months = max(1, getattr(args, "months", 1))
    ids = [i.strip() for i in (args.ids or "").split(",") if i.strip()]
    all_rows = []
    grand_total = 0
    # 接口限制：查询时间间隔不能大于一个月 → 按月窗口循环，窗口间留 1 秒间隔
    for m in range(months):
        end_ts = time.time() - m * 30 * 86400
        start_ts = end_ts - 30 * 86400
        start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start_ts))
        end = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end_ts))
        rows, total = _fetch_log_window(start, end, args, ids)
        all_rows.extend(rows)
        grand_total += total
    # 跨窗口去重（同一任务ID/货源ID+发布时间只留一次）
    seen = set()
    dedup = []
    for r in all_rows:
        key = (r["货源ID"], r["任务ID"], r["发布时间"])
        if key in seen:
            continue
        seen.add(key)
        dedup.append(r)
    csv_path, json_path = _write_out(args, "publish_logs", dedup)
    # 统计口径（与 SKILL 一致：中间态不计成功）
    cnt = {}
    for r in dedup:
        cnt[r["状态"]] = cnt.get(r["状态"], 0) + 1
    print(f"[erp] 发布记录: 近{months}个月 窗口合计={grand_total} 去重后={len(dedup)}")
    print(f"  状态分布: {json.dumps(cnt, ensure_ascii=False)}")
    # --advice：失败记录自动对照归因库（selection-rules.md 第五节）
    if getattr(args, "advice", False):
        fails = [r for r in dedup if r["状态"] == "fail"]
        stat = {}
        for r in fails:
            reason = r["失败原因"] or ""
            if not reason.strip():
                r["严重度"], r["处理建议"] = "未知", "接口未返回原因文本：检查该记录站点级 failReason（sitePublishStatusList）或 ERP 页面详情；多为商品资料问题，对照 selection-rules 第五节人工归因"
            else:
                hit = _advice_for(reason)
                if hit:
                    r["严重度"], r["处理建议"] = hit
                else:
                    r["严重度"], r["处理建议"] = "未收录", "未收录原因：抄录原文，对照 selection-rules 第五节人工归因；无法归因的按『整品失败弃品 / 单站点忽略 / 可重试』三选一处理"
            stat[r["严重度"]] = stat.get(r["严重度"], 0) + 1
        if fails:
            csv_path, json_path = _write_out(args, "publish_logs", dedup)  # 重写 CSV 带建议列
            print(f"  失败归因: 共 {len(fails)} 条失败 → {json.dumps(stat, ensure_ascii=False)}")
            print(f"  建议已写入 CSV/JSON（列：严重度/处理建议），CSV : {csv_path}")
        else:
            print("  失败归因: 无失败记录")
    print(f"  CSV : {csv_path}\n  JSON: {json_path}")


def cmd_collect(args):
    """Step3 链接采集提交（写操作）：把 offerId 清单采集进 ERP 采集箱。

    接口 POST /item/center/batchPluginCollectItem，body {"itemIdList":[offerId...]}。
    实测行为：已在采集箱的 ID 幂等算成功；无效 ID 计 fail；单批上限 500（页面同口径）。
    """
    ids = []
    if args.ids:
        ids += [i.strip() for i in args.ids.split(",") if i.strip()]
    if args.ids_file:
        with open(args.ids_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                # 兼容纯 ID 行 / CSV 首列 / 1688 链接三种形式
                m = line.split(",")[0].strip()
                if "detail.1688.com/offer/" in line:
                    m = line.split("detail.1688.com/offer/")[1].split(".")[0].split("/")[0].strip()
                ids.append(m)
    if not ids:
        sys.exit("[erp] collect 需要 --ids 或 --ids-file（offerId 清单）")
    ids = list(dict.fromkeys(ids))  # 去重保序
    # 分批（页面口径单次最多 500）
    batch_rows = []
    total_success = total_fail = total_skip = 0
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        d = _post("/item/center/batchPluginCollectItem", {"itemIdList": chunk}, args,
                  recovery_ok=True)
        if d.get("_recovery_required"):
            # T3：写超时/707 不自动重放——collect 幂等（已在箱算成功），对账后缺再补采
            print(f"[erp][collect写恢复] 本批 {len(chunk)} 个状态未知：先跑 items 对账采集箱，"
                  "已出现的货源ID视为成功，仅对缺失ID人工补采（docs/ERROR_HANDLING.md）")
            sys.exit(4)
        total_success += d.get("collectSuccessNum", 0)
        total_fail += d.get("collectFailNum", 0)
        total_skip += d.get("collectSkipNum", 0)
        batch_rows.append({
            "批次": i // 500 + 1,
            "提交数": len(chunk),
            "成功": d.get("collectSuccessNum", 0),
            "失败": d.get("collectFailNum", 0),
            "跳过": d.get("collectSkipNum", 0),
            "跳过原因": json.dumps(d.get("skipReasonCountMap") or {}, ensure_ascii=False),
        })
    csv_path, json_path = _write_out(args, "collect_result", batch_rows)
    print(f"[erp] 采集提交: 清单 {len(ids)} 个offerId，成功 {total_success}、失败 {total_fail}、跳过 {total_skip}")
    print(f"  明细: CSV {csv_path} / JSON {json_path}")
    if total_fail:
        print(f"  [提示] {total_fail} 个采集失败（多为无效/已下架 offerId），可对失败项在浏览器核对")
    return total_fail


def cmd_shops(args):
    body = {"pageNo": 1, "pageSize": 100}
    if getattr(args, "platform", ""):
        body["platform"] = args.platform
    d = _post("/index/platformShop/getPlatformShops", body, args)
    lst = d.get("list") or []
    rows = []
    for s in lst:
        ext = s.get("extendInfo") or {}
        ok = (s.get("status") == 1) and (s.get("tokenStatus") == 1) and (s.get("enableStatus") == 1)
        shop_type = s.get("shopType", "")
        rows.append({
            "店铺名": s.get("sellerNick", "") or s.get("sellerAbbreviation", "") or "",
            "平台": s.get("platform", ""),
            "卖家ID": s.get("sellerId", ""),
            "店铺类型": "轻出海商户" if shop_type == "SHOPEE_MERCHANT" else ("站点店" if not shop_type else shop_type),
            "站点": ext.get("region", ""),
            "授权状态": "有效" if ok else "异常",
            "授权过期": s.get("tokenExpireTime", ""),
            "启用": s.get("enableStatus", ""),
        })
    csv_path, json_path = _write_out(args, "shops", rows)
    valid = [r for r in rows if r["授权状态"] == "有效"]
    merchants = [r for r in valid if r["店铺类型"] == "轻出海商户"]
    print(f"[erp] 店铺: total={d.get('total')} 返回={len(rows)} 有效授权={len(valid)} 轻出海商户={len(merchants)}")
    if merchants:
        first = merchants[0]
        print(f"[erp] 预查(Step5): 默认将勾选首个轻出海商户店 -> {first['店铺名']}")
        print(f"[erp] 预查: 轻出海商户店 {len(merchants)} 家；站点授权店不参与轻出海铺货")
    else:
        print("[erp] 预查(Step5): 无有效轻出海商户店！铺货会失败，先在 ERP 检查店铺授权")
    print(f"  CSV : {csv_path}\n  JSON: {json_path}")


def cmd_sites(args):
    """逐站点发布状态监控（Step6 真监控）：从 queryLogs 的 sitePublishStatusList /
    extInfo.CROSS_MULTINATIONAL_DISTRIBUTION_RESULT 提取每个站点的成功/失败与原因。

    ⚠️ 关键认知：ERP 顶层 status=success 仅表示『刊登任务提交成功』，不代表各站点平台审核通过；
       逐站点失败只藏在 sitePublishStatusList 里（BR/MX/PH/VN 等站点独立二审）。只看 logs 顶层
       status 会漏掉全部站点级失败。本命令即『轻出海站点发布状态接口』的查询封装。"""
    months = max(1, getattr(args, "months", 1))
    ids = [i.strip() for i in (args.ids or "").split(",") if i.strip()]
    all_recs = []
    seen = set()
    for m in range(months):
        end_ts = time.time() - m * 30 * 86400
        start_ts = end_ts - 30 * 86400
        start = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(start_ts))
        end = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end_ts))
        body = {"pageNo": 1, "pageSize": 100, "startTime": start, "endTime": end,
                "fromPlatformList": ["1688"], "toPlatformList": ["shopees"]}
        if args.status:
            body["status"] = args.status
        if ids:
            body["fromItemIdList"] = ids  # 货源ID(源商品)筛选
        page = 1
        while True:
            body["pageNo"] = page
            d = _post("/item/distribute/queryLogs", body, args)
            lst = d.get("list") or []
            total = d.get("total", 0)
            for it in lst:
                key = (it.get("taskId"), it.get("createTime"))
                if key in seen:
                    continue
                seen.add(key)
                all_recs.append(it)
            if page * 100 >= total or not lst:
                break
            page += 1
            if page > 50:
                break
    site_rows = []
    item_summary = []
    reason_counter = {}
    for it in all_recs:
        ext = it.get("extInfo") or {}
        src = str(ext.get("ITEM_SOURCE_NUM_IID") or it.get("itemId") or "")
        title = _pick(it, "title", "fromTitle")
        sps = it.get("sitePublishStatusList") or []
        if not sps:  # 备用：解析 CROSS_MULTINATIONAL_DISTRIBUTION_RESULT
            raw = ext.get("CROSS_MULTINATIONAL_DISTRIBUTION_RESULT") or ""
            try:
                sps = json.loads(raw)
            except Exception:
                sps = []
        norm = []
        for s in sps:
            site = str(s.get("siteName") or s.get("site") or s.get("region") or "")
            st = str(s.get("status") or "")
            fr = s.get("failReason") or s.get("error") or ""
            norm.append((site, st, fr))
        failed = [n for n in norm if n[1].upper() != "SUCCESS"]
        for site, st, fr in norm:
            site_rows.append({"货源ID": src, "标题": title, "站点": site, "状态": st, "失败原因": fr})
        for _, _, fr in failed:
            if "规格选项名称重复" in fr:
                reason_counter["规格选项名称重复(多规格品)"] = reason_counter.get("规格选项名称重复(多规格品)", 0) + 1
            elif "translate" in fr.lower() or "翻译" in fr:
                reason_counter["标题翻译失败(瞬时,多现于VN)"] = reason_counter.get("标题翻译失败(瞬时,多现于VN)", 0) + 1
            else:
                reason_counter[fr[:30]] = reason_counter.get(fr[:30], 0) + 1
        item_summary.append({
            "货源ID": src, "标题": title, "整品态": it.get("status"),
            "逐站总结": "全部成功" if not failed else f"{len(failed)}站失败",
            "失败站点": ",".join(n[0] for n in failed),
            "失败原因": "; ".join(sorted(set(n[2] for n in failed))),
        })
    csv1, json1 = _write_out(args, "sites_status", site_rows)
    csv2, json2 = _write_out(args, "sites_summary", item_summary)
    print(f"[erp] 逐站点监控: 商品 {len(item_summary)} 款")
    n_fail_item = sum(1 for r in item_summary if r["逐站总结"] != "全部成功")
    print(f"  有失败站点的商品: {n_fail_item} 款；失败站点合计: {sum(reason_counter.values())}")
    print(f"  失败原因归类: {json.dumps(reason_counter, ensure_ascii=False)}")
    print(f"  明细: 站点级 CSV {csv1} / JSON {json1}")
    print(f"  汇总: 商品级 CSV {csv2} / JSON {json2}")


def main():
    p = argparse.ArgumentParser(description="快递助手ERP 只读接口客户端")
    sub = p.add_subparsers(dest="cmd", required=True)

    pt = sub.add_parser("token", help="token 管理（set/check/decode/status/sync）")
    pt.add_argument("action", choices=["set", "check", "decode", "status", "sync"])
    pt.add_argument("--token", default="")
    pt.add_argument("--force", action="store_true", help="sync 时确认切换 ERP 账号")

    pi = sub.add_parser("items", help="公共采集箱列表")
    pi.add_argument("--page", type=int, default=1)
    pi.add_argument("--size", type=int, default=100)
    pi.add_argument("--unclaimed", action="store_true", help="只看未认领(claimPlatformList=[''])")
    pi.add_argument("--ids", default="", help="按货源ID筛选，逗号分隔")
    pi.add_argument("--out", default="")

    pl = sub.add_parser("logs", help="Shopee轻出海发布记录")
    pl.add_argument("--months", type=int, default=1, help="按月循环拉取 N 个月历史（接口单窗限31天），去重比对建议 3-6")
    pl.add_argument("--status", default="", choices=["", "success", "fail", "processing", "examine"])
    pl.add_argument("--ids", default="", help="按货源ID筛选，逗号分隔")
    pl.add_argument("--advice", action="store_true", help="失败记录自动对照归因库，附加严重度/处理建议（selection-rules 第五节）")
    pl.add_argument("--out", default="")

    ps = sub.add_parser("shops", help="店铺列表 + Step5 铺货前预查")
    ps.add_argument("--platform", default="", help="按平台过滤（轻出海=shopees，默认全部）")
    ps.add_argument("--out", default="")

    pc = sub.add_parser("collect", help="Step3 链接采集提交（写操作）")
    pc.add_argument("--ids", default="", help="offerId 清单，逗号分隔")
    pc.add_argument("--ids-file", default="", help="offerId 清单文件（每行一个；支持纯ID/CSV首列/1688链接）")
    pc.add_argument("--out", default="")

    pd = sub.add_parser("distribute", help="Step5 铺货提交（写操作，接口直连）")
    pd.add_argument("--ids", default="", help="货源ID（platNumIid）清单，逗号分隔")
    pd.add_argument("--shop", default="", help="目标店铺 sellerId（默认取首个有效授权店铺）")
    pd.add_argument("--category-map", default="",
                    help="必填：货源ID -> {categoryIds,categoryNames} 的 JSON 文件；禁止空类目铺货")
    pd.add_argument("--out", default="")
    pd.add_argument("--force", action="store_true",
                    help="跳过 SQLite 台账的重复提交拦截（默认：已有非失败任务的货源自动跳过）")

    pst = sub.add_parser("sites", help="逐站点发布状态监控（轻出海真监控：提取 sitePublishStatusList）")
    pst.add_argument("--months", type=int, default=1, help="按月循环拉取 N 个月历史（接口单窗限31天）")
    pst.add_argument("--status", default="", choices=["", "success", "fail", "processing", "examine"])
    pst.add_argument("--ids", default="", help="按货源ID筛选，逗号分隔")
    pst.add_argument("--out", default="")

    pig = sub.add_parser("imgcheck", help="图集完整性巡检（只读）：查静默少图/首图漂移/描述图为空")
    pig.add_argument("--ids", default="", help="货源ID清单，逗号分隔；留空=全量（配合 --limit 抽样）")
    pig.add_argument("--limit", type=int, default=0, help="只查前 N 个（抽样验证用）")
    pig.add_argument("--interval", type=float, default=2.5, help="逐条查详情的间隔秒数，默认 2.5（低于此值易触发 707）")
    pig.add_argument("--snapshot", action="store_true", help="记录基线（采集完成后跑），不比对")
    pig.add_argument("--baseline", default="", help="基线文件路径，默认 <out>/img_baseline.json")
    pig.add_argument("--out", default="")

    for sp in (pi, pl, ps, pc, pd, pst, pig):
        sp.add_argument("--token", default="")
    args = p.parse_args()

    if args.cmd == "token":
        cmd_token(args)
    else:
        ensure_token(args)  # 前置 exp gate：保证 token 有效，否则浏览器刷新/清晰中止
        if args.cmd == "items":
            cmd_items(args)
        elif args.cmd == "logs":
            cmd_logs(args)
        elif args.cmd == "shops":
            cmd_shops(args)
        elif args.cmd == "collect":
            cmd_collect(args)
        elif args.cmd == "distribute":
            cmd_distribute(args)
        elif args.cmd == "sites":
            cmd_sites(args)
        elif args.cmd == "imgcheck":
            cmd_imgcheck(args)


if __name__ == "__main__":
    main()
