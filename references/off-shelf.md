# Shopee轻出海商品批量下架操作手册

> 用途：批量下架已上架的低价/倒挂/零出单商品。
> 配套脚本：`scripts/off_shelf.py`

## 一、前置条件

- ERP已登录，浏览器在「Shopee轻出海-在线商品」页面
- 待下架货源ID清单已准备好（文件或命令行）
- token有效（`python3 scripts/erp_api_client.py token check`）

## 二、完整流程

### Step 1: 建立货源ID → platformItemId映射

```bash
python3 scripts/off_shelf.py --ids-file ./to_remove_ids.txt --out ./off_shelf_result.json
```

输出包含：
- `matched`: 货源ID → platformItemId 映射表
- `unmatched`: 未匹配到的货源ID（可能已下架或发布失败）
- `platform_ids`: 平台商品ID列表（供后续UI操作）

### Step 2: 通过浏览器UI批量下架

拿到platform_ids后，通过browser_use在ERP页面逐个操作：

```
对每个platformItemId:
  1. 在「商品ID」搜索框输入该ID，点查询
  2. 勾选表格中的商品checkbox
  3. hover「批量修改」下拉菜单
  4. 点「批量下架」
  5. 在确认弹窗中点「确定」
  6. 等待「批量更新」弹窗消失（约8-12秒）
  7. 再处理下一个
```

### 关键踩坑（必看）

1. **必须等批量更新弹窗消失再继续下一个**
   - 之前失败就是因为没等完就搜下一个，导致新搜索打断了正在进行的下架
   - 每个商品约需15-20秒，不要急

2. **hover批量修改后菜单可能不出现**
   - 需要同时触发mouseenter和mouseover事件
   - 等1.5秒确认菜单展开后再点「批量下架」

3. **商品ID搜索框用平台ID精确搜索**
   - 输入platformItemId，搜索结果只有1个商品
   - 不要用货源ID搜索（搜不到）

4. **确认弹窗按钮选择器**
   - 按钮文本是「确定」，注意去空格后匹配
   - 选择器：`.ant-modal-confirm-btns button, .ant-modal-footer button`

## 三、下架API（未搞通，仅记录）

已确认API路径：
```
POST /item/item/itemBatchUpDownShelf
Content-Type: application/json;charset=UTF-8
qnquerystring: <JWT>
appType: 3
```

试了十几种body格式都返回500"系统异常"：
- `{"ops":[{"itemId":"xxx","type":2}]}` → 500
- `{"ops":[{"platformItemId":"xxx","type":2}]}` → 500
- `{"ops":[{"itemId":"xxx","type":2,"shopId":"xxx","platform":"shopees"}]}` → 500
- `{"itemIds":["xxx"],"type":2}` → "ops is null"

**结论**：ops参数必须存在，但数组内对象结构还需进一步抓包确认。
下次重新操作时，优先在浏览器DevTools Network面板抓一次真实请求body。

## 四、批量更新进度轮询

下架后有个进度轮询接口：
```
POST /item/async/getProgress
```
但实际操作中通过等待弹窗消失即可，不需要主动轮询。

## 五、验证

下架完成后，清空搜索框看在线商品总数：
- 之前226条，下架34个后变为192条
- 数量应与预期一致（减去之前已下架的）

## 六、常见问题

| 问题 | 原因 | 解决 |
|------|------|------|
| 搜索商品ID返回暂无数据 | 该商品已下架 | 跳过，说明之前已下架成功 |
| 勾选后批量修改菜单不出现 | hover事件未触发 | 重新hover，等1.5秒 |
| 点确定后弹窗不消失 | 批量更新进行中 | 等10-15秒 |
| 总数没减少 | 下架被新搜索打断 | 重新跑，确保每个都等完 |
