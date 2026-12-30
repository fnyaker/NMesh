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
            s.learn_pseudos({ID_A: "bob"})
            # A fresh instance on the same drawer reloads it. Our own pseudo is
            # not among what is reloaded — the node holds that one.
            s2 = ChatState(store=_store(d, ident))
            assert any(c["pseudo"] == "bob" for c in s2.snapshot()["contacts"])

    def test_state_encrypted_at_rest(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            s = ChatState(store=_store(d, ident))
            s.add_contact(ID_A)
            s.learn_pseudos({ID_A: "topsecret-pseudo"})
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

    def test_no_store_is_ram_only(self, tmp_path, monkeypatch):
        """No store: nothing in the folder a path left out would mean."""
        monkeypatch.chdir(tmp_path)
        b = ChatBridge(ChatApp(StubClient()))
        _incoming(b, ID_A, "ephemeral")
        assert [m["text"] for m in b.snapshot(0)["messages"]] == ["ephemeral"]
        assert os.listdir(tmp_path) == []

    def test_corrupt_feed_starts_empty(self):
        with tempfile.TemporaryDirectory() as d:
            ident = CryptoIdentity()
            b1 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            _incoming(b1, ID_A, "hi")
            open(os.path.join(d, CHAT_APP_ID.hex() + ".drawer"), "wb").write(os.urandom(150))
            b2 = ChatBridge(ChatApp(StubClient()), store=_store(d, ident))
            assert b2.snapshot(0)["messages"] == []


FRIEND = "aa" * 20
STRANGER = "bb" * 20
FULL_TEXT = "x" * 16_000


def _bridge(store=None, friends=(FRIEND,)):
    app = ChatApp(StubClient())
    for friend in friends:
        app.state.add_contact(friend)
    return ChatBridge(app, store=store)


def _kept(bridge, conv):
    return [m["text"] for m in bridge.snapshot(0)["messages"] if m["conv"] == conv]


def _unread(bridge):
    return dict(bridge._unread)


class TestAStrangerCannotEraseAConversation:
    @pytest.mark.parametrize("text", [FULL_TEXT, "\u00e9" * 8_000, "\n" * 16_000])
    def test_long_messages_from_a_stranger_cost_a_friend_nothing(self, tmp_path, text):
        """Five used to be enough to erase everything."""
        store = _store(str(tmp_path), CryptoIdentity())
        bridge = _bridge(store)
        for i in range(100):
            _incoming(bridge, FRIEND, f"friend {i}")
        for _ in range(60):
            _incoming(bridge, STRANGER, text)
        expected = [f"friend {i}" for i in range(100)]
        assert _kept(bridge, FRIEND) == expected
        again = _bridge(store)
        assert _kept(again, FRIEND) == expected
        assert _kept(again, STRANGER)            # and the stranger is heard

    def test_nor_do_many_short_ones_or_many_strangers(self):
        bridge = _bridge()
        for i in range(100):
            _incoming(bridge, FRIEND, f"friend {i}")
        for i in range(2500):
            _incoming(bridge, f"{i % 300:040x}", "hi")
        assert len(_kept(bridge, FRIEND)) == 100
        assert len(bridge._messages) <= 100 + 200
        assert len(bridge._by_mid) == len(bridge._messages)

    def test_a_group_a_stranger_made_is_a_stranger(self, tmp_path):
        bridge = _bridge(_store(str(tmp_path), CryptoIdentity()))
        bridge._chat.state.add_group("07" * 16, "spam", [STRANGER])
        for i in range(100):
            _incoming(bridge, FRIEND, f"friend {i}")
        for _ in range(30):
            bridge._on_event(TextMessage(NodeID(bytes.fromhex(STRANGER)), FULL_TEXT,
                                         new_mid(), group_id=b"\x07" * 16))
        assert len(_kept(bridge, FRIEND)) == 100 and _kept(bridge, "g:" + "07" * 16)

    def test_somebody_we_answered_is_not_a_stranger(self):
        bridge = _bridge(friends=())
        _incoming(bridge, STRANGER, "hello")
        with bridge._lock:
            bridge._add(STRANGER, "me", bridge._text_rec(new_mid(), "hi", None))
        for i in range(5):               # more than every stranger's share
            _incoming(bridge, STRANGER, f"{i} " + FULL_TEXT[:15_000])
        for i in range(10):
            _incoming(bridge, f"{i:040x}", FULL_TEXT)
        assert len(_kept(bridge, STRANGER)) == 7

    def test_one_long_conversation_does_not_cost_the_others(self):
        other = "cc" * 20
        bridge = _bridge(friends=(FRIEND, other))
        _incoming(bridge, other, "short")
        for i in range(40):
            _incoming(bridge, FRIEND, f"{i} " + FULL_TEXT[:15_000])
        assert _kept(bridge, other) == ["short"]
        kept = _kept(bridge, FRIEND)
        assert 4 <= len(kept) <= 7 and kept[-1].startswith("39 ")    # `_CONV_BUDGET`

    def test_unread_counts_only_what_can_still_be_read(self, tmp_path):
        store = _store(str(tmp_path), CryptoIdentity())
        bridge = _bridge(store)
        for _ in range(30):
            _incoming(bridge, FRIEND, FULL_TEXT)
            _incoming(bridge, STRANGER, FULL_TEXT)
        for held in (bridge, _bridge(store)):
            assert _unread(held) == {FRIEND: len(_kept(held, FRIEND)),
                                     STRANGER: len(_kept(held, STRANGER))}

    def test_the_whole_feed_always_fits_one_drawer_value(self, tmp_path):
        """At every bound at once, with the shortest records and with names
        that each need an unread count of their own."""
        from src.app_storage import MAX_VALUE
        store = _store(str(tmp_path), CryptoIdentity())
        friends = [f"{i:040x}" for i in range(900)]
        bridge = _bridge(None, friends=friends)
        for friend in friends:
            _incoming(bridge, friend, "")
        for i in range(500):
            _incoming(bridge, f"{i + 5000:040x}", "")
        bridge._store = store
        _incoming(bridge, friends[0], "last")
        blob = store.get("messages")
        assert blob is not None and len(blob) <= MAX_VALUE
        assert len(bridge._messages) > 700

    def test_a_feed_written_by_an_earlier_version_is_read(self, tmp_path):
        import json
        store = _store(str(tmp_path), CryptoIdentity())
        record = {"mid": "01" * 8, "kind": "text", "text": "h\u00e9", "reply": None,
                  "reactions": {}, "id": 1, "seq": 1, "conv": FRIEND, "src": FRIEND,
                  "t": 1.0}
        # Its count outlived the messages it counted; so did a conversation.
        store.put("messages", json.dumps(
            {"messages": [record, {"id": 2}, 5], "unread": {FRIEND: 100, STRANGER: 3}}
        ).encode())
        bridge = _bridge(store)
        assert _kept(bridge, FRIEND) == ["h\u00e9"] and _unread(bridge) == {FRIEND: 1}
        _incoming(bridge, FRIEND, "next")
        # And what is written back is the document an earlier version loads.
        document = json.loads(store.get("messages").decode("utf-8"))
        assert [m["text"] for m in document["messages"]] == ["h\u00e9", "next"]
        assert document["unread"] == {FRIEND: 2}

    def test_half_a_surrogate_pair_does_not_stop_the_saving(self, tmp_path):
        store = _store(str(tmp_path), CryptoIdentity())
        bridge = _bridge(store)
        _incoming(bridge, FRIEND, "\ud83d")
        assert _kept(_bridge(store), FRIEND) == ["\ud83d"]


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
