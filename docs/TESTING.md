# TESTING — 测试体系（2026-11-30 企业级改造后）

## 运行方式

```bash
# 依赖：pytest（python3 -m pip install pytest；标准库之外仅此一项）
# 沙箱环境注意：系统 tmp 可能报 EEXIST，统一带 basetemp
python3 -m pytest -q --basetemp=.pytest_tmp/t
```

当前结果：**111 passed**（2026-11-30 实测），全部 Mock/合成数据，零真实 ERP 写调用、零网络。
数字以 `metrics.json → test_count` 为唯一真源：跑 `python3 scripts/metrics.py refresh --apply && python3 scripts/metrics.py write` 自动校准，`scripts/metrics.py check` 会在文档与真源不一致时报错（也被 pytest 收录）。

## 结构

```
tests/
  unit/
    test_erp_client.py       20 项：token缺失/过期、HTTP 429/500、超时、非JSON（反爬壳）、
                             业务错误、写超时不重放、限流写不重放、703刷新重试一次、脱敏
    test_token_manager.py     8 项：env/secrets/legacy 优先级、迁移600、过期报错含指引且不漏token、
                             刷新链采纳/垃圾忽略、全缺失报错
    test_repair_validation.py 17 项：五 mode 修复逻辑、图片不可达不删图、删图过度FAIL、
                             SKU映射一致性、价格压差、风险拦截、快照剔敏感、ALLOWED_FIELDS 锁定
    test_repair_diff.py       3 项：diff 结构契约、无敏感、price_cap removed_skus 留痕
    test_task_store.py       12 项：重复商品幂等、异站并存、不覆盖既有、非法转换原子回滚、
                             PARTIAL_FAILED 留站点、retry计数、占用口径、CSV导入/重导/dry-run、
                             修复记录生命周期、事务中断回滚、8线程并发唯一
    test_state_machine.py     9 项：终态锁、证据要求、原因要求、恢复路径
    test_recovery_guard.py    9 项：schema校验、AI降级拦截、审批强制、白名单映射、MANUAL_REVIEW
    test_task_logger.py       4 项：JSONL字段、嵌套脱敏、task_id链路还原
  integration/
    test_mock_publish.py      2 项：collect→对账→distribute→logs→台账全链（Mock opener）；
                             published_ledger CLI 契约回归（subprocess+HOME隔离）
    test_mock_recovery.py     6 项：写超时→对账已建任务→零重发→RECOVERED；
                             对账无任务→人工通道→重提恰2次；业务拒绝不重试；
                             update dry-run/超时恢复链
    test_dry_run_no_write.py  9 项：五 mode × dry-run 零写调用断言、快照/diff 产出、
                             真实提交路径 update 恰1次+验证PASS
  fixtures/
    sample_product.json      合成 DTO（结构对齐真实 queryDetailByNumIid 返回）
    sample_sku.json          五种 SKU 边界样本
    sample_errors.json       ERP 错误响应样本（703/707/500/校验失败——实测外层结构）
```

## 原则

1. **默认 Mock**：fake opener 注入 `ERPClient(opener=…)`；路由未预设直接 AssertionError（暴露臆造调用）。
2. **不调真实写接口**：CI/本地跑测试不需要 token、不触网。health_check.py 是唯一真实链路体检（只读），属部署验证不属测试。
3. **安全属性进测试**：「写不重放」「dry-run 零写」「AI 不能降级风险」「日志无 token」均为断言而非文档承诺。
4. **回归口径**：旧 CLI 契约（OCCUPIED=/FREE=/APPENDED=）在 integration 中锁定，SQLite 化不破坏 run_batch 调用面。

## 尚未覆盖（真实环境验证清单，交用户择机执行）

- [ ] 真实 distribute 一次 → 台账 SUBMITTING→SUBMITTED 流转与 `--force` 拦截行为
- [ ] 真实 update 超时场景（无法主动制造，出现时按 recovery 协议观察）
- [ ] erp_token_grab Chrome 落盘刷新链（依赖本机浏览器数据，测试已 Mock）
- [ ] 图片探测 `_img_ratio` 对真实 cbu01 CDN Range 请求（网络相关，测试注入 fn）
