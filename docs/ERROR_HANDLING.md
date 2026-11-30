# ERROR_HANDLING — 错误分类与恢复语义（2026-11-30 改造后）

## 统一错误对象

所有 ERP 调用经 `scripts/erp_client.py`，失败返回结构化结果（不 sys.exit、不抛裸异常）：

```json
{"success": false, "error_type": "NETWORK_TIMEOUT", "error_code": null,
 "error_message": "Request timeout", "retryable": true, "recovery_required": true,
 "http_status": 0, "request_id": null}
```

## 错误类型（依据实测响应，不臆造 ERP 码）

| error_type | 判据 | retryable | 读请求行为 | 写请求行为 |
|---|---|---|---|---|
| AUTH_EXPIRED | errorCode=703 / 文案含 token（实测） | 否 | 刷新链一次→失败即返回 | 同左 |
| AUTH_FAILED | HTTP 401/403 | 否 | 返回 | 返回 |
| NETWORK_TIMEOUT | 超时异常 | 是 | 退避重试≤max_retries | **不重放**，recovery_required=True |
| CONNECTION_ERROR | 连接类异常 | 是 | 退避重试 | **不重放**，recovery_required=True |
| RATE_LIMITED | errorCode=707 / 文案含「频繁」（实测） | 是 | 双倍退避重试 | **不重放**（无法证实未执行），recovery_required=True |
| SERVER_ERROR | HTTP≥500（无业务体） | 是 | 退避重试 | 不重放 |
| VALIDATION_ERROR | 响应非 JSON / 非对象（如反爬验证页） | 视情况 | 重试后返回 | 不重放 |
| BUSINESS_REJECTED | success=false 且其余未命中 | 否 | 返回 | 返回（保留原始 errorCode，**不翻译语义**） |
| UNKNOWN_ERROR | 兜底（当前映射归入 BUSINESS_REJECTED） | 否 | 返回 | 返回 |

## 写请求恢复协议（核心）

**接口超时 ≠ 服务端未接受。** 任何写调用返回 `recovery_required=True` 后：

1. 台账转 `RECOVERY_PENDING`（禁止直接重试）。
2. 对账查询（只读、可重试）：
   - distribute 超时 → `queryLogs` 查该货源新 taskId/platformItemId；
   - collect 超时 → `queryErpItemListPage` 查 platNumIid 是否已入采集箱（collect 幂等，已存在即成功）；
   - update 超时 → `queryDetailByNumIid` 回读比对目标字段。
3. 已生效 → 继续跟踪，**绝不重发**；确认未生效 → 人工/审批通道重提（retry_count+1 留痕）；无法判定 → `MANUAL_REVIEW`。

`repair_erp_item.py`/`update_erp_item.py` 已内置该协议（超时分支自动回读判定并给出快照路径）。

## 兼容层

- 旧 `erp_http.make_post` 保留原签名；新代码用 `erp_client.make_erp_post(client)`（同样返回 `(status, resp)`，写超时 resp 带 `_recovery_required`）。
- 存量 `(st, resp)` 判断逻辑不受影响；`resp.get("success")` 语义不变。

## 已知遗留（如实记录）

- ~~`erp_api_client.py` 内部 `_post` 仍是旧「出错 sys.exit」风格~~ **已收口（2026-11-30 T3）**：`_post` 委托 `ERPClient.request(read_only=按 path 判定)`，AUTH 类仍 exit(2)，写超时/707 默认打印对账指引 exit(4) 且零重放；`cmd_collect`/`cmd_distribute` 带 `recovery_ok=True` 显式处置（distribute 本批任务落 RECOVERY_PENDING）。Mock 冒烟见 `tests/integration/test_erp_api_client_mock.py`。
- 业务 errorCode 除 703/707 外语义未验证，保留原码透传，不做猜测性映射。
