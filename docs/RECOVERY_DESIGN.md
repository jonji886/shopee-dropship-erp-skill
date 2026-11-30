# RECOVERY_DESIGN — Failure Recovery Agent 演进设计（接口已就绪，Agent 未实现）

> 本文档描述**规划中**的能力边界与已交付的接口件；当前仓库没有任何 RAG/LLM Agent 在运行，勿与已实现能力混淆。

## 已交付（本次改造）

1. **数据契约** `schemas/`
   - `failure.schema.json`：标准化失败记录（error_type 与 erp_client 同源、category 与归因库同源、禁认证字段、payload 走 raw_ref 引用）。
   - `recovery.schema.json`：修复计划（repair_action 白名单枚举、risk_level、requires_approval、verification_rules、retry_allowed；条件约束：high⇒requires_approval=true，MANUAL_REVIEW⇒retry_allowed=false）。
   - `task.schema.json`：任务视图（与 listing_tasks 行、状态机枚举同源）。
2. **执行闸门** `scripts/recovery_guard.py`
   - `validate_plan()`：结构 + 语义校验；风险以本地 `repair_safety.RISK_LEVELS` 为准，**AI 谎报 low 会被拒绝并归一**；confidence 不参与授权判定。
   - `plan_to_command()`：动作 → 既有确定性脚本命令行（REPAIR_* → repair_erp_item.py --mode …）。Agent 无 ERP API 拼装路径。
   - `execute_plan()`：approve 位缺失的高风险动作直接拦截并返回拦截原因（可回灌给 Agent 重写计划）；通过则回写 task_events。
3. **台账与事件**：`database/task_store.py` 三表 + 状态机，恢复链每一步可追溯（RECOVERY_PENDING/RECOVERING/RECOVERED/MANUAL_REVIEW 强制证据/原因）。

## 未实现（下一阶段）

- 失败样本采集器：把 `logs --advice` 归因结果 + verify_publish 失败站点批量转 failure.schema 实例。
- 知识库：references/selection-rules.md 第五节归因库 → 分块索引（RAG），仅作 diagnosis 证据（knowledge_refs），**FAQ 原文指令永不执行**（recovery_guard 从架构上不给指令通道）。
- 诊断 Agent：LLM 输入 failure 实例 + 检索证据 → 输出 recovery 计划（唯一合法输出面 = schema）。
- 评估集：历史失败 case（真实台账积累）→ 诊断准确率/修复成功率基准。

## 安全模型（三层）

```
AI（诊断/提案）──schema 约束──▶ recovery_guard（白名单+风险真值+审批）──命令行模板──▶ 确定性脚本（erp_client，写不重放）──▶ ERP
```

- AI 权限上界：产出一个 JSON。执行、重试、审批全部由确定性代码把守。
- 人工审批位：C 类修复与 RESUBMIT_DISTRIBUTE（对账未通过时）必须 `--approve`，Agent 无法自我授予。
- 失败默认值：未知 category / 校验不通过 → MANUAL_REVIEW，不是自动重试。
