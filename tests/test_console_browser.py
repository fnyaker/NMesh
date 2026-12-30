"""The console in a real browser, on a real node.

What only a browser can hold: which screen is on show after which press, and
whether a button that says a thing did it. Skipped where there is no browser, except in CI;
`test_console_page_logic.py` holds the rules underneath with `node` alone.
"""
import asyncio
import pathlib
import socket
import subprocess

import pytest

from src.node import MeshNode
from tests.browser_kit import NODE, browser_env
from src.webconsole import WebConsole
from src.transports.manager import TransportManager
from src.transports.registry import register_all

SUITE = pathlib.Path(__file__).with_name("console_browser_test.js")
DRIVEN = SUITE.with_name("console_driven_test.js")
PW = "correct-horse-battery-staple"


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize("scenario", ["tabs", "moved", "adding", "udp", "slow", "listeners", "config", "login"])
async def test_in_a_browser(scenario, tmp_path):
    await _run(SUITE, scenario, tmp_path)


@pytest.mark.parametrize("scenario", [
    "hostile", "left", "named", "build", "standing", "refused", "revision",
    "returning", "landing", "updating", "older", "readings", "small",
    "hidden", "words"])
async def test_driving_another_machine(scenario, tmp_path):
    """The same page, over answers a machine being managed may send."""
    await _run(DRIVEN, scenario, tmp_path)


async def _run(suite, scenario, tmp_path):
    env = await asyncio.to_thread(browser_env)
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
            [NODE, str(suite), scenario, f"http://127.0.0.1:{console.port}/",
             PW, str(_free_udp_port())],
            capture_output=True, text=True, env=env, timeout=100)
        assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]
    finally:
        console.stop()
        await node.stop()
