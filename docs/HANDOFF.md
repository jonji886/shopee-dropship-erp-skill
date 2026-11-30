# HANDOFF — Shopee Dropship ERP Skill 企业级改造 · 未完成工作交接

> **数字口径**：本文是 2026-11-30 的交接快照，其中的测试数/指标可能已过时。当前数字一律以仓库根 `metrics.json` 为准（`python3 scripts/metrics.py check` 可校验）。

> 交接日期：2026-11-30 ｜ 交接人：WorkBuddy Agent（已完成 Phase 0-4 及 Phase 5 大部分）
> 仓库路径：`/Users/jizhongjian/.workbuddy/skills/shopee-light-listing`（git remote: github.com/jonji886/shopee-dropship-erp-skill）
> **注意**：上面这个路径是**软链**，真实目录（git 仓库实体）是
> `/Users/jizhongjian/Library/Application Support/DoubaoWork/Default/.doubaowork/agent_mode/workspace/.user_skills/shopee-light-listing`
> 两者同一份文件；路径含空格，shell 命令务必加引号。
> 任务背景：将个人铺货 Skill 升级为企业级工程（原始任务书见对话记录，Phase 0-5 + 验收标准）。

## 0. 环境事实（先读，避免踩坑）

- Python 3.14.3（`python3`），pytest 已装；**跑测试必须带 basetemp**（沙箱系统 tmp 会 EEXIST）：
  `cd <仓库> && python3 -m pytest -q --basetemp=.pytest_tmp/t` → 当前基线 **94 passed**（2026-11-30 实测）。
- ERP token：`~/.workbuddy/secrets/erp_qnquerystring`（JWT，2026-11-26 签发，会过期；703 即失效，需用户重新登录/授权抓取，**不得绕登录**）。开工先 `python3 scripts/erp_api_client.py token check`。
- SQLite 台账：`~/.workbuddy/secrets/shopee_listing.sqlite`（已从旧 CSV 迁移 159 条，权限 600）。
- 回归用真实样本（只读安全）：numIid=`1575508551069364224`，erpCode=`1051619141136`，货源=1051619141136。
- **写操作红线**：collect/distribute/update 等对真实店铺的一切写操作，必须由用户点名授权后才能执行；只读接口（query*/logs/shops/items）低频可用。
- **不要 push**：GitHub 仓库是公开的（历史上已做过一次脱敏 commit f0d99f8）。本地产物含大量运行数据，push 与否由用户决定，任何 push 前先跑第 4 节安全检查。

## 1. 已完成（4 个 commit，全部实测过）

| commit | 内容 |
|---|---|
| `4ac9edc` | 改造前 WIP 基线快照（erp_http、各脚本提效改造入库） |
| `a4d51e7` | Phase 1+2：`scripts/erp_auth.py`（token 统一治理）、`scripts/erp_client.py`（ERPClient：读写分离重试/结构化错误/脱敏/make_erp_post 兼容层）；9 个脚本的 token/post 收口（update/repair/clean_title/fix_sku_names/prepublish_guard/off_shelf/erp_upload/title_compliance/llm_title_rewrite）；`scripts/repair_safety.py` + `repair_erp_item.py` 重写（快照/dry-run/A·B·C 分级/--approve/修复后验证/写超时对账恢复）、`update_erp_item.py` 加 --dry-run+快照+超时恢复；`docs/CODE_AUDIT.md` |
| `e8ad4d0` | Phase 3：`database/state_machine.py`（11 状态+转换校验）、`database/task_store.py`（三表+事务+唯一约束+CSV 迁移）、`published_ledger.py` 改 SQLite 门面（CLI 契约不变，`PUBLISHED_LEDGER_CSV=1` 回滚通道）、`erp_api_client.py` distribute 接台账（建任务/重复拦截/`--force`） |
| `e8391e2` | Phase 4+5 部分：`scripts/task_logger.py`（JSONL 脱敏日志）、`scripts/recovery_guard.py`（AI 计划执行闸门）、`schemas/` 三件、`tests/` 94 项 Mock 测试、`pytest.ini` |

文档已写：`docs/CODE_AUDIT.md`（含逐 mode 风险实读结论与 R1-R10 清单）、`docs/ARCHITECTURE.md`、`docs/ERROR_HANDLING.md`、`docs/RECOVERY_DESIGN.md`、`docs/SECURITY.md`、`docs/TESTING.md`。README.md 已更新（目录/工程机制/已实现 vs 未实现口径）。

已做的真实环境回归（只读）：token check ✓、shops 22 店 ✓、新 client 读采集箱 ✓、`clean_title/fix_stock/prepublish_guard` 对真实商品 dry-run/guard 通过 ✓、`repair_erp_item --dry-run` 五 mode 对真实商品通过 ✓（zero write）。

## 2. 未完成任务（按优先级）

### T1｜SKILL.md 更新（唯一做到一半的必改项，被中断）

