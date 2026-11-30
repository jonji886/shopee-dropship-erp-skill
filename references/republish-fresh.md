# 已发布商品：删除重采重发与验收

> 用于同一货源曾发布过，再次 distribute/UI 铺货只有 success 回包却没有新任务的场景。
> 配套：`browser_collection_delete.py`、`recollect_republish.py`、`verify_publish.py`。

## 1. 先判定，不盲目重发

1. 查采集箱：记录旧 `numIid`、`claimStatus`。
2. 查发布记录：确认该货源已有历史任务；顶层 success 仍需看逐站状态。
3. 用户明确要求重发后才走本流程；普通新品去重仍按 Step 4.5 拦截。
4. 若只是 erpCode 撞编码，错误文本应明确为“资料编码已存在”。**换 erpCode、重复 distribute、UI 再铺货都不能解决“同一采集箱身份已发布过”的静默去重。**

## 2. 删除旧采集箱身份（只影响公共采集箱）

在 `browser_use(plane="bu")` 单元中：

```python
import aha_browser_use as bu
exec(open("<skill>/scripts/browser_collection_delete.py").read())
configure("/absolute/path/collection_delete_progress.json")
run_delete(["货源ID1", "货源ID2"])
```

- 页面：公共采集箱。先移除“未认领”筛选，再按货源ID精确搜索。
- 必须确认结果行文本包含目标货源ID，才允许点该行的“删除”；确认按钮为“删 除”。
- `deleted` 仅表示公共采集箱删除成功，**不表示线上旧品已下架或删除**。
- 禁止勾选默认列表第一行；导航、重连、筛选重置后必须重新核对目标ID。

## 3. 重采、修复、提交

```bash
# 只读预检：旧身份仍存在则退出码 2，绝不 collect/distribute
python3 scripts/recollect_republish.py --ids <货源ID逗号分隔> --out ./erp_data

# 预检通过后执行写操作
python3 scripts/recollect_republish.py --ids <货源ID逗号分隔> --out ./erp_data --execute

# 同一商品已修过中文规格名、机翻后仍撞名时才加
python3 scripts/recollect_republish.py --ids <货源ID> --unique-suffix --execute
```

脚本固定顺序：采集 → 取得新 `numIid` → 清洗标题 → 精简规格名 → 价差≤3倍 → 库存收敛 → 逐品 guard → 仅提交 PASS 项。

注意：

- 重采会恢复 1688 原始标题、规格名、库存和价格，**旧修复不会继承，必须全部重跑**。
- 以实际返回的新 `numIid` 为准，禁止复用旧 numIid。
- guard 报告逐品保存为 `guard_<货源ID>.json`，run 目录不覆盖。
- distribute 返回 success 只记为 `submitted_unverified`，不得写成“已入队/发布成功”。
- `unify_pic` 会把变体图统一成主图、损失规格区分度；WARN 不自动处理，需用户明确选择。

## 4. 验收：按新任务，不按货源ID

```bash
python3 scripts/verify_publish.py \
  --ids <货源ID逗号分隔> --start "<本次重发开始时间>" --out ./erp_data

# 已有 货源ID→新platformItemId 映射时，精确锁定新品
python3 scripts/verify_publish.py --ids <货源ID> --start "<开始时间>" \
  --platform-map ./new_platform_ids.json --out ./erp_data
```

- `--start` 必传，排除旧任务；同一货源ID可同时命中新旧任务，不能混算。
- 顶层 `success` 不是全站成功；必须读取 `sitePublishStatusList`。
- 审核中、站点未回填返回退出码 2；有明确失败返回 1；全部站点 SUCCESS 才返回 0。
- 输出独立 `verify_时间戳/`：`acceptance.csv/json` + 原始 `publish_logs.json`。
- 最终再核对在线商品：新 platformItemId 可查、旧品状态符合预期、在线总数可对账。

## 5. 新旧品与残留失败

| 现象 | 正确解释 | 下一步 |
|---|---|---|
| 中文规格名唯一，仍“规格选项名称重复/Option name translate failed” | 机翻后撞名或翻译失败 | `--unique-suffix` 加数字前缀后重走授权重发；多规格过多时优先精简变体 |
| “此产品与您店铺中的另一产品重复” | 店铺内仍有相同/相似 listing | 下架不等于删除；定位旧 listing，按可用入口删除或修改重复项，勿重复盲发 |
| distribute success，时间窗内长期 NO_TASK | 静默去重或提交未建任务 | 核对是否确实删除旧采集箱身份并取得新 numIid，不重复提交旧身份 |

默认先确认新任务和新品在线，再下架旧品；但下架旧品不能保证解除“产品重复”。保留旧/新 `numIid`、`taskId`、`platformItemId` 对照。
