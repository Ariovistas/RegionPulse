"""Runs the browser model's node tests when Node.js is installed; skipped otherwise."""
import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_status_model_in_node():
    test_file = Path(__file__).parent / "web" / "status-model.test.js"
    r = subprocess.run(["node", "--test", str(test_file)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_history_model_in_node():
    test_file = Path(__file__).parent / "web" / "history-model.test.js"
    r = subprocess.run(["node", "--test", str(test_file)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr


WEB = Path(__file__).parent.parent / "src" / "regionpulse" / "web"


@pytest.mark.parametrize("page", ["index.html", "console.html"])
def test_pages_have_no_inline_script_or_handlers(page):
    import re

    html = (WEB / page).read_text()
    assert re.search(r"<script>", html) is None and re.search(r"\son[a-z]+=", html) is None


@pytest.mark.parametrize("js", ["app.js", "console.js"])
def test_scripts_do_not_use_innerhtml_with_data(js):
    src = (WEB / js).read_text()
    assert "innerHTML" not in src and "eval(" not in src and "document.write" not in src


def test_console_keeps_token_in_session_storage_only():
    src = (WEB / "console.js").read_text()
    assert "sessionStorage" in src and "localStorage" not in src
