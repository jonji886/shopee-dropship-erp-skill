# Shopee Dropship ERP Skill

面向 **Shopee 轻出海** 铺货的 AI Agent 技能（Skill）：只读接口拉 1688 遨虾（aibuy）Shopee 区域榜单 → AI 按评分规则自动判定最优商品 → 接口关键词/图搜自动匹配 1688 现货 → **快递助手 ERP 跨境版接口直连**链接采集 → 公共采集箱接口对账 → 接口自动铺货至 Shopee 轻出海 → 发布记录接口统计与失败自动归因。

**全链路接口化架构（Step1-6 默认全部走接口，浏览器仅兜底）**：
- **Step1 取候选（默认 LinkFox 需求数据）**：LinkFox MCP `youying/shopee/getProductInfos` 拉 Shopee 真实在售 listing（sold/payment/rating），`scripts/linkfox_demand.py` 打分出候选；LinkFox 不可用或用户点名免费链路时回退 `scripts/aibuy_rank_client.py` 匿名拉遨虾榜单。**Step2 匹配 1688 现货（遨虾只读接口）**：检索 1688 现货，导出匹配清单；个人只读、低频（≥0.6s 间隔）、不转售。
- **Step3-6 ERP 接口直连**：`scripts/erp_api_client.py` 直连快递助手 ERP 后台接口，完成 链接采集提交（collect）、公共采集箱对账（items）、发布记录去重与统计（logs）、店铺预查与铺货提交（shops + distribute）；认证复用浏览器登录态 JWT（`qnquerystring` 头 + `appType:3`），比浏览器点击更快更准，且失败原因可自动对照归因库（logs --advice）。
- **浏览器兜底**：接口失效/改版/风控时，回退 `references/browser-recipes.md` 对应节（受控浏览器 `aha_browser_use` / `bu`），不绕登录、不写账号密码。

> 说明：Shopee 轻出海是平台代运营、卖家只供货的模式。工具链（选品→采集→铺货）可以跑通，但**铺完 ≠ 快速出单**，出单取决于平台选品与运营；本 Skill 的价值是把供货侧动作标准化并测量发布成功率。接口给的是遨虾前端同源快照（无 Shopee 销量/GMV/评分/趋势），1688 月销是供给侧热度，不得据此推断下游好卖。

> **LinkFox 真实需求模式（默认）**：用 LinkFox MCP 拉 Shopee 真实 listing 的 `sold`/`payment`/`rating` 作为候选发现上游，补上"无 Shopee 实时需求数据"的缺口（详见 `references/linkfox-demand-selection.md`）；该模式为积分计费（实测一批 ≈¥0.56，成本可忽略）。遨虾榜单链路降级为免费回退项。

## 适用范围（模式绑定）

**本 Skill 仅适用于一种模式：`快递助手 ERP 跨境版（erp.kuaidizs.cn）+ Shopee 轻出海（平台代运营、卖家供货）`。**

- **适用**：（默认）LinkFox 拉 Shopee 真实在售 listing /（回退）接口拉遨虾榜单 → AI 自动判定最优 → 接口检索 1688 现货自动匹配 → ERP 接口链接采集 → 公共采集箱接口对账 → 接口自动铺货至 Shopee 轻出海 → 发布记录接口统计成功率。
- **不适用**（页面/URL/选择器/接口不同会失效，不得直接套用）：
  - 其他 ERP（甩手、芒果店长、店小秘等）；
  - Shopee 自营店铺直接上架（非轻出海代运营模式）；
  - 其他平台铺货（Lazada、TikTok Shop、Amazon 等）。

所有 URL、选择器、接口参数、结算价模板、成功率口径、失败归因均基于该模式实测；换模式需重做链路适配，不能只改参数。

## 流程（6 步，接口直连）

