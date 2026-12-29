"""The console in a real browser, on a real node.

What only a browser can hold: which screen is on show after which press, and
whether a button that says a thing did it. Skipped where there is no browser;
`test_console_page_logic.py` holds the rules underneath with `node` alone.
"""
import asyncio
import functools
import os
import pathlib
import shutil
import socket
import subprocess

import pytest

from src.node import MeshNode
from src.webconsole import WebConsole
from src.transports.manager import TransportManager
from src.transports.registry import register_all

NODE = shutil.which("node")
SUITE = pathlib.Path(__file__).with_name("console_browser_test.js")
PW = "correct-horse-battery-staple"


@functools.lru_cache(maxsize=1)
def _browser_env():
    """The environment in which `require('playwright')` finds a browser, or
    None. Asked once, at the first test and not at collection."""
    if NODE is None:
        return None
    env = dict(os.environ)
    npm = shutil.which("npm")
    if npm and not env.get("NODE_PATH"):
        root = subprocess.run([npm, "root", "-g"], capture_output=True,
                              text=True, timeout=60)
        env["NODE_PATH"] = root.stdout.strip()
    probe = subprocess.run(
        [NODE, "-e", "const p = require('playwright').chromium.executablePath();"
                     "process.exit(require('fs').existsSync(p) ? 0 : 1)"],
        capture_output=True, env=env, timeout=60)
    return env if probe.returncode == 0 else None


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("0.0.0.0", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize("scenario", ["tabs", "udp", "listeners", "config", "login"])
async def test_in_a_browser(scenario, tmp_path):
    env = await asyncio.to_thread(_browser_env)
    if env is None:
        pytest.skip("node with playwright and chromium is needed")
    config = tmp_path / "nmesh.conf"
    config.write_text("# nothing set: every value is its default\n")
    node = MeshNode(transport_manager=register_all(TransportManager()))
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, config_path=str(config))
    console.start(loop=asyncio.get_running_loop())
    try:
        if scenario == "listeners":
            for _ in range(2):
                with socket.socket() as sock:
                    sock.bind(("127.0.0.1", 0))
                    port = sock.getsockname()[1]
                await node.add_listen(f"tcp://127.0.0.1:{port}")
        result = await asyncio.to_thread(
            subprocess.run,
            [NODE, str(SUITE), scenario, f"http://127.0.0.1:{console.port}/",
             PW, str(_free_udp_port())],
            capture_output=True, text=True, env=env, timeout=100)
        assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]
    finally:
        console.stop()
        await node.stop()
