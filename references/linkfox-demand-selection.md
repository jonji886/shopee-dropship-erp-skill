# LinkFox 需求侧选品（默认模式B）

## 定位
本模式是 `shopee-light-listing` 的**默认候选发现上游**（与"遨虾榜单"回退模式互斥二选一）。用 LinkFox MCP 直拉 **Shopee 真实在售 listing**（含 `sold` 前30天销量、`payment` 前30天销售额、`rating`/`ratings` 评价、`price`、`categoryStructure`、`imageUrl`、`shopeeUrl`），以**真实需求侧数据**替代遨虾的供给侧榜单，作为 Step2（1688 供给匹配）的候选源。

**为什么设为默认**：`selection-rules.md` 第 7.4 节自陈"下游 Shopee 实时需求数据本链路口径没有"，长期用知虾/海鹰 CSV 关键词白名单代理需求。而 LinkFox 的 `sourceTool` 即"友鹰数据"，返回的是**逐商品真实 Shopee listing 级 sold/payment/rating**，正好补上这块缺口，且比关键词白名单更贴近"这个品在 Shopee 真有人买"。

## 前置
- LinkFox 连接器已连接（当前状态：connected）。未连接时按「LinkFox Shopee选品」Skill 引导安装授权；**禁止 curl/urllib 等直连工具网关，MCP 缺失禁止静默 HTTP fallback**。
- LinkFox 列表调用（`youying/shopee/getProductInfos`）与单品明细（`shopee/product/detail`）均为**积分计费**调用；返回体不暴露扣费字段，按 LinkFox 计费纪律执行。

## 调用契约（已实测可用）
- 工具：`mcp__linkfox__proxy_call`
- `toolName`：`youying/shopee/getProductInfos`
- `arguments`（已验证字段，见实测返回）：
  - `station`（必填）：站点码。对齐轻出海开放站点，默认 `malaysia` / `philippines` / `indonesia` / `vietnam` / `singapore` / `thailand`；先用 `--strategy` 对应站（MY+PH / ID+VN / SG+TH）。
  - `keyword`：搜索词（英文/本地语种混合，如 `Storage Box` / `phone case`）。
  - `soldMin`：前30天销量门槛（如 100 / 1000 / 10000），配合 `orderBy=sold` 取真实热卖。
  - `orderBy` / `orderByType`：`sold` + `DESC` 取销量降序；或 `payment` + `DESC` 取销售额降序。
  - `page` / `pageSize`：`page` 从 1；`pageSize` 1–1000。本模式**只取前 1–2 页**（top 结果），不深翻。
  - （可选，字段名以「LinkFox Shopee选品」reference 为准；未随包下发时先用 `keyword` 代替）`category`、`price` 区间过滤。
- 返回：`errcode:200`、`sourceTool:"友鹰数据"`、`products[]`（真实 listing）。Agent 把返回体存成 `demand_data/linkfox_<site>_<kw>.json`。

## 站点对齐（硬约束）
LinkFox 覆盖 11 个 Shopee 站点；**Shopee 轻出海实际开放站点（平台代运营）不一定全 11 个**。先用 `python3 scripts/erp_api_client.py shops --platform shopees` 确认轻出海商户店所在站点，LinkFox 的 `station` 只取这些站，否则选出来没店可铺。

## 数据质量（如实标注，禁止推断出单）
- `sold` = 前30天销售件数，是 Shopee **档位化数字**（实测返回 40000/30000/20000 这类封顶值，非精确）。做"热卖程度排序"够用，当精确销量算不行。
- `stock` 列表端点**不可靠**（实测全返回 0），要真实每 SKU 库存必须走 `shopee/product/detail`（付费、单次一链接、需单独确认）。
- `statTime` 为抓取统计时间，取当日/近日的才作数；过期快照降权。
- `currency` 为站点本地货币（MYR/RMB 等），价格不自动换汇。

## 预算治理（解决"全自动 vs LinkFox 计费纪律"冲突）
「LinkFox Shopee选品」Skill 规定：列表转详情需用户确认第二次收费调用；不得自动换词/换站/放宽/翻页/重试。而本 Skill 下游是"AI 全自动不停下问人"。两者冲突，解法：**任务级预算授权**。
- 用户声明 `LF_BUDGET` 时按其执行（如"MY、PH 各 1 次 list（keyword=白名单词），不调 detail"）；未声明时用默认预算（目标站各 1 次 list、不调 detail），开工时告知一次即视为对列表调用的预先确认。
- 在预算内，Agent 自动执行，不逐次确认；预算外（如要加 detail、加站、换词）必须停下一步确认。
- 列表返回空/报错：**立即停止并报告**，不自动换词/放宽/翻页/重试（遵守 LinkFox 纪律）。
- `shopee/product/detail` 任何调用都需单独确认，且每次只接一个链接。

## 红线（与 selection-rules 第一节共用）
- **标题级（脚本 `linkfox_demand.py` 自动）**：命中品牌贴牌词（Godrej/VANZO/Cmall/ShopWithJoy/STABILO/FOXDRY 等）、知名动漫/卡通/影视IP词（Hello Kitty/三丽鸥/迪士尼/漫威/宝可梦/奥特曼/哆啦A梦/芭比/Line Friends/哈利波特/任天堂等）、"正版/联名/授权"字样 → 一票否决。
- **主图级（Agent 用视觉核查 `imageUrl`）**：标题没写但主图出现知名角色印花/造型，同样判 IP 侵权跳过。**脚本无法扫图，此步由 Agent 在喂 Step2 前完成**，拿不准保守跳过。
- 权威清单见 `references/selection-rules.md` 第一节。

## 打分（用真实需求信号，替代遨虾的毛利/同款数维度）
通过红线后，按真实需求信号打分（`linkfox_demand.py` 权重），取前 N 进入 Step2：
- `sold`（前30天销量档，越高越好，≥门槛）
- `payment`（前30天销售额，规模信号）
- `rating` ≥ 4.8 且 `ratings`（评价数）≥ 200（真实口碑，剔除刷单/新店虚高）
- `price` 落在站点客单价舒适带（不与物流成本倒挂；等价于 selection-rules 第二节"来源价<2元淘汰"）
- `skuNumber` 适中（极端多规格后续易触发"规格价差>7倍"失败，见 selection-rules 四附）
- `categoryStructure` 落在高需求类目（女装/美妆/手机配件/配饰/轻小家居收纳），可用 `whitelist.json` 二次闸门

## 输出 → Step2 衔接
`linkfox_demand.py` 产出 `demand_data/lf_candidates.json` + `.csv`，字段：`rank, title, imageUrl, categoryStructure, site, sold, payment, rating, ratings, price, currency, shopeeUrl, pid, score`。
- Agent 对每条候选：用 `title` 抽核心词 → Step2 的 `search --keyword`；用 `imageUrl` → Step2 的 `search-image --image-url`。
- 即：LinkFox 出"真实热卖品长什么样"，1688 出"哪有同款现货供货"，ERP 出"铺到轻出海"。三者各司其职。

## 与现有需求底座（whitelist）的关系
- `demand_filter.py` 的 `whitelist.json`（知虾/海鹰/官方 关键词-类目级）继续作为**类目/关键词闸门**：LinkFox 候选可二次过滤"只保留命中 whitelist 的类目/关键词"，双保险。
- 但 LinkFox 的真实 `sold`/`payment` 是**比 whitelist 更强的一手需求证据**，优先级高于 whitelist 的软门槛；whitelist 仅作类目/合规收窄，不覆盖 LinkFox 的真实销量信号。