1. **取候选 + AI 判定最优**（全自动，默认模式B）：LinkFox `youying/shopee/getProductInfos` 按站点/关键词拉 Shopee 真实在售 listing → `linkfox_demand.py` 红线过滤 + 需求打分（回退模式A 时用 `aibuy_rank_client.py` 按站点/榜单/类目拉遨虾候选）；AI 按红线剔除 → 倒挂/拥挤/平价微利过滤 → 毛利空间/同款数/类目安全打分，取最高分进入下一步，不暂停问人。**默认口径（新店/新账号）**：飙升榜+新品榜（蓝海，避开红海热销）；`--strategy newbie` 默认展开 MY+PH 两站（规则见 selection-rules.md 第七节），可 `--strategy volume|premium|custom --market blue|red|balanced` 覆盖。
2. **接口检索 1688 现货 + AI 自动匹配**（全自动）：关键词搜 + 图搜并行取候选，AI 按同类硬过滤 → 评分/月销/起订量资格线 → 自动选 1 个最优 offer；无合格候选跳过并记录原因。接口失效时回退浏览器"找同款"兜底。
3. **批量链接采集（接口直连）**：`erp_api_client.py collect --ids <offerId清单>` 直接提交采集（`POST /item/center/batchPluginCollectItem`），返回成功/失败/跳过数；已采集过的 ID 幂等算成功。
4. **公共采集箱对账（接口直连）**：`erp_api_client.py items --ids <货源ID>` 核对条数与货源 ID，拿 `platNumIid`（货源ID）与 `numIid`（ERP 内部 ID）映射。
5. **去重 + 标题清洗 + 铺货提交（接口直连）**：`logs --months 3-6` 做发布记录去重（任意状态算占用）→ 本地台账去重（`published_ledger.py`）→ **Step4.6 标题清洗**（`clean_title.py`，剔除平台名/跨境行话前缀，防违规扣分+保搜索权重）→ `distribute --ids <货源ID>` 铺货提交（`POST /item/distribute/batchPublish`，自动映射 numIid、预查并默认选中轻出海商户店 `shopType=SHOPEE_MERCHANT`、每批 4 个串行提交）。**提交前四道拦截自检**（选品价差/主图防盗链/库存来源/标题清洗，实测拦下 60%+ 失败）。仅登录/验证码/支付由用户接管。
6. **发布记录统计 + 失败自动归因（接口直连）**：`erp_api_client.py logs --months 1 --advice` 输出 发布中/审核中（中间态）/发布成功/发布失败，失败记录自动对照归因库（selection-rules.md 第五节）附加「严重度/处理建议」（整品失败=弃品换单规格、可重试=改后重提或 `repair_erp_item.py` 修复结构、单站点=忽略或补站点、撞红线=剔除）。

## 候选发现上游：两种模式（决定 Step1 从哪来货）

- **模式B·LinkFox 真实需求（默认，付费/积分）**：用 LinkFox MCP 拉 Shopee 真实 listing（sold/payment/rating）作为候选发现源，治"盲选"。详见 `references/linkfox-demand-selection.md`；处理脚本 `scripts/linkfox_demand.py`。
- **模式A·遨虾榜单（免费、回退）**：拉遨虾/Shopee 区域榜单（供给侧快照）；仅当用户点名免费链路，或 LinkFox 不可用（未授权/积分耗尽/接口报错）并经用户同意时使用。

两模式互斥，下游 Step2-6 完全共用。模式B 在任务开始时做 `LF_BUDGET` 预算授权；未声明时用默认预算（目标站各 1 次 list、不调 detail，开工时告知一次）。

## 自动化边界

| 环节 | 方式 |
|---|---|
| 拉榜单、打分判定、匹配现货、采集、对账、去重、铺货、统计、失败归因 | **AI 全自动**（不停下问人） |
| 硬红线（品牌侵权/液体化工/带电/食品保健医疗/宗教/易碎/活体） | **AI 自动阻断**，命中或拿不准即跳过不发布 |
| ERP 登录、短信/验证码、支付 | **人工接管** |
| collect / distribute 写操作 | 仅对用户明确点名的 Step2 清单执行，不扩大范围 |

