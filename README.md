# Shopee 轻出海 · 铺货可靠性流水线

> AI Agent Skill ｜ 模式绑定：快递助手 ERP 跨境版（`erp.kuaidizs.cn`）+ Shopee 轻出海（平台代运营、卖家供货）

**一句话**：把「1688 选货 → 链接采集 → 批量铺货到 7 个站点 → 逐站验收 → 失败归因」做成一条**可重放、可测量、失败可归因**的流水线。两批共 6 个 SKU、42 个站点任务全部验收通过（批 1：1 SKU/7 站；批 2：5 SKU/35 站，整批全终态 123 秒），全程只有 ERP 登录需要人。

**给评估者的三段**：

- **问题**：轻出海要的是产能（官方激励任务要求一个周期发满 500 款），而手工铺货的公开口径从 78 秒到 60 分钟/款不等——相差 46 倍，谁都能挑一个对自己有利的数。更要命的是**铺了不等于成功**：改造前 198 条发布记录有 35 条失败（17.7%），且失败高度集中在 4 类本可在提交前预防的原因。
- **做了什么**：把失败前移到提交之前（四道拦截关卡）、把写操作做成幂等且**永不自动重放**（11 状态机 + SQLite 台账 + 逐站验收证据）、把候选源从供给侧榜单换成需求侧真实 listing。
- **结果**：站点级验收 42/42 通过、单批 5 个 SKU 全部终态 123 秒、Mock 测试全绿。**下游出单数据为 0 覆盖——本项目不主张任何商业收益**，理由见「边界」。

## 结果

<!-- METRICS:BEGIN -->

**交付结果**

| 指标 | 值 | n | 口径 | 证据等级 | 日期 |
|---|---|---|---|---|---|
| 端到端发布成功率（站点级） | 42/42 站点（100%） | 6 SKU × 7 站点（2 批） | verify_publish.py 逐站验收，acceptance=ALL_SITES_SUCCESS 才计入 | VERIFIED | 2026-11-30 |
| 单批耗时·首个站点终态 | 102.6 s | 5 SKU（该批） | publish_logs 轮询，记录最早出现终态站点的耗时 | VERIFIED | 2026-11-30 |
| 单批耗时·全部站点终态 | 122.9 s | 5 SKU（该批） | 同上，全部品取得终态即停（7 次轮询） | VERIFIED | 2026-11-30 |
| Mock 测试用例数 | 152 passed | 152 | pytest 全绿；全部 Mock，零真实写操作 | VERIFIED | 2026-11-30 |
| 选品检索成本 | ≈ ¥0.56 / 批 | 8 次调用/批 | LinkFox 消耗记录页逐笔对应实调（5 点/图搜、9 点/选品） | VERIFIED | 2026-11-20 |

**基线问题（改造前）**

| 指标 | 值 | n | 口径 | 证据等级 | 日期 |
|---|---|---|---|---|---|
| 改造前发布失败率 | 17.7%（35/198） | 198 条发布记录 | ERP 发布记录逐条统计，任意站点失败即计入该品失败 | ARCHIVED | 2026-10 |
| 铺货前四道关卡可覆盖的失败占比 | 60%（21/35） | 35 条失败 | 对 35 条失败逐条归因，判定是否属四道关卡可拦类型；含双因记录为 71%（25/35） | ARCHIVED | 2026-10 |
| 失败 Top 原因（实测条数） | 规格价差>7倍 9 / 库存超界 7-11 / 图片防盗链 5 / 包装类 11 次全败 | 35 条失败 | 逐条读 ERP 失败原文后归类 | ARCHIVED | 2026-10 |
| 下游效果数据覆盖（曝光/点击/订单） | 0/239 条（0%） | 239 条已发布记录 | backflow.csv 逐字段统计 t7/t20 曝光·点击·订单非空行数 | VERIFIED | 2026-11-30 |

**运行台账（快照）**

| 指标 | 值 | n | 口径 | 证据等级 | 日期 |
|---|---|---|---|---|---|
| 台账任务状态分布 | PUBLISHED 60 / SUBMITTED 112 / MANUAL_REVIEW 23 / PROCESSING 10 / FAILED 1 | 206 | SQLite task_store stats 快照 | VERIFIED | 2026-11-30 |

