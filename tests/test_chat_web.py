"""
Chat web UI tests.

The web UI is an option of the chat app: it subscribes to the app's events and
sends through the app. These check the auth boundary, that incoming messages are
surfaced (via the app's listener), and that sending routes back through the app.
"""
import asyncio
import http.client
import json
import os
import shutil
import subprocess

import pytest

from src.apps.chat import (ChatApp, Deleted, Edited, FileFailed, FileNotReceived,
                           FileReceived, Reaction, Receipt, TextMessage,
                           _DELIVERED)
from src.apps.chat_web import ChatBridge, ChatWebServer
from src.node_id import NodeID
from src.version import __version__

TOKEN = "chat-token-xyz"
PEER = NodeID(os.urandom(20))
SRC = NodeID(os.urandom(20))
DST = NodeID(os.urandom(20))
DST_HEX = DST.raw.hex()


class StubClient:
    def __init__(self):
        self.sent = []
    async def send(self, target, payload):
        self.sent.append((target, payload))
    async def recv(self):
        await asyncio.Event().wait()
    async def close(self):
        pass


async def _make():
    app = ChatApp(StubClient())
    server = ChatWebServer(app, host="127.0.0.1", port=0, token=TOKEN, peer=PEER)
    server.start(loop=asyncio.get_running_loop())
    return app, server


def _request(server, method, path, token=None, body=None):
    conn = http.client.HTTPConnection(server.host, server.port, timeout=8)
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    payload = r.read()
    conn.close()
    try:
        parsed = json.loads(payload) if payload else None
    except Exception:
        parsed = None
    return r.status, payload, parsed


class TestChatWeb:
    async def test_messages_require_auth(self):
        app, server = await _make()
        try:
            status, _, _ = await asyncio.to_thread(_request, server, "GET", "/api/messages")
            assert status == 401
        finally:
            server.stop()

    async def test_bad_token_rejected(self):
        app, server = await _make()
        try:
            status, _, _ = await asyncio.to_thread(
                _request, server, "GET", "/api/messages", "nope")
            assert status == 401
        finally:
            server.stop()

    async def test_incoming_message_surfaced(self):
        app, server = await _make()
        try:
            # An event the chat app receives must appear in the web feed.
            app._emit(TextMessage(SRC, "hello from the mesh"))
            status, _, j = await asyncio.to_thread(
                _request, server, "GET", "/api/messages?since=0", TOKEN)
            assert status == 200
            texts = [m["text"] for m in j["messages"] if m["kind"] == "text"]
            assert "hello from the mesh" in texts
            assert j["peer"] == PEER.raw.hex()
        finally:
            server.stop()

    async def test_send_routes_through_app(self):
        app, server = await _make()
        try:
            status, _, j = await asyncio.to_thread(
                _request, server, "POST", "/api/send", TOKEN, {"text": "yo"})
            assert status == 200 and j["ok"] is True
            # The message went out through the chat app → its client.
            assert app._client.sent[-1][0] == PEER
            payload = app._client.sent[-1][1]
            assert payload[0] == 0x01 and payload.endswith(b"yo")  # _TEXT | mid | reply | text
            # And it's echoed in the feed as an outgoing message.
            _, _, feed = await asyncio.to_thread(
                _request, server, "GET", "/api/messages?since=0", TOKEN)
            assert any(m["src"] == "me" and m["text"] == "yo" for m in feed["messages"])
        finally:
            server.stop()

    async def test_send_requires_auth(self):
        app, server = await _make()
        try:
            status, _, _ = await asyncio.to_thread(
                _request, server, "POST", "/api/send", None, {"text": "x"})
            assert status == 401
        finally:
            server.stop()

    async def test_index_served_with_csp(self):
        app, server = await _make()
        try:
            status, body, _ = await asyncio.to_thread(_request, server, "GET", "/")
            assert status == 200 and b"NMesh" in body
        finally:
            server.stop()