## 状态口径（不可混算）

| 状态 | 性质 | 计入成功 |
|---|---|---|
| 发布中 / 审核中 / 排队中 | 中间态 | 否 |
| 发布成功 | 终态 | 是 |
| 发布失败 | 终态 | 否（记录原因并自动归因） |

- 提交成功率 ≠ 最终发布成功率 ≠ 出单，三个口径分开记录。

## 目录

```
shopee-dropship-erp-skill/
├── SKILL.md                          # 主流程、接口化架构、自动化边界、状态口径
├── scripts/
│   ├── aibuy_rank_client.py          # Step1/2 遨虾只读 mtop 客户端（纯标准库）
│   ├── erp_auth.py                   # ★Token 统一治理（env→secrets→legacy、JWT exp gate、脱敏指引）
│   ├── erp_client.py                 # ★ERPClient：读写分离重试/结构化错误/限速/日志脱敏
│   ├── erp_http.py                   # 旧统一请求层（make_post 兼容保留）
│   ├── erp_api_client.py             # Step3-6 ERP 主客户端：token/items/logs/shops/collect/distribute（含 --advice 归因）
│   ├── clean_title.py                # Step4.6 标题清洗（clean/clean-all，支持 --dry-run）
│   ├── repair_safety.py              # ★修复安全层：风险分级/纯函数plan/快照/diff/修复后验证
│   ├── repair_erp_item.py            # 结构修复（5 mode）：--dry-run、C类默认拦截需--approve、快照+验证
│   ├── update_erp_item.py            # 采集箱编辑（query/update/batch）：--dry-run、写超时对账恢复
│   ├── recovery_guard.py             # ★AI 修复计划执行闸门（白名单/风险真值/审批位）
│   ├── task_logger.py                # ★JSONL 任务链路日志（task_id 还原、敏感打码）
│   ├── published_ledger.py           # Step4.5 本地已发台账（CLI 不变，后端 SQLite，CSV 自动迁移）
│   └── linkfox_demand.py             # 模式B·LinkFox 真实需求选品处理
├── database/
│   ├── state_machine.py              # ★11 状态任务状态机（PUBLISHED/RECOVERED 强制证据）
│   └── task_store.py                 # ★SQLite 台账：listing_tasks/repair_records/task_events
├── schemas/                          # ★Failure Recovery Agent 数据契约（failure/recovery/task）
├── tests/                            # ★Mock 测试体系 94 项（unit/integration/fixtures，零真实写）
├── docs/                             # ★CODE_AUDIT / ARCHITECTURE / ERROR_HANDLING / RECOVERY_DESIGN / SECURITY / TESTING
└── references/
    ├── api-candidates.md             # 遨虾接口族、命令、字段口径、限制与回退方式
    ├── erp-api.md                    # ERP 接口契约、token 维护、已知坑
    ├── selection-rules.md            # 红线、打分、匹配、拦截自检、失败归因库、站点策略
    ├── browser-recipes.md            # bu 片段（接口失效兜底）
    └── linkfox-demand-selection.md   # 模式B 调用契约/预算治理/打分
（★ = 2026-11-30 企业级改造新增）
```

## 运行要求

- Python 3 标准库即可运行；跑测试需 `pytest`（`python3 -m pip install pytest`）。
- **Mock 测试**（无需 token/网络）：`python3 -m pytest -q --basetemp=.pytest_tmp/t`，预期 94 passed。
- ERP 接口认证：token 统一优先级 `ERP_QNQUERYSTRING`/`ERP_TOKEN` 环境变量 → `~/.workbuddy/secrets/erp_qnquerystring`（0600）→ 旧 `scripts/erp_token.txt`（自动迁移）。不要把 token 写进 Skill 目录。失效（703）按 erp-api.md 刷新；`python3 scripts/erp_api_client.py token check` 查状态。
- 受控浏览器环境仅在接口失效兜底时使用。
- 已登录快递助手 ERP（登录由用户接管，本 Skill 不含、不请求任何账号凭据）。
- ERP 内已配置结算价模板（校准口径 `来源价×150% + 3.00`，见 selection-rules.md）。