**人工基线（实测未完成，先给模型下限）**

| 指标 | 值 | n | 口径 | 证据等级 | 日期 |
|---|---|---|---|---|---|
| 人工铺货耗时基线（分钟/款） | 未实测 | 0 | 待用 scripts/timing_baseline.py 记录人工实操计时；行业口径仅作量级参照，不替代自有基线 | UNKNOWN | - |
| 人工耗时·KLM 模型估算（下限） | ≈ 0.87 分钟/款 | 500 款 ≈ 7.2 小时 | KLM/GOMS 解析估算：UI 动作拆成 K/P/B/H/M/R 原子操作 × Card-Moran-Newell(1980) 公开系数求和；作用域仅「已在采集箱→提交→核对状态」，不含选品/采集/翻译/修图 | INFERRED | 2026-11-30 |

_本表由 `python3 scripts/metrics.py write` 从 `metrics.json` 生成，手改会被 `check` 判红。_

<!-- METRICS:END -->

**证据等级**（每格都能追到东西，追不到的不写）：

| 等级 | 含义 |
|---|---|
| `VERIFIED` | 本次任务里实际读到的原始产物（文件 / 接口响应 / 可复现命令） |
| `ARCHIVED` | 原始记录未归档，仅存本人汇总——口径可信，但无法回溯到原始行 |
| `3RD-PARTY` | 厂商或第三方公开口径，非本项目实测 |
| `INFERRED` | 我基于公开模型/系数推导得出，非实测；必须写明推导方法与作用域 |
| `UNKNOWN` | 无数据，缺口单列，不用"暂未发现"糊过去 |

## 问题

| 现象 | 数字 | 口径与出处 |
|---|---|---|
| 官方产能门槛 | 一个周期发满 500 款 | Shopee 官方新卖家激励任务三，2026-09-01~12-31 有效 |
| 手工铺货耗时 | 78 秒 ~ 60 分钟 / 款（46×） | 厂商与第三方公开口径，见 `benchmarks/industry_baseline.json`；**口径互不可比，不可当基线用** |
| 改造前发布失败率 | 17.7%（35/198） | 本人 ERP 发布记录，2026-10（`ARCHIVED`） |
| 失败集中在 4 类 | 规格价差>7 倍 9 条 / 库存超界 7~11 条 / 图片防盗链 5 条 / 包装类 11 次全败 | 逐条读失败原文归类（`ARCHIVED`） |
| 其中可在提交前拦掉 | 60%（21/35；含双因记录 71%） | **回顾性归因，非上线前后对照**；改造后的降幅尚无数据 |
| 旧选品链路产出 | 224 款已上架、0 出单 | 供给侧盲选的反面证据（本人历史实测汇总，`ARCHIVED`） |
| 平台审核时延 | 数分钟 ~ 48 小时 | TikTok Shop 服务商汇编口径 → 所以「审核中」只能算中间态，不能计失败 |

结论：这个项目的价值不在"AI 帮你选品"（无法证明），而在**把铺货做成可测量的工程**——失败率、成功率、耗时、成本四项都能被独立复核。

## 方案

三个决策，附带放弃的替代方案：

**1. 前置拦截 > 事后修复**
四道关卡在提交前逐条过：选品价差预检、主图防盗链/404、库存统一写 9999、标题清洗。理由：像「规格价差>7 倍」这类失败事后根本救不回（在 ERP 里逐个删 SKU 易出错，换同款 offer 也无效，属品类特性），只能在选品阶段拦掉。**放弃的方案**：先发出去、失败了再改——35 条失败里 60% 属于这种"本来能省掉的返工"。

**2. 写请求永不自动重放**
`collect` / `distribute` 超时或返回 707 一律**只查账不重试**（服务端可能已生效，重放会重复建单、撞编码冲突）。配套：SQLite 台账 `UNIQUE(offer_id, shop_id, site_id)` 防并发重复提交、11 状态机强制校验（`PUBLISHED` 必须有站点级验收证据才允许置位）。**放弃的方案**：失败重试 3 次——实测会出现"结构修好但编码已被上次失败占用"的二次冲突。

