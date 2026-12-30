"""The tools run by hand still run.

`mesh_sim.py`, `api_fuzz.py` and `ui_walk.py` are how the mesh is measured and
the console attacked, and nothing else in the repository calls them: a renamed
import or a moved element would be found on the day somebody needs an answer.
One very small run of each, as its own process, the way a person starts it.

And `js.py`, which decides whether a page's script is checked at all: absent
`node` is a skip on a laptop and a failure in CI.
"""
import asyncio
import http.server
import os
import pathlib
import re
import subprocess
import sys
import threading

import pytest

from src import webassets
from tests.test_webconsole import PW, _make_console
from tests.tools import api_fuzz
from tests.tools.js import IN_CI, needs_node, run_node

ROOT = pathlib.Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tests" / "tools"


def _python(*arguments, timeout=90, **environ):
    return subprocess.run([sys.executable, *map(str, arguments)], cwd=ROOT,
                          capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **environ})


class TestTheSimulator:
    def test_a_mesh_of_four_nodes_delivers(self):
        result = _python(TOOLS / "mesh_sim.py", "--fast", "--procs", "1",
                         "--nodes", "4", "--degree", "2", "--pairs", "1",
                         "--settle", "0.5", "--wait", "20")
        assert result.returncode == 0, result.stdout + result.stderr
        assert "built 4 nodes" in result.stdout and "0 links failed" in result.stdout
        assert "first contacts 1/1" in result.stdout, result.stdout

    def test_a_mesh_that_delivers_nothing_is_not_a_success(self):
        result = _python(TOOLS / "mesh_sim.py", "--fast", "--procs", "1",
                         "--nodes", "4", "--degree", "2", "--pairs", "1",
                         "--settle", "0.5", "--wait", "0")
        assert "first contacts 0/1" in result.stdout, result.stdout + result.stderr
        assert result.returncode == 1

    def test_a_worker_that_dies_is_shown_with_its_reason(self, tmp_path):
        result = _python(TOOLS / "mesh_sim.py", "--procs", "2", "--nodes", "2",
                         "--src", tmp_path)
        assert result.returncode == 1
        assert "No module named 'src'" in result.stderr, result.stderr


class TestTheConsoleFuzzer:
    async def test_a_run_against_a_real_console(self, tmp_path):
        table = tmp_path / "routes"
        table.write_text("GET /api/state\n")
        node, console = await _make_console()
        try:
            result = await asyncio.to_thread(
                _python, TOOLS / "api_fuzz.py", f"http://127.0.0.1:{console.port}",
                PW, "--rounds", "1", "--routes", table)
        finally:
            console.stop()
            await node.stop()
        assert result.returncode == 0, result.stdout + result.stderr
        assert re.search(r"without a session: \{.*401", result.stdout), result.stdout
        assert re.search(r"hostile requests: \{.*\d", result.stdout), result.stdout
        assert "0 distinct findings" in result.stdout

    async def test_it_reports_a_console_that_answers_anybody(self, tmp_path):
        """A fuzzer that reports nothing whatever it meets would pass the run
        above too."""
        class Open(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                broken = self.path.startswith("/api/state") and "Cookie" in self.headers
                self.send_response(500 if broken else 200)
                self.send_header("Set-Cookie", "session=x")
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            do_POST = do_GET

            def log_message(self, *args):
                pass

        table = tmp_path / "routes"
        table.write_text("GET /api/state\n")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Open)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            result = await asyncio.to_thread(
                _python, TOOLS / "api_fuzz.py",
                f"http://127.0.0.1:{server.server_port}", "any", "--rounds", "1",
                "--routes", table)
        finally:
            server.shutdown()
            server.server_close()
        assert result.returncode == 1, result.stdout + result.stderr
        assert "NO-SESSION GET /api/state -> 200" in result.stdout
        assert "GET /api/state -> 500" in result.stdout

    def test_its_own_table_reaches_the_console_s_routes(self):
        table = api_fuzz.routes(None)
        assert ("GET", "/api/remote/targets") in table and len(table) > 20


def _a_browser_starts() -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False
    return _python("-c", "from playwright.sync_api import sync_playwright as s\n"
                         "from tests.tools.ui_walk import launch\n"
                         "with s() as p: launch(p).close()").returncode == 0


class TestThePageWalk:
    def _stub(self, tmp_path):
        """Playwright is optional: a stand-in lets the tool start without it."""
        package = tmp_path / "playwright"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "sync_api.py").write_text("sync_playwright = None\n")
        return str(tmp_path)

    def test_it_starts(self, tmp_path):
        result = _python(TOOLS / "ui_walk.py", "--help",
                         PYTHONPATH=self._stub(tmp_path))
        assert result.returncode == 0, result.stderr
        assert "--out" in result.stdout

    def test_what_it_types_into_is_on_the_page(self):
        source = (TOOLS / "ui_walk.py").read_text()
        ids = set(re.findall(r"[\"']#([a-z-]+)", source))
        assert {"password", "nav"} <= ids
        for name in ids:
            assert f'id="{name}"' in webassets.INDEX_HTML, name
        nav = webassets.INDEX_HTML.split('id="nav"', 1)[1].split("</nav>", 1)[0]
        assert nav.count("data-tab=") >= 4

    @needs_node
    def test_the_scripts_it_runs_in_the_page_parse(self, tmp_path):
        source = (TOOLS / "ui_walk.py").read_text()
        scripts = re.findall(r'page\.evaluate\("""(.*?)"""', source, re.S)
        assert len(scripts) == 3
        for number, script in enumerate(scripts):
            page = tmp_path / f"{number}.js"
            page.write_text("(" + script.encode().decode("unicode_escape")
                            .encode("latin-1", "ignore").decode("utf-8", "ignore") + ");")
            run_node("--check", page)

    async def test_a_walk_in_a_real_browser(self, tmp_path):
        if not await asyncio.to_thread(_a_browser_starts):
            assert not IN_CI, "no browser starts in CI: see docker/Dockerfile.test"
            pytest.skip("needs Playwright and its Chromium, which are optional")
        node, console = await _make_console()
        try:
            result = await asyncio.to_thread(
                _python, TOOLS / "ui_walk.py", f"http://127.0.0.1:{console.port}",
                PW, "--out", tmp_path / "shots")
        finally:
            console.stop()
            await node.stop()
        # 1 is "walked, and found something to say"; anything else is a crash.
        assert result.returncode in (0, 1), result.stderr
        assert re.search(r"^\d+ findings", result.stdout, re.M), result.stderr
        assert "script error" not in result.stdout, result.stdout
        shots = {path.name.split("-")[0] for path in (tmp_path / "shots").iterdir()}
        assert shots == {"desktop", "phone"}


class TestAMissingNode:
    """Run in a process of its own, with a PATH that holds no `node`."""

    def _suite(self, tmp_path, ci):
        return _python("-m", "pytest", "-q", "-n", "0", "-rs", "-p", "no:cacheprovider",
                       "tests/test_webassets.py", "-k", "test_the_script_parses",
                       PATH=str(tmp_path), CI=ci)

    def test_is_a_failure_in_ci(self, tmp_path):
        result = self._suite(tmp_path, "true")
        assert result.returncode == 1, result.stdout
        assert "node is not installed" in result.stdout
        assert not re.search(r"\d+ (skipped|passed)", result.stdout), result.stdout

    @pytest.mark.parametrize("ci", ["", "false"])
    def test_is_a_skip_elsewhere(self, tmp_path, ci):
        result = self._suite(tmp_path, ci)
        assert result.returncode == 0, result.stdout
        assert "skipped" in result.stdout and "passed" not in result.stdout
