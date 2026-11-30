# CODE_AUDIT — shopee-dropship-erp-skill 改造前代码审计

审计日期：2026-11-30 ｜ 审计基线：commit `4ac9edc`（改造前 WIP 快照）｜ 审计人：WorkBuddy Agent（逐文件通读，非抽样）

> 标注约定：`VERIFIED` = 本次通读源码/真实样本（`erp_probe/detail.json`）确认；`INFERRED` = 由代码逻辑推断；`THIRD_PARTY_ONLY` = 文档自述未独立复核。

---

## 1. 当前项目架构

纯 Python 3 标准库脚本集（无第三方强依赖，`erp_token_grab` 可选依赖 cramjam），无包结构、无入口类，全部以 `python3 scripts/<name>.py` 独立进程运行。Python 环境 3.14.3（VERIFIED），**pytest 未安装、无任何测试目录**（VERIFIED）。

```
SKILL.md / README.md            Agent 编排入口与流程说明（60KB / 10KB）
references/                     9 份契约与规则文档（erp-api、selection-rules 等）
scripts/
  erp_api_client.py (1021行)    ERP 主客户端：token/items/logs/shops/collect/distribute/sites/imgcheck
  erp_http.py (117行)           统一请求层（令牌桶+707退避），2026-11-26 新增
  erp_token_grab.py             Chrome LevelDB 解析抓 JWT
  update_erp_item.py            采集箱编辑（query/update/batch）
  repair_erp_item.py            结构修复（5 种 mode）
  clean_title.py / fix_sku_names.py / fix_stock.py / llm_title_rewrite.py   修复族
  select_gate.py / prepublish_guard.py / title_compliance.py / img_grade.py  闸门族
  published_ledger.py           CSV 发布台账
  recollect_republish.py / verify_publish.py / off_shelf*.py                重发/验收/下架
  run_batch.py (514行)          全链路编排（subprocess 串接各脚本）
  health_check.py               开工前体检
aibuy_data/ erp_data/ demand_data/  运行数据（gitignore，erp_data/aibuy_data 已排除）
```

Git 现状（VERIFIED）：31 个 tracked 文件，`erp_data/`、`aibuy_data/`、`.env`、`scripts/erp_token.txt` 已 gitignore；tracked 文件中未发现 JWT 形态字符串（`git grep eyJ…` 空）。**但 20+ 个脚本文件（erp_http、fix_stock、recollect_republish、verify_publish、run_batch、health_check、erp_token_grab、llm_title_rewrite、off_shelf_api 等）未被 git 跟踪**——审计范围以磁盘工作区为准。

## 2. 商品从采集到发布的完整执行链路

```
Step0.5 类目体检(market_scan) → Step1 取候选(LinkFox/遨虾) → Step2 匹配1688(aibuy)
→ Step3 collect(写) → Step4 items 对账 → Step4.5 logs+published_ledger 去重
→ Step4.6 clean_title(写) → Step4.7 llm_title_rewrite(Hero) → fix_sku_names/fix_stock(写)
→ prepublish_guard(只读闸) → Step5 distribute(写) → Step6 logs/sites/verify_publish 统计验收
→ published_ledger append/status → Step6.5 backflow 回流
```

编排固化在 `run_batch.py`（subprocess 逐段调用，写操作需 `--yes`）。VERIFIED：`recollect_republish.py`、`llm_title_rewrite.py` 也走 subprocess 复用同链路。

## 3. ERP API 调用关系（全部为未公开内部接口，非官方开放 API）