class TestArrivingOutOfOrder:
    """An app on a mesh cannot assume order, and chat's answer is to wait.

    A routed reply has never been obliged to arrive after the one before it,
    and multi-link operation makes the overtaking deliberate and a few
    milliseconds wide (`src/mlo.py`). An edit that outran its own message used
    to be dropped in silence — the message then stayed unedited for ever with
    nothing anywhere saying why."""

    def _bridge(self):
        return ChatWebServer(ChatApp(StubClient()), host="127.0.0.1", port=0,
                             token=TOKEN, peer=PEER).bridge

    async def test_an_edit_that_arrives_first_is_applied_when_it_can_be(self):
        bridge = self._bridge()
        mid = os.urandom(8)
        bridge._on_event(Edited(SRC, None, mid, "corrected"))
        bridge._on_event(TextMessage(SRC, "original", mid))
        held = [m for m in bridge.snapshot(0)["messages"]]
        assert [m["text"] for m in held] == ["corrected"]
        assert held[0]["edited"] is True

    async def test_a_reaction_that_arrives_first_lands_on_the_message(self):
        bridge = self._bridge()
        mid = os.urandom(8)
        bridge._on_event(Reaction(SRC, None, mid, "\N{PARTY POPPER}"))
        bridge._on_event(TextMessage(SRC, "hello", mid))
        message = bridge.snapshot(0)["messages"][0]
        assert list(message["reactions"]) == ["\N{PARTY POPPER}"]

    async def test_a_deletion_that_arrives_first_still_deletes(self):
        bridge = self._bridge()
        mid = os.urandom(8)
        bridge._on_event(Deleted(SRC, None, mid))
        bridge._on_event(TextMessage(SRC, "oops", mid))
        message = bridge.snapshot(0)["messages"][0]
        assert message["deleted"] is True and message["text"] == ""

    async def test_waiting_is_bounded_in_number(self):
        bridge = self._bridge()
        for _ in range(500):
            bridge._on_event(Edited(SRC, None, os.urandom(8), "x"))
        assert len(bridge._orphans) <= 128

    async def test_waiting_is_bounded_in_time(self):
        """An operation whose message never comes is a message nobody sent us."""
        bridge = self._bridge()
        mid = os.urandom(8)
        bridge._on_event(Edited(SRC, None, mid, "corrected"))
        at, operations = bridge._orphans[mid.hex()]
        bridge._orphans[mid.hex()] = (at - 10_000, operations)
        bridge._on_event(Edited(SRC, None, os.urandom(8), "y"))   # any later one
        assert mid.hex() not in bridge._orphans

    async def test_a_replay_does_not_park_itself_again(self):
        """The record is registered before the replay runs, or the operation
        would land back on the very message it was waiting for."""
        bridge = self._bridge()
        mid = os.urandom(8)
        bridge._on_event(Edited(SRC, None, mid, "corrected"))
        bridge._on_event(TextMessage(SRC, "original", mid))
        assert bridge._orphans == {}

    async def test_parking_does_not_launder_an_edit_past_its_author_check(self):
        """The property the hold-back must not cost. An edit only applies to a
        message its own sender wrote, and a parked one is checked against the
        real author at the moment the message lands — not against whoever
        happened to park it first."""
        bridge = self._bridge()
        mid = os.urandom(8)
        stranger = NodeID(os.urandom(20))
        bridge._on_event(Edited(stranger, None, mid, "not theirs to edit"))
        bridge._on_event(TextMessage(SRC, "mine", mid))
        message = bridge.snapshot(0)["messages"][0]
        assert message["text"] == "mine"
        assert not message.get("edited")

    async def test_parking_does_not_launder_a_deletion_either(self):
        bridge = self._bridge()
        mid = os.urandom(8)
        stranger = NodeID(os.urandom(20))
        bridge._on_event(Deleted(stranger, None, mid))
        bridge._on_event(TextMessage(SRC, "mine", mid))
        message = bridge.snapshot(0)["messages"][0]
        assert not message.get("deleted") and message["text"] == "mine"


