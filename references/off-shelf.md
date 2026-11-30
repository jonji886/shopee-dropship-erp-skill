# Shopee 轻出海商品批量下架操作手册

> 用途：下架低价、倒挂、零出单或被替换的线上商品。
> 配套：`off_shelf.py`（映射）+ `browser_off_shelf.py`（受控浏览器执行与复查）。

## 1. 输入与边界

- 输入下架对象必须是 `platformItemId`；货源ID只用于映射，不在在线商品页直接搜索。
- 映射命令：`python3 scripts/off_shelf.py --ids-file ./to_remove_ids.txt --out ./off_shelf_result.json`。
- **【2026-11-17 补充】走接口下架时不需要货源ID，也不需要 `off_shelf.py` 映射**：直接取在线行的 `numIid` 提交即可。实测 `itemSourceLinks` 大量为空（某店 113 行只有 28 行有值），依赖货源ID反查会让 70%+ 的商品下不了架。
- 同一货源重发后会有多个平台商品ID，必须核对任务/标题/时间，不能只按货源ID猜新旧。
- 浏览器保持「Shopee轻出海 → 在线商品」；登录/验证码按 Browser Use 规则交用户接管。
- **【2026-11-16 更正】`itemBatchUpDownShelf` 可用**：此前 500 是请求体字段用错（传了 platformItemId），不是接口不可用。正确契约见第 5 节，优先走接口，浏览器流程仅作兜底/验收。

## 2. 稳健浏览器流程

在 `browser_use(plane="bu")` 单元中：

```python
import aha_browser_use as bu
exec(open("<skill>/scripts/browser_off_shelf.py").read())
configure("/absolute/path/offshelf_progress.json")
run_batch(
    ["platformItemId1", "platformItemId2"],
    sanity_pid="一个已知仍在线的平台商品ID",  # 强烈建议每批首跑传入
)
```

每个商品必须完成闭环：

1. 清“商品标题”筛选残留，精确输入商品ID并回读。
2. 搜索结果首行必须包含目标ID，否则不得勾选；禁止勾选默认第一行。
3. 勾选该行，触发“批量修改”。下拉菜单可能不被快照收录，也会在工具调用间隙关闭。
4. 在同一浏览器单元内标记可见“批量下架”菜单项 → CSS 真实点击 → 快照提取“确 定”ref → 真实点击。
5. 等待后再次精确搜索；仅当返回“暂无数据”才记 `offshelved`。
6. 清空筛选后核对在线总数；数量只能作旁证，逐品复查才是依据。

**全 JS 点击“批量下架/确定”不等于真实下架。不能用按钮消失、提交提示或工具返回成功代替搜索复查。**

## 3. 进度与异常恢复

`offshelf_progress.json` 逐品即时保存，重复执行会跳过完成项。

| 状态 | 含义 | 是否完成 |
|---|---|---|
| `offshelved` | 操作后出售中精确搜索无数据 | 是 |
| `not_found` | 当前“出售中”筛选下无数据 | 本流程完成；不是全状态删除证明 |
| `submitted` / `unverified` / `error` | 结果未闭环 | 否，先复查再决定重试 |

- 浏览器 `COMMAND_TIMEOUT` 不代表动作未执行：先读进度文件和当前页面，禁止盲目重放。
- 连续出现意外 `not_found` 时，用已知在线品做 sanity check；若它也查不到，说明筛选残留、登录态或页面异常，整批停止。
- SPA 导航、刷新或重连后旧 ref 失效；重新观察，不刷新页面来“清状态”。
- 僵尸确认弹窗只清与下架相关的 `.ant-modal-confirm`，不要无差别删除业务弹窗。

## 4. 与重发的关系

- 默认先确认新任务和新品在线，再下架旧品，避免空窗。
- **下架 ≠ 删除**：旧 listing 下架后仍可能触发“此产品与您店铺中的另一产品重复”。遇此错误需定位并删除/修改重复 listing，不要反复下架或重发。
- 公共采集箱删除与线上商品下架是两套状态，互不作为对方完成证明。

## 5. 接口批量下架（2026-11-16 实测，优先走这条）

