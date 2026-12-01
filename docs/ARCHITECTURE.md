# ARCHITECTURE — 系统架构（2026-11-30 企业级改造后）

## 分层总览

```
┌─ 编排层 ─────────────────────────────────────────────────────┐
│ SKILL.md（Agent 流程契约） · run_batch.py（全链路编排，--yes 写闸门）│
├─ 业务脚本层 ─────────────────────────────────────────────────┤
│ 取数: linkfox_demand / aibuy_rank_client                      │
│ 闸门: select_gate → clean_title → prepublish_guard →(SQLite)台账去重│
│ 修复: repair_erp_item（5 mode，安全层护航） fix_* update_erp_item │
│ 发布: erp_api_client collect/distribute/logs/sites verify_publish│
│ 回流: published_ledger（门面） backflow                        │
├─ 平台层（本次改造新增） ─────────────────────────────────────┤
│ erp_auth.py     Token 统一治理（env→secrets→legacy + exp gate）│
│ erp_client.py   ERPClient：读写分离重试/结构化错误/限速/脱敏    │
│ erp_http.py     （保留）旧 make_post 兼容层                    │
│ repair_safety.py修复安全：分级/纯函数plan/快照/diff/验证         │
│ recovery_guard.py AI 修复计划执行闸门（白名单+审批+回写）        │
│ task_logger.py  JSONL 任务链路日志（脱敏）                     │
├─ 数据层 ─────────────────────────────────────────────────────┤
│ database/state_machine.py  11 状态转换校验                     │
│ database/task_store.py     SQLite：listing_tasks/repair_records│
│                            /task_events（事务+唯一约束）        │
│ schemas/{failure,recovery,task}.schema.json  Agent 接口契约    │
│ erp_data/ aibuy_data/ …    运行数据（gitignore）               │
└─ ERP：erp.kuaidizs.cn 未公开内部接口（qnquerystring JWT + appType:3）┘
```

## 商品执行链路（含状态机）

```
候选 → 匹配1688 → collect(写) → items 对账 → 台账check（SQLite 占用=非FAILED）
→ clean_title(写) → prepublish_guard(只读闸) → distribute(写)
   ├─ 台账建任务 PENDING→SUBMITTING→SUBMITTED（success≠建任务）
   ├─ 超时/未知态 → RECOVERY_PENDING → 对账 queryLogs → RECOVERING →RECOVERED→ 或重提
   └─ logs/verify_publish 终态回填 PROCESSING→PUBLISHED|PARTIAL_FAILED|FAILED
→ published_ledger status 回写 → backflow 回流
```

## 关键设计决策

1. **读写分离重试**（`erp_client.ERPClient.request(read_only=…)`）：读接口 707/超时/5xx 自动退避重试；写接口一律不自动重放，超时返回 `recovery_required=True`，恢复语义交状态机。原因：ERP 无幂等键，超时≠未执行（batchPublish success 仅代表请求接受，实测口径）。
2. **修复 = 纯函数 + 闸门**：`repair_plan()` 只算 diff，`risk_gate()` 拦 C 类，`validate_repair()` 独立业务验证。AI/脚本共享同一实现，dry-run 与 apply 走同一条代码路径（只相差一次写调用），杜绝「dry-run 通过≠真实通过」。
3. **台账门面**：`published_ledger.py` CLI 契约不变（OCCUPIED=/FREE=/APPENDED=），底层换 SQLite；`PUBLISHED_LEDGER_CSV=1` 保留旧 CSV 应急回滚通道。首次运行自动从旧 CSV 迁移（备份+防重）。
4. **AI 无 ERP 写权限**（Phase 5 预留）：Recovery Agent 只能产出 `recovery.schema.json` 计划；`recovery_guard.execute_plan()` 校验白名单/风险真值/审批位后映射为确定性脚本命令。confidence 不构成授权。
5. **三处留痕互相印证**：SQLite task_events（业务态）、JSONL logs（执行态含耗时/重试）、文件系统 snapshot/diff（数据态）。任一进程中断，`database/task_store.py events --task-id` + `task_logger.py tail --task-id` 可还原全链路。

## Token 生命周期（2026-12-01 加固）

`erp_auth.TokenManager` 是唯一读取口。会话首次 `get()` 走三道闸：
① 浏览器对账（同 userId 轮换自动同步并压过 env 陈旧副本；换 userId 抛 `TokenConflictError` 停下）；
② exp gate 仅做快速排除；③ 服务端只读探活 `probe_token()` 判定 `valid/invalid/unknown`，
`invalid` 先 `invalidate()` 再 `get(force_refresh=True)`，刷新后仍拒绝才中止。
`ERPClient.request` 收到 703 同样走 invalidate + 强制刷新，不再把同一个 token 重发一遍。
写请求遇鉴权失败只换 token，不自动重放提交（见 `docs/ERROR_HANDLING.md`）。

## 数据流安全边界

- token 只在 `qnquerystring` 请求头出现；所有日志/错误消息过 `sanitize()`（JWT 形态打码）。
- TokenManager/health_check 不回显 token 明文，只输出 source、userId、状态与剩余时长。
- 快照/diff/事件均剔除或不含认证字段（`_SNAPSHOT_DROP`：itemLink 含 secret、operatorName）。
- 运行数据（erp_data/、*.sqlite、logs/、*.jsonl）全部 gitignore；库文件放 `~/.workbuddy/secrets/`（600）。
