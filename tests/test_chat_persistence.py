"""
Chat persistence in the encrypted per-app drawer.

The built-in chat keeps its social state (pseudo/contacts/groups) and its message
feed in the node's encrypted drawer, so nothing sits in the clear and history
survives a restart. These tests drive ChatState and ChatBridge against a real
AppStorage and check: round-trip across reopen, encryption at rest, and that a
corrupt drawer never crashes (empty start).
"""
import asyncio
import os
import tempfile

import pytest

from src.crypto import CryptoIdentity
from src.app_storage import AppStorage
from src.app_channel import CHAT_APP_ID
from src.apps.chat import ChatApp, TextMessage, new_mid
from src.apps.chat_state import ChatState, DrawerStore
from src.apps.chat_web import ChatBridge
from src.node_id import NodeID

ID_A = NodeID(os.urandom(20)).raw.hex()


class StubClient:
    def __init__(self):
        self.sent = []
    async def send(self, target, payload):
        self.sent.append((target, payload))
    async def recv(self):
        await asyncio.Event().wait()
    async def close(self):
        pass


def _store(d, ident):
    return DrawerStore(AppStorage(d, ident), CHAT_APP_ID)


class TestChatStatePersistence:
    def test_state_survives_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            s = ChatState(store=_store(d, ident))
            s.add_contact(ID_A)
            s.learn_pseudo(ID_A, "bob")
            # A fresh instance on the same drawer reloads it. Our own pseudo is
            # not among what is reloaded — the node holds that one.
            s2 = ChatState(store=_store(d, ident))
            assert any(c["pseudo"] == "bob" for c in s2.snapshot()["contacts"])

    def test_state_encrypted_at_rest(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            s = ChatState(store=_store(d, ident))
            s.add_contact(ID_A)
            s.learn_pseudo(ID_A, "topsecret-pseudo")
            blob = open(os.path.join(d, CHAT_APP_ID.hex() + ".drawer"), "rb").read()
            assert b"topsecret-pseudo" not in blob

    def test_corrupt_drawer_starts_empty(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            ChatState(store=_store(d, ident)).add_contact(ID_A)
            path = os.path.join(d, CHAT_APP_ID.hex() + ".drawer")
            open(path, "wb").write(os.urandom(200))   # clobber
            assert ChatState(store=_store(d, ident)).contacts == {}


def _incoming(bridge, src_hex, text):
    """Simulate an inbound text message into the bridge's feed (no loop needed)."""
    bridge._on_event(TextMessage(NodeID(bytes.fromhex(src_hex)), text, new_mid()))


class TestMessageFeedPersistence:
    def test_feed_survives_reopen(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            _incoming(b1, ID_A, "hello world")
            _incoming(b1, ID_A, "second one")
            # A new bridge on the same drawer reloads the history.
            b2 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            texts = [m["text"] for m in b2.snapshot(0)["messages"]]
            assert "hello world" in texts and "second one" in texts

    def test_version_preserved_so_since_still_works(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            _incoming(b1, ID_A, "one")
            _incoming(b1, ID_A, "two")
            last = b1.snapshot(0)["version"]
            b2 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            # New messages get seq strictly after the restored version.
            _incoming(b2, ID_A, "three")
            newer = b2.snapshot(last)["messages"]
            assert newer[-1]["text"] == "three" and newer[-1]["seq"] > last

    def test_no_store_is_ram_only(self):
        with tempfile.TemporaryDirectory() as d:
            b = ChatBridge(ChatApp(StubClient()))   # no store
            _incoming(b, ID_A, "ephemeral")
            assert os.listdir(d) == []

    def test_corrupt_feed_starts_empty(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            _incoming(b1, ID_A, "hi")
            open(os.path.join(d, CHAT_APP_ID.hex() + ".drawer"), "wb").write(os.urandom(150))
            b2 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            assert b2.snapshot(0)["messages"] == []


class TestDeletingAConversationForGood:
    def test_it_does_not_come_back_after_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            other = NodeID(os.urandom(20)).raw.hex()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            _incoming(b1, ID_A, "gone")
            _incoming(b1, other, "kept")
            assert b1.delete_message(ID_A, "*") is True
            got = ChatBridge(ChatApp(StubClient()), store=_store(d, ident)).snapshot(0)
            assert [m["text"] for m in got["messages"]] == ["kept"]
            assert got["unread"] == {other: 1}

    def test_a_deletion_that_was_not_stored_is_not_claimed(self):
        """The drawer refuses the write: the messages would be back after a
        restart, so they stay on screen and the caller hears no."""
        with tempfile.TemporaryDirectory() as d:
            store = _store(d, CryptoIdentity())
            bridge = ChatBridge(ChatApp(StubClient()), store=store)
            _incoming(bridge, ID_A, "still here")
            mid = bridge.snapshot(0)["messages"][0]["mid"]
            store.put = lambda *_a: False
            assert bridge.delete_message(ID_A, "*") is False
            got = bridge.snapshot(0)
            assert [m["text"] for m in got["messages"]] == ["still here"]
            assert got["unread"] == {ID_A: 1} and got["dropped"] == {}
            assert mid in bridge._by_mid

    def test_a_file_the_node_stopped_under_is_not_left_sending(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            rec = b1._file_rec(new_mid(), "big.bin", 10, None)
            rec["status"] = "sending"
            with b1._lock:
                b1._add(ID_A, "me", rec)
            (got,) = ChatBridge(ChatApp(StubClient()),
                                store=_store(d, ident)).snapshot(0)["messages"]
            assert got["status"] == "failed" and got["failed"] == "unsent"