**3. 候选源换到需求侧**
默认用 LinkFox 拉 Shopee 真实在售 listing 的 `sold` / `payment` / `rating` 打分（≈ ¥0.56/批），LinkFox 不可用才回退免费榜单。理由：纯供给侧打分（毛利/同款数/类目安全）选出来的品"有货有毛利但没人搜"，224 款零出单就是这条路的天花板。**放弃的方案**：用知虾/海鹰 CSV 白名单代理需求——粒度太粗，只是关键词级。

## 边界

明确不承诺的事，比承诺什么更重要：

- **铺完 ≠ 出单**。出单由平台选品与运营决定，不在本流水线控制范围内；下游曝光/点击/订单当前 0 覆盖，因此**不出任何收益结论**。
- **只适用一个模式**。换 ERP（甩手/芒果/店小秘）、换自营店铺、换平台（Lazada/TikTok/Amazon）都要重做链路适配，不是改配置参数。
- **接口性质**：调用的是快递助手跨境版**未公开的内部 Web 接口**（登录态 JWT 重放），非官方开放 API、无 SLA、前端改版会断；报错即回退受控浏览器兜底，不硬刷。合规声明见 `docs/SECURITY.md`。
- **不做**：账号密码托管、短信/验证码、支付、C 类结构修复的自动执行（默认代码级拦截，须显式 `--approve`）。
- **生效范围**：`collect` / `distribute` 写操作只对用户点名清单执行，不扩大范围。

## 怎么跑

### 零上下文启动（不需要 ERP 账号、不需要 token）

```bash
git clone <repo> && cd shopee-light-listing
./bootstrap.sh          # 建 venv → 装 pytest → 规则校验 → 测试 → 归因评测 → 离线演示
```

约 90 秒。跑完会看到 `152 passed`、评测报告写到 `eval/report.md`、3 个离线 case 全部 PASS。

```bash
python3 scripts/sll.py list                        # 20 个子命令一览
python3 scripts/sll.py demo --case ip-redline      # 看一个品是怎么被拦下来的
python3 scripts/sll.py eval                        # 重跑归因评测
```

**最后一步跑的是离线回放，不是模拟**：输入换成本地快照（`samples/cases/`），
代码仍是同一份生产代码（`prepublish_guard.check_detail` / `classify_failure.classify`）。
演示期间对外网络被 socket 熔断，结束时打印尝试次数——「零网络」是被测量出来的。

### 真实链路（需要 ERP 登录态）

```bash
# 1. 体检：接口契约 / token / 前端版本指纹 / 数据账本，FAIL 先修再开工
python3 scripts/sll.py doctor
python3 scripts/erp_api_client.py token check          # 703 = 失效，按 references/erp-api.md 刷新

# 2. 单批：取候选 → 匹配 → 采集 → 对账 → 清洗 → 铺货 → 验收
python3 scripts/sll.py publish --help                  # 每个子命令的参数透传底层脚本
python3 scripts/run_batch.py --strategy newbie --yes --out ./erp_data
```

- Python **>= 3.11**（`rules_loader` 用标准库 `tomllib`）；运行时零第三方依赖，跑测试需 `pytest`。
- ERP token 优先级：`ERP_QNQUERYSTRING`/`ERP_TOKEN` 环境变量 → `~/.workbuddy/secrets/erp_qnquerystring`（0600）→ 旧 `scripts/erp_token.txt`（自动迁移）。不要把 token 写进 Skill 目录。
- 登录态由用户在浏览器完成，本 Skill 不含、不请求任何账号凭据。
- ERP 内需预先配置结算价模板（校准口径 `来源价×150% + 3.00`，见 `references/selection-rules.md` 第四节；旧模板按比例 130% 加 5 元，已废弃）。

### 规则与评测在哪改

