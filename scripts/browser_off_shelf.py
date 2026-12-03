#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Browser Use 单元内使用的 Shopee 轻出海在线商品下架助手（不独立运行）。

在 browser_use(plane="bu") 单元中：
  import aha_browser_use as bu
  exec(open("<skill>/scripts/browser_off_shelf.py").read())
  configure("/absolute/path/offshelf_progress.json")
  run_batch(["platformItemId1", "platformItemId2"], sanity_pid="已知仍在线商品ID")

状态：offshelved=下架后精确搜索无数据；not_found=当前出售中筛选无数据（不代表全状态删除）；
submitted/unverified/error=不可当完成，必须先复查再决定是否重试。工具超时后先读进度文件。
"""
import json
import os
import re
import time

PROG = os.environ.get("OFFSHELF_PROGRESS", os.path.abspath("offshelf_progress.json"))


def configure(progress_path):
    global PROG
    PROG = os.path.abspath(progress_path)


JS_KILL_ZOMBIE = """
document.querySelectorAll('.ant-modal-confirm').forEach(m => {
  if (m.textContent.includes('下架')) {
    const root = m.closest('.ant-modal-root') || m.closest('.ant-modal-wrap') || m;
    root.remove();
  }
});
'ok'
"""
JS_SET = """
(() => {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const tInp = [...document.querySelectorAll('input')].find(i => i.placeholder === '商品标题' && i.offsetParent);
  if (tInp && tInp.value) {
    setter.call(tInp, '');
    tInp.dispatchEvent(new Event('input', {bubbles:true}));
  }
  const inp = [...document.querySelectorAll('input')].find(i => i.placeholder === '商品ID' && i.offsetParent);
  if (!inp) return 'no_input';
  setter.call(inp, '%s');
  inp.dispatchEvent(new Event('input', {bubbles:true}));
  return inp.value;
})()
"""
JS_GET = """
(() => {
  const inp = [...document.querySelectorAll('input')].find(i => i.placeholder === '商品ID' && i.offsetParent);
  return inp ? inp.value : 'no_input';
})()
"""
JS_QUERY = """
(() => {
  const btn = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === '查询');
  if (!btn) return 'no_btn';
  btn.click(); return 'ok';
})()
"""
JS_CHECK = """
(() => {
  const row = document.querySelector('table tbody tr.ant-table-row');
  if (!row) return 'no_row';
  const cb = row.querySelector('input.ant-checkbox-input') || row.querySelector('input[type=checkbox]');
  if (!cb) return 'no_cb';
  if (!cb.checked) cb.click();
  const btn = [...document.querySelectorAll('button')].find(b => b.textContent.trim().startsWith('批量修改'));
  if (!btn) return 'no_batchbtn';
  ['mouseenter','mouseover'].forEach(t => btn.dispatchEvent(new MouseEvent(t, {bubbles:true})));
  return cb.checked ? 'ok' : 'not_checked';
})()
"""
JS_CLOSE_MODAL = """
(() => {
  let n = 0;
  document.querySelectorAll('.ant-modal-close').forEach(x => { x.click(); n++; });
  return n;
})()
"""
JS_MARK_OFF = """
(() => {
  const dd = [...document.querySelectorAll('.ant-dropdown')].find(d => d.offsetParent && d.textContent.includes('批量下架'));
  if (!dd) return 'no_dd';
  const li = [...dd.querySelectorAll('li')].find(l => l.textContent.trim() === '批量下架');
  if (!li) return 'no_li';
  li.id = 'offitem';
  return 'marked';
})()
"""


def _load():
    return json.load(open(PROG, encoding="utf-8")) if os.path.exists(PROG) else {}


def _save(progress):
    os.makedirs(os.path.dirname(PROG), exist_ok=True)
    json.dump(progress, open(PROG, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _search(pid):
    """精确搜索并要求首行文本含目标ID；每次先清标题筛选残留。"""
    for _ in range(3):
        bu.js(JS_SET % pid)
        time.sleep(1)
        if bu.js(JS_GET) != pid:
            continue
        bu.js(JS_QUERY)
        time.sleep(3)
        rows = bu.read_all("table tbody tr", fields=["text"], limit=2)
        if not rows or "暂无数据" in rows[0]["text"]:
            return "not_found"
        if pid not in rows[0]["text"]:
            continue
        return "found"
    return "search_fail"


def _click_offitem():
    """菜单可能在工具调用间隙关闭：标记与真实 CSS 点击必须在同一浏览器单元。"""
    for _ in range(4):
        if bu.js(JS_MARK_OFF) == 'marked':
            bu.click(bu.css("#offitem", match="unique"))
            return True
        match = bu.find("批量修改", search_type="interaction", limit=1).first
        if match:
            bu.click(match)
        time.sleep(1.2)
    return False


def offshelf(pid):
    bu.js(JS_KILL_ZOMBIE)
    status = _search(pid)
    if status != "found":
        return status
    # _search 已校验目标ID；禁止脱离该校验直接勾选默认首行。
    check = bu.js(JS_CHECK)
    if check != 'ok':
        return 'check_' + str(check)
    time.sleep(1)
    if not _click_offitem():
        return "no_offitem"
    time.sleep(2)
    confirmed = False
    for _ in range(5):
        snap = bu.snapshot(within="viewport", view="interactive", max_chars=6000)
        match = re.search(r'(n\d+) button "确 定"', snap)
        if match:
            try:
                bu.click(match.group(1))
                confirmed = True
                break
            except Exception:
                time.sleep(1)
        else:
            time.sleep(1.5)
    if not confirmed:
        return "no_confirm"
    time.sleep(10)
    bu.js(JS_CLOSE_MODAL)
    bu.js(JS_KILL_ZOMBIE)
    time.sleep(1)
    verify = _search(pid)
    if verify == "not_found":
        return "offshelved"
    return "unverified:" + str(verify)[:40]


def run_batch(pids, sanity_pid=None):
    """先可用一个已知在线品做 sanity check，拦截筛选残留造成的批量假 not_found。"""
    progress = _load()
    if sanity_pid:
        sane = _search(str(sanity_pid))
        if sane != "found":
            print(f"SANITY_FAIL {sanity_pid} -> {sane}；未执行任何下架，先检查筛选/登录态", flush=True)
            return False
        print(f"SANITY_OK {sanity_pid}", flush=True)
    for pid in pids:
        if progress.get(pid) in ("offshelved", "not_found"):
            continue
        status = ""
        for _ in range(2):
            try:
                status = offshelf(pid)
            except Exception as exc:
                status = "error:" + str(exc)[:80]
            if status in ("offshelved", "not_found"):
                break
            time.sleep(2)
        progress[pid] = status
        _save(progress)
        print(pid, "->", status, flush=True)
    print("BATCH DONE", flush=True)
    return True
