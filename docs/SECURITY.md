# SECURITY — 安全机制与威胁模型（2026-11-30 改造后）

## 认证凭据（ERP JWT）

| 措施 | 实现 |
|---|---|
| 存储优先级统一 | `scripts/erp_auth.py`：env `ERP_QNQUERYSTRING`/`ERP_TOKEN` → `~/.workbuddy/secrets/erp_qnquerystring`（0600）→ 旧 `scripts/erp_token.txt`（读到即迁移） |
| 不入 Git | `.gitignore`：`scripts/erp_token.txt`、`.env`、`*.sqlite`、`logs/`、`*.jsonl`、`erp_data/`、`aibuy_data/` |
| 不入日志 | `erp_client.sanitize()`：JWT 形态串/qnquerystring/Cookie 值打码；`task_logger` 键名含 token/cookie/password/secret 一律 `[REDACTED]`；单测锁定（test_erp_client::test_logs_never_contain_token） |
| 过期治理 | JWT exp 解码 gate（`token_state`），过期给刷新指引（REFRESH_GUIDE）；不自动绕登录/验证码（浏览器落盘扫描失败即抛错交人工） |
| 不硬编码 | 全仓 tracked 文件无 JWT 形态串（审计 git grep 复核，2026-11-30） |

## 数据与隐私

- 修复快照剔除 `itemLink`（含 secret 参数）、`operatorName`（手机号）、卖家字段（`repair_safety._SNAPSHOT_DROP`；单测验证）。
- 测试夹具为合成数据（`tests/fixtures/*.json` 标注脱敏构造）。
- 文档中店铺名/sellerId 用占位符（references/erp-api.md，前次 commit f0d99f8 已处理，本次复核）。
- SQLite 台账放在 secrets 目录（用户数据域），不进仓库。

## 接口属性声明（合规红线）

本项目调用的全部为**快递助手 ERP 跨境版未公开内部 Web 接口**（登录态 JWT 重放），**不是官方开放 API**：
- 无官方 SLA，字段/路径可能随时变更（health_check 开工体检即为此设计）；
- 使用范围限于用户本人账号的低频个人操作；触发 707 限流即退避，不绕风控；
- 禁止用于打码平台、代理池、批量注册等规避手段（SKILL.md 硬约束继承）。

## 写操作防护

1. 分级：A/B/C（repair_safety.RISK_LEVELS），C 类默认拒绝执行，需显式 `--approve`；AI 计划经 recovery_guard 复核，风险声明降级被拒。
2. dry-run 全链路覆盖（repair/update/fix_stock/clean_title/off_shelf/recollect）；dry-run 不触发写调用（集成测试断言调用序列）。
3. 写超时不重放 + 台账对账（ERROR_HANDLING.md 恢复协议）。
4. distribute 前置：SQLite 台账重复拦截（非 FAILED 任务默认跳过，`--force` 人工放行并留痕）。
5. 快照先行：正式修复前落原始 DTO，回滚路径随错误信息给出。

## 已知风险与限制（如实）

- 内部接口属逆向性质：Cookie/JWT 过期、字段变更、风控升级都可能使链路失效——设计目标即「失效可发现（health_check）、失败可恢复（状态机）、绝不盲写」。
- 台账唯一键是 (offer_id, shop_id, site_id)：同品多站需分任务记录，当前 distribute 为整品提交（site 空串），站点级细分留给 verify 回填。
- 本机明文 token 文件（secrets 目录）安全性依赖 OS 权限模型，未做系统 keychain 集成（列为后续项）。