| 想改什么 | 改哪里 | 改完必须跑 |
|---|---|---|
| 失败原因 → 处置动作 | `rules/failure_taxonomy.toml` | `scripts/eval_classify.py` + `pytest` |
| 选品红线词表 | `rules/redline.toml` | `pytest tests/unit/test_rules_sync.py` |
| 评测样本 | `eval/failure_cases.jsonl` | `scripts/eval_classify.py` |
| 失败的线上样本回流 | `task_store.py export-eval --out eval/ledger_cases.jsonl` | 人工确认 `expect` 后再并入 |

规则**不在代码里**。`scripts/` 只做匹配与执行，词表/分类/动作映射全部在 `rules/*.toml`，
配置坏了 `rules_loader` 会直接报错而不是静默用默认值（一条规则静默失效 = 一个该拦的品被发出去）。

## 指标体系

**问题**：数字散在 README / SKILL.md / docs 里，人肉维护必然漂移——本项目已真实发生过（README 一处写 94、另一处写 104，实际 104；SKILL.md 还留着已废弃的 130% 定价模板）。**解法不靠自觉，靠可执行的规则**。

`metrics.json` 是**唯一指标真源**，`scripts/metrics.py` 提供四个子命令：

| 命令 | 作用 |
|---|---|
| `render` | 打印渲染后的结果表 |
| `write` | 把结果表写回 README 的 marker 之间，其余内容不动 |
| `check` | 一致性闸门：证据是否存在 / 陈旧数字 / 数字断言 / 渲染块是否被手改 / README 章节结构 |
| `refresh [--apply]` | 从实际产物**重算**派生指标（pytest 数、验收结果、回流覆盖、台账快照） |

`check` 的四条硬规则（任何一条不过就退出码 1，`tests/unit/test_docs_consistency.py` 已把它接进 pytest，本地或 CI 一跑就红）：

1. **证据必须存在**：`metrics.json` 里每个 `evidence` 路径若指向本地文件，必须存在且非空。
2. **陈旧数字黑名单**：`doc_lint.forbidden` 命中即 FAIL——当前登记三类：陈旧测试数、已废弃的结算价模板、把"回顾性归因"写成"实测拦下"的措辞。
3. **数字断言对齐**：文档里任何 `N passed` / `N 项 Mock 测试` 必须等于 `metrics.test_count`。
4. **禁止手改结果表**：README 的 METRICS 区块必须与 `render` 结果逐字一致。

日常动线（改完代码 → 指标 → 文档，一条命令走完）：

```bash
python3 scripts/metrics.py refresh --apply   # 重算，写回 metrics.json
python3 scripts/metrics.py write            # 渲染进 README
python3 scripts/metrics.py check            # 闸门（pytest 里也会跑一遍）
```

**新增一个指标**：在 `metrics.json.metrics` 加条目（必须有 `tier` / `method` / `evidence`）→ 加进 `render.groups` → `write`。没有 `tier` 或证据指不出来的条目，`check` 会拦。

### 为什么不让 AI"假装人工"去计时

让 Agent 驱动浏览器点一遍来当人工基线，量到的是「Agent 的推理间隔 + 页面延迟」——既不是人类的肌肉/认知时间，也不是自动化接口耗时，**两头都不可比**。改用 KLM（Keystroke-Level Model，GOMS 家族里最底层的一个）：把 UI 路径拆成原子操作，乘公开系数求和。

| 算子 | 含义 | 系数（秒） |
|---|---|---|
| K | 击键 | 0.28（40 wpm 平均打字者） |
| P | 鼠标指向 | 1.10 |
| B | 点击 | 0.20 |
| H | 换手 | 0.40 |
| M | 心智准备 | 1.35 |
| R | 系统响应 | 实测/假设 |

来源：Card, Moran & Newell (1980) CACM 23(7)，三份独立课件与百科条目交叉核对一致；模型预测的 RMSE 约 21%，故结果必须给区间。

```bash
python3 scripts/manual_baseline_model.py            # 两种操作法对比 + 分摊到 100/500 款
python3 scripts/manual_baseline_model.py --checklist # 无写入的 UI 点检清单（不点"开始铺货"）
```

结果见结果表 `人工耗时·KLM 模型估算`：**0.87 分钟/款**（逐个搜索法，±21%），500 款约 7.2 小时。**这个数比直觉小得多，而它恰恰是重要的结论**：

