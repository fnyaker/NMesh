"""The chat page in a real browser, on a real console.

Only a browser holds these: whether a conversation somebody is looking at counts
as unread, what a refusal looks like, and which of two answers is shown.
"""
import asyncio
import base64
import os
import pathlib
import subprocess
import time

import pytest

from src.apps.chat import ChatApp, FileReceived, TextMessage, new_mid
from src.apps.chat_web import ChatBridge
from src.node import MeshNode
from src.node_id import NodeID
from src.webconsole import WebConsole
from tests.browser_kit import NODE, browser_env
from tests.conftest import make_manager

SUITE = pathlib.Path(__file__).with_name("chat_browser_test.js")
PW = "correct-horse-battery-staple"
ME, PEER = NodeID(b"\x01" * 20), NodeID(b"\x02" * 20)
PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9Q"
                         "DwADhgGAWjR9awAAAABJRU5ErkJggg==")


class _StubClient:
    async def send(self, target, payload):
        pass

    async def close(self):
        pass


def _history(bridge):
    """What the page opens on: one of everything a message can be."""
    conv = PEER.raw.hex()
    gone = new_mid()
    bridge._on_event(TextMessage(PEER, "hi", new_mid()))
    bridge._on_event(FileReceived(PEER, "here.png", PIXEL, new_mid()))
    bridge._on_event(FileReceived(PEER, "gone.png", PIXEL, gone))
    bridge._on_event(FileReceived(PEER, "notes.pdf", b"x" * 2048, new_mid()))
    with bridge._lock:
        bridge._drop_file(gone.hex())
        bridge._by_mid[gone.hex()]["available"] = False
        lost = {**bridge._file_rec(new_mid(), "big.bin", 9000, None),
                "status": "failed", "failed": "stalled"}
        bridge._add(conv, "me", lost)
        for text, status in (("got it", "delivered"), ("are you there", "sent"),
                             ("hello?", "sent")):
            rec = {**bridge._text_rec(new_mid(), text, None), "status": status}
            bridge._add(conv, "me", rec)["t"] = time.time() - 90


@pytest.mark.parametrize("scenario", ["arriving", "states", "refusals", "search"])
async def test_in_a_browser(scenario):
    env = await asyncio.to_thread(browser_env)
    node = MeshNode(transport_manager=make_manager())
    app = ChatApp(_StubClient(), node_id=ME)
    app.state.add_contact(PEER.raw.hex())
    app.state.learn_pseudos({PEER.raw.hex(): "Ada"})
    app.state.learn_profile(PEER.raw.hex(), avatar=PIXEL)
    bridge = ChatBridge(app)
    _history(bridge)
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, chat_bridge=bridge)
    console.start(loop=asyncio.get_running_loop())

    async def chatter():
        while scenario == "arriving":
            await asyncio.sleep(1)
            app._emit(TextMessage(PEER, "still here", new_mid()))
    talking = asyncio.create_task(chatter())
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [NODE, str(SUITE), scenario, f"http://127.0.0.1:{console.port}/", PW,
             PEER.raw.hex(), os.environ.get("NMESH_TEST_PICTURES", "")],
            capture_output=True, text=True, env=env, timeout=100)
        assert result.returncode == 0, result.stdout[-6000:] + result.stderr[-2000:]
    finally:
        talking.cancel()
        console.stop()
        await node.stop()
