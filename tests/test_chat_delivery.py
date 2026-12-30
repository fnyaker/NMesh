"""
What becomes of a message: waiting, delivered, read or failed — and of a file,
whose missing pieces are asked for again and whose bytes do not outlive the node.
"""
import asyncio
import gc
import math
import os
import weakref

import pytest

from src.app_channel import CHAT_APP_ID
from src.app_storage import AppStorage
from src.apps import chat, chat_state, chat_web
from src.apps.chat import (ChatApp, FILE_CHUNK_SIZE, FileFailed, FileReceived, Receipt,
                           TextMessage, new_mid, _DELIVERED, _READ)
from src.apps.chat_state import ChatState, DrawerStore
from src.apps.chat_web import ChatBridge
from src.crypto import CryptoIdentity
from src.node_id import NodeID

ME, PEER, OTHER = (NodeID(bytes([n]) * 20) for n in (1, 2, 3))
CONV = PEER.raw.hex()
GID = b"\x07" * 16
GROUP = "g:" + GID.hex()


class StubClient:
    def __init__(self):
        self.sent = []
        self.closed = 0

    async def send(self, target, payload):
        self.sent.append((target, payload))

    async def recv(self):
        await asyncio.Event().wait()

    async def close(self):
        self.closed += 1


def _of(client, kind):
    return [(t, p) for t, p in client.sent if p[0] == kind]


async def _started(node=ME):
    app = ChatApp(StubClient(), node_id=node)
    app.state.add_group(GID.hex(), "team", [n.raw.hex() for n in (ME, PEER, OTHER)])
    bridge = ChatBridge(app)
    bridge.start(asyncio.get_running_loop())
    return app, bridge


async def _until(condition):
    for _ in range(2000):
        if condition():
            return
        await asyncio.sleep(0.001)
    raise AssertionError("it never came")


def _one(bridge):
    (record,) = bridge.snapshot(0)["messages"]
    return record


class TestAFileInAGroup:
    async def test_it_lands_in_the_group(self):
        app, bridge = await _started()
        there, there_bridge = await _started(PEER)
        await asyncio.to_thread(bridge.send_file, GROUP, "plan.pdf", b"the plan")
        await _until(lambda: len(_of(app._client, chat._FILE_CHUNK)) == 2)
        for target, payload in app._client.sent:
            if target == PEER:
                there._dispatch(ME, payload)
        got = _one(there_bridge)
        assert got["conv"] == GROUP and got["name"] == "plan.pdf"
        assert there_bridge.get_file(got["mid"]) == ("plan.pdf", b"the plan")

    async def test_an_earlier_version_reads_the_same_offer(self):
        """It takes the name by its length and never looks past it."""
        app = ChatApp(StubClient(), node_id=ME)
        await app.send_file(PEER, "plan.pdf", b"x", group_id=GID)
        body = app._client.sent[0][1][1:]
        (*_, name_len) = chat._OFFER.unpack_from(body, 32)
        off = 32 + chat._OFFER.size
        assert body[off:off + name_len] == b"plan.pdf" and body[off + name_len:] == GID

    async def test_one_from_an_earlier_version_is_a_direct_message(self):
        app, bridge = await _started()
        old = ChatApp(StubClient())
        await old.send_file(ME, "plan.pdf", b"x")
        for _, payload in old._client.sent:
            app._dispatch(PEER, payload)
        assert _one(bridge)["conv"] == CONV

    async def test_one_that_stopped_is_said_in_the_group(self):
        app, bridge = await _started()
        sender = ChatApp(StubClient())
        await sender.send_file(ME, "plan.pdf", b"x" * (FILE_CHUNK_SIZE + 1), group_id=GID)
        for _, payload in sender._client.sent[:-1]:
            app._dispatch(PEER, payload)
        app._sweep_transfers(chat.time.monotonic() + chat._TRANSFER_IDLE)
        got = _one(bridge)
        assert got["conv"] == GROUP and got["failed"] == "stalled"