已定位的待改点（行号以当前 HEAD 为准）：
1. **L322 附近** `scripts/repair_erp_item.py` 条目：现文只列 5 mode 和「unify_pic 默认不自动执行」（旧口径，当时只是文档口头约束）。改为：
   - 全部模式支持 `--dry-run`（只算 diff/验证，不写）；
   - 风险分级：fill_pic=A、fix_imgs=B、single_tier/price_cap/unify_pic=C——**C 类代码级强制拦截**，须显式 `--approve`；
   - 正式修复自动落快照 `erp_data/repair_snapshots/` 与 `repair_diff_*.json`，提交后强制 `validate_repair`，验证不过=非零退出且禁止进入发布；
   - 退出码：0 成功/1 验证或写失败/2 高风险拦截/3 详情拉取失败。
2. **L151/153/232** `published_ledger.py` 三处：CLI 不变，但补一句「后端已 SQLite（首次运行自动迁移旧 CSV，带备份；应急回滚 `PUBLISHED_LEDGER_CSV=1`）；FAILED 不再占用可重提（旧版任意状态都占用，口径变更已在 README 声明）」。
3. **「自动化边界」表**：加一行「C 类结构修复（single_tier/price_cap/unify_pic）：默认拦截，仅编排链（run_batch --yes / recollect --execute 已代传 --approve）或人工显式批准」。
4. **写操作恢复协议**：在 ERP 接口相关章节加一句：写请求超时/707 一律不自动重放，先查 logs/items 对账（详见 docs/ERROR_HANDLING.md）。
5. 检查 SKILL.md 里所有 `repair_erp_item` 调用示例（grep 确认），逐个补 `--approve`/`--dry-run` 语义说明。

### T2｜编排层 task_id 贯通（验收标准「可通过 task_id 还原完整执行链路」的最后一公里）

现状：distribute 已在 SQLite 建任务并返回 task_id 打印；但 `run_batch.py` 不传 task_id、`repair_erp_item.py` 的 `--task-id` 参数无人调用（task_logger 已支持）。要做：
1. `run_batch.py`：Step5 提交段从 distribute 输出（或 task_store 查询）拿 task_id，在后续 repair/verify 调用链透传 `--task-id`；每段结束 `TaskLogger.event(...)`。
2. `recollect_republish.py`：同样接 task_id（它 subprocess 调 repair 处已带 --approve，注意保持）。
3. 补 1-2 个集成测试：mock 全链跑完后 `task_logger.tail(task_id)` 事件序列完整（created→transition→repair→verified）。
工作量小，但必须测试覆盖「台账 events + JSONL 双链路都能还原」。

### T3｜erp_api_client 主客户端的写路径切换 ERPClient（技术债，docs/ERROR_HANDLING.md 已声明）

现状：`erp_api_client.py._post` 仍是旧「失败即 sys.exit」；写接口（batchPublish/batchPluginCollectItem）超时后 exit，恢复靠台账对账提示而非代码强制。要做：
1. `_post` 内部改为委托 `ERPClient.request(read_only=按 path 判定)`，保留 `(status, resp)`→data 的原返回契约，`sys.exit` 仅留给 AUTH 类不可恢复错误；
2. `cmd_collect/cmd_distribute` 对 `recovery_required` 分支显式处理：打印「先跑 logs/items 对账，勿直接重跑」+ 非零退出；
3. 用 `tests/integration/test_mock_publish.py` 的 MockERP 模式补 erp_api_client 层测试（token/items/collect/distribute 四命令的 Mock 冒烟）。
注意：1021 行老文件，改动保持最小侵入，别动归因库/CSV 输出格式（SKILL.md 依赖）。

### T4｜真实环境验证清单（只能由用户在场时做，记录进最终报告即可，不算阻塞）

见 `docs/TESTING.md`「尚未覆盖」四项：distribute 一次真实流转、update 超时演练（不可主动制造）、erp_token_grab 本机 Chrome 刷新链、`_img_ratio` 对真实 cbu01 CDN 探测。完成 T1-T3 后建议用户跑一小批（3-5 品）端到端 --yes 实测，用台账 stats + verify_publish 对照旧链路成功率不退化（**这是验收标准第 1 条的最终确认，目前只做了只读回归**）。

### T5｜收尾交付物（任务书「最终输出」第 4/6/7/8 条汇总）

1. `docs/HANDOFF.md` 完成后（即本文档可删），产出一份 `docs/REFCTOR_SUMMARY.md`（或并入最终回复）：新增/修改文件清单（`git diff --stat c6f8ea8..HEAD`）、94 测试报告、只读回归结论、R1-R10 处置对照表（哪些已修/哪些遗留）、下一阶段 Failure Recovery Agent 开发建议（骨架在 docs/RECOVERY_DESIGN.md，补充：失败样本采集器→归因库分块索引→诊断 Agent→评估集四步）。
2. push 前安全检查（必做）：
   `git grep -nE "eyJ[A-Za-z0-9_-]{20,}\.eyJ"`（tracked 应为空）、
   `git ls-files | grep -iE "\.sqlite|\.jsonl|erp_token|\.env"`（应为空）、
   `git grep -nE "<真实手机号-已脱敏>"` 扫个人信息（历史遗留明文号，push 前务必用本地密钥库中的真实号重建正则扫描）、
   确认 `.gitignore` 含 `*.sqlite`/`logs/`/`*.jsonl`/`.pytest_tmp/`。