- 作用域只到「货已在采集箱 → 提交 → 核对状态」，不含选品、采集、翻译、修图；拿它跟厂商「30-60 分钟/款」相减是错的。
- 人工耗时里 **约 40% 是在等 ERP 页面刷新**（逐个搜索法）——接口化的收益主要来自把"人等"变成"机器等"，不是省点击。
- 模型是「熟练且无错」的下限，不含犹豫、看错行、弹窗打断、失败返工。所以**"省工时"不是这个项目的主要卖点**：500 款也就 1-3 人天。真正的价值在失败率（17.7% 基线）和可审计性上——这一点必须诚实写出来，不能拿工时讲故事。

### 人工基线怎么采（仍是缺口，工具已就绪）

行业公开口径从 78 秒到 60 分钟/款，差 46 倍，所以**不能拿行业数当自己的基线**——真跑一次才算数：

```bash
python3 scripts/timing_baseline.py start --mode manual --sku 5 --note "1688→轻出海，含翻译，手工点页面"
# ... 在 ERP 页面手工铺完 5 款 ...
python3 scripts/timing_baseline.py stop
python3 scripts/timing_baseline.py report     # 中位数 + 区间；样本 <3 款会警告「不得引用」
```

纪律：同一货源清单、同一账号、同一时段；人工那条链路禁用脚本；报告里必须写明样本量与是否含审核等待。对照数据落在 `benchmarks/manual_timing.jsonl`，填回 `metrics.json → manual_baseline` 后才允许在 README 里出现「效率提升 N 倍」这种话。

## 已知局限

- **下游效果零数据**：239 条已发布记录的回流表里，曝光/点击/订单字段一条没填。没有 T+7 回流，就无法回答"这条流水线到底赚不赚钱"。
- **人工基线仍是模型不是实测**：KLM 估算是下限（0.87 分钟/款，不含错误与中断），要变成实测必须有人真跑一次计时；因此本项目**不用工时倍数讲 ROI**，只讲失败率与可审计性。
- **台账有 23 条 `MANUAL_REVIEW`**：需要人工复核，未归零前不能宣称"全自动"。
- 固定结算价模板不随重量变化，重货会亏；建议按重量分档并用真实结算账单回填校准。
- ERP 接口低频约定：客户端内置 ≥1s 令牌桶，实测快速连打触发 707 限流。
- 铺货目标必须是轻出海商户店（`shopType=SHOPEE_MERCHANT`）；普通站点授权店不参与。
- 台账站点级细分：`distribute` 为整品提交（site 空串），站点状态在 verify 回填，非一站一行。
- **Failure Recovery Agent 本体未实现**：`schemas/` 数据契约与 `recovery_guard` 执行闸门已就绪，RAG 诊断与评估集是下一阶段。

## 附录 A：工程细节

### 目录

```
shopee-dropship-erp-skill/
├── metrics.json                      # ★ 唯一指标真源（README 结果表由它渲染）
├── scripts/
│   ├── metrics.py                    # ★ 指标渲染/校验/重算（render|write|check|refresh）
│   ├── timing_baseline.py            # ★ 人工 vs 自动铺货计时器
│   ├── erp_auth.py                   # Token 统一治理（env→secrets→legacy、JWT exp gate）
│   ├── erp_client.py                 # ERPClient：读写分离重试/结构化错误/限速/日志脱敏
│   ├── erp_api_client.py             # Step3-6 主客户端：token/items/logs/shops/collect/distribute
│   ├── run_batch.py                  # 单批编排（含 task_id 贯通）
│   ├── clean_title.py                # 标题清洗（剔除平台名/跨境行话前缀）
│   ├── repair_safety.py              # 修复安全层：风险分级/纯函数 plan/快照/diff/验证
│   ├── repair_erp_item.py            # 结构修复（5 mode），C 类默认拦截
│   ├── recovery_guard.py             # AI 修复计划执行闸门（白名单/审批位）
│   ├── task_logger.py                # JSONL 链路日志（task_id 还原、敏感打码）
│   ├── published_ledger.py           # 本地已发台账（SQLite 后端，CSV 自动迁移）
│   └── linkfox_demand.py             # 模式B·LinkFox 真实需求选品
├── database/                         # 11 状态任务状态机 + SQLite 台账
├── schemas/                          # Failure Recovery Agent 数据契约
├── benchmarks/industry_baseline.json # 行业人工耗时口径汇编（带出处与可信层级）
├── evidence/e2e_20261130/            # 站点级验收原始产物（已脱敏，供复核）
├── tests/                            # Mock 测试体系（unit/integration，零真实写）
├── docs/                             # ARCHITECTURE / ERROR_HANDLING / RECOVERY_DESIGN / SECURITY / TESTING / CODE_AUDIT
└── references/
    ├── erp-api.md                    # ERP 接口契约、token 维护、已知坑
    ├── api-candidates.md             # 遨虾接口族、字段口径、回退方式
    ├── selection-rules.md            # 红线、打分、拦截自检、失败归因库、站点策略
    ├── linkfox-demand-selection.md   # 模式B 调用契约/预算治理/打分
    └── browser-recipes.md            # 浏览器兜底片段
```