| 接口 | 读/写 | 调用方 |
|---|---|---|
| POST /item/center/queryErpItemListPage | 读 | erp_api_client、clean_title、fix_stock、fix_sku_names、prepublish_guard、recollect… |
| POST /item/center/queryDetailByNumIid | 读 | update/repair/fix_*/guard/recollect |
| POST /item/center/updateErpItemByNumIid | **写** | update_erp_item、repair_erp_item、fix_stock、fix_sku_names、clean_title、recollect |
| POST /item/center/batchPluginCollectItem | **写** | erp_api_client collect、recollect |
| POST /item/distribute/batchPublish | **写** | erp_api_client distribute |
| POST /item/distribute/queryLogs | 读 | logs/sites/verify_publish/off_shelf |
| POST /index/platformShop/getPlatformShops | 读 | erp_api_client、health_check |
| POST /bhd/item/sysItem/listOfItemRelationPlatformItemView | 读 | off_shelf_api |
| POST /item/item/itemBatchUpDownShelf | **写** | off_shelf_api（`--execute` 闸门） |
| POST /item/async/getProgress | 读 | off_shelf_api 轮询 |
| POST /item/file/getUploadPolicy + OSS 表单 | **写(传图)** | erp_upload |

实测契约（VERIFIED，erp_probe/detail.json）：`updateErpItemByNumIid` 必须提交 queryDetail 全量 DTO（只传最小字段会被后端当**新建商品**）；响应外层 `{success, errorCode, errorMessage, data}`；703=token 失效、707=限流（THIRD_PARTY_ONLY，文档与代码注释口径）。

## 4. Token 获取与传递方式 —— **8 处重复实现，优先级互不一致**（高风险）

| 脚本 | env 变量 | secrets 文件 | 旧文件迁移 | exp 校验 | 自动刷新 |
|---|---|---|---|---|---|
| erp_api_client | ERP_QNQUERYSTRING/ERP_TOKEN | ✓ | ✓ | ✓ + 浏览器刷新 | ✓ |
| update_erp_item / repair_erp_item / clean_title | 两者 | ✓ | 读旧文件 | ✗ | ✗ |
| fix_sku_names / prepublish_guard | **只认 ERP_TOKEN** | ✓ | ✓ | ✗ | ✗ |
| off_shelf(load_token) | 两者 | ✓ | ✓ | ✗ | ✗ |
| erp_upload | **只认 ERP_TOKEN，不读 secrets** | ✗ | 仅旧文件（**文件不存在直接抛 OSError**） | ✗ | ✗ |
| title_compliance / llm_title_rewrite | ERP_QNQUERYSTRING | ✓ | ✓ | ✗ | ✗ |
| health_check | ✗ | **只读 secrets** | ✗ | ✓ | ✗ |
| erp_http | 由 token_getter 注入 | — | — | — | —（明确不管鉴权） |

问题：只设 `ERP_QNQUERYSTRING` 时 fix_sku_names/prepublish_guard/erp_upload 找不到 token（VERIFIED 代码路径）；token 过期时除 erp_api_client 外全部直接报错/返回 703；日志面未发现打印 token（VERIFIED），但 `_img_ratio` 等函数把整个响应 dict 打进 stderr（`print(f"[warn] queryDetail…{resp}")`），响应体虽无 token 但含客户/店铺字段，无脱敏机制。

## 5. 商品修复执行逻辑（repair_erp_item.py 逐 mode 实读）

结构缺陷（VERIFIED）：mode 分发依赖 `if fix_imgs → if price_cap → else{...}` 的错位嵌套——`single_tier/fill_pic` 在 else 内的 for 循环处理，`unify_pic` 的分支在 for 循环**之后**，可读性差且 `price_cap` 与图片清理互斥失效（price_cap 不会清图，但 single_tier 分支里嵌 `if mode=="single_tier"` 再判一次）。