来源：ERP 前端 `app.7cc506d6.js` 与 `CrossPlatformGoods` chunk 反查 + 直连实测。认证沿用 `erp_api_client.py`（`qnquerystring` + `appType:3`）。

| 步骤 | 接口 | 请求体 / 返回 |
|---|---|---|
| 1 取在线行 | `POST /bhd/item/sysItem/listOfItemRelationPlatformItemView` | `{platformList:["shopees"], sellerIdList:["<sellerId>"], pageNo:1, pageSize:100, itemType:1, approveStatus:"onsale"}`；返回 `data.list`，每行含 `numIid / sellerId / platform / approveStatus / itemSourceLinks[].sourceNumIid` |
| 2 提交下架 | `POST /item/item/itemBatchUpDownShelf` | `{list:[{numIid,sellerId,platform}], ops:"DOWN_SHELF"}`；返回 `data.cacheKey`（**按用户复用，同一用户多任务会覆盖**） |
| 3 轮询 | `POST /item/async/getProgress` | `{asyncCode:<cacheKey>}`；`progress` 到 100 后读 `result.successSize/failSize/dataList[].isSuccess` |
| 4 验收（必做） | 重复步骤 1，`approveStatus:"onsale"` 与 `"instock"` 各拉一遍 | 目标 numIid 必须全部从 onsale 消失且出现在 instock；**不能用进度 100 或 successSize 代替状态复查** |

注意：
- `/item/sysItem/queryPlatformItemListWithPage` **忽略 `approveStatus`**，返回全状态行，不能用于验收；它也不含 `approveStatus` 字段。
- 下架对象是 `numIid`（在线行的 ERP 平台商品ID，形如 51685259），**不是货源ID、不是 outerId**；发布记录里的 `platformItemId` 与该 `numIid` 同源。`outerId` / `varietyOuterId` 是 ERP 商品编码，拿它下架必然失败。
- 大批量任务进度会在中间值停留数分钟（实测 36 行约 2–3 分钟），不要重复提交；cacheKey 复用导致二次提交会覆盖进度记录，先用状态复查判断。
- 实测：2 行试写 + 36 行批量，`successSize=36, failSize=0`，onsale 149→113、instock 152→188，逐行复查全部迁移。

### 5.1 轮询的坑（2026-11-17 实测，最容易误判的地方）

一次 50 行的实操踩出来的，按顺序看：

| 现象 | 真相 | 正确动作 |
|---|---|---|
| 提交返回 `success:true` 且给了 cacheKey | **只代表请求入队**，不代表商品已下架 | 继续轮询 |
| `progress=0` 持续 60 秒以上 | **任务在排队，不是失败**。实测 16 行约 3 分钟才启动，34 行约 4 分钟 | 继续等，不要改参数重试 |
| 再次提交返回 `errorCode:200 / success:false / errorMessage:"上次操作还未结束,请勿重复提交"` | 上一任务仍在跑，这是并发保护 | **立刻停止重试**，回去轮询原 cacheKey |
| cacheKey 两次提交完全相同（形如 `erp_item_batch_item_up_down_shelf_cache_key_<userId>_<userId>`） | 按用户固定复用，**不能凭 cacheKey 变化判断是否新建任务** | 用状态复查判断，不看 cacheKey |
| `numIid` 传 int 或 string | 两种都能成功（16 行 int、34 行 string 各成功一批） | 不用纠结类型 |
| 步骤 1 返回的 `total` 字段跳动（113/1000/0） | 分页 total 不可靠 | 用累计 `list` 长度判断条数，翻到 `len(lst)<pageSize` 为止 |

**排错优先级**：先等够 4 分钟 → 再拉一次 onsale 计数看有没有在减 → 减了就等它跑完；一条没减且 progress 仍是 0，才怀疑参数或接口改版。

❌ 反面案例：第一次遇到 `progress=0` 60 秒，误判接口失效；复查发现商品的在线数一条没少，其实是任务还在排队。**如果当时改参数重投，会同时踩「重复提交被拒」和「cacheKey 覆盖」两个坑。**

✅ 本次实测结果：50 行分两批（16 + 34），两批 `failSize=0`，onsale 113→63，逐条比对 50 个目标全部迁移，无误伤。