### 流程（6 步，接口直连）

1. **取候选 + AI 判定**：LinkFox 拉 Shopee 真实 listing → `linkfox_demand.py` 红线过滤 + 需求打分（回退模式 A 用 `aibuy_rank_client.py`）；默认口径为新店/新账号（蓝海榜 + MY/PH 两站）。
2. **匹配 1688 现货**：关键词搜 + 图搜并行，按同类硬过滤 → 评分/月销/起订量资格线 → 自动选 1 个最优 offer。
3. **批量采集**：`erp_api_client.py collect --ids <清单>` → 返回成功/失败/跳过，已采集过的幂等算成功。
4. **公共采集箱对账**：`items --ids` 核对条数与货源 ID，拿 `platNumIid` → `numIid` 映射。
5. **去重 + 清洗 + 铺货**：`logs --months 3-6` 与本地台账双重去重 → `clean_title.py` → `distribute --ids`（每批 4 个串行提交）。提交前四道拦截自检。
6. **统计 + 归因**：`logs --months 1 --advice` 输出发布中/审核中/发布成功/发布失败，失败自动对照归因库附加处置建议。

状态口径不可混算：**发布中 / 审核中 / 排队中 = 中间态（不计成功）**；发布成功 = 终态（是）；发布失败 = 终态（否，必须抄录原因）。提交成功率 ≠ 最终发布成功率 ≠ 出单。

### 企业级机制

- **写不重放 + 恢复协议**：写请求超时/限流一律不自动重放，返回 `recovery_required`，走"先查发布记录再决定"的恢复流程（`docs/ERROR_HANDLING.md`）。
- **自动修复安全**：修复前快照 → 风险 A/B/C 分级（C 类默认拦截，须 `--approve`）→ `--dry-run` 只算 diff → 修复后独立业务验证（SKU 完整性/价格映射/图集/库存范围）。**API success ≠ 修复成功**。
- **SQLite 台账 + 状态机**：事务 + 唯一约束防并发重复提交；11 状态转换校验；旧 CSV 首次运行自动迁移（带备份；`PUBLISHED_LEDGER_CSV=1` 应急回滚）。
- **链路追踪**：`database/task_store.py events --task-id T` + `scripts/task_logger.py tail --task-id T` 还原任一商品完整执行链。

### 已实现 / 未实现（勿混用）

**已实现**：统一 Token/Client、写不重放 + 恢复协议、修复分级/dry-run/快照/验证、SQLite 台账/状态机/CSV 迁移、JSONL 链路日志 + 编排层 task_id 贯通、Mock 测试体系、真实环境两批端到端验收（站点级全通过，证据在 `evidence/e2e_20261130/`）、Recovery Agent 数据契约与执行闸门、指标真源与文档一致性闸门。
**未实现**：Failure Recovery Agent 本体（RAG 诊断/评估集）、真实环境超时演练（不可主动制造）、SQLite 台账对 `collect`/`logs` 的全量回填、逐路径回归（当前覆盖 `collect`/`distribute`/`logs` 的 Mock 冒烟）、下游回流数据的自动化采集。