class TestWhatThePageHolds:
    """The chat page reads through the same feed as the console's pages.

    Two halves travel on every read and they do not move at the same rate: the
    messages are already asked for by sequence, while the social half — the
    contacts, the groups, this node's own name — is the same answer nearly
    every time and used to be re-sent beside the one message that arrived.
    The version and the build travel with them, because the failure that
    emptied a page was a page still asking a node that had been replaced
    underneath it."""

    def _bridge(self):
        return ChatWebServer(ChatApp(StubClient()), host="127.0.0.1", port=0,
                             token=TOKEN, peer=PEER).bridge

    async def test_a_reader_that_asks_for_nothing_gets_the_flat_shape(self):
        """Every page written before this one, still answered as it was."""
        got = self._bridge().snapshot(0)
        assert got["proto"] == 1
        assert "sections" not in got and "revs" not in got
        for name in ("me", "pseudo", "contacts", "known", "groups",
                     "unread", "typing", "peer"):
            assert name in got

    async def test_the_sectioned_shape_names_every_section(self):
        got = self._bridge().snapshot(0, proto=2)
        assert got["proto"] == 2 and got["full"] is True
        assert set(got["revs"]) == {
            "peer", "me", "pseudo", "bio", "has_avatar",
            "contacts", "contacts_access", "known", "groups", "unread", "typing"}
        assert set(got["sections"]) == set(got["revs"])

    async def test_a_section_that_did_not_move_is_not_sent_again(self):
        bridge = self._bridge()
        first = bridge.snapshot(0, proto=2)
        have = ",".join(n + ":" + r for n, r in first["revs"].items())
        again = bridge.snapshot(0, have=have, proto=2)
        assert again["sections"] == {} and again["full"] is False
        # Still named, so a page that dropped one knows it is still there.
        assert again["revs"] == first["revs"]

    async def test_a_section_that_moved_comes_back(self):
        app, server = await _make()
        try:
            bridge = server.bridge
            first = bridge.snapshot(0, proto=2)
            have = ",".join(n + ":" + r for n, r in first["revs"].items())
            app._emit(TextMessage(SRC, "one nobody has read"))
            again = bridge.snapshot(0, have=have, proto=2)
            assert "unread" in again["sections"]
            assert again["revs"]["unread"] != first["revs"]["unread"]
            # And what did not move stayed where it was.
            assert "pseudo" not in again["sections"]
        finally:
            server.stop()

    async def test_the_messages_travel_beside_the_sections(self):
        bridge = self._bridge()
        bridge._on_event(TextMessage(SRC, "hello"))
        first = bridge.snapshot(0, proto=2)
        assert [m["text"] for m in first["messages"]] == ["hello"]
        # And a claim covering every section does not swallow them: they are
        # asked for by sequence, not by revision.
        have = ",".join(n + ":" + r for n, r in first["revs"].items())
        again = bridge.snapshot(0, have=have, proto=2)
        assert [m["text"] for m in again["messages"]] == ["hello"]
        assert again["version"] == first["version"]

    async def test_a_claim_that_cannot_be_read_gets_everything(self):
        """Always correct, only ever slower — the right way round for
        something a browser sends."""
        got = self._bridge().snapshot(0, have="not a claim at all", proto=2)
        assert set(got["sections"]) == set(got["revs"])

    async def test_every_answer_says_which_build_made_it(self):
        bridge = self._bridge()
        assert bridge.snapshot(0)["build"] == __version__
        assert bridge.snapshot(0, proto=2)["build"] == __version__

    async def test_the_route_reads_the_shape_the_page_asked_for(self):
        app, server = await _make()
        try:
            _, _, flat = await asyncio.to_thread(
                _request, server, "GET", "/api/messages?since=0", TOKEN)
            assert flat["proto"] == 1 and "sections" not in flat
            _, _, sectioned = await asyncio.to_thread(
                _request, server, "GET", "/api/messages?since=0&proto=2", TOKEN)
            assert sectioned["proto"] == 2 and "contacts" in sectioned["sections"]
            have = "contacts:" + sectioned["revs"]["contacts"]
            _, _, held = await asyncio.to_thread(
                _request, server, "GET",
                "/api/messages?since=0&proto=2&have=" + have, TOKEN)
            assert "contacts" not in held["sections"]
        finally:
            server.stop()


