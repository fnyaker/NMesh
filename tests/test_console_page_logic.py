"""The rules under the console's buttons, without a browser.

`test_console_browser.py` drives the same behaviour for real and is skipped
where there is no browser; this holds the decisions everywhere `node` is.
"""
import pathlib
import shutil
import subprocess

import pytest

from src import webassets

NODE = shutil.which("node")
SUITE = pathlib.Path(__file__).with_name("console_logic_test.js")


@pytest.mark.skipif(NODE is None, reason="node is needed to run the JS")
def test_the_console_decides_from_what_the_node_reports(tmp_path):
    ui, console = tmp_path / "ui.js", tmp_path / "console.js"
    ui.write_text(webassets.ui.JS, encoding="utf-8")
    console.write_text(webassets.console.CONSOLE_PAGE_JS, encoding="utf-8")
    result = subprocess.run([NODE, str(SUITE), str(ui), str(console)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("page", ["console", "nodeview", "chat", "contacts", "fleet",
                                  "terminal", "packages"])
def test_a_page_signs_in_through_the_shared_door(page):
    """Five pages each reading the refusal their own way is how one of them
    came to answer "not reachable" to a wrong password."""
    source = pathlib.Path(webassets.__file__).with_name(page + ".py").read_text(
        encoding="utf-8")
    assert "await signIn(" in source
    assert "/api/login" not in source


@pytest.mark.parametrize("page", ["console_join", "nodeview", "fleet"])
def test_a_drawing_from_a_node_goes_through_the_one_check(page):
    """The page may be driving another node, and this is that node's markup."""
    source = pathlib.Path(webassets.__file__).with_name(page + ".py").read_text(
        encoding="utf-8")
    assert source.count("qr_svg") == source.count(".qr_svg)") == source.count("qrHTML(") > 0
