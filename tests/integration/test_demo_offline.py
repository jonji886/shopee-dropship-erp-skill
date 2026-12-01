# -*- coding: utf-8 -*-
"""离线演示的可复现性测试。

测的不是「输出好不好看」，而是两条承诺：
  ① 所有 case 的自检都成立（样例与生产代码没有跑偏）；
  ② 真的是零网络——socket 熔断生效且计数为 0。
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "scripts" / "demo_offline.py"


def _run(*args):
    return subprocess.run(
        [sys.executable, str(DEMO), *args],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120)


def test_list_has_three_cases():
    r = _run("--list")
    assert r.returncode == 0, r.stderr
    names = r.stdout.split()
    assert set(names) >= {"ip-redline", "price-gap", "erpcode-dup"}


def test_all_cases_pass_and_report_zero_network():
    r = _run("--all")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "PASS  ip-redline" in r.stdout
    assert "PASS  price-gap" in r.stdout
    assert "PASS  erpcode-dup" in r.stdout

    counts = [int(x) for x in re.findall(r"网络尝试 (\d+) 次", r.stdout)]
    assert counts, "输出里没有网络计数，零网络无从证明"
    assert all(c == 0 for c in counts), f"存在对外网络尝试：{counts}"


def test_unknown_case_is_rejected():
    r = _run("--case", "no-such-case")
    assert r.returncode == 2


def test_ip_case_blocks_publish():
    """这个 case 的价值就在于「拦住了」，而不是「跑通了」。"""
    r = _run("--case", "ip-redline")
    assert r.returncode == 0
    assert "sku_ip_redline" in r.stdout
    assert "阻断发布" in r.stdout
