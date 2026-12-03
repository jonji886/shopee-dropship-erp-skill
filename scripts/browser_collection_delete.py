#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Browser Use 单元内使用的公共采集箱精确删除助手（不独立运行）。

仅用于“删除旧采集箱身份→重新采集”的第一步；删除不影响线上商品。
  import aha_browser_use as bu
  exec(open("<skill>/scripts/browser_collection_delete.py").read())
  configure("/absolute/path/collection_delete_progress.json")
  run_delete(["货源ID1", "货源ID2"])

禁止把默认列表第一行当目标；每步都校验行内货源ID。不要在未核对行时勾选或铺货。
"""
import json
import os
import re
import time

PROG = os.environ.get("COLLECTION_DELETE_PROGRESS", os.path.abspath("collection_delete_progress.json"))


def configure(progress_path):
    global PROG
    PROG = os.path.abspath(progress_path)


JS_SET_SOURCE = """
(() => {
  const item = document.querySelector('.ant-select-selection-item[title="未认领"]');
  if (item) {
    const x = item.querySelector('.ant-select-selection-item-remove .anticon-close');
    if (x) { x.dispatchEvent(new MouseEvent('click', {bubbles:true})); x.click(); }
  }
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  const inp = [...document.querySelectorAll('input')].find(i => i.placeholder === '货源ID' && i.offsetParent);
  if (!inp) return 'no_input';
  setter.call(inp, '%s');
  inp.dispatchEvent(new Event('input', {bubbles:true}));
  return inp.value;
})()
"""
JS_QUERY = """
(() => {
  const btn = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === '查询' && b.offsetParent);
  if (!btn) return 'no_btn';
  btn.click(); return 'ok';
})()
"""
JS_ROW_TEXT = """
(() => {
  const row = document.querySelector('table tbody tr.ant-table-row');
  return row ? row.textContent : '';
})()
"""
JS_CLICK_ROW_DELETE = """
(() => {
  const row = document.querySelector('table tbody tr.ant-table-row');
  if (!row) return 'no_row';
  const leaves = [...row.querySelectorAll('*')].filter(e => e.children.length === 0 && e.textContent.trim() === '删除');
  if (!leaves.length) return 'no_delete';
  leaves[0].click(); return 'clicked';
})()
"""


def _load():
    return json.load(open(PROG, encoding="utf-8")) if os.path.exists(PROG) else {}


def _save(progress):
    os.makedirs(os.path.dirname(PROG), exist_ok=True)
    json.dump(progress, open(PROG, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _query():
    bu.js(JS_QUERY)
    time.sleep(3)


def _search(source_id):
    for _ in range(3):
        value = bu.js(JS_SET_SOURCE % source_id)
        if value != source_id:
            time.sleep(1)
            continue
        time.sleep(1)
        _query()
        text = bu.js(JS_ROW_TEXT) or ""
        if not text:
            return "not_found"
        if source_id in text:
            return "found"
    return "search_fail"


def delete_by_source_id(source_id):
    status = _search(source_id)
    if status != "found":
        return status
    if bu.js(JS_CLICK_ROW_DELETE) != "clicked":
        return "no_delete_button"
    time.sleep(2)
    snap = bu.snapshot(within="viewport", view="interactive", max_chars=4000)
    match = re.search(r'(n\d+) button "删 除"', snap)
    if not match:
        return "no_confirm"
    bu.click(match.group(1))
    time.sleep(3)
    _query()
    text = bu.js(JS_ROW_TEXT) or ""
    if source_id not in text:
        return "deleted"
    return "delete_unverified"


def run_delete(source_ids):
    progress = _load()
    for sid in source_ids:
        if progress.get(sid) in {"deleted", "not_found"}:
            continue
        try:
            status = delete_by_source_id(sid)
        except Exception as exc:
            status = "error:" + str(exc)[:100]
        progress[sid] = status
        _save(progress)
        print(sid, "->", status, flush=True)
    print("DELETE BATCH DONE；deleted 仅指公共采集箱，线上旧品需另行处理", flush=True)
