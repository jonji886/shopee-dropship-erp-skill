# pytest 路径：仓库根 + scripts/ + database/
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, os.path.join(ROOT, "database"))


@pytest.fixture(autouse=True)
def isolate_browser_token(monkeypatch):
    """单测不得读取本机真实 Chrome token。

    TokenManager 会话启动会对账浏览器；不隔离的话测试会被开发机登录态污染
    （浏览器 token 会写进 tmp secrets 并压过 env/测试夹具）。
    """
    import erp_auth
    monkeypatch.setattr(erp_auth, "browser_candidates", lambda: [])
    try:
        import erp_token_grab
        monkeypatch.setattr(erp_token_grab, "grab_tokens", lambda: [])
    except Exception:
        pass