## 企业级工程机制（2026-11-30）

- **统一 ERP Client**：所有脚本共享 erp_auth（Token）+ erp_client（HTTP/重试/错误分类/脱敏）。**写请求超时/限流一律不自动重放**，返回 recovery_required，由「先查发布记录再决定」的恢复协议处置（docs/ERROR_HANDLING.md）。
- **自动修复安全**：修复前快照 → 风险 A/B/C 分级（C 类默认拦截，须 `--approve`）→ `--dry-run` 只算 diff 不写 → 修复后独立业务验证（SKU 完整性/价格映射/图集/库存范围），**API success ≠ 修复成功**（docs/CODE_AUDIT.md 第 5 节为分级依据）。
- **SQLite 台账 + 状态机**：事务 + `UNIQUE(offer_id, shop_id, site_id)` 防并发重复提交；11 状态转换校验（PUBLISHED 必须有站点级验收证据）；旧 CSV 首次运行自动迁移（带备份、防重复导入；`PUBLISHED_LEDGER_CSV=1` 应急回滚；`distribute` 内置非失败任务拦截，`--force` 人工放行）。
- **链路追踪**：`database/task_store.py events --task-id T` + `scripts/task_logger.py tail --task-id T` 还原任一商品完整执行链（JSONL 逐行脱敏落盘）。**编排层 task_id 已贯通**：`run_batch`/`recollect_republish` 在 distribute 建单后反查台账、透传 `--task-id` 给 repair 并续写 batch_submitted/verified/ledger_updated，双链路（台账 events + JSONL）可还原 created→transition→repair→verified。
- **Failure Recovery Agent 接口**：schemas 三件 + recovery_guard 执行闸门已就绪——AI 只能输出 schema 约束的修复计划，执行由确定性脚本完成，confidence≠授权（docs/RECOVERY_DESIGN.md）。**Agent 本体未实现**，属下一阶段。

## 已实现 / 未实现（工程能力口径，2026-11-30）

**已实现**：统一 Token/Client、写不重放+恢复协议、修复分级/dry-run/快照/验证、SQLite 台账/状态机/CSV 迁移、JSONL 链路日志+编排层 task_id 贯通、**erp_api_client._post 已委托 ERPClient**（写超时/707 落 RECOVERY_PENDING、exit 4、零重放；token/items/collect/distribute Mock 冒烟覆盖）、104 项 Mock 测试、真实环境 E2E 6/6 全站成功（task_id 双链路可还原）、Recovery Agent 数据契约与执行闸门。
**未实现（规划中，勿当已交付引用）**：Failure Recovery Agent 本体（RAG 诊断/评估集）、真实环境超时演练（不可主动制造）、SQLite 台账对 collect/logs 的全量回填（当前 distribute/ledger/repair 已接）、collect/distribute/logs 三命令的 ERPClient 冒烟之外的逐路径回归。

## 已知局限（正式放量前优化）

- 固定结算价模板不随重量变化，重货会亏；建议按重量分档并用真实结算账单回填校准。
- **ERP 集成性质**：调用的是快递助手跨境版**未公开内部 Web 接口**（登录态 JWT 重放），非官方开放 API、无 SLA，前端改版会断；报错即回退浏览器兜底，不要反复硬刷（docs/SECURITY.md 合规声明）。
- ERP 接口低频约定：客户端内置 ≥1s 令牌桶间隔，实测快速连续请求触发限流（707）。
- 铺货目标必须是轻出海商户店（`shopType=SHOPEE_MERCHANT`）；普通站点授权店不参与轻出海铺货。
- 选择器为实测值，页面改版会失效；兜底按 SKILL.md 用文本 `find` 重新定位。
- 台账站点级细分：distribute 为整品提交（site 空串），站点状态在 verify 回填，非一站一行。
