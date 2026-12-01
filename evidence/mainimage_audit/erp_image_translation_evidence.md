# 实证：轻出海 ERP 铺货链路是否对图片做翻译/处理

采集时间：2026-11-16 14:35-14:45 GMT+8
数据来源：快递助手 ERP 生产接口 `/item/distribute/queryLogs`（token 为卖家本人在用登录态）
样本：2026-10-20 ~ 2026-11-16 的 Shopee 轻出海发布记录 **243 条**

---

## 结论

**ERP 在铺货时对图片不做任何处理。原图原样进平台。100%，零例外。**

---

## 证据 1：toPicUrl ≡ picUrl，243/243

| 字段 | 含义 | 实测 |
|---|---|---|
| `picUrl` | 源商品图（1688/拼多多采集图） | 243/243 非空 |
| `toPicUrl` | 发往目标平台的图 | 243/243 非空 |
| **两者完全相等** | — | **243/243 = 100.0%** |

243 条记录中，`toPicUrl` 与 `picUrl` 逐字符完全相同，且域名 100% 为 `cbu01.alicdn.com`（1688 图片 CDN）。

样例（itemId=55547628）：
```
picUrl  : https://cbu01.alicdn.com/img/ibank/O1CN01KFjv941M2G4EEvM23_!!2009911376-0-cib.jpg
toPicUrl: https://cbu01.alicdn.com/img/ibank/O1CN01KFjv941M2G4EEvM23_!!2009911376-0-cib.jpg
```

→ 发布时不存在"图片翻译"这一步。没有替换、没有重绘、没有改字。

---

## 证据 2（对照实验，最有说服力）：视频被拦 95 个，图片零校验

同一条发布链路的 extInfo 里，视频有完整的规格校验逻辑：

| 字段 | 实际返回值 | 条数 |
|---|---|---|
| `SHOPEES_VIDEO_CHECK_RESULT` = success（校验通过） | — | 82 |
| `MAIN_VIDEO_UPLOAD_FILTER_ERROR` | `视频宽高比为:1280.0 / 720.0, 非 1:1 或 3:4` | 30 |
| 同上 | `720.0 / 1280.0, 非 1:1 或 3:4` | 18 |
| 同上 | `954.0 / 540.0, 非 1:1 或 3:4` | 4 |
| 同上 | `544.0 / 960.0, 非 1:1 或 3:4` | 3 |

**177/243 条记录触发了视频校验，其中 95 个视频因为宽高比不合规被直接过滤、不予发布。**

→ 关键推论：**这条链路具备媒体文件预处理能力，并且已经在对视频生效。它选择性地只处理视频，对图片没有任何对应字段、没有任何校验、没有任何过滤。**

这不是"没能力做"，是"没做"。

---

## 证据 3：图片翻译是独立接口 + 独立额度，与铺货链路解耦

从 ERP 前端代码（`erp/1.5.1/app.7cc506d6.js`）提取：

| 接口 | 作用 | 是否在铺货链路内 |
|---|---|---|
| `/item/materials/imageTranslate` | 图片翻译 | ❌ 独立，用户手动触发 |
| `/item/materials/imageWhiteBackground` | 图片白底 | ❌ 独立 |
| `/item/materials/queryTodayProcessCount` | 查剩余额度 | ❌ 独立 |
| `/item/distribute/batchPublish` | 铺货发布 | — 不含任何图片处理参数 |

卖家账号实际额度（`queryTodayProcessCount` 实测）：

```
imageTranslateFreeRemaining  : 4      图片翻译免费剩余 4 张
imageTranslatePaidRemaining  : 0      付费剩余 0 张
todayImageTranslateProcessCount : 4   今日已用 4 张
whiteBackgroundFreeRemaining : 1      白底图免费剩余 1 张
```

→ 如果铺货时自动翻译，就不会存在"剩余额度"这个概念。额度制本身就证明它是**用户主动触发的一次性扣费动作**。

---

## 证据 4：AI 只处理标题，不处理图片

同一条记录（taskId=369904）的 extInfo 里存在：

```
AI_TITEL: "热销四叶草元素串珠配饰短款手机挂绳手腕绳手机壳垫片钥匙扣挂件防滑防丢实用"
FROM_TITLE: "四叶草元素手机挂绳短款串珠配饰钥匙扣挂件手机壳垫片手腕绳"
```

ERP 用 AI 给标题加了"热销""防滑防丢实用"等修饰词。

→ 链路里对**文本**有 AI 加工环节，字段名叫 AI_TITEL；**图片没有任何对应的处理字段或结果字段**。

---

## 证据 5：带中文 banner 的图被原样送上去的比例

把 243 条发布记录与 2026-11-02 的主图风险扫描（`erp_data/chinese_mainimage_risk.csv`）按 itemId 关联：

| 源图风险等级 | 条数 | 占比 |
|---|---|---|
| A 级（满版中文 1688 促销 banner） | **92** | 37.9% |
| B 级（含少量中文） | 28 | 11.5% |
| 未在风险表 | 122 | 50.2% |
| 其他 | 1 | 0.4% |

**120/243（49.4%）的发布记录，是把带中文的源图直接送进了 Shopee。**

---

## 未能验证的一环（标注 UNKNOWN）

**Shopee 服务端在收录图片后是否做二次处理，本次无法验证。**

尝试过的路径与失败原因：

| 路径 | 结果 |
|---|---|
| Shopee MY 商品页 `shopee.com.my/product/{shopid}/{itemid}` | 返回 163818 字节固定空壳，与访问任意不存在页面字节数完全一致 → 反爬，200 不代表页面存在 |
| 浏览器直接打开 shopee.com.my / shopee.sg | 被判定 `scene=crawler_item`，重定向到 `verify/traffic` 验证页 |
| 知虾 `queryshopeeitemdetailbatch`（用 platformItemId 查） | 返回「计费失败: 积分不足」 |
| Shopee 公开 API `/api/v4/search/search_items` | HTTP 403 |

→ 因此"Shopee 侧渲染图内容 = 源图内容"这一条，本次只能标为 **INFERRED（高置信）**，不是 VERIFIED。

支撑该推断的间接依据：
1. 同链路视频有校验、图片零处理（证据 2）——链路上没有图片加工动作
2. 若平台会自动翻译图片文字，妙手/芒果店长/快递助手三家不会把"图片翻译"做成单独付费产品（证据 3）
3. 图片跨平台流转是「转存」（复制到平台 CDN），不是「重绘」；同一批 TikTok 商品中部分图 URL 变为 `p3-flow-sign.byteimg.com` 平台图床，说明发生了转存

---

## 附带发现

243 条记录中 `toCategoryName` 字段 **100% 为空或 `[]`**。类目信息在发布记录里没有落值，建议单独核查是否影响平台端类目匹配。