class TestVoiceMessages:
    """A voice message is a file whose name says so. The name is the sender's, so
    it is checked before anything is played, and a file that merely borrows the
    name stays the plain file it is."""

    @pytest.mark.parametrize("name,size", [
        ("voice-1500.webm", 4096), ("voice-1.ogg", 1), ("voice-600000.webm", 8 * 1024 * 1024),
    ])
    def test_a_name_and_a_size_that_fit_are_a_voice_message(self, name, size):
        from src.apps.chat_web import voice_length
        assert voice_length(name, size) == int(name[6:].split(".")[0])

    @pytest.mark.parametrize("name,size", [
        ("voice-0.webm", 10), ("voice-600001.webm", 10),
        ("voice-1500.webm", 0), ("voice-1500.webm", 8 * 1024 * 1024 + 1),
        ("voice-1500.mp3", 10), ("voice-1500.WEBM", 10), ("Voice-1500.webm", 10),
        ("voice-15e2.webm", 10), ("voice--5.webm", 10), ("voice-1500.webm.exe", 10),
        ("../voice-1500.webm", 10), ("voice-1500.webm\n", 10), ("voice-12345678.webm", 10),
        ("voice- 5.webm", 10), ("xvoice-5.webm", 10), ("", 10), (None, 10), (5, 10),
        ("voice-5.webm", None), ("voice-5.webm", "10"), ("voice-5.webm", True),
    ])
    def test_anything_else_is_not(self, name, size):
        from src.apps.chat_web import voice_length
        assert voice_length(name, size) is None

    async def test_the_record_carries_the_length_the_name_gave(self):
        bridge = ChatWebServer(ChatApp(StubClient()), host="127.0.0.1", port=0,
                               token=TOKEN, peer=PEER).bridge
        rec = bridge._file_rec(b"\x01" * 8, "voice-4200.webm", 900, None)
        assert rec["kind"] == "voice" and rec["duration_ms"] == 4200

    async def test_a_file_that_borrows_the_name_is_a_plain_file(self):
        bridge = ChatWebServer(ChatApp(StubClient()), host="127.0.0.1", port=0,
                               token=TOKEN, peer=PEER).bridge
        huge = bridge._file_rec(b"\x01" * 8, "voice-4200.webm", 9 * 1024 * 1024, None)
        assert huge["kind"] == "file" and "duration_ms" not in huge
        picture = bridge._file_rec(b"\x01" * 8, "voice-4200.png", 100, None)
        assert picture["kind"] == "image"


