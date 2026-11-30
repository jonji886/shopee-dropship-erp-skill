# 验收证据（2026-11-30 两批端到端）

`README.md` 与 `metrics.json` 里 `e2e_*` 指标的原始来源，直接由 `scripts/verify_publish.py` 产出，未做任何数值修改。

| 文件 | 内容 |
|---|---|
| `acceptance_batch1.csv` / `.json` | 批 1：1 个 SKU × 7 站点 |
| `acceptance_batch2.csv` / `.json` | 批 2：6 个 SKU × 42 站点，含 `wait_meta`（首终态 102.6 s / 全量 122.9 s） |

字段口径：
- `站点成功数/站点总数` 来自 ERP 发布记录的逐站结果，`ALL_SITES_SUCCESS` 才计入成功；
- `顶层状态=success` 但站点有失败 → 记 `PARTIAL_SITES_SUCCESS`，**不计入**本项目的成功率分子。

脱敏与边界：
- 已剔除店铺名称、账号、token、商品链接 secret；保留货源 ID 与商品标题（公开商品信息，用于复核同一 SKU）。
- 复现需要有效 ERP 登录态（JWT），**无法仅凭本目录复现**；本目录只用于核对"当时的返回值确实是这样"。

复算命令：

```bash
python3 scripts/metrics.py refresh          # 从 erp_data/verify_e2e_* 重算，dry-run 看 diff
python3 scripts/metrics.py refresh --apply  # 落盘（前提：本机仍有对应 erp_data 产物）
```