class TestWhatIsSaidOfAMessage:
    async def test_a_receipt_faster_than_the_record_counts(self):
        """Two nodes on one machine: the answer is here before the send returns."""
        app, bridge = await _started()

        async def instant(target, payload):
            if payload[0] == chat._TEXT:
                app._emit(Receipt(target, _DELIVERED, None, [payload[1:17]]))
        app._client.send = instant
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        assert _one(bridge)["status"] == "delivered" and bridge._leaving == {}

    async def test_a_message_the_node_did_not_take_leaves_nothing_behind(self):
        app, bridge = await _started()

        async def refused(*_a):
            raise ConnectionError("gone")
        app._client.send = refused
        with pytest.raises(ConnectionError):
            await asyncio.to_thread(bridge.send_text, CONV, "hello")
        assert bridge.snapshot(0)["messages"] == [] and bridge._leaving == {}

    async def test_messages_of_a_group_are_acknowledged_too(self):
        app, bridge = await _started()
        app._dispatch(PEER, bytes([chat._GROUP_TEXT]) + GID + b"m" * 16 + bytes(16) + b"hi")
        await _until(lambda: app._client.sent)
        ((target, payload),) = app._client.sent
        assert target == PEER
        assert payload == (bytes([chat._RECEIPT, _DELIVERED]) + GID + b"\x00\x01" + b"m" * 16)

    async def test_receipts_travel_together(self, monkeypatch):
        """A receiver of any version counts 60 receipts in ten seconds."""
        monkeypatch.setattr(chat_web, "_ACK_EVERY", 0.05)
        app, bridge = await _started()
        mids = [new_mid() for _ in range(40)]
        for mid in mids:
            app._emit(TextMessage(PEER, "x", mid))
        await _until(lambda: not bridge._acking)
        receipts = _of(app._client, chat._RECEIPT)
        assert len(receipts) == 1
        assert receipts[0][1].endswith(b"".join(mids))

    async def test_sending_again_keeps_the_id_and_the_other_side_keeps_one(self):
        app, bridge = await _started()
        there, there_bridge = await _started(PEER)
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        first = _one(bridge)
        assert await asyncio.to_thread(bridge.edit_message, CONV, first["mid"], "hello")
        payloads = [p for _, p in _of(app._client, chat._TEXT)]
        assert len(payloads) == 2 and payloads[0] == payloads[1]
        again = _one(bridge)
        assert again["status"] == "sent" and again["tried"] >= first["t"]
        assert again["seq"] > first["seq"] and not again.get("edited")
        for payload in payloads:
            there._dispatch(ME, payload)
        assert _one(there_bridge)["text"] == "hello"
        await _until(lambda: there._client.sent)

    async def test_what_somebody_has_is_not_sent_again(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        mid = _one(bridge)["mid"]
        app._emit(Receipt(PEER, _DELIVERED, None, [bytes.fromhex(mid)]))
        assert not await asyncio.to_thread(bridge.edit_message, CONV, mid, "hello")
        assert len(_of(app._client, chat._TEXT)) == 1

    async def test_a_duplicate_is_acknowledged_and_not_shown_twice(self, monkeypatch):
        monkeypatch.setattr(chat_web, "_ACK_EVERY", 0.001)
        app, bridge = await _started()
        mid = new_mid()
        app._emit(TextMessage(PEER, "hello", mid))
        await _until(lambda: len(_of(app._client, chat._RECEIPT)) == 1)
        app._emit(TextMessage(PEER, "hello", mid))
        await _until(lambda: len(_of(app._client, chat._RECEIPT)) == 2)
        assert _one(bridge)["text"] == "hello"
        assert bridge.snapshot(0)["unread"] == {CONV: 1}

    async def test_a_file_that_failed_can_be_sent_again(self):
        app, bridge = await _started()
        there, there_bridge = await _started(PEER)
        await asyncio.to_thread(bridge.send_file, CONV, "f.bin", b"whole")
        await _until(lambda: not bridge._sending)
        mid = _one(bridge)["mid"]
        app._emit(FileFailed(PEER, bytes.fromhex(mid), "stalled", outgoing=True))
        there._emit(FileFailed(ME, bytes.fromhex(mid), "stalled", "f.bin", 5))
        app._client.sent.clear()
        assert await asyncio.to_thread(bridge.edit_message, CONV, mid, "")
        await _until(lambda: not bridge._sending)
        assert _one(bridge)["status"] == "sent" and "failed" not in _one(bridge)
        for _, payload in app._client.sent:
            there._dispatch(ME, payload)
        got = _one(there_bridge)
        assert got["available"] and "failed" not in got
        assert there_bridge.get_file(mid) == ("f.bin", b"whole")

    async def test_an_edit_goes_to_the_conversation_the_message_is_in(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        mid = _one(bridge)["mid"]
        assert await asyncio.to_thread(bridge.edit_message, OTHER.raw.hex(), mid, "changed")
        assert await asyncio.to_thread(bridge.delete_message, OTHER.raw.hex(), mid)
        assert {t for t, _ in app._client.sent} == {PEER}

    async def test_a_change_nobody_took_is_an_error(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        mid = _one(bridge)["mid"]

        async def refused(*_a):
            raise ConnectionError("gone")
        app._client.send = refused
        for change in (lambda: bridge.edit_message(CONV, mid, "x"),
                       lambda: bridge.delete_message(CONV, mid),
                       lambda: bridge.react(CONV, mid, "+")):
            with pytest.raises(ConnectionError):
                await asyncio.to_thread(change)
        got = _one(bridge)
        assert got["text"] == "hello" and not got.get("deleted") and not got["reactions"]


class TestWhatThePageMayAsk:
    async def test_only_a_message_of_ours_is_changed(self):
        app, bridge = await _started()
        theirs = new_mid()
        app._emit(TextMessage(PEER, "theirs", theirs))
        await _until(lambda: not any(bridge._acks.values()) and app._client.sent)
        app._client.sent.clear()
        edit = lambda mid, text: asyncio.to_thread(bridge.edit_message, CONV, mid, text)
        assert not await edit(theirs.hex(), "mine")
        assert not await edit(theirs.hex(), "theirs")
        assert not await edit(new_mid().hex(), "nothing")
        await asyncio.to_thread(bridge.send_text, CONV, "ours")
        mid = bridge.snapshot(0)["messages"][-1]["mid"]
        app._client.sent.clear()
        for text in (None, 7, "", "x" * 16001):
            assert not await edit(mid, text)
        assert await asyncio.to_thread(bridge.delete_message, CONV, mid)
        app._client.sent.clear()
        assert not await edit(mid, "back") and not await edit(mid, "")
        assert not await asyncio.to_thread(bridge.react, CONV, mid, "+")
        assert not await asyncio.to_thread(bridge.react, CONV, new_mid().hex(), "+")
        assert app._client.sent == []

    async def test_a_text_too_long_to_travel_whole_is_refused(self):
        app, bridge = await _started()
        with pytest.raises(ValueError):
            await asyncio.to_thread(bridge.send_text, CONV, "x" * 16001)
        with pytest.raises(ValueError):
            await asyncio.to_thread(bridge.send_text, CONV, "\u00e9" * 8001)
        assert app._client.sent == [] and bridge.snapshot(0)["messages"] == []
        await asyncio.to_thread(bridge.send_text, CONV, "x" * 16000)
        assert len(app._client.sent) == 1

    async def test_a_group_message_is_sent_and_sent_again_to_the_group(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, GROUP, "hello")
        mid = _one(bridge)["mid"]
        assert await asyncio.to_thread(bridge.edit_message, GROUP, mid, "hello")
        assert [t for t, _ in app._client.sent] == [PEER, OTHER] * 2
        assert {p[0] for _, p in app._client.sent} == {chat._GROUP_TEXT}

    async def test_one_member_that_takes_it_is_enough(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, GROUP, "hello")
        mid, sent = _one(bridge)["mid"], []

        async def half(target, payload):
            if target == PEER:
                raise ConnectionError("gone")
            sent.append(target)
        app._client.send = half
        assert await asyncio.to_thread(bridge.edit_message, GROUP, mid, "changed")
        assert sent == [OTHER] and _one(bridge)["text"] == "changed"

    async def test_typing_is_said_to_the_conversation(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.set_typing, GROUP, True)
        assert [t for t, _ in _of(app._client, chat._TYPING)] == [PEER, OTHER]

    async def test_what_cannot_be_sent_again_says_so(self, monkeypatch):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_text, CONV, "hello")
        text = _one(bridge)

        async def refused(*_a):
            raise ConnectionError("gone")
        works, app._client.send = app._client.send, refused
        before = bridge.snapshot(0)["version"]
        assert not await asyncio.to_thread(bridge.edit_message, CONV, text["mid"], "hello")
        (failed,) = bridge.snapshot(before + 1)["messages"]
        assert failed["status"] == "failed" and failed["failed"]
        app._client.send = works
        assert await asyncio.to_thread(bridge.edit_message, CONV, text["mid"], "hello")
        assert _one(bridge)["status"] == "sent"

    async def test_a_file_is_sent_again_only_if_it_is_here_and_there_is_room(
            self, monkeypatch):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_file, CONV, "f.bin", b"whole")
        await _until(lambda: not bridge._sending)
        mid = _one(bridge)["mid"]
        again = lambda text="": asyncio.to_thread(bridge.edit_message, CONV, mid, text)
        app._client.sent.clear()
        assert not await again("a text")                # a file has none to change
        monkeypatch.setattr(chat_web, "_SENDING_MAX", 0)
        assert not await again()
        monkeypatch.undo()
        with bridge._lock:
            bridge._drop_file(mid)
        assert not await again()
        assert app._client.sent == [] and _one(bridge)["status"] == "sent"


class TestTheSameIdTwice:
    async def _failed(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(FileFailed(PEER, mid, "stalled", "f", 5))
        return app, bridge, mid

    async def test_nobody_else_completes_a_file_that_failed(self):
        app, bridge, mid = await self._failed()
        app._emit(FileReceived(OTHER, "f", b"other", mid))
        app._emit(FileReceived(PEER, "f", b"other", mid, None, GID))
        await asyncio.sleep(0)
        assert _one(bridge)["failed"] == "stalled" and bridge.get_file(mid.hex()) is None
        assert app._client.sent == []           # and is not told that it arrived

    async def test_nor_does_another_member_of_the_group(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(FileFailed(PEER, mid, "stalled", "f", 5, group_id=GID))
        app._emit(FileReceived(OTHER, "f", b"other", mid, None, GID))
        assert _one(bridge)["failed"] == "stalled" and bridge.get_file(mid.hex()) is None

    async def test_nothing_is_added_to_a_message_deleted(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(TextMessage(PEER, "x", mid))
        app._emit(chat.Deleted(PEER, None, mid))
        app._emit(chat.Reaction(PEER, None, mid, "+"))
        assert _one(bridge)["reactions"] == {}

    async def test_its_sender_does_and_the_page_hears_of_it(self):
        app, bridge, mid = await self._failed()
        before = bridge.snapshot(0)["version"]
        bridge.snapshot(0)
        app._emit(FileReceived(PEER, "f", b"whole", mid))
        (changed,) = bridge.snapshot(before)["messages"]
        assert changed["available"] and "failed" not in changed

    async def test_one_deleted_does_not_come_back(self):
        app, bridge, mid = await self._failed()
        app._emit(chat.Deleted(PEER, None, mid))
        app._emit(FileReceived(PEER, "f", b"whole", mid))
        assert _one(bridge)["deleted"] and bridge.get_file(mid.hex()) is None

    async def test_a_file_already_here_is_not_replaced(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(FileReceived(PEER, "f", b"first", mid))
        app._emit(FileReceived(PEER, "f", b"again", mid))
        assert bridge.get_file(mid.hex()) == ("f", b"first")
        assert bridge._files_bytes == 5


class TestReading:
    async def test_each_message_is_said_read_once_to_who_wrote_it(self):
        app, bridge = await _started()
        a, b = new_mid(), new_mid()
        app._emit(TextMessage(PEER, "one", a, group_id=GID))
        app._emit(TextMessage(OTHER, "two", b, group_id=GID))
        await _until(lambda: not any(bridge._acks.values()) and len(app._client.sent) == 2)
        app._client.sent.clear()
        await asyncio.to_thread(bridge.mark_read, GROUP)
        head = bytes([chat._RECEIPT, _READ]) + GID + b"\x00\x01"
        assert sorted(app._client.sent, key=lambda x: x[0].raw) == [
            (PEER, head + a), (OTHER, head + b)]
        assert bridge.snapshot(0)["unread"] == {}
        app._client.sent.clear()
        await asyncio.to_thread(bridge.mark_read, GROUP)
        assert app._client.sent == []

    async def test_only_the_conversation_read_is_said_read(self):
        app, bridge = await _started()
        here, elsewhere = new_mid(), new_mid()
        app._emit(TextMessage(PEER, "here", here))
        app._emit(TextMessage(OTHER, "elsewhere", elsewhere))
        await asyncio.to_thread(bridge.send_text, CONV, "ours")
        await _until(lambda: len(_of(app._client, chat._RECEIPT)) == 2)
        app._client.sent.clear()
        await asyncio.to_thread(bridge.mark_read, CONV)
        ((target, payload),) = app._client.sent
        assert target == PEER and payload.endswith(b"\x00\x01" + here)
        assert bridge.snapshot(0)["unread"] == {OTHER.raw.hex(): 1}

    async def test_a_receipt_says_nothing_of_a_message_that_is_not_ours(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(TextMessage(PEER, "theirs", mid))
        app._emit(Receipt(PEER, _READ, None, [mid, new_mid()]))
        assert "status" not in _one(bridge)

    async def test_a_file_is_acknowledged(self):
        app, bridge = await _started()
        mid = new_mid()
        app._emit(FileReceived(PEER, "f", b"x", mid))
        await _until(lambda: app._client.sent)
        assert app._client.sent[0][1].endswith(mid)

    async def test_a_file_of_a_group_from_outside_it_is_not_shown_lost_or_whole(self):
        app, bridge = await _started()
        stranger = NodeID(b"\x09" * 20)
        app._emit(FileFailed(stranger, new_mid(), "stalled", "f", 5, group_id=GID))
        app._emit(FileReceived(stranger, "f", b"x", new_mid(), None, GID))
        assert bridge.snapshot(0)["messages"] == []

    async def test_past_256_the_newest_are_the_ones_acknowledged(self):
        app, bridge = await _started()
        app.state.add_contact(CONV)
        mids = [new_mid() for _ in range(300)]
        with bridge._lock:
            for mid in mids:
                bridge._add(CONV, CONV, bridge._text_rec(mid, "x", None))
        await asyncio.to_thread(bridge.mark_read, CONV)
        ((_, payload),) = app._client.sent
        assert payload.endswith(b"".join(mids[-256:]))


class TestFilesDoNotOutliveTheNode:
    def _store(self, tmp_path, identity):
        return DrawerStore(AppStorage(str(tmp_path), identity), CHAT_APP_ID)

    async def test_after_a_restart_a_file_is_said_to_be_gone(self, tmp_path):
        identity = CryptoIdentity()
        first = ChatBridge(ChatApp(StubClient()), store=self._store(tmp_path, identity))
        first._on_event(FileReceived(PEER, "a.png", b"picture", new_mid()))
        first._on_event(TextMessage(PEER, "look", new_mid()))
        seen = first.snapshot(0)
        assert seen["messages"][0]["available"] is True
        again = ChatBridge(ChatApp(StubClient()), store=self._store(tmp_path, identity))
        # A page open across the restart asks from where it was, and is told.
        (changed,) = again.snapshot(seen["version"])["messages"]
        assert changed["name"] == "a.png" and changed["available"] is False
        assert again.get_file(changed["mid"]) is None

    async def test_one_pushed_out_of_memory_is_said_to_be_gone(self, monkeypatch):
        monkeypatch.setattr(chat_web, "_FILES_MAX", 2)
        bridge = ChatBridge(ChatApp(StubClient()))
        for name in "abc":
            bridge._on_event(FileReceived(PEER, name, b"x", new_mid()))
        records = bridge.snapshot(0)["messages"]
        assert {m["name"]: m["available"] for m in records} == {
            "a": False, "b": True, "c": True}
        assert all((bridge.get_file(m["mid"]) is not None) == m["available"] for m in records)

    async def test_deleting_a_file_deletes_it(self):
        app, bridge = await _started()
        await asyncio.to_thread(bridge.send_file, CONV, "f", b"secret")
        await _until(lambda: not bridge._sending)
        mid = _one(bridge)["mid"]
        assert app._sent
        assert await asyncio.to_thread(bridge.delete_message, CONV, mid)
        assert bridge.get_file(mid) is None and app._sent == {}
        assert bridge._files_bytes == 0

    async def test_received_files_are_not_kept_by_a_queue_nobody_reads(self):
        app, bridge = await _started()
        event = FileReceived(PEER, "f", b"x" * 1000, new_mid())
        gone = weakref.ref(event)
        app._emit(event)
        del event
        gc.collect()
        assert gone() is None and app._events.empty()

    async def test_a_reader_of_events_is_bounded_in_bytes(self, monkeypatch):
        monkeypatch.setattr(chat, "_MAX_EVENT_BYTES", 100)
        app = ChatApp(StubClient())
        for i in range(10):
            app._emit(FileReceived(PEER, str(i), b"x" * 40, new_mid()))
        assert app._events.qsize() == 2
        assert [(await app.next_event()).name for _ in range(2)] == ["8", "9"]
        assert app._event_bytes == 0
        app._emit(FileReceived(PEER, "big", b"x" * 400, new_mid()))     # still handed over
        assert (await app.next_event()).name == "big"

    async def test_a_reader_of_events_is_bounded_in_number(self, monkeypatch):
        monkeypatch.setattr(chat, "_MAX_EVENTS", 3)
        app = ChatApp(StubClient())
        for i in range(5):
            app._emit(TextMessage(PEER, str(i), new_mid()))
        assert [app._events.get_nowait().text for _ in range(3)] == ["2", "3", "4"]
        assert app._events.empty()
        app._emit(TextMessage(PEER, "late", new_mid()))
        app.listeners_only()
        assert app._events.empty()

    async def test_stopping_lets_go_of_every_file(self):
        app, _ = await _started()
        await app.send_file(PEER, "f", b"x")
        app._dispatch(PEER, bytes([chat._FILE_OFFER]) + new_mid() + bytes(16)
                      + chat._OFFER.pack(1, 1, 1, bytes(32), 1) + b"n")
        assert app._sent and app._transfers
        await app.stop()
        assert app._sent == {} and app._transfers == {}


class TestMissingPieces:
    """A piece lost on the way is asked for again, once the file went quiet."""

    async def _lossy(self, lost, chunks=5):
        a, b = ChatApp(StubClient(), node_id=ME), ChatApp(StubClient(), node_id=PEER)
        data = os.urandom(FILE_CHUNK_SIZE * (chunks - 1) + 7)
        mid = await a.send_file(PEER, "film", data)
        for i, (_, payload) in enumerate(a._client.sent):
            if i - 1 not in lost:
                b._dispatch(ME, payload)
        a._client.sent.clear()
        assert b._events.empty()
        return a, b, mid, data

    async def _ask(self, b):
        b._sweep_transfers(chat.time.monotonic() + chat._RESUME_AFTER)
        await asyncio.sleep(0)
        while b._jobs:
            await asyncio.sleep(0)
        return _of(b._client, chat._FILE_WANT)

    async def test_the_file_arrives_whole_and_only_the_holes_travel(self):
        a, b, _, data = await self._lossy({0, 2, 3})
        ((target, want),) = await self._ask(b)
        assert target == ME
        a._dispatch(PEER, want)
        await _until(lambda: not a._jobs)
        assert [chat._CHUNK.unpack_from(p, 1)[1]
                for _, p in _of(a._client, chat._FILE_CHUNK)] == [0, 2, 3]
        for _, payload in a._client.sent:
            b._dispatch(ME, payload)
        assert (await b.next_event()).data == data

    async def test_a_file_still_coming_is_not_asked_for(self):
        _, b, _, _ = await self._lossy({4})
        b._sweep_transfers(chat.time.monotonic() + chat._RESUME_AFTER - 1)
        assert not b._jobs and b._client.sent == []

    async def test_asking_is_not_repeated_at_every_look(self):
        _, b, _, _ = await self._lossy({4})
        # Whole seconds: a fraction, added to and taken away again, may come out
        # a hair under the fifteen this counts.
        now = math.ceil(chat.time.monotonic()) + chat._RESUME_AFTER
        for later in (0, 5, 14, 15):
            b._sweep_transfers(now + later)
        await _until(lambda: not b._jobs)
        assert len(b._client.sent) == 2

    async def test_a_sender_that_does_not_answer_still_ends_it(self):
        _, b, _, _ = await self._lossy({4})
        b._sweep_transfers(chat.time.monotonic() + chat._TRANSFER_IDLE)
        assert isinstance(await b.next_event(), FileFailed) and b._transfers == {}

    async def test_nobody_but_the_receiver_is_answered(self):
        a, b, _, _ = await self._lossy({1})
        ((_, want),) = await self._ask(b)
        a._dispatch(OTHER, want)
        assert not a._jobs and a._client.sent == []

    async def test_answers_are_bounded_over_the_life_of_the_file(self):
        a, b, mid, _ = await self._lossy({1})
        everything = (bytes([chat._FILE_WANT]) + mid
                      + chat._WANT.pack(1, 1) + chat._RUN.pack(0, 5))
        for _ in range(20):
            a._guard._gates.clear()
            a._dispatch(PEER, everything)
            a._dispatch(PEER, everything)            # one answer at a time
            await _until(lambda: not a._jobs)
        assert len(a._client.sent) == 5 * chat._RESEND_FACTOR

    async def test_once_received_or_old_it_is_let_go(self):
        a, _, mid, _ = await self._lossy({1})
        a._dispatch(OTHER, bytes([chat._RECEIPT, 1]) + bytes(16) + b"\x00\x01" + mid)
        assert a._sent
        a._dispatch(PEER, bytes([chat._RECEIPT, 1]) + bytes(16) + b"\x00\x01" + mid)
        assert a._sent == {}
        await a.send_file(PEER, "f", b"x")
        a._sweep_transfers(chat.time.monotonic() + chat._SENT_KEPT)
        assert a._sent == {}

    async def test_what_is_kept_is_bounded_and_a_group_is_one_copy(self, monkeypatch):
        monkeypatch.setattr(chat, "_MAX_SENT_BYTES", 100)
        a = ChatApp(StubClient(), node_id=ME)
        shared = b"s" * 80
        for i in range(5):
            await a.send_file(NodeID(bytes([i + 10]) * 20), "g", shared)
        assert len(a._sent) == 5
        await a.send_file(PEER, "f", b"o" * 80)
        assert len(a._sent) == 1

    @pytest.mark.parametrize("runs", [
        [], [(0, 0)], [(5, 1)], [(0, 6)], [(1, 1), (0, 1)], [(0, 2), (1, 1)],
        [(0xFFFFFFFF, 0xFFFFFFFF)], [(0, 0xFFFFFFFF)]])
    async def test_a_request_that_makes_no_sense_is_dropped(self, runs):
        a, _, mid, _ = await self._lossy({1})
        a._dispatch(PEER, bytes([chat._FILE_WANT]) + mid + chat._WANT.pack(1, len(runs))
                    + b"".join(chat._RUN.pack(*run) for run in runs))
        assert not a._jobs and a._client.sent == []

    def test_a_request_names_a_bounded_number_of_holes(self):
        transfer = chat._Transfer("f", FILE_CHUNK_SIZE * 1000, b"", 1000, b"", None)
        for index in range(0, 1000, 2):
            transfer.accept(index, b"x")
        runs = transfer.missing()
        assert len(runs) == chat._MAX_WANT_RUNS and runs[0] == (1, 1)

    async def test_a_piece_lost_twice_is_asked_for_twice(self):
        a, b, _, data = await self._lossy({1})
        ((_, want),) = await self._ask(b)
        a._dispatch(PEER, want)
        await _until(lambda: not a._jobs)
        a._client.sent.clear()
        b._sweep_transfers(chat.time.monotonic() + 2 * chat._RESUME_AFTER)
        await _until(lambda: not b._jobs)
        a._dispatch(PEER, b._client.sent[-1][1])
        await _until(lambda: not a._jobs)
        b._dispatch(ME, a._client.sent[-1][1])
        assert (await b.next_event()).data == data

    async def test_holes_side_by_side_are_one_run(self):
        transfer = chat._Transfer("f", FILE_CHUNK_SIZE * 9, b"", 9, b"", None)
        for index in (0, 4, 5):
            transfer.accept(index, b"x")
        assert transfer.missing() == [(1, 3), (6, 3)]

    def _want(self, mid, runs, tid=1):
        return (bytes([chat._FILE_WANT]) + mid + chat._WANT.pack(tid, len(runs))
                + b"".join(chat._RUN.pack(*run) for run in runs))

    async def test_a_request_for_another_transfer_or_of_the_wrong_length_is_dropped(self):
        a, _, mid, _ = await self._lossy({1})
        good = self._want(mid, [(1, 1)])
        many = self._want(mid, [(0, 1)] * (chat._MAX_WANT_RUNS + 1))
        for bad in (self._want(mid, [(1, 1)], tid=2), good + b"x", good[:-1], good[:10], many):
            a._guard._gates.clear()
            a._dispatch(PEER, bad)
            assert not a._jobs and a._client.sent == []
        a._dispatch(PEER, good)
        await _until(lambda: not a._jobs)
        assert len(a._client.sent) == 1

    async def test_pieces_sent_again_wait_their_turn(self, monkeypatch):
        """They share the pace of the files being sent to the same peer."""
        a, _, mid, _ = await self._lossy({1})
        turns = []

        async def turn(lane):
            turns.append(len(a._client.sent))
        monkeypatch.setattr(chat._Lane, "turn", turn)
        a._dispatch(PEER, self._want(mid, [(0, 3)]))
        await _until(lambda: not a._jobs)
        assert turns == [0, 1, 2] and len(a._client.sent) == 3

    async def test_sending_again_stops_once_the_file_is_let_go(self):
        a, _, mid, _ = await self._lossy({1})
        send = a._client.send

        async def send_then_forget(target, payload):
            await send(target, payload)
            a.forget_sent(mid, target)
        a._client.send = send_then_forget
        a._dispatch(PEER, self._want(mid, [(0, 5)]))
        await _until(lambda: not a._jobs)
        assert len(a._client.sent) == 1

    async def test_letting_go_of_one_leaves_the_others(self):
        a = ChatApp(StubClient(), node_id=ME)
        first, second = new_mid(), new_mid()
        for target in (PEER, OTHER):
            for mid in (first, second):
                await a.send_file(target, "f", b"x", mid=mid)
        a._dispatch(PEER, bytes([chat._FILE_FAILED, chat._FAIL_CODES["stalled"]]) + first)
        assert set(a._sent) == {(PEER.raw, second), (OTHER.raw, first), (OTHER.raw, second)}
        a.forget_sent(second)
        assert set(a._sent) == {(OTHER.raw, first)}

    async def test_a_look_keeps_what_is_recent_or_being_sent(self):
        a, _, mid, _ = await self._lossy({1})
        (kept,) = a._sent.values()
        kept.touched = 1000.0            # (t + 180) - t is not 180 for every t
        a._sweep_transfers(kept.touched + chat._SENT_KEPT - 1)
        assert a._sent
        kept.busy = True
        a._sweep_transfers(kept.touched + chat._SENT_KEPT)
        assert a._sent
        kept.busy = False
        a._sweep_transfers(kept.touched + chat._SENT_KEPT)
        assert a._sent == {}

    async def test_only_so_many_files_are_kept(self, monkeypatch):
        monkeypatch.setattr(chat, "_MAX_SENT", 3)
        a = ChatApp(StubClient(), node_id=ME)
        mids = [await a.send_file(PEER, "f", b"x") for _ in range(5)]
        assert [mid for _, mid in a._sent] == mids[2:]

    async def test_a_request_that_could_not_run_is_not_left_busy(self, monkeypatch):
        a, _, mid, _ = await self._lossy({1})
        monkeypatch.setattr(chat, "_MAX_JOBS", 0)
        a._dispatch(PEER, self._want(mid, [(1, 1)]))
        assert [kept.busy for kept in a._sent.values()] == [False]


class TestWhatTheDiskSees:
    class CountingStore:
        def __init__(self):
            self.data, self.puts = {}, []

        def get(self, key):
            return self.data.get(key)

        def put(self, key, value):
            self.puts.append(key)
            self.data[key] = value
            return True

        def delete(self, key):
            return self.data.pop(key, None) is not None

    async def test_names_that_did_not_change_are_not_written(self):
        store = self.CountingStore()
        app = ChatApp(StubClient(), node_id=ME, state=ChatState(store=store))
        names = {f"{i:040x}": f"name {i}" for i in range(50)}
        for id_hex in names:
            app.state.add_contact(id_hex)

        async def answer(ids):
            return {i: names[i] for i in ids}
        app._client.refresh_names = answer
        store.puts.clear()
        await app.refresh_pseudos()
        assert store.puts == ["state"]               # fifty names, one write
        await app.refresh_pseudos()
        assert store.puts == ["state"]               # and none for nothing new
        names["0" * 40] = "renamed"
        await app.refresh_pseudos()
        assert store.puts == ["state"] * 2
        assert ChatState(store=store).contacts["0" * 40]["pseudo"] == "renamed"

    def test_names_of_people_met_are_bounded_and_the_oldest_goes(self, monkeypatch):
        monkeypatch.setattr(chat_state, "_MAX_KNOWN", 3)
        state, clock = ChatState(), iter(range(100))
        monkeypatch.setattr(chat_state.time, "time", lambda: next(clock))
        for i in (0, 1, 2, 0, 3):                   # 0 was seen again: 1 is the oldest
            state.learn_pseudos({f"{i:040x}": f"name {i}"})
        assert {int(k, 16) for k in state.known} == {0, 2, 3}
        state.learn_pseudos({"nobody": "x", "9" * 40: "", "8" * 40: None})
        assert {int(k, 16) for k in state.known} == {0, 2, 3}

    def test_a_profile_said_again_is_not_written_again(self):
        store = self.CountingStore()
        state = ChatState(store=store)
        state.add_contact(CONV)
        state.learn_profile(CONV, bio="hi", avatar=b"face")
        store.puts.clear()
        state.learn_profile(CONV, bio="hi", avatar=b"face")
        assert store.puts == []
        state.learn_profile(CONV, bio="hi", avatar=b"new face")
        assert store.puts == ["avatar:" + CONV, "state"]


class TestPictures:
    def _entry(self, state):
        return state.snapshot()["contacts"][0]

    def test_a_picture_is_named_by_its_content(self):
        store = TestWhatTheDiskSees.CountingStore()
        state = ChatState(store=store)
        state.add_contact(CONV)
        assert self._entry(state)["avatar_rev"] == ""
        state.learn_profile(CONV, avatar=b"face")
        first = self._entry(state)["avatar_rev"]
        assert first and self._entry(ChatState(store=store))["avatar_rev"] == first
        state.learn_profile(CONV, avatar=b"another")
        assert self._entry(state)["avatar_rev"] != first

    def test_a_picture_taken_off_is_off(self):
        state = ChatState()
        state.set_profile(avatar=b"me")
        assert state.snapshot()["has_avatar"] is True
        state.set_profile(avatar=b"")
        assert state.snapshot()["has_avatar"] is False

    def test_other_people_s_never_push_ours_out(self):
        store = TestWhatTheDiskSees.CountingStore()
        state = ChatState(store=store)
        state.set_profile(avatar=b"me")
        for i in range(200):
            state.learn_profile(f"{i:040x}", avatar=b"x%d" % i)
        assert state.get_avatar("self") == b"me" and len(state._avatars) == 128
        assert len(state._avatar_revs) == 128
        assert len([key for key in store.data if key.startswith("avatar:")]) == 128
        assert ChatState(store=store).snapshot()["has_avatar"] is True


class TestTurningChatOff:
    async def test_the_connection_is_closed(self):
        app, bridge = await _started()
        await app.start()
        bridge.stop()
        await app.stop()
        assert app._client.closed == 1

    async def test_the_node_has_the_place_back(self):
        from src.data_connector import ConnectorClient, DataConnector
        from src.node import MeshNode
        from tests.conftest import make_manager
        node = MeshNode(transport_manager=make_manager())
        connector = DataConnector(node, host="127.0.0.1", port=0, token="tok")
        await connector.start()
        try:
            for _ in range(3):
                client = ConnectorClient(connector.host, connector.port, "tok", CHAT_APP_ID)
                await client.connect()
                app = ChatApp(client, node_id=node.id)
                await app.start()
                await app.stop()
            await _until(lambda: not connector._clients)
        finally:
            await connector.stop()
            await node.stop()
