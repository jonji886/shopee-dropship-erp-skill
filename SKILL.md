---
name: shopee-light-listing
slug: shopee-dropship-erp-skill
version: 2.2.0
displayName: Shopee 轻出海铺货（快递助手ERP跨境版 + LinkFox选品）
summary: Shopee 轻出海铺货全链路技能：接口取候选打分→1688现货匹配→ERP批量采集→铺货提交→发布成功率统计与失败归因闭环，含标题合规闸与红线硬闸
license: MIT
homepage: https://github.com/jonji886/shopee-dropship-erp-skill
tags: [电商运营, 跨境电商, Shopee, ERP, 选品]
description: "Shopee 轻出海铺货实操，仅适用于『快递助手ERP跨境版(erp.kuaidizs.cn) + Shopee轻出海』模式：默认用 LinkFox 直拉 Shopee 真实在售 listing（sold/payment/rating，模式B）取候选（用户指定免费/LinkFox不可用时回退1688遨虾(aibuy)Shopee区域榜单，模式A）→AI按评分规则自动判定最优商品→接口关键词/图搜自动匹配1688现货→ERP接口批量链接采集→公共采集箱接口对账→接口自动铺货至Shopee轻出海→发布记录接口统计成功/审核中/失败与失败原因；支持已发布商品删除重采重发、按新任务逐站验收及浏览器稳健下架。当用户要给Shopee轻出海/Shopee代运营供货铺品、批量上传1688货源到Shopee轻出海、测批量发布成功率、按榜单自动选品采集铺货时使用。不适用于其他ERP、Shopee自营店铺、Lazada/TikTok等其他平台铺货。选品与铺货全自动执行，仅ERP登录/短信验证码/支付由用户接管；硬红线（品牌侵权、动漫卡通/影视IP联名如Hello Kitty/迪士尼/漫威/宝可梦、液体化工、带电、食品保健医疗、宗教、易碎、活体）由AI按标题+主图自动剔除，拿不准的品跳过不发。Step1/2 用只读接口取候选（默认 LinkFox MCP，回退遨虾 mtop）、Step3-6 全部用 ERP 接口采集/对账/铺货/统计（个人低频、复用浏览器登录态不绕登录；collect/distribute 写操作仅提交点名清单）。"
---

# Shopee 轻出海铺货（接口取候选 → 1688采集 → 快递助手铺货 → 成功率统计）

## Overview

在快递助手ERP跨境版内，把1688货源批量铺到 Shopee 轻出海（平台代运营、卖家只供货）。

**统一入口（2026-12-01 起）**：操作优先走 `python3 scripts/sll.py <命令>`（`sll list` 看全部，参数透传底层脚本，退出码语义不变）。
新环境先跑 `./bootstrap.sh` 自检（零凭证），要验证闸门是否正常用 `sll demo --case ip-redline`。
**规则改 `rules/failure_taxonomy.toml` 与 `rules/redline.toml`，不要改脚本里的常量**——改完必须跑 `sll eval` 与 `pytest`。

链路分段：
- **Step1 取候选（默认模式B·LinkFox）**：用 LinkFox MCP `youying/shopee/getProductInfos` 直拉 Shopee 真实在售 listing（含 `sold`/`payment`/`rating`），跑 `scripts/linkfox_demand.py` 打分出候选；契约见 `references/linkfox-demand-selection.md`。用户要求免费链路或 LinkFox 不可用（未授权/积分耗尽）时回退模式A：用 `scripts/aibuy_rank_client.py` 匿名拉遨虾榜单（见 Step 1A）。
- **Step2 匹配1688现货（只读接口）**：对候选用遨虾接口关键词/图搜检索1688现货，导出匹配清单；个人只读、低频、不转售，接口细节见 `references/api-candidates.md`。
- **Step3/4/4.5/5/6 采集/对账/铺货/统计（ERP接口）**：用 `scripts/erp_api_client.py` 直连快递助手ERP后台接口完成链接采集提交（collect，写操作）、采集箱对账（items）、发布记录去重/统计（logs）、店铺预查（shops）、铺货提交（distribute，写操作）；登录态复用浏览器 JWT（`qnquerystring` 头认证），比浏览器点击更快更准；接口细节见 `references/erp-api.md`。
- **Step3-6 兜底（受控浏览器 `bu`，`import aha_browser_use as bu`, `plane="bu"`）**：接口失效/改版/风控时回退浏览器（采集/对账/去重/铺货/统计对应 `browser-recipes.md` 第3/4/7/5/6节），不绕登录、不写账号密码。

接口失效或被风控时，Step1/2 回退 `references/browser-recipes.md` 第1/2节，Step3/4/4.5/5/6 回退第3/4/7/5/6节。

## 适用范围（模式绑定）

**本 Skill 只适用于一种模式：`快递助手ERP跨境版（erp.kuaidizs.cn）+ Shopee 轻出海（平台代运营、卖家供货）`。**