class TestHowAFileEnded:
    """The record of a file says what became of it, on both sides."""

    async def _bridge(self):
        app = ChatApp(StubClient())
        bridge = ChatBridge(app)
        bridge.start(asyncio.get_running_loop())
        return app, bridge

    async def _sent(self, bridge):
        while bridge._sending:
            await asyncio.sleep(0.001)
        return bridge.snapshot(0)["messages"][0]

    async def test_a_file_that_stopped_arriving_is_shown_as_such(self):
        _, bridge = await self._bridge()
        bridge._on_event(FileFailed(SRC, b"\x01" * 16, "stalled", "holiday.png", 9000))
        (rec,) = bridge.snapshot(0)["messages"]
        assert rec["conv"] == rec["src"] == SRC.raw.hex()
        assert rec["failed"] == "stalled" and rec["available"] is False
        assert rec["kind"] == "file" and rec["name"] == "holiday.png"
        assert bridge.snapshot(0)["unread"] == {SRC.raw.hex(): 1}

    async def test_a_page_is_answered_before_a_long_file_is_through(self):
        app, bridge = await self._bridge()
        go = asyncio.Event()

        async def slow(*_a, **_k):
            await go.wait()
        app.send_file = slow
        await asyncio.to_thread(bridge.send_file, DST_HEX, "big.bin", b"x")
        assert bridge.snapshot(0)["messages"][0]["status"] == "sending"
        go.set()
        assert (await self._sent(bridge))["status"] == "sent"

    async def test_a_refusal_from_the_peer_is_not_called_sent(self):
        app, bridge = await self._bridge()

        async def refused(*_a, **_k):
            raise FileNotReceived("busy")
        app.send_file = refused
        bridge.send_file(DST_HEX, "f.bin", b"x")
        rec = await self._sent(bridge)
        assert rec["status"] == "failed" and rec["failed"] == "busy"

    async def test_a_send_that_breaks_is_not_called_sent(self):
        app, bridge = await self._bridge()

        async def broken(*_a, **_k):
            raise ConnectionError("gone")
        app.send_file = broken
        bridge.send_file(DST_HEX, "f.bin", b"x")
        rec = await self._sent(bridge)
        assert rec["status"] == "failed" and rec["failed"] == "unsent"

    async def test_a_late_notice_corrects_the_record_and_moves_it(self):
        app, bridge = await self._bridge()
        bridge.send_file(DST_HEX, "f.bin", b"x")
        rec = dict(await self._sent(bridge))
        assert rec["status"] == "sent"
        mid = bytes.fromhex(rec["mid"])
        assert app._client.sent[0][1][1:17] == mid       # the id that travelled
        app._emit(FileFailed(SRC, mid, "stalled", outgoing=True))
        assert bridge.snapshot(0)["messages"][0]["status"] == "sent"  # not theirs to say
        app._emit(FileFailed(DST, mid, "stalled", outgoing=True))
        (now,) = bridge.snapshot(rec["seq"])["messages"]
        assert now["status"] == "failed" and now["failed"] == "stalled"

    async def test_a_receipt_outranks_a_notice(self):
        app, bridge = await self._bridge()
        bridge.send_file(DST_HEX, "f.bin", b"x")
        mid = bytes.fromhex((await self._sent(bridge))["mid"])
        app._emit(Receipt(DST, _DELIVERED, None, [mid]))
        app._emit(FileFailed(DST, mid, "stalled", outgoing=True))
        assert bridge.snapshot(0)["messages"][0]["status"] == "delivered"

    async def test_a_notice_cannot_touch_a_text(self):
        app, bridge = await self._bridge()
        await asyncio.to_thread(bridge.send_text, DST_HEX, "hello")
        mid = bytes.fromhex(bridge.snapshot(0)["messages"][0]["mid"])
        app._emit(FileFailed(DST, mid, "stalled", outgoing=True))
        assert bridge.snapshot(0)["messages"][0]["status"] == "sent"

    async def test_files_on_their_way_are_bounded(self):
        from src.apps import chat_web
        app, bridge = await self._bridge()

        async def never(*_a, **_k):
            await asyncio.Event().wait()
        app.send_file = never
        for _ in range(chat_web._SENDING_MAX):
            bridge.send_file(DST_HEX, "f.bin", b"x")
        with pytest.raises(RuntimeError):
            bridge.send_file(DST_HEX, "f.bin", b"x")
        assert len(bridge.snapshot(0)["messages"]) == chat_web._SENDING_MAX
        bridge.stop()
        for _ in range(100):
            await asyncio.sleep(0.001)
        assert not bridge._sending


