# REFACTOR_SUMMARY — Shopee Dropship ERP Skill 企业级改造总结（2026-11-30）

> 取代 `docs/HANDOFF.md`（其 T1-T3 已完成，见下）。原始任务书 Phase 0-5 + 验收标准的最终交付汇总。

## 1. 文件清单

**已提交（4 个改造 commit，`git diff --stat c6f8ea8..359a17b`：90 文件，+14154/-613）**

| commit | 范围 |
|---|---|
| `4ac9edc` | 改造前 WIP 基线快照 |
| `a4d51e7` | Phase 1+2：`erp_auth.py` `erp_client.py` `repair_safety.py` `repair_erp_item.py` 重写 + 9 脚本 token/post 收口 |
| `e8ad4d0` | Phase 3：`database/state_machine.py` `database/task_store.py` `published_ledger.py` SQLite 门面 |
| `e8391e2` | Phase 4+5：`task_logger.py` `recovery_guard.py` `schemas/` 三件 `tests/` 94 项 `pytest.ini` |
| `6f47718`/`359a17b` | 文档六件 + HANDOFF |

**本轮收尾（T1-T3，工作区未提交：7 文件 +217/-61，另新增 2 个测试文件）**

| 文件 | 改动 |
|---|---|
| `SKILL.md` | T1 五处：repair 条目全量重写（dry-run/A·B·C 分级/快照/验证/退出码）、published_ledger 三处 SQLite 口径+FAILED 不占用、动作分层新增「人工批准（C 类）」行、写操作恢复协议、L212 unify_pic 口径同步 |
| `scripts/run_batch.py` | T2：`task_store()/resolve_task_id()` 助手；repair 透传 `--task-id`；distribute 后反查台账建 JSONL 链（batch_submitted→verified→ledger_updated），report.json 增 `task_ids` |
| `scripts/recollect_republish.py` | T2：`get_store/lookup_task_id/task_log`；repair 带 `--task-id` + `--out` 绝对路径（修快照落 `scripts/erp_data` 的旧偏）；collected/repairs_done/guard/blocked/republish_submitted 事件链；manifest 增 `task_ids` |
| `scripts/erp_api_client.py` | T3：`_post` 委托 `ERPClient.request(read_only=按 path 判定)`；写超时/707 不重放（默认 exit 4 + 对账指引；collect/distribute 带 `recovery_ok=True` 显式处置，distribute 本批落 RECOVERY_PENDING） |
| `scripts/erp_http.py` | 过时注释同步 |
| `README.md` / `docs/ERROR_HANDLING.md` | 已实现/未实现口径更新（ERPClient 全量切换、task_id 贯通、103 测试） |
| `tests/integration/test_task_id_chain.py` | 新增 3 项：created→transition→repair→verified 双链还原、resolve 助手契约、recollect 链路 |
| `tests/integration/test_erp_api_client_mock.py` | 新增 6 项：token/items/collect/distribute 四命令 Mock 冒烟（读重试、写零重放、RECOVERY_PENDING 落账、CSV 列名契约） |

## 2. 测试报告

- `python3 -m pytest -q --basetemp=.pytest_tmp/t` → **103 passed**（基线 94 + T2 3 + T3 6），无 skip 无 fail。
- 测试锁定红线不回归：写请求永不自动重放、C 类默认拦截（单测锁 RISK_LEVELS/ALLOWED_FIELDS 集合）、日志/快照不落 token/JWT（新增断言 `"eyJ" not in raw`）。

## 3. 真实环境只读回归（本轮实测）

- `erp_api_client.py token check`：token expiring（剩余约 9h），`shops total=22` ✓ —— 该调用即走 T3 新委托链，真实端点冒烟通过。
- `git diff` 后全量 Mock 套 + `py_compile` 通过；未执行任何店铺写操作（collect/distribute/update 零调用）。
- 真实写链路端到端（3-5 品 `--yes`）仍待用户在场执行（docs/TESTING.md「尚未覆盖」四项不变）。

## 4. R1-R10 处置对照

| # | 风险 | 状态 |
|---|---|---|
| R1 | repair 直写无安全层 | ✅ Phase 2 + 本轮 T1 文档收口 |
| R2 | 写超时盲目重放 | ✅ Phase 1 + 本轮 T3（erp_api_client 主客户端补齐） |
| R3 | 台账全量重写/并发 | ✅ Phase 3 |
| R4 | Token 8 处重复 | ✅ Phase 1 |
| R5 | 异常=sys.exit 无分类 | ✅ Phase 1/4（CLI 层保留 exit 契约，内部结构化） |
| R6 | 无 task_id 链路 | ✅ Phase 3/4 + 本轮 T2 编排层贯通 |
| R7 | 修复后验证形同虚设 | ✅ Phase 2 |
| R8 | 台账三套状态口径 | ✅ Phase 3 归一 |
| R9 | 归因纯关键词 | ➖ 设计如此，schemas 已预留 Agent 扩展 |
| R10 | health_check 依赖网络 | ➖ 保留；Mock 测试层已独立覆盖 |

## 5. 下一阶段建议（Failure Recovery Agent）

骨架见 docs/RECOVERY_DESIGN.md，四步推进：
1. **失败样本采集器**：logs --advice 未收录原因自动落 `failure_samples.jsonl`（套 schemas/failure.schema.json），积累归因库分块索引；
2. **归因库分块索引**：selection-rules 第五节拆结构化条目，供检索式诊断；
3. **诊断 Agent**：输出 recovery.schema.json 约束的计划 → recovery_guard 闸门执行（confidence≠授权不变）；
4. **评估集**：以台账 PARTIAL_FAILED/FAILED 历史任务做回归评估，验收=修复建议命中率。

## 6. 安全检查结论（push 前置，2026-11-30）

- tracked 文件 JWT 形态串：空 ✓；`.sqlite/.jsonl/.env` tracked：空 ✓（`erp_token_grab.py` 仅为抓取脚本，无内嵌 token）；`.gitignore` 含 sqlite/jsonl/pytest_tmp/logs ✓。
- ✅ **已脱敏（2026-11-30 用户决策）**：`docs/HANDOFF.md` 原含真实手机号，现工作区文本已改为占位描述。但该明文号**仍在 git 历史 commit `6f47718`**（远端为公开 GitHub）。工作区删除/改写只防未来 commit；历史清除需 `git filter-repo`/BFG 重写 + force push，**由用户在 push 前另行决策执行**。总结文档本身不再出现明文号（此条即为脱敏记录）。