- **适用**：（默认）LinkFox 拉 Shopee 真实在售 listing / （回退）接口拉遨虾榜单 → AI自动判定最优 → 接口检索1688现货自动匹配 → 1688链接采集 → 公共采集箱对账 → 自动铺货至Shopee轻出海 → 发布记录统计成功率。
- **不适用**（会因页面/URL/选择器不同而失效，不得直接套用）：
  - 其他ERP（甩手、芒果店长、店小秘等）；
  - Shopee 自营店铺直接上架（非轻出海代运营模式）；
  - 其他平台铺货（Lazada、TikTok Shop、Amazon等）；
  - 除 LinkFox `youying/shopee`（默认候选源）与遨虾(aibuy，回退候选源，须带 `bizType=ERP&customerId=kdzhushou` 参数）之外的选品来源。

所有 URL、选择器、结算价模板、成功率口径、失败归因都基于该模式实测；换模式时需重做链路适配，不能只改参数。

## 候选发现上游：两种模式（决定 Step1 从哪来货）

本 Skill 的"取候选"上游有两种，互斥二选一，**默认模式B**，下游 Step2-6 不变：

- **模式B·LinkFox 真实需求（默认，付费/积分）**：用 LinkFox MCP 直拉 Shopee 真实在售 listing（含 `sold`/`payment`/`rating`）作为候选发现源；详见 Step 1 与 `references/linkfox-demand-selection.md`，处理脚本 `scripts/linkfox_demand.py`。
- **模式A·遨虾榜单（免费、回退）**：仅当用户明确要求免费链路，或 LinkFox 不可用（连接器未授权/积分耗尽/接口报错）时使用；见 Step 1A，用 `aibuy_rank_client.py` 拉遨虾/Shopee 区域榜单（供给侧快照，无 Shopee 真实销量）。

**为什么默认 B**：原链路（selection-rules 7.4）自陈"下游 Shopee 实时需求数据本链路口径没有"，长期用知虾/海鹰 CSV 白名单代理需求；LinkFox 返回的是逐商品真实 Shopee listing 级销量/销售额/评分，直接补上缺口，且比关键词白名单更贴近"这个品在 Shopee 真有人买"。A 链路"供给侧盲选"已被实测证伪（224 个已上架品零出单）。成本不构成理由：一批检索 ≈8 次调用，实测积分消耗可忽略。

**预算治理（模式B 硬约束）**：LinkFox 列表/明细均为积分计费，且其 Skill 规定"不自动换词/换站/翻页/重试、列表转明细需确认"。本 Skill 下游是全自动，冲突解法＝**任务级预算授权**：用户声明 `LF_BUDGET` 则按其执行（如"MY、PH 各 1 次 list，不调 detail"）；**未声明时用默认预算**——按目标站（默认 MY+PH）每站白名单词各 1 次 list、不调 detail（实测一批 ≈8 次调用、成本可忽略，2026-11-20），开工时告知用户一次即可，预算内自动执行，预算外停下一步确认。LinkFox 不可用（未授权/积分耗尽/连续报错）→ 报告缺口，经用户同意后回退模式A。

**动作分层（全自动选品铺货，仅登录类人工接管）：**
- **AI自动（Agent直接做，不再停下来问人）**：拉候选（默认 LinkFox 需求数据，回退遨虾榜单）、按评分规则判定最优商品、红线自动剔除、倒挂/拥挤自动过滤、接口匹配1688现货、采集、对账、勾选店铺、沿用模板、提交铺货、发布记录统计。
- **硬红线自动阻断（不发布，直接跳过该品）**：品牌侵权、动漫卡通/影视IP联名（Hello Kitty/迪士尼/漫威/宝可梦/奥特曼等）、液体/膏体/化工、电池/带电、食品/保健/医疗、宗教敏感、超重易碎、活物种苗、多规格组合品（卷材/管材/多尺寸类，SKU价差必超7倍）；规则见 selection-rules.md。**三处必查（2026-12-03 BR 事故后强化）**：标题、SKU 规格名（`skuName` 与 `valueName` 双字段）、主图 OCR 文字，共用 `rules/redline.toml` 的 IP/品牌/借势三组；只查标题等于没查。命中或认不准的品跳过，不提交。
- **人工批准（默认代码级拦截，非人工显式授权不得执行）**：C 类结构修复（single_tier/price_cap/unify_pic，删SKU/改层级/抹变体映射）——`repair_erp_item.py` 默认拒绝（退出码 2），仅编排链（run_batch `--yes` / recollect_republish `--execute` 已代传 `--approve`）或人工单独确认影响面后显式加 `--approve` 才执行；AI 不得自行扩大 `repair_safety.ALLOWED_FIELDS`。
- **人工接管（Agent不得代做）**：ERP登录、短信/验证码、支付。

**接口使用约定（Step1 默认 LinkFox / 回退遨虾 + Step2 遨虾 + Step3-6 ERP）：**
- 只读命令（items/logs/shops）个人选品/对账、低频（脚本内置间隔：遨虾 ≥0.6s、ERP ≥1s），不批量抓取、不转售数据；collect/distribute 为写操作，仅对用户明确点名的 Step2 清单执行，不扩大范围。
- 遨虾接口无 Shopee 销量/GMV/评分/关键词趋势（模式A 因此为供给侧盲选，仅作回退）；1688月销是供给侧热度，不等于下游好卖，不得据此推断出单。需求侧信号在默认链路里由 Step 1（模式B）的 LinkFox listing 级 `sold`/`payment`/`rating` 提供。
- ERP 接口复用浏览器登录态 JWT（`qnquerystring` 头 + `appType:3`），不绕登录。token 治理见 `references/erp-api.md` 第1节：会话启动先与浏览器对账（换账号即停），再用只读接口做服务端探活（exp 未到不等于有效），703 时作废缓存后强制刷新，绝不拿失效 token 重试。
- **写操作恢复协议（代码级强制）**：collect/distribute/update 等写请求超时或返回 707 一律**不自动重放**（服务端可能已生效），先查 `logs`/`items` 对账确认实际状态再决定下一步（详见 `docs/ERROR_HANDLING.md`）；只读请求才允许重试。
- 接口为未公开内部 mtop/HTTP、无SLA、前端改版会断；报错即回退浏览器兜底，不要反复硬刷。

## 执行前约定

- **开工前先跑 `python3 scripts/health_check.py`**（2026-11-19 新增）：接口契约/token/前端版本指纹/数据账本一次性体检，FAIL 修复后再开工；接口变版要在开工前发现，不是铺到一半才发现。
- **接口取候选/采集/对账/铺货（Step1-6）**：Step1 默认（模式B）先读 `references/linkfox-demand-selection.md`，回退（模式A）与 Step2 先读 `references/api-candidates.md`、Step3-6 先读 `references/erp-api.md`，按脚本命令执行；只读命令不写、不提交、不转售，collect/distribute 仅对用户点名清单执行。
- **浏览器（各步兜底）**：始终先 `bu.snapshot()` / `bu.find()` 观察拿到 ref 再动作；导航或翻页后旧 ref 失效，必须重新观察。
- 所有 ERP 页面都是登录态 + 前端动态渲染。遇到 `blocked=auth`、跳转登录页、验证码，**立即** `interaction.request_action(type="browserControl")` 请用户接管，不要文本求登录、不要绕登录。
- 不存储、不输入任何账号密码；登录态由用户在浏览器里完成。
- **【批量铺货纪律·2026-12-01】目标 ≥10 款一律走 `scripts/run_batch.py` 一键编排，禁止 Agent 手工串 20+ 个临时脚本。**（2026-12-03 补充：必须传 `--category-map` 或 `--category-default`，否则编排链会在 Step5 铺货提交处直接退出；两类参数已由脚本透传给 distribute。） 脚本已内置：候选打标排序→选品闸→collect→对账→**用 ERP 真 picUrl 打标**→prepublish_guard→自动修规格名/价差/标题→换候选自愈→逐站验收→自动计时。2026-12-01 MY50 任务手工串脚本跑 86 分钟，其中约 24 分钟纯属"闸门拦下→人工找 offer→重采重发"的返工循环，正是脚本已自动化的部分。仅当用户明确要求调试单步、或脚本接口失效时才手工执行对应子命令。
- **【候选余量纪律·2026-12-01】** 因发布合规判定只能在 collect 后（真图/SKU/价差），选品池要预留淘汰余量：`run_batch --count N` 的干净候选池应 ≥ N×1.3（脚本替补池已按 30% 预留）。候选挖尽就如实停在合格数，**不放宽红线凑数**——40 款干净可发优于 50 款含 10 款带风险（下架/扣分成本远大于 10 款铺货收益）。
- 结算价模板（默认 `来源价×150% + 3.00 − 0.00`，2026-11 校准口径；旧的按比例 130% 再 +5.00 元模板已废弃）由用户在ERP内预先配置，本流程沿用，不每次重算；依据见 selection-rules.md 第四节。

## 产能分层（Hero / 长尾，2026-11-19 新增）

> **依据**：官方新卖家激励任务三要求"在轻出海店铺成功发布 500 个商品"、任务二"结算价不高于国内前台到手价"（Shopee 官方公众号，2026-09-01~12-31 有效）；官方三个爆单案例全部靠量——单品上架 3-4 分钟/款、先 100 款试水再扩 500+ SKU、2000+ SKU 选品即测款。**当前单品全流程（清洗+LLM改写+品类复检+图片分级+多闸门）的成本远超该节奏，500 款目标数学上不可达**（tiktok-light-listing 重构前同款死法：单品全流程导致两周只铺 3 款）。
> **原理**：标题改写/图片修复是 **hygiene 杠杆**（防 319E 下架、防发布失败），必须全量；但它们是防损失不产生订单。**growth 杠杆是款数×结算价竞争力**（平台管投放），只把边际投入给被回流数据证明的品。

- **长尾档（默认，每批 80-90%）**：
  - 走：Step4.6 `clean_title` + `title_compliance` 硬闸（退出码 1 弃）→ `img_grade` D/C 级**优先换干净 offer**（不跑 aidge 修图）→ `fix_stock` → `prepublish_guard` → distribute。
  - 跳过：Step4.7 LLM 语义改写三件套、`aidge_client` matting/remove、`market_scan`/`settlement_grade` 深度体检（类目级体检 Step0.5 仍必做，那是批次级不是单品级）。
- **Hero 档（每批 10-20 款）**：全流程含 Step4.7 三件套 + aidge 修图 + `settlement_grade` 调价体检。
  - **入选资格（数据说话，不凭感觉）**：T+7/T+20 有成交；或 ERP 报表显示利润为正；或用户点名。曝光仅作归因参考、不作升档依据（2026-12-03 起）。仅凭"我觉得这个标题差"不给升档。
  - 升档动作：Step4.7 语义改写 → 「在线商品」编辑抽屉改线上标题 → 继续走 T+20 回流。
  - **Hero 修图 SOP（2026-11-26 P0-2 定稿，纪律移植自 TikTok 实测）**——仅当干净替代 offer 与图集内挑图都不可行时才修：
    1. `aidge_client.py remove --url <图> --non-object 3,4 --out <本地>`（0.025元/张；实测全清）或 `matting`（换白底 0.002元/张；⚠️挂架/场景图慎用，会把非商品元素抠掉）。
    2. **转存**：Aidge 结果链约 7 天过期（OSS 签名链），必须 `python3 scripts/erp_upload.py <修复图本地文件>` 转存 ERP OSS 拿永久直链——**禁止把 aidge_data 临时链直接回写采集箱**（发布后 7 天图裂）。
    3. **回写**：`update_erp_item.py` 写 itemImgs/picUrl（传 URL 数组；URL 必须真实可达）。**修复回写后禁止重采**——collect 幂等拉回 1688 原图会覆盖修复结果（2026-11-26 修正旧文档"remove 后重采"的矛盾口径）。
    4. **复检五条款**（目视修复结果）：①文字清除完整 ②无中文残留 ③无幻觉注入字 ④无旧 URL/水印残留 ⑤商品本体未被改动。过 → 用图；不过 → **补刀限 1 轮**；仍不过 → 弃图（回退换源），不无限返修。依据：自建抹除实测"文字清除率 100% 但画面可用率仅 40%"（evidence/mainimage_audit），修图永远优先于换源是错的——换源才是第一解。
    5. 图片级 IP 红线不因修图豁免：印花本身是 IP 形象的图，擦字救不回，直接弃。
- **批次节奏对齐官方考核**：长尾档按 ≤3 分钟/款的节奏排产（官方工厂案例口径）；**店铺在售商品数 <100 时只铺不杀**（100 是官方任务五最低档门槛，低于此数一切 kill 判定无意义），≥100 后才按 kill 阈值清理。

## 工作流（Step 0.5 类目体检 + 6 步，标注自动化边界）

### Step 0 登录检查（人工接管，进入Step3前做即可）
- Step1/2 接口取候选匿名即可，不需要登录。到 Step3 进 ERP 前，导航快递助手ERP任意页面，若被重定向到登录页或 `blocked=auth`，调用 `interaction.request_action(type="browserControl")` 请用户登录；返回后重新 `bu.snapshot()` 验证登录态再继续。

### Step 0.5 类目跨境可行性体检（**新铺类目 / 诊断零单必做，先于任何选品**）

> **2026-11-17 教训**：先做了三轮选品（榜单 → 1688 匹配 → 闸门 → 价格带），最后才查"类目跨境份额"，发现 27% 库存压在**中国跨境仅 3%** 的家居收纳里，前面全白做。**顺序错，后面全错。**

- 每类目 1 次 LinkFox list：`youying/shopee/getProductInfos`（`soldMin=100` / `orderBy=sold` / `pageSize=100`）。
- **必须拆口径**：`cbOption=1` 只代表跨境，含印尼等邻国。算份额要用 `shopLocation` 含 `China`/`中国大陆` 计数（实测服饰 10 条"跨境"里只有 2 条是中国发货，用错口径会把 8% 读成 38%）。
- **必须选对词**：从目标品标题抽形态词，查完看 TOP100 是否覆盖目标形态，覆盖率 <50% 换词重查（实测 `kitchen cleaner` 只覆盖清洁剂，差点把整个厨房类目误判为不可做；换 `ice cube mold` 后中国跨境 15%，结论反向）。
- **三条否决条件**可直接外推，不必每次查：大件/体积件、有尺码（服装鞋）、低值耗材 → 中国跨境基本无位置。
- 中国跨境份额 <10% → 该批商品直接进入下架/不铺流程，**不做选品、不做 1688 匹配、不做调价**。
- 已测类目基准表（发饰/宠物/制冰盒/服饰/收纳/清洁布）、输出模板、常见误判清单见 `references/market-viability.md`。
- 一键体检：`python3 scripts/market_scan.py --file demand_data/linkfox_<site>_<kw>.json --csv ./entry.csv`（详见 References）。

### Step 1（默认·模式B）LinkFox 真实需求发现

> 默认候选入口。除非用户明确要求免费/遨虾链路，或 LinkFox 不可用（未授权/积分耗尽/接口报错），一律走本步；此时跳过 Step 1A 的遨虾榜单，两者互斥，下游 Step2 一致。用户点名"用榜单/免费选品"才走 Step 1A。

- Agent 调 LinkFox MCP `mcp__linkfox__proxy_call` → `toolName: youying/shopee/getProductInfos`（`station`/`keyword`/`soldMin`/`orderBy=sold`/`orderByType=DESC`/`page=1`/`pageSize`），把返回体存 `demand_data/linkfox_<site>_<kw>.json`（契约见 `references/linkfox-demand-selection.md`）。
- 跑 `python3 scripts/linkfox_demand.py --site <站> --kw <词>`：标题级红线过滤（品牌/IP/授权字样）→ 真实需求信号打分（sold/payment/rating/ratings/price/skuNumber）→ 输出 `demand_data/lf_candidates.json`+`.csv`（按 score 降序，仅 passed）。
- **主图级 IP 核查（Agent 必做，脚本扫不了图）**：对 `lf_candidates.csv` 每条候选的 `imageUrl` 用视觉确认无知名角色印花/造型，命中或拿不准保守跳过，不进 Step2。
- **站点对齐**：`station` 只取 `erp_api_client.py shops --platform shopees` 确认的轻出海开放站，否则选出来没店可铺。
- **预算纪律**：在 `LF_BUDGET` 内执行；列表空/报错即停报，不自动换词/放宽/翻页/重试；`shopee/product/detail` 任何调用单独确认、单次一链接。
- 输出喂 Step2：用 `title` 抽核心词 → Step2 `search --keyword`；用 `imageUrl` → Step2 `search-image --image-url`。

### Step 1A（回退·模式A·遨虾榜单，免费）接口拉榜单 + AI判定最优商品（全自动，不停下问人）
> 仅当用户点名"用榜单/免费选品"，或默认 Step1（LinkFox）不可用（连接器未授权/积分耗尽/接口连续报错）并经用户同意回退时执行；否则跳过本步。
- 用 `scripts/aibuy_rank_client.py`：`sites` 选站点 → `tabs` 选榜（热销/飙升/新品）→ `categories` 逐层选类目(L1/L2/L3) → `items` 分页导出候选 CSV/JSON。命令与字段见 `references/api-candidates.md` 第2节。
- **榜单默认口径（新店/新账号，2026-10 更新）**：默认选 **飙升榜 `overseas_soaring_list` ＋ 新品榜 `overseas_new_product_list`**（抓刚起量的潜力款，避开已成红海的热销品）；热销榜 `overseas_hot_selling_list_v1` 仅作风向验证。用户明确要求跟热销时除外。
- **输入参数组（Step1 可选，缺省用默认口径，规则见 `references/selection-rules.md` 第七节）**：`--strategy newbie|volume|premium|custom`（默认 `newbie`，展开站点组合：新手=**MY+PH**、放量=ID+VN、精品=SG+TH/MY、自定义=用户站点列表）、`--market blue|red|balanced`（默认 `blue`：蓝海=飙升+新品、红海=热销+飙升、均衡=三榜合并）、`--price-band <客单价带>`、`--budget <数量/预算>`、`--cats <类目白名单>`（默认 空=高需求白名单：手机配件/女装/美妆个护/配饰/轻小家居收纳，排除包装/胶带卷材/汽配）、`--weight-max <kg>`（默认 1.0，轻小件优先）。用户显式指定参数即覆盖默认口径；未指定按第七节映射展开执行。站点/榜单/类目仍按脚本参数切换，策略只决定"拉哪些站点×榜单×类目的组合"。
- 站点/榜单/类目通过参数切换，不存在浏览器 `back` 丢状态问题；每榜封顶约500条，`cateId` 与 `cateLevel` 必须同层。
- **AI 自动执行筛选与打分（规则见 `references/selection-rules.md`），不向用户请求确认：** 注意：本链路接口无 Shopee 销量/关键词搜索量（供给侧盲选），Step1 打分须叠加 selection-rules 第二节"需求侧信号门槛"——默认守高需求类目（手机配件/女装/美妆个护/配饰/轻小家居收纳），排除包装/胶带卷材/汽配，否则易重蹈"224 个已上架品零出单"覆辙。
  1. 按 rankId 去重；
  2. 硬红线自动剔除（品牌侵权、动漫/卡通/影视IP联名、液体化工、带电、食品保健医疗/宠物粮、宗教、易碎、活体），标题+主图双查，命中或认不准直接跳过；
  3. 自动剔除倒挂（下游人民币价 ≤ 1688同款中位价）、同款数≥3000 极度拥挤、平价微利；
  4. 按毛利空间（下游价/中位价倍数）、同款数适中区间、类目安全度打分，取最高分的 1 个（或按任务指定数量）进入 Step2；
  5. 在结果里记录选定理由（分数、关键数值），但不暂停等待人工拍板。

### Step 2 接口检索1688现货 + AI自动匹配（全自动，不停下问人）
- 对 Step1 选定的候选（默认来自 `lf_candidates.csv`：用 `title` 抽核心词、`imageUrl` 作图搜；回退模式A时来自榜单候选，用 `oppImageUrl`）：`search --keyword` 与 `search-image --image-url` 并行取1688候选，字段：offerId、起批价、1688月销、评分、起订量、供应商、标准offer链接。用法见 `references/api-candidates.md` 第3节。
- **AI 自动匹配，不取第一条：**先过IP/品牌红线（读offer标题+主图+SKU规格名，命中知名卡通/影视IP或"正版/联名/授权"即跳过，认不准也跳——**2026-12-01 教训：IP 字样常只出现在 SKU 名（如"哆啦A梦款"）而标题干净，漏检=白跑一轮 collect+distribute**；**主图目视顺带查第三方平台标识**——词/图检索候选标题带"跨境/亚马逊"的 1688 品，主图常直接印 amazon logo（TikTok 侧 VERIFIED 同款货源），Shopee 封面禁他平台标识）；**同一次看图顺带判定 `is_collage`（主图是否多商品宫格拼图，官方封面硬规则禁——拼图 offer 可保留但候选清单 collage 列记 1，铺货前从该 offer 图集挑单品图换封面；⚠️抠图对拼图无效）**；再按同类核对（标题/图与榜单品同类）、月销降序、评分≥4.0、起订量低、现货优先打分，自动选 1 个最优 offer；无合格候选则跳过该榜单品并记录原因，不强行发。
- **【图片选源·软参考，2026-12-01 修正】**候选 offer 定稿前跑 `python3 scripts/img_grade.py urls --file <候选URL清单>`（本地 OCR，零成本），结果落 `erp_data/img_grade_url.json`，用于**选源排序**（A/B 级优先、D 级排后、同级按销量降序）。**⚠️ 不要把它当发布硬闸**：imageUrl 是 1688 搜索结果图，**发布用的是 collect 后 ERP 采集的详情页主图 picUrl，两者实测 16/16 不是同一张图**。2026-11-26 曾把 `select_gate img_cn` 升级 FAIL，导致双重错误——误杀"搜索图脏但采集图干净"的品，又给"搜索图 A/B=可发"的假安全感（MY50 中 16 款采集后被判中文返工）。**2026-12-01 已降级为 WARN，不再阻断 collect**；`select_gate` 的 `img_cn` 只提示、不淘汰。发布图的**唯一硬闸**是 collect 后 `prepublish_guard` 对 ERP 真实 picUrl 的现场判定（D 级 FAIL，换 offer 或 Hero 修图）。同关键词有 A/B 级货源可优先换，但勿因搜索图脏就弃品。
- 记录标准格式URL：`https://detail.1688.com/offer/<offerId>.html`，累积成清单交给 Step3。
- 接口失效时回退 `references/browser-recipes.md` 第1/2节（浏览器切榜、点"找同款"提offer链接），匹配判定规则不变。

### Step 3 批量链接采集（接口优先，浏览器兜底）
- **【前置硬闸·必跑】collect 前必须过选品闸门**（2026-11-12 新增，治"门槛写在文档里没执行"）：
  ```bash
  python3 scripts/select_gate.py --init-template        # 首次生成候选模板 erp_data/selection_candidates.csv
  # 回填 offerId,title,priceLow,priceHigh,category,note（可选 domestic_front_price/opp_rmb_price 锚点列）后：
  python3 scripts/select_gate.py --csv erp_data/selection_candidates.csv [--market-map mm.json]
  ```
  退出码 **0** 才允许把 offerId 交给本步 collect；退出码 **1 禁止采集**。闸门机器校验：来源价≥2元、SKU价差≤3倍（官方全托管口径）、红线词（IP/品牌/液体化工/带电/食品保健/宗教/活体）、二维规格词（卷材/磅数分档）、包装/汽配默认禁入、**需求侧关键词命中**（自动叠加 `demand_data/whitelist.json` 白名单；无需求证据不铺，`--no-demand-gate` 跳过须在 note 写明理由）、**结算价竞争力闸（2026-11-19 新增，官方任务二口径）**：结算价(priceLow×1.3+5) ≤ 国内前台到手价（`domestic_front_price`），缺时用代理口径 结算价+8 ≤ 站内同款中位价人民币（`opp_rmb_price`，Step2 match 的 oppRmbPrice 可经 `--market-map` 注入）；**两个锚点全缺默认 FAIL**（无市场锚点不铺，`--no-price-gate` 跳过须 note 说明），规则见 selection-rules 8.3；**imageUrl 列查图集账本：D 级=WARN 降权（2026-12-01 修正，imageUrl 是 1688 搜索图非发布用的 ERP 采集图，实测 16/16 不同图，不再阻断 collect；发布图硬闸在 collect 后 prepublish_guard）、C 级=提示瞄一眼促销字；collage 列 WARN 提示拼图封面（官方封面禁多商品拼图，从图集挑单品图换封面，勿用抠图）**。历史教训：339 条发布记录里 92 款来源价<2元、44 款标题带行话全是门槛没被代码拦住漏进来的。脚本纯本地只读，图片级 IP 红线仍需人工/多模态复核。
- **接口（默认）**：Step2 清单即 offerId，直接提交 `python3 scripts/erp_api_client.py collect --ids <逗号分隔>`（或 `--ids-file <清单文件>`，每行一个，支持纯ID/CSV首列/1688链接；单批≤500自动分批）。输出「成功 X、失败 Y、跳过 Z」，对应页面"本次共采集N个"口径。命令见 `references/erp-api.md` 第3节。
- 失败的逐条核对 offerId（多为无效/已下架链接）后重试或剔除；**已采集过的 offerId 接口幂等算成功**，不会重复入库。
- **浏览器兜底**：接口报错/改版时进「商品采集-链接采集」页，textarea 粘贴URL（Enter换行，单次最多500），点"开始采集"，代码见 `references/browser-recipes.md` 第3节。

### Step 4 公共采集箱对账（接口优先，浏览器兜底）
- **接口（默认）**：`python3 scripts/erp_api_client.py items --size 100 --out ./erp_data`，或只查本次清单 `items --ids <本次货源ID逗号分隔>`；拿返回的 `platNumIid`(货源ID) 与 Step2 清单核对条数与ID一致；不一致先补齐/剔除再铺货。命令与字段见 `references/erp-api.md` 第3节。
- 采集箱内已存在的货源ID不重复粘贴、不重复采集。
- **浏览器兜底**：接口报错/改版时进「公共采集箱」核对，代码见 `references/browser-recipes.md` 第4节。**注意浏览器默认"未认领"筛选会隐藏已认领商品，先删筛选tag再查询。**

### Step 4.5 去重检查（接口优先，提交前最后一道）
对 Step2 清单逐个过两道去重，命中即从铺货清单剔除，不重复上架：
1. **ERP发布记录比对（接口优先）**：`python3 scripts/erp_api_client.py logs --months 3-6 --ids <本次货源ID逗号分隔>`（或全量 `--months 3-6`），取返回的全部历史货源ID（**任意状态**：发布成功/审核中/发布中/发布失败都视为已提交过；中间态也算占用，避免审核期误重发）。命中的剔除。命令见 `references/erp-api.md` 第3节；接口失效时回退 `references/browser-recipes.md` 第7节。
2. **本地已发台账比对**：`scripts/published_ledger.py check --ids <本次offerId逗号分隔> --ledger ./aibuy_data/published_offers.csv`，OCCUPIED 命中的剔除，只对 FREE 的继续。**后端已升级 SQLite（2026-11-30，首次运行自动迁移旧 CSV 并备份；应急回滚 `PUBLISHED_LEDGER_CSV=1`）。口径变更：FAILED（发布失败）不再占用可重提，仅 submitted/审核中/发布中/排队中/发布成功视为占用（旧版任意状态都占用）。**
3. **跨链接同款**：标题归一化（去规格/促销/品牌词）后近似、主图雷同、同款中位价接近的，只保留打分最高的1个，其余剔除。
- 两道都放行的清单才交给 Step5；提交成功后用 `published_ledger.py append` 把本次 offerId 写回台账（CLI 与输出行格式不变，写操作已落 SQLite 并带事务/唯一约束，重复 append 幂等跳过）。
- **例外**：用户明确要求重发已发布过的缺站/失败品时，不对旧采集箱身份反复 distribute，走 Step 5.5 的“删除旧身份→重新采集”流程。

### Step 4.6 标题清洗（接口直连，全自动，不暂停问人）
- **背景**：1688 货源标题常自带"跨境/外贸/亚马逊/ebay/速卖通/海外代购/原单尾单"等营销前缀。这些词在 Shopee 端有两个问题：①其他平台名（亚马逊/ebay 等）违反 Shopee《跨境卖家政策指引手册》1.1.1.4"关键词/品牌、属性滥用"，首次下架、再犯删除扣分；②"跨境/外贸"是中国卖家行话，本地买家从不搜，却堆在标题前 30 字符（吃 70% 搜索权重），把核心词挤出去。
- **接口（默认）**：对 Step4.5 放行的清单逐条清洗标题
  `python3 scripts/clean_title.py clean --num-iid <ERP内部ID>`（单条）
  或批量扫采集箱：`python3 scripts/clean_title.py clean-all --out ./erp_data`。
  自动剔除：平台名（亚马逊/Amazon/ebay/Etsy/wish/速卖通/AliExpress，任意位置）+ 行话前缀（跨境/外贸/出口/海外/原单/尾单/专供/代发，仅开头连续）+ **营销/时效/风格词（热销/爆款/新款/2024新款/ins风/韩国网红/高级感/百搭…，任意位置，词表同源 `rules/redline.toml` 的「标题营销/时效/风格词」组）**；保留产品词（90L/大容量/材质/品类名）。
- **先 dry-run 看效果**：`--dry-run` 只显示不写入，确认清洗规则不误删产品词后再正式执行。
- **【新增·2026-11-17】品类堆叠检查（clean_title 之后必跑，治 319E 下架）**：`clean_title.py` 只清平台名和行话，**管不了品类堆叠**——1688 标题天生把"发夹/发饰/头饰/刘海夹"全写上，直译上线就被判 [319E] Keyword Spam（TH 站实测已下架一个品）。改完标题后再过一道：
  ```bash
  python3 scripts/title_compliance.py --num-iid <ERP内部ID> --suggest   # 查原题并出单品类中文草稿
  python3 scripts/title_compliance.py --lang th --text "<目标语标题>"     # 目标语复检（中文干净≠泰/越干净）
  python3 scripts/title_compliance.py --csv ./erp_data/items.csv --col title  # 批量
  ```
  退出码 **1 = 有 FAIL（≥2 个不同品类词，或同一品类词出现 ≥3 次，或含品牌/借势词，或含营销/时效/风格词），禁止 distribute**。规则与本案复盘见 `references/listing-compliance.md`。
  **2026-12-01 收紧**：阈值从 ≥3 改为 **≥2**（TH 站 8 封 319E 邮件实证 2 个品类词即被判）；新增 `BRAND_RISK`（品牌名 + 小香风/同款/原版等借势写法），词表唯一真源=`rules/redline.toml`，与选品闸共用。
  **2026-12-03 新增 `TITLE_HYPE`**：`热销/爆款/新款/2024新款/ins风/韩国网红/高级感/百搭…` 命中即 FAIL（官方禁主观性言论/促销信息/无关词，且占前 30 字符权重位）。`select_gate` 扫全部红线组、`title_compliance` 与 `prepublish_guard` 显式扫同一组——**前置三闸同步拦截，不允许"先发再改"**。
- **线上标题边界（重要）**：ERP 采集箱标题改干净后，**已发布到 Shopee 站点的线上标题不会自动同步**（distribute 是创建新任务不是更新已有商品）。
  **要改线上标题，走「Shopee轻出海-在线商品」行内「编辑」抽屉**（2026-11-17 实测路径）：`在线商品` → 目标行右侧「编辑」→ 弹「编辑商品」抽屉 → 「基础信息」改「商品标题」（上限 60 字符）→ 保存。该抽屉**可改**：标题/描述/描述图/主图；**不可改**：商品编码、商品视频、尺码表、**规格名、规格值**、包装重量尺寸（横幅明写，输入框灰置）。保存不产生新的发布任务（`logs` 不会多一条），属"更新"不是"重发"。
  → 规格名/规格值要改，只能在**上架前**于采集箱修（`fix_sku_names.py`），或去 Shopee 站点后台编辑选项；线上已发布的改不了。
- **被平台判违规时不要用重发替代改标题**：distribute 会造出其余 6 站的重复 listing，旧违规品仍在、定级不回滚。顺序：线上改（在线商品编辑抽屉 / Shopee 后台「การละเมิด」页）→ 采集箱同步改。见 `references/listing-compliance.md` 第 4 节。
- **批量清洗注意**：35 条以上批量跑时，queryDetailByNumIid 连续调用会触发后端静默限流（返回空 data）；脚本已内置 2s 间隔 + 失败自动重试 1 次，仍失败的条目用 `update_erp_item.py update --num-iid <ID> --erp-code <code> --title "<新标题>"` 独立进程补跑。

### Step 4.7 标题语义改写（LLM 改写 + 机器过闸，2026-11-17 新增；**仅 Hero 档，长尾档跳过**）

> 为什么要它：Step4.6 的规则清洗删不掉品类堆叠，而"这到底该叫抓夹还是发夹"是语义判断，规则做不了。
> 但模型改写会引入两个新风险——**编造属性**（毛绒→羊羔绒）和**删过头**（卖点丢光）。所以是"改写 + 过闸 + 写回"三件套，过不了闸一律不写。
> **产能分层（2026-11-19）**：三件套是单品边际质量投入，只给 Hero 档（回流数据证明的品）用；长尾档靠 `title_compliance` 硬闸兜住 319E 风险即可。

```bash
# 1) 出任务（含 prompt、原标题、规格名）
python3 scripts/llm_title_rewrite.py plan --ids-file ./erp_data/new_ids.txt --out ./erp_data
# 2) Agent 逐条按 prompt 改写，产出 erp_data/rewrite_results.json：{"<numIid>": "<新标题>"}
# 3) 机器过闸
python3 scripts/llm_title_rewrite.py verify --tasks ./erp_data/rewrite_tasks.json \
        --results ./erp_data/rewrite_results.json --out ./erp_data
# 4) 写回采集箱（默认 dry-run；--apply 才真写，内部调 update_erp_item.py batch）
python3 scripts/llm_title_rewrite.py apply --tasks ./erp_data/rewrite_tasks.json \
        --results ./erp_data/rewrite_results.json [--apply]
```

- **五道闸**（`verify` 退出码 1 = 有 FAIL，禁止写回）：①品类词 ≤1；②中文 ≤35 字（>45 判 FAIL）；③数字集合 ⊆ 原标题（18件套不许变 12 件）；④字符覆盖率 ≥75%（防整段新编），新增材质/功能词（羊羔绒/真丝/加厚/防水…）直接判 FAIL；⑤复用 `title_compliance` 的平台名/行话/品牌 IP 判定。
- **模型由 Agent 或外部 API 提供**，脚本不内置 LLM 调用；要无人值守跑批在 `plan` 产物上加 adapter 即可，校验逻辑不变。
- **中文干净 ≠ 译文干净**：写回后用 `title_compliance.py --lang th/vi` 对译文再检一遍（实测「头饰」被译成 `ผ้าโพกศีรษะ`＝头巾，凭空多一个品类）。
- 规则、提示词、失效模式见 `references/title-rewrite-spec.md`。

### Step 5 自动铺货提交（接口直连，全自动，不暂停问人）
- **【新增·2026-11-17】库存归一（distribute 前必做）**：1688 来源库存常是百万级（实测 988 万），Shopee 限 0–500000，沿用会整品失败或站级失败。**库存不需要真实值**（轻出海出单后才采购，数字只作"可售"标记），统一写 9999：
  ```bash
  python3 scripts/fix_stock.py --source-ids <本次货源ID逗号分隔> [--dry-run]
  ```
  先 `--dry-run` 看会改多少个 SKU，确认后去掉。脚本会 query 完整 DTO → 改 `skus[].quantity` → 整包提交 → 回读验证标题未被误改（**只传最小字段会被后端当新建商品**）。
- **【前置硬闸·必跑】distribute 前必须过发布闸门**（2026-11-12 新增，治"发布后才被平台打回"）：
  ```bash
  python3 scripts/prepublish_guard.py --source-ids <本次货源ID逗号分隔> --out ./erp_data
  # 或 --source-ids-file <清单文件>
  ```
  退出码 **0** 才允许 `distribute`；退出码 **1 禁止提交**。逐品拉采集箱详情本地预检（实测 157 个站点级失败全部可预判）：SKU数>0 / 规格名归一化唯一且≤20字符（治"规格选项名称重复"+翻译失败，命中→先跑 `fix_sku_names.py`）/ 属性层数≤2 / 价差≤3倍 / 库存 0–500000 / 标题无行话平台名（命中→`clean_title.py`）/ 主图非 sorry 占位 / **主图无中文（`pic_cn_text` FAIL，2026-11-19 图片语言策略：复用 `img_grade.py` 本地 OCR 分级，优先换干净 offer，救不回走 `aidge_client.py remove` 后重采）**。**2026-12-01 前移新增 FAIL（实测返工教训）**：规格名 IP 红线（`sku_ip_redline`，标题干净但 SKU 名带迪士尼/哆啦A梦等，词表复用 select_gate.REDLINE，命中弃品）、同层级变体图混用（`variant_pic_partial`，部分选项有图部分没图必报"图片数量不等于选项数量"整品 fail，常见缺图源=占位客服 SKU）；WARN 不阻断：标题>45字符（VN 翻译风险）、主图含英文/大段文字（C 级，瞄一眼是否促销字）、变体图不在主图集（`unify_pic` 属 C 类高风险修复：会损失变体区分度，代码级默认拦截，须确认影响面后 `repair_erp_item.py --approve` 才执行）、规格名长同构机翻撞名风险（`name_translation_collision_risk`：≥10 选项且平均 ≥8 字符时点名 `fix_sku_names --unique-suffix` 预防——中文唯一≠译文唯一，733744765017 首轮 6/7 站败于此）。报告落 `erp_data/prepublish_guard_report.json`。
- **【2026-12-03 新增·类目必填】distribute 前必须备好 `--category-map`**：ERP 前端「一键批量铺货」会先弹「确认商品类目」，为每个店铺选到叶子类目才允许提交；旧接口直连写死 `categoryIds:[], categoryNames:[]`，Shopee 自动归类，实测 PH 站 2 件商品（945072330682 手机壳、947245899330 鸭嘴夹）被判 `Wrong Product Category` 搜索降权，且顶层 status/7 站状态全 success，事后才发现。**无映射即拒绝提交，不许空数组蒙混**。映射 JSON 格式：`{"<货源ID>":{"categoryIds":"101,102,103","categoryNames":"配饰,发饰,发夹"}}`（前端 Cascader 的 `join(",")` 口径）。当前账号 `categoryTree`/`syncCategory` 实测返回空/异常，类目 ID 从铺货弹窗人工读取，不要编造。已上线商品改类目走 Shopee 卖家中心/ERP 在线商品编辑，不能用重发替代。
- **接口（默认，写操作）**：对已通过 prepublish_guard 且备好类目映射的货源ID清单提交
  `python3 scripts/erp_api_client.py distribute --ids <本次货源ID逗号分隔> --category-map ./category_map.json --out ./erp_data`。
  命令内置：采集箱按货源ID取 `numIid`（铺货接口必须用 ERP 内部ID）→ 自动预查并默认选**首个有效轻出海商户店**（`shopType=SHOPEE_MERCHANT`，与浏览器弹窗默认一致）→ 构造 `distribItemVos` → 每批4个串行提交 `POST /item/distribute/batchPublish`。返回 `success` **仅表示请求被接受，不证明新任务已创建**；必须查 logs 出现新 `taskId/platformItemId`，再查逐站状态。无新任务且该货源曾发布过时，按 Step 5.5 处理，不重复提交旧身份。
- 需要指定店铺时 `--shop <轻出海商户店sellerId>`；传普通站点授权店会警告（不参与轻出海铺货，任务不会正常发布）。店铺可用 `shops --platform shopees` 预查（输出含轻出海商户店数）。
- **提交前拦截自检（全自动，命中即剔除/重采/改配置/清洗标题，不提交）**：按 selection-rules 四附四道关卡执行——①选品价差预检（第一节第9条/第三节第4条，卷材/多尺寸/磅数分档类直接换品；标题含"可定制/印logo/刻字"的过四附关卡1可定制品三道检查——规格/模式/交付，定制驱动品跳过、能力标签品按标准款卖）；②采集后主图防盗链/404 检查（sorry 占位图、高度<32、404 先重采刷新再铺；**描述图接口取不到，此类失败后直接换同款，重采幂等不刷新**）；③库存统一写 9999（`fix_stock.py --source-ids`，**不要沿用来源库存**——1688 常是百万级、Shopee 限 50 万，实测此坑导致整品 FAIL）；④标题清洗（Step4.6，剔除平台名+行话前缀）。实测近1个月35条失败中21条（60%，含图片伴生记录为71%）可在此拦下。
- 结算价模板、库存、发货方式沿用 ERP 已保存配置，不每次重算、不暂停确认（接口不传 `publishConfig` 即用默认）。
- **浏览器兜底**：接口报错/改版时进公共采集箱，按货源ID精确搜索并校验结果行包含目标ID后才勾选；禁止勾选默认列表第一行。点"铺货至Shopee轻出海" → 弹窗自动勾选首个轻出海店铺 → 沿用模板 → 点"开始铺货"。UI 返回成功同样不等于创建新任务，仍须查 logs。仅登录/验证码/支付转人工接管。

### Step 5.5 已发布商品重发（fresh identity，写操作）
- 同一货源曾发布过时，旧采集箱 `numIid` 可能被静默去重；换 erpCode、API/UI 重复铺货、下架旧品后再提交均不能替代本流程。
- 先按 `references/republish-fresh.md` 在公共采集箱精确删除旧身份，再跑 `python3 scripts/recollect_republish.py --ids <货源ID> --out ./erp_data` 做只读预检；旧身份仍存在会中止。**`--execute` 时必须同时传 `--category-map <json>` 或 `--category-default '1,2,3|手机配件,手机壳,保护套'`**（2026-12-03 起 distribute 已 fail-closed 拒空类目）。
- 预检通过后加 `--execute`：重采取得新 numIid → 重新清洗标题/规格名/价差/库存 → 逐品 guard → 仅提交 PASS 项。重采会丢失旧修复，禁止复用旧修复结论。
- 默认先确认新品任务和在线状态，再处理旧品；下架不等于删除，“产品重复”需另行定位重复 listing。

### Step 6 发布记录统计（接口优先，终态需等待）
- **接口（默认）**：`python3 scripts/erp_api_client.py logs --months 1 --out ./erp_data`，输出按货源ID逐条归类 + 状态分布 + 失败原因（`status`：success=发布成功、fail=发布失败、processing=发布中、examine=审核中）。统计口径见下；命令见 `references/erp-api.md` 第3节。
- **⚠️ 逐站点真监控（必做，漏看会误判"全成功"）**：首次发布可用 `python3 scripts/erp_api_client.py sites --months 1 --ids <本次货源ID> --out ./erp_data`；**重发必须用** `python3 scripts/verify_publish.py --ids <货源ID> --start "<本次开始时间>" --out ./erp_data`，有新品映射时再加 `--platform-map <json>`。`logs` 顶层 success 不代表逐站成功；`sites` 按货源ID会混入新旧任务，不能单独作为重发验收。`verify_publish` 输出独立时间戳目录的 `acceptance.csv/json`，全部站点 SUCCESS 才算全站成功。
- **失败自动归因（推荐）**：`python3 scripts/erp_api_client.py logs --months 1 --advice --out ./erp_data`，失败记录自动对照 selection-rules 第五节归因库，附加「严重度/处理建议」列（整品失败=弃品换单规格、可重试=改后重提、单站点=忽略或补站点、撞红线=剔除）；未收录的抄录原文人工归因，CSV/JSON 同写。
- **失败处置策略（按归因级别处置，不要全部进编辑页改；Shopee 校验的是提交的规格/图片/库存数据，改 1688 原品无效，除非重采同步）**：整品失败（规格价差>3倍）→ 直接弃品换单规格offer，不编辑；图片防盗链/404 → 重采刷新即可，不是商品问题；规格结构缺漏（属性为空/层级超2层/映像错乱）→ 编辑采集箱商品规格后保存重提；单站点（层变体名重复）→ 可忽略或补该站点重提；原因为空 → 打开 ERP 发布记录页人工查该货源ID站点级状态再归因，勿盲目重提。判定细则见 selection-rules 第五节处置时机速查。
- **浏览器兜底**：接口报错/改版时进「Shopee轻出海-发布记录」按货源ID逐条归类，代码见 references/browser-recipes.md 第6节。
- 审核/上传为异步，现场等待不改变终态；记录初始快照，告知用户稍后刷新复核（**`sitePublishStatusList` 异步回填，提交后等 5–10 分钟再查才是终态**）。
- 终态回来后用 `published_ledger.py status --ids <offerId> --status 发布成功/发布失败` 更新台账；发布失败的按归因库处理，不在台账里自动删除（SQLite 后端下 FAILED 记录保留但不再占用，可重提；状态转换由 `database/state_machine.py` 校验，非法流转拒绝写入）。

### Step 6.5 T+7 / T+20 数据回流 + 入池体检（必做，否则无法放大赢家/淘汰僵尸品，2026-11-12 新增；2026-11-19 加入池体检）
**回流不再是"记得就填"**：排期与到期提醒已脚本化（`scripts/backflow.py`，离线台账，不联网）。
```bash
python3 scripts/backflow.py sync --logs ./erp_data/publish_logs.csv   # 登记新发布成功品，自动排 T+7/T+20 复查日
python3 scripts/backflow.py due                                       # 只看订单字段；曝光缺失标 UNAVAILABLE，不产生逾期
python3 scripts/report_import.py --input <报表.csv> --stage t20 --dry-run   # ERP 毛利润报表 → 台账（先预览）
python3 scripts/report_import.py --input <报表.csv> --stage t20        # 确认后写入
python3 scripts/backflow.py mark --source-id <货源ID> --stage t20 --data-source erp_report --orders 0 --profit -12.5
python3 scripts/backflow.py judge --dry-run                            # 先预览，不写台账
python3 scripts/backflow.py judge                                      # 订单优先三态判定
python3 scripts/backflow.py stats                                      # 判定分布 + 赢家清单 + 官方 KPI 对齐
```
- 数据仍要人工从 **Shopee 轻出海卖家后台（商品表现/生命周期看板）** 抄（无接口），但不用再记哪天该看哪款。
- **【2026-12-03 事故修复】判定阈值改为订单优先三态**：T+7/T+20 有成交→**放大**；T+20 明确 0 单 + 曝光≥100→**培养**；T+20 明确 0 单 + 曝光<100→**kill**；T+20 明确 0 单但**无曝光数据**→**未判_保留**（禁止 kill）；订单字段为空→**待回流**（曝光不能替代订单做决策）。
  - 事故证据：旧规则把 250 款全空台账判成 **250 kill**（`judge` 把空串 `''` 当 0）。回归锁见 `tests/unit/test_backflow_judge.py`。
  - **曝光退出判定链**：Shopee 卖家后台登录不可用时曝光不可得，一律标 UNAVAILABLE，**绝不填 0**。填 0 会把未入池误判成已入池低曝光。
  - **主数据源改为 ERP 跨境版** `#/cross/report/grossProfit`「按订单商品」维度（订单数/销量/订单金额/成本/利润/利润率），比曝光更贴近业务目标；`data_source` 列记录来源（erp_report / shopee / none）。
- **纪律教训（2026-11-12 实测）**：241 款发布成功品从未做过任何回流复盘，`backflow.py sync` 首跑即揪出 300+ 逾期未填——"铺完就不管"是零出单后无法归因的直接原因。

**入池体检（2026-11-19 新增，移植 tiktok 破零三闸；原"疑未入池"观察规则提前到上架后 48h 强制体检）**：
```bash
python3 scripts/backflow.py index-due          # 上架满 48h 未体检清单（退出码 1 = 逾期）
python3 scripts/backflow.py index --source-id <货源ID> --site my --found yes|no \
        --keyword "<核心词>" --exposure-7d <后台近7天曝光>
python3 scripts/backflow.py index-stats        # 入池率分布 + 待换主图重收录清单
```
- 判据：出单是结果，**入池是唯一能控的过程指标**（T+2 体检 → NOT_POOLED 换主图强制重收录 → 48h 复验；POOLED_LOW_EXPOSURE → Hero 档候选补词根；PARTIAL_INDEX → 只改标题别动主图）。
- 曝光主判据从后台抄；核心词搜索验证可用 LinkFox `youying` 按词搜（积分计费、不翻页，判读看该 listing 存在与而非排名——新品零销量按 sold 排序搜不到属正常）。
- **官方新卖家激励 KPI 对齐（stats 已内置）**：任务三 500 款（台账累计对照）、任务五 预售占比<10% / 30天未完成率≤3% / 30天订单>5单（无接口，后台人工核查，见 selection-rules 8.2/8.4）。

## 状态口径（务必区分，不可混算）

| 状态 | 性质 | 是否计入成功 |
|---|---|---|
| 发布中 / 审核中 / 排队中 | 中间态 | 否 |
| 发布成功 | 终态成功 | 是 |
| 发布失败 | 终态失败 | 否，需记原因 |

- **接口接受率** = 返回 HTTP success 数 / 提交数；不等于任务创建率，更不等于发布成功率。
- **最终发布成功率** = 发布成功数 / 提交数（等平台审核后才可得）。
- **出单** 是更后置的真实订单结果，与发布成功率无关，不得用"铺完"推断"会出单"。

## 已知坑与规避（实测沉淀，必读）

| # | 坑 | 规避 |
|---|---|---|
| 1 | **监控盲点**：`logs` 顶层 `status=success` 只代表"刊登任务提交成功"，轻出海把商品分发到 7 站（BR/MX/MY/PH/TH/TW/VN）独立二审，**站点级失败只写在 `sitePublishStatusList`，顶层仍 success**。只看 `logs` 会误判"全成功" | 发布后必跑 `sites` 命令查逐站状态（`sitePublishStatusList`），不要只看 `logs` |
| 2 | **站点数≠选品站**：轻出海商户店默认全 7 站分发，失败集中在难站 **BR/MX/VN**（葡/西/越语校验最严、翻译服务不稳），目标站 MY/PH 反而稳 | 选品/铺货按"全站最严"准备；难站失败要有补站重提预案，不要以为只铺 MY+PH |
| 3 | **多规格品站级失败**：手机绳/穿戴甲/发夹等多规格品推 BR/MX/PH/VN 报"规格选项名称重复"（变体名去重失败）。根因＝1688 规格名长且同构（30 个 SKU 共享长前缀），机翻超选项名长度被截断→译文撞名 | 发布前 `prepublish_guard.py` 拦截；修复用 `fix_sku_names.py`（剥公共前后缀→去装饰符→唯一短名≤20字符，两处字段按 vid 同步）；难站（BR/MX/VN）豁免多规格或换单规格 offer |
| 4 | **VN 翻译失败**：VN 站常见 `Name/Option name translate failed`（翻译服务瞬时失败，长堆词标题/超长选项名更易触发） | `prepublish_guard.py` 对标题>45字符 WARN、选项名>20字符 FAIL；补站重提 VN 视为瞬时错误；发布前精简标题与规格名降触发率 |
| 5 | **状态异步回填**：`sitePublishStatusList` 在提交后数分钟才回填，刚提交就查会全空/全 SUCCESS | 提交后等 5–10 分钟再查 `sites` 终态，别立刻下"全成功"结论 |
| 6 | **ERP token 过期**：`exp` 到期后用 `sites`/`logs` 返 703 | 跑查询前先 `token check`；过期**自动**走 `erp_api_client.py` 内置刷新链（本机 Chrome 落盘扫描，升级为 `erp_token_grab.py` 完整 LevelDB 解析器：snappy 解压 + UTF-16LE 解码，2026-11-19 移植自 tiktok——旧裸 regex 对 Session Storage 必然匹配不到，这正是本坑长期存在的原因）；Chrome 里 ERP 标签已关时扫不到 → 重新登录一次 ERP 再跑 `python3 scripts/erp_token_grab.py --save`（写入 `~/.workbuddy/secrets/erp_qnquerystring`，600），仍失败才回退浏览器 |
| 7 | **distribute/UI success 但无新任务**：同一采集箱身份已发布过会被静默去重 | 查新 taskId/platformItemId；无则删除旧采集箱身份后重采，勿换码反复提交 |
| 8 | **重发按货源ID验收混入旧任务** | 用 `verify_publish.py` 限定新任务时间窗/platformItemId |
| 9 | **下架旧品仍报产品重复** | 下架≠删除；定位重复 listing，勿盲目重发 |
| 9b | **品牌借势 → 定性假冒（比 319E 重一级）**：1688 写「小香风」→ 机翻成 `Phong Cách Chanel` → VN 判 `BPPB - Hàng giả/nhái`（2026-12-01 实测）。原 `redline.toml` 品牌表只有 6 个冷门牌，Chanel 完整穿过三道闸 | ①`rules/redline.toml` 已补 91 个品牌 + 21 个借势词（小香风/同款/原版/正品/高仿），选品闸与标题闸共用这一张表；②标题出现品牌/借势=FAIL，**优先级高于 319E**（假冒会累计扣分，319E 只下架）；③改法同 319E，但必须在平台给的最后期限前完成 |
| 9c | **阈值过松导致整批炸弹**：原 `SPAM_MULTI` 阈值 ≥3，2026-12-01 铺的 30 款发饰 **30/30 全部命中**（4–6 品类词），当天就被平台批量判 319E | 阈值已收紧到 **≥2**；铺货前 `title_compliance` 退出码 1 一律不放行，不要用「先上再说、错了再改」赌平台巡查周期 |
| 10 | **浏览器误选/假下架/超时重放** | 行内ID校验+真实菜单点击+搜索复查+进度文件；超时先查台账 |
| 11 | **静默少图（第三方整图过滤）**：ERP/插件类"AI 采集优化"按词过滤是**整图丢弃**不是擦字，命中后无提示、无序号区分，图集变少但界面不报 | 采集后立刻 `erp_api_client.py imgcheck --snapshot` 记基线，铺货前 `imgcheck` 比对；**picUrl≡itemImgs[0]（231/231 实测），不能用 picUrl 判断首图是否被换** |
| 12 | **标题品类堆叠被判 [319E] Keyword Spam 下架（2026-11-17 TH 实测）**：1688 标题天生写"发夹/发饰/头饰/刘海夹/礼盒"，直译上线＝一句话报 4–5 个品类，Shopee 判"标题含指向其他商品种类的词，或同种类用超 3 次"。`clean_title.py` 只清平台名和行话，**管不了这一类** | ①上架前：Step4.6 之后必跑 `title_compliance.py`（退出码 1 禁止 distribute），中文干净后**再按目标语复检**（「头饰」机翻成 `ผ้าโพกศีรษะ`＝头巾）。②已下架：在「在线商品」行内**编辑抽屉改标题**（可改），规格名改不了；**不能靠重发**（造其余 6 站重复 listing）。详见 `references/listing-compliance.md` |
| 13 | **机翻把颜色名译成别的商品**：韩粉→`แป้งเกาหลี`（韩式粉饼）、雪芽→`สีสโนว์บัด`、雪牙→`ฟันหิมะ`。`prepublish_guard` 的 ≤20 字符只防"撞名"，防不了语义错乱 | 规格名上线前**逐个核对目标语语义**，颜色规格只许写颜色＋包装形态；`title_compliance.py --skus` 可扫出规格里的品类名词 |
| 14 | **`updateErpItemByNumIid` 写后回读有延迟**（2026-12-01 实测）：改完规格名 2s 回读仍是旧值，`fix_sku_names.py` 误判"写未生效"，把 `recollect_republish` 卡在 `BLOCKED: fix_sku_names 失败`，实际已写成功 | 已修：回读改为轮询 4×6s，只有持续未变才判失败。手工排查时用 `queryDetailByNumIid` 间隔 ≥10s 复核，别信第一次回读 |
| 15 | **公共采集箱已无行内"删除"按钮**（2026-12-01 改版）：行操作只剩「搜1688同款/认领」，`browser_collection_delete.py` 找行内"删除"文字必然 `no_delete_button` | 改走：去「未认领」筛选（下拉里取消勾选该来源）→ 按货源ID查询 → 勾**表头全选框**（行级复选框坐标不稳）→ 点「批量删除」→ 确认弹窗点「确认」。删完用 `items --ids` 验 total=0 |
| 17 | **标题干净 ≠ 商品干净；SKU 名与主图文字才是侵权高发区**（2026-12-03 BR 店 jingshan_shop.br 收到整店侵权警告）：231 条在线品标题 0 命中，12 条在 SKU 名（`KT/Kitty/轻松熊/克罗心/水冰月/小香风/爱马仕橙/蒂芙尼蓝`），另 1 条 SKU 名带 `KT`、2 条在主图 OCR（`网红同款/高端原版定制`）共 15 条下架。三处闸门口径不一致是根因 | ① 词表唯一真源 `rules/redline.toml`，`rules_loader.redline_text_hits()` 三处共用；② `title_compliance.check_skus()` 命中 `SKU_REDLINE` FAIL；③ `prepublish_guard` 扫三组 + `skuName` + 主图 OCR（`pic_text_redline`）；④ 收到侵权警告按 `references/listing-compliance.md` 第 1.3 节处理；⑤ **下架不等于删除**，ERP 无在线商品删除接口，不要声称已删除 |
| 16 | **BR 站"注册ID"属性必填**（2026-12-01 实测）：发饰类 6/7 站成功后，BR 单独失败于「"注册ID"属性为必填项」。这是巴西本地强制资质字段，非规格名/图片问题 | 无真实注册资质不要伪造。按单站点失败处置：接受 6/7，或补齐真实资质后整品重发 |

> 根因归类（12 个站点失败实测）：多规格品的"规格选项名称重复"（BR/MX/PH/VN，7 次）+ VN 站"标题翻译失败"（瞬时，5 次）。两者都在选品/铺货阶段可前置规避。

## 耗时基线与优化（2026-12-01 MY50 实测）

> 目标 50 款、实铺 40 款、全流程 86 分钟。逐阶段原始数据见 `run_my50_1201/timing.jsonl` 与 `耗时与优化报告.md`（本次工作区）。用作后续批次对标。

| 阶段 | 实测 | 性质 |
|---|---:|---|
| Step1 LinkFox 拉数+打分 | 4 min | 创造结果 |
| Step2 1688 匹配（词搜+图搜） | 3 min | 创造结果 |
| Step2 图片分级 | **26 min** | ⚠️ 浪费：对 1000+ offer 全量打标，15 min 那轮因顺序错中止 |
| 闸门→采集→清洗→库存 | 12 min | 创造结果 |
| 补货换 offer 循环（2 轮） | **24 min** | ⚠️ 浪费：搜索图打标≠采集图，26 款采集后才被判中文 |
| 铺货+逐站验收+台账 | 6 min | 创造结果 |
| 决策/返工/脚本调试 | 11 min | 部分可避免 |

**第一性原理结论**：决定能否发布的信息（真实主图、SKU 规格、价差）只在 collect 后才存在，故发布硬闸必须全部后置到 collect 之后一次性并行执行。本次把图片硬闸装在信息产生上游（Step2 搜索图），必然漏检 + 必然返工。

**已落地改动（2026-12-01）**：
1. `select_gate.py` `img_cn` FAIL→WARN——消除"验证错误对象"的误杀与假安全感。
2. `run_batch.py` 替补池 12→`ceil(N×0.3)`——预留淘汰余量，避免候选挖尽。
3. 本文件加入"批量必走 run_batch"与"候选余量"纪律。

**预期优化后**：批量走 run_batch 自愈 + 硬闸全后置，同规模批次可从 86 min 压到 ~35-40 min，首次铺货合格率从 56% 提到接近 100%（不合格项在 collect 后一次性剔除，不进入 distribute）。

**未做（防过度优化）**：批量写接口替代逐条 2s 限速（改 ERP 客户端风险大于收益，收益仅 ~5 min/批）。

## References
- `references/market-viability.md`：**Step 0.5 类目跨境可行性体检**——跨境口径（`cbOption` vs `shopLocation`）、选词三步法、必看四组指标、三条否决条件、已测六类目基准表、价格带与定价模板的对齐算法、输出模板与误判清单。新铺类目或诊断零单前先读。
- `scripts/market_scan.py`：**Step 0.5 类目体检工具**——读 `demand_data/linkfox_*.json`，一次输出：双口径跨境份额（cbOption vs shopLocation=China，含差值告警）、价格带×销量、形态词频、评价效率、可切入位（中国跨境+sold200-5000+评价≤800）、否决条件命中提示、**价格带↔定价模板可行性（反解来源价，为负即"数学上做不了"）**。头部强制打印 markup/fx 未验证假设。`--csv` 可直接导出可切入位。
- `scripts/settlement_grade.py`：**在售商品结算价分级**——读 `online_onsale_*.json`，按 `前台价=(结算价+markup)/fx` 分 L0–L4，给出反解来源价、SKU 价差>3倍告警、以及"目标前台价→需结算价→需来源价"的调价可行性。**报告头强制声明 markup 与 fx 是假设而非平台真实值**。
- `scripts/match_guard.py`：**1688 匹配质量校验**——英文/本地语标题的形态词（bow/claw/pearl/acrylic…）必须在中文 1688 标题里有对应词，否则标 `suspect`；同 offerId 被多条候选命中标 `dup` 并保留最优。`--strict` 把部分缺失也算不通过。实测 16 条匹配抓出 4 条需复核（含 3 条肉眼错配）。
- `references/title-rewrite-spec.md`：**标题语义改写规范**——7 条硬约束（单品类 / 中文 ≤35 字 / 不新增事实 / 不丢关键事实 / 禁平台名行话 / 禁 IP / 语序正常）、可直接复用的改写提示词、6 类已知失效模式（编造材质、数字漂移、删过头、中文干净译语脏、过度营销、长度膨胀）、流程与边界。Step4.7 前必读。
- `scripts/llm_title_rewrite.py`：**改写 + 过闸 + 写回三件套**（`plan` 出 prompt／`verify` 五道机器校验／`apply` 默认 dry-run，`--apply` 调 `update_erp_item.py batch` 写回采集箱）。不内置 LLM 调用，模型由 Agent 或外部 API 提供。Step4.7 用。
- `references/listing-compliance.md`：**线上 listing 合规手册（关键词堆砌 319E / 机翻陷阱）**——本案复盘（TH 站 4–5 品类堆叠被判下架）、机器可判规则表、SKU 机翻错译案例（韩粉→แป้งเกาหลี）、修复流程（Shopee 后台「การละเมิด」页改，**禁止用重发替代**）、各站经验与处置清单。改标题/收到违规邮件时必读。
- `scripts/title_compliance.py`：**标题/规格名合规硬闸（319E + IP/假冒，纯本地只读）**——按"≥2 个不同品类词 / 同一品类词 ≥3 次"判 FAIL，附包装词、营销泛词、长度检查；`check_skus()` 对 SKU 名扫 `rules/redline.toml` 三组（IP/品牌/借势），命中 `SKU_REDLINE` FAIL（2026-12-03 BR 事故）；`--suggest` 出单品类中文草稿（需重新翻译，不替代人工）。支持 `--num-iid`（拉 ERP 采集箱）与 `--lang zh|th|vi`。退出码 1 = 禁止 distribute。Step4.6 之后跑。
- `scripts/rules_loader.py::redline_text_hits()`：**红线匹配唯一实现**——select_gate / title_compliance / prepublish_guard 共用，IP/品牌/借势三组同源；改词只改 `rules/redline.toml`，不要在各脚本各写一份。
- `references/api-candidates.md`：Step1/2 只读接口说明、命令、字段、口径警告与回退方式。取候选前必读。
- `references/erp-api.md`：Step3-6 ERP 接口（采集提交/采集箱/发布记录/店铺/铺货提交）契约、token 维护、命令、已知坑与回退方式。采集/对账/去重/统计/店铺预查/铺货提交前必读。
- `references/selection-rules.md`：AI自动剔除的红线清单、Step1打分规则、Step2同类自动匹配规则、结算价说明、失败原因归因库、第七节=站点策略映射与输入参数组默认口径（--strategy/--market 等）。判定前必读。
- `references/browser-recipes.md`：bu 代码片段；第1/2节为遨虾接口失效兜底，第3-7节为 ERP 采集/对账/铺货/统计/去重比对兜底（Step3-6 默认走接口，接口失效时用），执行时复制并按当前页面调整。
- `references/off-shelf.md`：在线商品浏览器下架闭环（精确映射→行内ID校验→真实菜单点击→搜索复查→进度恢复）。下架低价/倒挂/零出单商品时必读。
- `references/republish-fresh.md`：已发布商品静默去重排查、公共采集箱精确删除、重采重发、按新任务逐站验收与产品重复处置。重发前必读。
- `scripts/aibuy_rank_client.py`：Step1/2 只读客户端（纯标准库）。
- `scripts/erp_api_client.py`：Step3-6 ERP 接口客户端（纯标准库；含 collect/distribute 写操作命令与 `imgcheck` 巡检）。token 子命令：`status`（source/userId/exp/浏览器一致性/服务端探活）、`sync`（浏览器同步，换账号需 `--force`）、`set/check/decode`。会话启动统一走 `erp_auth.TokenManager` 对账 + exp gate + 服务端探活。
- `scripts/erp_token_grab.py`：**ERP 登录 JWT 自动抓取（2026-12-01 加固）**——Chrome 所有 profile 的 Session/Local Storage LevelDB 解析（snappy 解压 + UTF-16LE 解码，裸 grep 必然失败的坑就是它解决的）；已知键名优先，兜底按 ERP 域名命名空间 + JWT 结构扫描，前端改键名也不会断。`--save` 写入 `~/.workbuddy/secrets/erp_qnquerystring`，`--check` 顺带探活鉴权。前提：Chrome 里 ERP 处于登录状态；过期后重新登录一次再跑。依赖 `pip install cramjam`。
- `scripts/health_check.py`：**开工前接口契约 smoke test（2026-11-19 移植自 tiktok 哲学，只读）**——`runtime/token/erp/frontend/gate/data` 六组检查：cramjam、secrets token 剩余天数、ERP 只读鉴权 + 轻出海商户店在场（distribute 前置）、前端版本指纹（变版即 WARN，回归 items/logs/batchPublish）、select_gate 模板常量漂移提醒 + whitelist、backflow 列契约 + index_check + 候选锚点列。FAIL 退出码 1；`--skip-net` 离线可跑。**每次开新任务前先跑一遍**（治"铺到一半才发现接口改版"）。
- `scripts/fix_stock.py`：**库存归一（distribute 前必做）**——把采集箱 `skus[].quantity` 统一写 9999（1688 来源常为百万级，超 Shopee 上限 50 万，沿用会整品 FAIL）。query 完整 DTO → 改库存 → 整包提交 → 回读验证标题未被误改。`--dry-run` 先看影响面。
- `scripts/off_shelf_api.py`：**接口批量下架（含排队容忍与状态验收）**——输入 numIid，预检（默认只读）→ 分批提交 → 轮询（容忍 `progress=0` 数分钟）→ 重拉 onsale 计数逐条验收；内置"任务未结束不重投"与"不信 total 只用本页条数"。`--execute` 才真下架。2026-11-17 实测 50 品 failSize=0。
- `scripts/off_shelf.py`：批量下架工具（建立货源ID→platformItemId映射，输出供UI操作的平台ID列表）。
- `scripts/update_erp_item.py`：采集箱商品编辑（query/update/batch 改标题；batch 读 csv: numIid,erpCode,new_title，内置限速+回读验证）。发布失败需改标题时用。
- `scripts/clean_title.py`：标题清洗（单条 clean / 批量 clean-all；自动剔除平台名亚马逊/ebay/速卖通等**任意位置**+行话词**批发/现货/可定制任意位置**（机翻 wholesale/in stock 是官方禁词）+行话前缀跨境/外贸/出口/原单等仅开头连续+孤立连接字清理；支持 --dry-run；写回采集箱并回读验证）。Step4.6 用。
- `scripts/fix_sku_names.py`：**规格名精简去重**——治"规格选项名称重复"与"Option name translate failed"。剥公共前后缀→去装饰符→唯一短名≤20字符，两处字段按 vid 同步；中文唯一但机翻后仍撞名时加 `--unique-suffix`，给规格名稳定数字前缀。`fix` 单品，`fix-all --fails-csv` 批量（先 dry-run）。
- `scripts/select_gate.py`：**collect 前选品硬闸（2026-11-12 新增，纯本地只读）**——候选 CSV 过闸：来源价≥2元、价差≤3倍、红线词、二维规格词、包装/汽配禁入、需求关键词命中（叠加 `demand_data/whitelist.json`）；候选 CSV 可加 `imageUrl` 列，按 `erp_data/img_grade_url.json` 账本提示图集 D/C 级（WARN，引导换干净货源）。`--init-template` 出模板；退出码 1 = 禁止 collect。移植自 tiktok-light-listing 的"门槛必须代码化成退出码"哲学。
- `scripts/img_grade.py`：**图集四级打标（2026-11-19 图片语言策略）**——A白底无字/B有背景无字/C含英文大段字/D含中文。本地 Vision OCR + 白度统计，零 API 成本；`main` 模式打存量（erp_data/img_grade_main.json 账本，P0 用），`urls` 模式打候选清单（img_grade_url.json 供 select_gate 查）。4 张标定图实测判级正确。
- `scripts/aidge_client.py`：**阿里云 Aidge 图片处理客户端（2026-11-19 接入并实测）**——凭证走 Skill 根 `.env`（AIDGE_ACCESS_KEY_ID/SECRET，已 gitignore）；`matting` 抠图换白底 0.002元/张、`remove` 消除中文/水印 0.025元/张（枚举模式 `--non-object 3,4` 实测全清）、`batch` 批量抠图。POP V3 签名、QPS 限流内置、结果自动落盘 aidge_data/。**结果链约 7 天过期，Hero 修图必须接 erp_upload.py 转存（见「Hero 修图 SOP」）**。
- `scripts/erp_upload.py`：**ERP 官方图片上传通道（2026-11-26 自 tiktok 移植，同源同鉴权）**——getUploadPolicy + OSS 表单直传，回读 SHA-256 核验；修复图转存永久直链用；`--verify <url> <local>` 校验公网可达。
- `scripts/prepublish_guard.py`：**distribute 前发布硬闸（2026-11-12 新增）**——逐品拉采集箱详情预检 SKU数/规格名唯一≤20字符/层级≤2/价差≤3/库存0-500000/标题行话/主图防盗链/**主图无中文（pic_cn_text FAIL，账本缺条目时现场下载分级并回写 img_grade_guard.json）**。退出码 1 = 禁止 distribute；报告落 `erp_data/prepublish_guard_report.json`。
- `scripts/backflow.py`：**T+7/T+20 数据回流台账 + 入池体检（2026-11-12 新增，2026-12-03 改订单优先三态，离线）**——`sync/due/mark/judge/stats` 五命令 + `index/index-due/index-stats` 三命令；从 publish_logs.csv 自动排期；**due 只看订单字段**（曝光缺失标 UNAVAILABLE 不算逾期）；judge 缺数据绝不 kill（支持 `--dry-run`）；上架 48h 入池体检在曝光不可得时只用 `--found` 搜词判，UNKNOWN 可接受。数据主源为 ERP 跨境版报表（见下）。
- `scripts/report_import.py`：**ERP 跨境版销售毛利润报表 → backflow 台账（2026-12-03 新增）**——容错识别中英文表头（货源ID/商品ID、订单数、销量、利润、销售额），先按货源ID精确、再按商品名唯一匹配，歧义跳过不猜；只更新台账已有行；命中写 `data_source=erp_report`；支持 `--dry-run`、`--stage t7|t20`。取数位置：`#/cross/report/grossProfit` → 「按订单商品」。
- `scripts/published_ledger.py`：Step4.5 本地已发台账（check/append/list，纯标准库）。
- `scripts/repair_erp_item.py`：发布失败商品结构修复（`--mode`：fill_pic 给缺图属性补主图 / fix_imgs 删宽高比越界图 / single_tier 规格层精简到1层并同步清 skuPropertyList / price_cap 删极端价格SKU压价差≤3倍 / unify_pic 变体三图字段统一主图，会损失变体区分度；`--keep-title` 防标题被原样回写）。安全层（2026-11-30 起代码级强制，见 `scripts/repair_safety.py`）：
  - **全模式支持 `--dry-run`**：只拉详情→算 diff→跑验证，不写任何接口；正式修复前先 dry-run。
  - **风险分级**：fill_pic=A（低风险，直接可执行）、fix_imgs/title=B（改字段，diff 自动留痕）、single_tier/price_cap/unify_pic=C（删SKU/改层级/抹变体映射）——**C 类默认拦截，必须显式 `--approve`**；编排链 run_batch `--yes` / recollect_republish `--execute` 已代传（视为用户批次级授权）。
  - **修复前自动快照**：原始 DTO 落 `erp_data/repair_snapshots/`（剔除认证字段，不覆盖历史），并写 `repair_diff_*.json`；回滚=用快照 original_dto 走 update_erp_item 整包回写。
  - **修复后强制验证**：提交后回读 `validate_repair`（SKU数/映射/价格/图集独立业务校验，API success ≠ 修复成功），验证不过=非零退出且禁止进入发布。
  - **退出码**：0 成功 / 1 验证或写失败 / 2 高风险拦截（需 --approve）/ 3 详情拉取失败。写超时不重放，回读判定生效状态后人工决定。
  - 支持 `--task-id <台账任务>` 关联 JSONL 链路日志（编排链自动透传，见 run_batch）。失败归因处置按 selection-rules 第五节速查。
- `scripts/recollect_republish.py`：删除旧采集箱身份后的通用重采重发流水线；默认只读预检，`--execute` 才写入，逐品 guard 报告和 run 目录不覆盖。
- `scripts/verify_publish.py`：按新任务时间窗/platformItemId 逐站验收，区分全站成功、部分成功、待回填与 NO_TASK，输出独立 acceptance 报告。
- `scripts/browser_off_shelf.py`：Browser Use 下架助手，精确搜索、行内ID校验、真实菜单点击、复查与进度续跑。
- `scripts/browser_collection_delete.py`：公共采集箱按货源ID精确删除助手；只影响采集箱，不影响线上商品。
- `scripts/linkfox_demand.py`：模式B·LinkFox 真实需求选品处理（读 `demand_data/linkfox_*.json`，标题级红线 + 真实需求打分，输出 `lf_candidates.json`/`.csv` 喂 Step2）。
- `references/linkfox-demand-selection.md`：模式B 调用契约、站点对齐、预算治理、红线、打分与 Step2 衔接。