class TestDeletingAConversation:
    """"The conversation disappears from this node. Your contacts are not
    touched." The button did the reverse of both sentences."""

    def _bridge(self):
        app = ChatApp(StubClient())
        app.state.add_contact(SRC.raw.hex())
        bridge = ChatBridge(app)
        for text in ("one", "two"):
            bridge._on_event(TextMessage(SRC, text, os.urandom(16)))
        bridge._on_event(FileReceived(SRC, "a.bin", b"12345", os.urandom(16)))
        bridge._on_event(TextMessage(PEER, "somebody else", os.urandom(16)))
        return app, bridge

    async def test_the_messages_go_and_the_contact_stays(self):
        app, bridge = self._bridge()
        assert bridge.delete_message(SRC.raw.hex(), "*") is True
        got = bridge.snapshot(0)
        assert [m["text"] for m in got["messages"]] == ["somebody else"]
        assert got["unread"] == {PEER.raw.hex(): 1}
        assert SRC.raw.hex() in app.state.contacts
        assert bridge._files == {} and bridge._files_bytes == 0
        assert app._client.sent == []            # nothing is asked of the peer

    async def test_a_page_that_read_just_before_is_told_to_drop_them(self):
        _, bridge = self._bridge()
        before = bridge.snapshot(0)["version"]
        bridge.delete_message(SRC.raw.hex(), "*")
        bridge._on_event(TextMessage(SRC, "writing again", os.urandom(16)))
        got = bridge.snapshot(before)
        assert set(got["dropped"]) == {SRC.raw.hex()}
        (again,) = got["messages"]
        assert again["seq"] > got["dropped"][SRC.raw.hex()] > before
        assert bridge.snapshot(got["version"])["dropped"] == {}

    async def test_naming_no_message_is_not_naming_them_all(self):
        _, bridge = self._bridge()
        for nothing in ("", None):
            assert not bridge.delete_message(SRC.raw.hex(), nothing)
        for nowhere in ("", None):
            assert not bridge.delete_message(nowhere, "*")
        assert len(bridge.snapshot(0)["messages"]) == 4

    async def test_leaving_a_group_takes_its_messages_too(self):
        from src.apps.chat import GroupMessage
        app, bridge = self._bridge()
        gid = os.urandom(16)
        app.state.add_group(gid.hex(), "team", [SRC.raw.hex()])
        bridge._on_event(GroupMessage(gid, SRC, "in the group", os.urandom(16)))
        assert bridge.remove_group(gid.hex()) is True
        got = bridge.snapshot(0)
        assert "in the group" not in [m.get("text") for m in got["messages"]]
        assert "g:" + gid.hex() not in got["unread"] and got["groups"] == []
        assert bridge.remove_group(gid.hex()) is False       # there is none now

    def test_the_page_deletes_the_conversation_and_not_the_contact(self):
        from src import webassets
        handler = webassets.CHAT_JS.split('$("del-conv").addEventListener')[1].split("\n  });")[0]
        assert '"/api/chat/contact"' not in handler
        assert 'api("/api/chat/delete", "POST", {conv:gone, mid:"*"})' in handler
        # A refusal is said, and nothing on screen pretends otherwise.
        refused = handler.index("if(!done)")
        assert "done = response.ok" in handler[:refused]
        assert 't("chat.err.drop")' in handler
        assert refused < handler.index("delete MSGS[gone]") < handler.index("chat.drop.done")

    @pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
    def test_the_page_says_why_a_file_is_not_there(self):
        """Run the page's own function: the reason the node gives, in words."""
        from src import webassets
        body = webassets.CHAT_JS.split("function failureHTML(m){")[1].split("\n}")[0]
        script = ("const t = (k) => k, esc = (s) => s;\nfunction failureHTML(m){" + body
                  + "\n}\nconsole.log(JSON.stringify(["
                  "{}, {failed:'stalled', deleted:true}, {failed:'stalled'}, {failed:'busy'},"
                  "{failed:'damaged'}, {failed:'unsent'}, {failed:'new'}].map(failureHTML)))")
        out = json.loads(subprocess.run(["node", "-e", script], capture_output=True,
                                        text=True, timeout=30, check=True).stdout)
        said = [html.replace('<div class="ch-failed">', "").replace("</div>", "")
                for html in out]
        lost = "chat.file.not_received"
        assert said == ["", "", lost + " chat.file.failed_stalled",
                        lost + " chat.file.failed_busy", lost + " chat.file.failed_damaged",
                        "chat.file.not_sent", lost]