### T6（可选增强，非验收必需）

- `verify_publish.py` 终态自动回写 SQLite（现在只出验收 CSV，回写靠 ledger status 手工）；PARTIAL_FAILED 站点明细进 last_error。
- `published_ledger.py check` 在 run_batch 里与 `distribute --force` 语义联动（当前两处拦截独立，可能重复提示）。
- tests 里 `test_ledger_cli_contract_stable` 依赖 subprocess+HOME 隔离，若 CI 化注意 PUBLISHED_LEDGER_DB 环境变量传递。

## 3. 关键设计约束（改任何代码前必读，防止倒退）

1. **写请求永不自动重放**（erp_client 语义）；恢复=先对账。这条有测试锁定，改动不得绕过。
2. **C 类修复默认拦截**；AI/脚本不得扩大 `repair_safety.ALLOWED_FIELDS` 与 RISK_LEVELS（有单测锁集合）。
3. **CLI 契约稳定**：published_ledger 的 OCCUPIED=/FREE=/APPENDED=、erp_api_client 的 CSV 输出列名，是 SKILL.md/run_batch 的依赖面。
4. **日志/快照/diff 永不落 token、手机号、itemLink secret**（sanitize + _SNAPSHOT_DROP，测试锁定）。
5. 文档口径：内部接口≠官方开放 API；未实现能力不得写成已实现（README「已实现/未实现」节是红线基准）。
6. ERP 是单盲个人低频使用场景：限速令牌桶（1-2s）保持，不要为提速调小间隔。

## 4. 快速自检命令

```bash
cd /Users/jizhongjian/.workbuddy/skills/shopee-light-listing
python3 -m pytest -q --basetemp=.pytest_tmp/t          # 基线：94 passed
python3 scripts/erp_api_client.py token check          # token 状态
python3 scripts/repair_erp_item.py --num-iid 1575508551069364224 \
  --erp-code 1051619141136 --mode fill_pic --dry-run --out /tmp/rp  # 只读冒烟
python3 database/task_store.py stats                   # 台账
git log --oneline -6 && git status --short | grep -v '^??'
```

## 附录 A：仓库完整目录（真实路径，2026-11-30）

```
shopee-light-listing/                      # git 仓库根（= DoubaoWork/.user_skills/shopee-light-listing）
├── SKILL.md  README.md  pytest.ini  .gitignore  .env(gitignored, Aidge凭证)
├── scripts/ (47 个)
│   ├── 平台层: erp_auth.py erp_client.py erp_http.py repair_safety.py recovery_guard.py task_logger.py
│   ├── ERP主链: erp_api_client.py update_erp_item.py repair_erp_item.py clean_title.py
│   │            fix_sku_names.py fix_stock.py erp_upload.py erp_token_grab.py recollect_republish.py
│   │            verify_publish.py published_ledger.py backflow.py profit_report.py
│   ├── 闸门族: select_gate.py prepublish_guard.py title_compliance.py image_gate.py img_grade.py
│   │            match_guard.py preselect.py settlement_grade.py demand_filter.py
│   ├── 取数族: aibuy_rank_client.py linkfox_demand.py aidge_client.py market_scan.py
│   ├── 下架族: off_shelf.py off_shelf_api.py browser_off_shelf.py browser_collection_delete.py
│   ├── 编排:   run_batch.py health_check.py
│   ├── 杂项:   erase_text.py erase_text_cv2.py audit_cn_images.py demand_cache_check.py
│   │            ocr_vision.swift _extract_picks.py _match_offers.py _step1_score.py
│   └── _backup_20261126/                  # 提效改造前脚本备份（勿引用）
├── database/  __init__.py state_machine.py task_store.py
├── schemas/   failure.schema.json recovery.schema.json task.schema.json
├── tests/     conftest.py
│   ├── unit/        test_erp_client test_token_manager test_repair_validation test_repair_diff
│   │                test_task_store test_state_machine test_recovery_guard test_task_logger (.py)
│   ├── integration/ test_mock_publish test_mock_recovery test_dry_run_no_write (.py)
│   └── fixtures/    sample_product.json sample_sku.json sample_errors.json（合成脱敏数据）
├── docs/      CODE_AUDIT ARCHITECTURE ERROR_HANDLING RECOVERY_DESIGN SECURITY TESTING HANDOFF (.md)
├── references/ api-candidates erp-api selection-rules browser-recipes linkfox-demand-selection
│               off-shelf republish-fresh listing-compliance market-viability title-rewrite-spec (.md)
└── 运行数据（gitignored，勿提交）：aibuy_data(301) erp_data(117) demand_data(72) aidge_data(7)
                erp_probe(1: detail.json 真实DTO样本) evidence(1) .pytest_tmp .pytest_cache
```

git 现状：tracked 104 文件（tests/docs/schemas/database 部分尚未入库的文件已随 5 个改造 commit 提交）；分支 main，HEAD=`6f47718`（+本次附录提交）。
