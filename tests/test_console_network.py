"""Creating a network, letting a machine in and getting in, by hand: two real
nodes, each behind its own console, and a browser with a tab on both."""
import asyncio
import pathlib
import socket
import subprocess

import pytest

from src.node import MeshNode
from src.transports.manager import TransportManager
from src.transports.registry import register_all
from src.webconsole import WebConsole
from tests.browser_kit import NODE, browser_env

SUITE = pathlib.Path(__file__).with_name("console_network_test.js")
PW = "correct-horse-battery-staple"


def _console(node):
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False, password=PW)
    console.start(loop=asyncio.get_running_loop())
    return console


@pytest.mark.parametrize("scenario", ["by_code", "by_file"])
async def test_in_a_browser(scenario):
    env = await asyncio.to_thread(browser_env)
    host, guest = (MeshNode(transport_manager=register_all(TransportManager()))
                   for _ in range(2))
    consoles = [_console(host), _console(guest)]
    try:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        await host.add_listen(f"tcp://0.0.0.0:{port}")
        await guest.add_listen("tcp://127.0.0.1:0")    # a machine that is stopped says only that
        if not any(row["scope"] == "lan" for row in host.reachability()):
            pytest.skip("this machine is on no local network")
        result = await asyncio.to_thread(
            subprocess.run,
            [NODE, str(SUITE), scenario, PW,
             *(f"http://127.0.0.1:{console.port}/" for console in consoles)],
            capture_output=True, text=True, env=env, timeout=150)
        assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]
        assert host.network_status()["adopted"]
        assert guest.network_status()["adopted"] is (scenario == "by_code")
    finally:
        for console in consoles:
            console.stop()
        for node in (host, guest):
            await node.stop()