| mode | 实际行为 | 对原始信息的改变 | 任务分级 |
|---|---|---|---|
| fill_pic | 缺 skuPicUrl 的属性回填主图 | 仅增图，SKU数/价/库存不动 | A（低） |
| fix_imgs | **下载头 64KB 解析宽高比**，删除 ratio<0.5 或 >32 的图（itemImgs+descImageList） | **删图**；解析失败不拦截（None 放行） | B（中，删除性） |
| single_tier | 每 SKU 只留 pid=1236 一个属性，其余层删除；同步裁剪 skuPropertyList | **改 SKU 层级结构、删属性组合** | C（高） |
| price_cap | 循环删偏离中位更远端的极端价 SKU 直到价差≤3倍；同步裁剪 valueId | **删 SKU、改 SKU↔价格映射** | C（高） |
| unify_pic | 三处字段（skus.picUrl / attrs.skuPicUrl / propertyValueInfoList.url）全部覆盖为主图 | 抹掉变体图区分度（文档自述「默认不自动执行」，**代码无任何拦截**，VERIFIED） | C（高） |

共同缺陷（VERIFIED）：无 dry-run、无修复前快照、无差异输出、无审批闸门、修复后仅 `time.sleep(2)+query_detail` 回读一次且**回读结果不参与任何校验判定**（single_tier 的 `chg` 算完即弃）；`repair()` 成功后返回 True 与「修复验证」无关。`fill_pic` 的主图取值 `(dto.get("picUrl") or (dto.get("itemImgs") or [""])[0] if dto.get("itemImgs") else "")` 存在优先级三目陷阱：itemImgs 为空时即使 picUrl 有值也返回 ""（VERIFIED 表达式解析）。

update_erp_item.py：update/batch 均先 query 全量→改 title→整包提交→回读比对标题（VERIFIED，这是目前唯一有回读验证的写路径）；但无 dry-run、无快照、batch 结果文件直接覆盖。

## 6. 发布台账数据结构（published_ledger.py，CSV）

`aibuy_data/published_offers.csv`，列 `offerId,rankId,title,submitted_at,shop,status,site`；实际 160 行（VERIFIED）。status 取值口径混乱：代码默认 `submitted`，SKILL.md 用中文终态（发布成功/发布失败），存量数据首行为「已提交」（VERIFIED）——三种写法并存，check 命令不区分状态（**任意状态都算占用**，发布失败的品也被拦，重发只能手删行）。

风险（VERIFIED 代码 + VERIFIED 实测排除一项）：~~append 模式 utf-8-sig 中段写 BOM 损坏 offerId~~——**已实测证伪**（Python 3.14 `a` 模式不重复写 BOM，存量 159 行 offerId 无不可见字符）。真实风险：① `cmd_status` 以 `open("w")` 全量重写，进程中断即清空台账；② 无文件锁，两进程并发 append 会交错、check-then-append 存在竞态；③ 无终态与占用的显式模型（见 R8）；④ 列结构无校验，手写/外部追加的坏行静默进账。

## 7. 当前异常处理方式

- erp_api_client `_post`：一切失败路径 `sys.exit()`（网络错误/非JSON/接口错误直接终止整个进程），无结构化错误对象、无错误分类；703 触发一次浏览器刷新重试；707 线性退避 4/8/12s 重试。
- erp_http `make_post`：网络错误与 707 均退避重试后**返回** `(0, {success:false})` 交由调用方处理——与 erp_api_client 的 exit 语义不一致（VERIFIED 两种风格并存）。
- **写请求盲目重放风险（INFERRED，最高危）**：erp_http 对**任意 path** 的 707/网络错误都重试，不区分读/写。`batchPublish` 提交后若响应超时（服务端可能已建任务），网络类错误会直接重 POST——SKILL.md 坑 7「同身份重复提交被静默去重」说明 batchPublish 部分场景幂等，但 `collect`/`update`/`itemBatchUpDownShelf` 超时重放的后果各不相同，当前代码没有任何「先查记录再决定重试」的恢复逻辑。
- 超时统一 30s 硬编码（除 imgcheck 的 15s 图片探测）；`off_shelf_api.wait_done` 轮询有「progress=0 排队容忍」设计（VERIFIED 注释）。

## 8. 已存在的安全机制（改造必须保留）

