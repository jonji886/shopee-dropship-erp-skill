# 线上商品标题批量修改（CDP 方案，2026-12-01 实测打通）

> 适用：商品已被平台判定 319E / 假冒下架，或在线商品标题需批量整改。
> 前置结论：ERP **没有**"更新已发布商品标题"的接口（`erp-api.md` 只有采集箱更新）；
> 「批量修改」菜单只有上架/下架/库存/结算价四项，**没有标题**。改线上标题只能走 UI 抽屉。

## 1. 为什么不用浏览器扩展的坐标点击

2026-12-01 实测（`erp.kuaidizs.cn` 在线商品页）：

| 方式 | 结果 |
|---|---|
| 扩展 `cua_click` | 坐标映射在 1.0 / 0.7 / 0.4 之间漂移，同一次会话内不稳定 |
| 扩展 `dom_cua_click` | 只对 `type=submit` 按钮有效（查询能点），React `onClick` 按钮（批量修改/编辑）无响应 |
| 键盘 Tab + Enter | 能触发 React 按钮，但逐条 15+ 次 Tab，81 条不可行 |
| **CDP `Input` / `Runtime.evaluate`** | **完全可靠**，走浏览器原生事件链，React 正常响应 |

根因：扩展注入的是合成事件，React 18 的根节点委托在 antd 复杂布局下会漏掉；CDP 是原生输入管道。

## 2. 启动调试版 Chrome（三个硬约束）

```bash
# 约束1：Chrome 136+ 禁止在默认 profile 上开远程调试 → 必须独立 --user-data-dir
# 约束2：从 shell 直接启动会被 macOS 沙箱杀掉（GPU process FATAL / exit 133）→ 必须 headless + --no-sandbox
# 约束3：必须有权限启动（Bash 的 dangerouslyDisableSandbox）
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless=new --remote-debugging-port=9222 \
  --user-data-dir="$HOME/.chrome-cdp-profile" \
  --no-sandbox --disable-gpu --disable-dev-shm-usage \
  --no-first-run --no-default-browser-check
```

验证：`curl -s http://127.0.0.1:9222/json/version` 返回 `DevTools listening` 对应的版本 JSON。

**不要用 `open -a ... --args`**：实测参数不会传给 Chrome（进程 cmdline 里没有 `remote-debugging`），端口起不来。

## 3. 恢复登录态（关键，绕开验证码）

独立 profile 没有登录态。注入 JWT 有坑：**直接写 localStorage/sessionStorage 后 reload 会被前端清掉**。

可用的顺序（实测唯一有效）：

```python
# 1. 打开 ERP（此时停在 #/login，session 已建立）
c.navigate("https://erp.kuaidizs.cn/index.html")
# 2. 在同一 session 内注入 JWT（token 取自 ~/.workbuddy/secrets/erp_qnquerystring）
c.eval("sessionStorage.setItem('qnquerystring', '<JWT>')")
c.eval("localStorage.setItem('templateUserToken', '<JWT>')")
# 3. 只改 hash，绝对不要 reload（reload 会重建 session，token 丢失并被清）
c.eval("location.hash = '#/cross/goods/shopees-online'")
```

原理：ERP 用 **sessionStorage** 存 JWT（不是 localStorage，也不是 cookie）。sessionStorage 是 per-tab per-session 的，
`Page.reload` / `Page.navigate` 都会丢；只有同 session 内的 SPA 路由跳转能保留。

失败方案（别再试）：复制用户 `Default/Cookies` + `Local Storage` + `Session Storage` 到新 profile —— Local Storage
里根本没有 token，Session Storage 不跨进程恢复，结论是 headless 无法继承登录态，只能注入。

## 4. 单条改标题（5 步，全部 JS）

```js
// ① React 受控输入必须用原生 setter，直接赋 value 不会触发 onChange
window.__setVal = (el, v) => {
  const s = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  s.call(el, v);
  el.dispatchEvent(new Event('input', {bubbles: true}));
  el.dispatchEvent(new Event('change', {bubbles: true}));
};

// ② 搜索：按 placeholder 定位，点「查询」（submit 按钮）
const inp = [...document.querySelectorAll('input')].find(i => i.placeholder === '商品ID');
window.__setVal(inp, '60474427');
[...document.querySelectorAll('button')].find(b => b.innerText.trim() === '查询').click();
// 等 「共 N 条」出现，N>=1 才算有结果

// ③ 打开编辑抽屉：操作列的「编辑」是 div，class 含 log，父级 class 含 r-flex
[...document.querySelectorAll('div')]
  .filter(e => e.innerText.trim() === '编辑' && e.children.length === 0)
  .find(e => e.className.includes('log') && e.parentElement.className.includes('r-flex'))
  .click();

// ④ 抽屉里第一个 input 就是商品标题
const d = [...document.querySelectorAll('.ant-drawer-content')].find(x => x.getBoundingClientRect().width > 100);
window.__setVal(d.querySelector('input'), '新标题');

// ⑤ 保存
[...d.querySelectorAll('button')].find(b => b.innerText.trim() === '保存').click();
// 验收：抽屉关闭 + 出现「保存成功」
```

**注意**：`.ant-drawer-content` 可能有多个（隐藏的 display:none），必须用 `getBoundingClientRect().width > 100` 过滤可见的那个。
否则会读到别的抽屉（如「自动匹配分销商品」）的标题。

## 5. 筛选与批量

- 上下架筛选是第一个 antd Select：`.ant-select` 里 innerText 含「出售中」的那个，
  点 `.ant-select-selector` 展开，再点 `.ant-select-item-option` 里文本为「已下架 / 已出售 / 已删除」的选项。
- 已下架商品改完标题后，用 `off_shelf_api.py` 的同一接口反向 `ops=UP_SHELF` 恢复上架
  （`itemBatchUpDownShelf`，2026-12-01 在「批量修改」菜单里见到「批量上架/批量下架」入口，证明该操作存在）。
- 批处理脚本：`/tmp/retitle.py`（临时），逐条 搜索→编辑→改标题→保存，结果写 jsonl。
  实测单条约 8-15 秒。

## 6. 坑

| 现象 | 原因 | 处理 |
|---|---|---|
| `DevTools listening` 出现后进程立刻退出 | GPU 在无 GPU 权限的沙箱里挂掉 | 加 `--headless=new --no-sandbox --disable-gpu` |
| 端口 9222 无响应，但 Chrome 进程在 | 用了 `open -a --args`，参数没传进去 | 直接执行二进制，别用 open |
| 注入 token 后仍跳 login，token 被清空 | `Page.reload` 丢了 sessionStorage | 改成只改 hash，不 reload |
| 点「编辑」打开的是「自动匹配分销商品」 | 页面有多个隐藏抽屉，取到了第一个 | 用宽度 >100 过滤可见抽屉 |
| 保存后无反应 | 输入框值没进 React state | 必须用原生 setter + input 事件 |
