"""
An answer goes to the question it answers, however late it arrives.

Replies on the connector carry no number: they are matched by order. A question
given up on (timed out, or cancelled by the app) left its answer on the way, and
that answer was handed to the next question of the same kind — and every one
after it was one behind, for good. For an app that is somebody else's value, or
an identity check answered with the verdict on another assertion.

The server here is a scripted one speaking only what every released node
speaks, because the repair must hold against a node that never heard of it.
"""
import asyncio

import pytest

from src.app_channel import GENERIC_APP_ID
from src.data_connector import (
    ConnectorClient, _read_frame, _write_frame, _AUTH, _AUTH_OK,
    _STORE_GET, _STORE_OK, _STORE_PUT, _STORE_VALUE, _WHOAMI, _WHOAMI_RESP,
)

US = b"\x07" * 20


class OldNode:
    """Answers in order, one frame at a time, as every node does."""

    def __init__(self):
        self.hold = {}          # key -> event that lets its answer go
        self.silent = set()     # keys never answered (a frame dropped as malformed)
        self.seen = []
        self.whoami = 0

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.client = ConnectorClient("127.0.0.1", port, "t", GENERIC_APP_ID)
        await self.client.connect()
        return self, self.client

    async def __aexit__(self, *_exc):
        for event in self.hold.values():
            event.set()
        await self.client.close()
        self.server.close()

    async def _serve(self, reader, writer):
        try:
            assert (await _read_frame(reader))[0] == _AUTH
            await _write_frame(writer, _AUTH_OK, b"")
            while True:
                ftype, body = await _read_frame(reader)
                key = body.decode() if ftype == _STORE_GET else ""
                if ftype == _WHOAMI:
                    self.whoami += 1
                    key = f"whoami{self.whoami}"
                self.seen.append(key)
                if key in self.hold:
                    await self.hold[key].wait()
                if key in self.silent:
                    continue
                if ftype == _WHOAMI:
                    await _write_frame(writer, _WHOAMI_RESP,
                                       bytes([self.whoami]) * 20)
                elif ftype == _STORE_GET:
                    await _write_frame(writer, _STORE_VALUE,
                                       b"\x01value of " + body)
                elif ftype == _STORE_PUT:
                    await _write_frame(writer, _STORE_OK, b"\x01")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    def stall(self, key):
        self.hold[key] = asyncio.Event()
        return self.hold[key]


async def _timed_out(client, key):
    with pytest.raises(asyncio.TimeoutError):
        await client._roundtrip(_STORE_GET, key.encode(), _STORE_VALUE, 0.1)


class TestALateAnswerGoesToNobody:
    async def test_after_a_timeout(self):
        async with OldNode() as (node, client):
            late = node.stall("a")
            await _timed_out(client, "a")
            asyncio.get_running_loop().call_later(0.1, late.set)
            for key in ("b", "c", "b"):
                assert await client.store_get(key) == b"value of " + key.encode()
            assert node.whoami == 1         # caught up once, and for good

    async def test_after_the_app_gave_up_by_itself(self):
        async with OldNode() as (node, client):
            late = node.stall("a")
            asking = asyncio.create_task(client.store_get("a"))
            while "a" not in node.seen:
                await asyncio.sleep(0.01)
            asking.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asking
            late.set()
            assert await client.store_get("b") == b"value of b"

    async def test_when_the_answer_never_comes_at_all(self):
        """A node drops a malformed question. Skipping "the next answer" would
        then throw away a good one."""
        async with OldNode() as (node, client):
            node.silent.add("a")
            await _timed_out(client, "a")
            assert await client.store_get("b") == b"value of b"
            assert await client.store_get("c") == b"value of c"

    async def test_when_the_question_was_who_am_i(self):
        """The one question whose answer looks like the marker."""
        async with OldNode() as (node, client):
            late, marker = node.stall("whoami1"), node.stall("whoami2")
            with pytest.raises(asyncio.TimeoutError):
                await client._roundtrip(_WHOAMI, b"", _WHOAMI_RESP, 0.1)
            late.set()
            asyncio.get_running_loop().call_later(0.1, marker.set)
            assert (await client.whoami()).raw == b"\x03" * 20
            assert await client.store_get("b") == b"value of b"

    async def test_a_node_still_stuck_is_not_sent_more_questions(self):
        async with OldNode() as (node, client):
            late = node.stall("a")
            await _timed_out(client, "a")
            for _ in range(3):
                await _timed_out(client, "b")
            late.set()
            assert await client.store_get("c") == b"value of c"
            # One marker however many gave up, and the questions given up on
            # before they were asked were never asked.
            assert node.whoami == 1
            assert node.seen == ["a", "whoami1", "c"]

    async def test_an_ordinary_question_costs_nothing_more(self):
        async with OldNode() as (node, client):
            await client.store_get("a")
            await client.store_get("b")
            assert node.seen == ["a", "b"]

    async def test_the_link_going_wakes_whoever_waits_for_the_marker(self):
        async with OldNode() as (node, client):
            node.stall("a")
            await _timed_out(client, "a")
            waiting = asyncio.create_task(client.store_get("b"))
            while client._fence is None:
                await asyncio.sleep(0.01)
            client._fail(ConnectionError("gone"))
            with pytest.raises(ConnectionError):
                await asyncio.wait_for(waiting, 2)