1. 写操作闸门：`run_batch --yes`、`off_shelf_api --execute`、`recollect_republish --execute`、`fix_stock --dry-run`、`clean_title --dry-run`（VERIFIED，但 repair_erp_item/update_erp_item **缺 dry-run**）。
2. 前置硬闸：select_gate（collect 前）、prepublish_guard（distribute 前）、title_compliance（319E）——退出码 1 阻断，编排层遵守。
3. token 文件 600 权限、secrets 目录与 gitignore 隔离、`.env` 排除（VERIFIED）。
4. distribute success ≠ 建任务的口径纪律 + verify_publish 时间窗验收（VERIFIED）。
5. collect 幂等（已采集算成功）、台账 check-first（VERIFIED，文档口径）。
6. 限速：erp_http 令牌桶（update/clean/guard 1.0-2.0s、repair 1.2s）+ 707 退避。

## 9. 已存在的测试能力

**无。** 无 tests/、无 CI、无 assert 自检；唯一近似能力是 `health_check.py` 的六组 smoke 检查（真实调用 ERP 只读接口，非 Mock，无法离线回归）。

## 10. 高风险问题清单与修改建议（= 本次实际修改清单）

| # | 风险 | 级别 | 处置（Phase） |
|---|---|---|---|
| R1 | repair_erp_item 五种 mode 全部直写 ERP，无 dry-run/快照/审批/验证；C 类（single_tier/price_cap/unify_pic）可删 SKU、改层级 | **P0** | Phase 2：风险分级 + `--approve` 强制 + dry-run + snapshot + repair_diff + validate_after_repair |
| R2 | 写请求超时/限流盲目重放（erp_http 不分读写） | **P0** | Phase 1：ERPClient 标记 read/write，write 默认不自动重试，超时返回 RECOVERY_PENDING 语义 |
| R3 | published_ledger 全量重写丢失 + 无并发保护 + 无列校验 | P1 | Phase 2 修 BOM bug（过渡保留 CSV），Phase 3 SQLite 替换（唯一约束/事务/迁移备份） |
| R4 | Token 8 处重复、env 变量支持不一致（fix_sku_names/prepublish_guard/erp_upload 不认 ERP_QNQUERYSTRING；erp_upload 不读 secrets 且缺文件抛裸 OSError） | P1 | Phase 1：统一 TokenManager（env→secrets→legacy 迁移）+ exp gate 报错，全脚本切换 |
| R5 | 异常=sys.exit，无错误分类，编排层（run_batch）靠 subprocess 退出码粗粒度重试 | P1 | Phase 1 结构化错误 + Phase 4 单测锁定语义 |
| R6 | 无 task_id/无执行链路日志，中断后无法回答「这个品现在处于哪一步」 | P1 | Phase 4 task_logger(JSONL 脱敏) + Phase 3 状态机落库 |
| R7 | 修复后验证=回读一次不看结果；fill_pic 主图三目 bug；unify_pic 文档说「默认不自动执行」但代码无拦截 | P2 | Phase 2 |
| R8 | 台账 status 三套口径（submitted/已提交/中文终态）混用 | P2 | Phase 3 迁移归一 + 状态机校验 |
| R9 | 失败归因纯关键词匹配，未命中落「未收录」人工兜底（设计如此，可接受） | P3 | Phase 5 文档明确 + schemas 预留 Agent 扩展 |
| R10 | health_check 依赖真实网络，无法离线回归 | P3 | Phase 4 补 Mock 测试层，health_check 保留不动 |

## 11. 审计结论

业务链路完整、闸门意识强（select_gate/prepublish_guard/--execute 三件套是现成的企业级雏形），但工程底座薄弱：**零测试、写操作无恢复语义、修复无安全约束、台账并发不安全、token 治理碎片化**。改造按 Phase 1→5 执行，顺序：先统一 Client（R2/R4/R5）→ 修复加固（R1/R7）→ SQLite+状态机（R3/R6/R8）→ 日志测试（R5/R6/R10）→ 文档（R9）。所有新增对 ERP 的行为默认 Mock 验证，真实店铺回归由用户择机执行。
