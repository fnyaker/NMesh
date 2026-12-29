"""
Who chat believes: the owner about a group, the people of a conversation about
its messages, and nobody else about either.

Everything here comes from an authenticated peer that lies.
"""
import asyncio
import os
import struct

import pytest

from src.apps import chat
from src.apps.chat import (ChatApp, FileReceived, GroupInvited, GroupMessage, Reaction,
                           Receipt, TextMessage, Typing, group_id_for, new_mid,
                           _DELIVERED, _READ)
from src.apps.chat_state import (ChatState, _MAX_GROUPS, _MAX_GROUPS_PER_OWNER,
                                 _MAX_INVITED_GROUPS, _MAX_STRANGER_GROUPS)
from src.apps.chat_web import ChatBridge
from src.node_id import NodeID

ME, OWNER, MEMBER, OUTSIDER = (NodeID(bytes([n]) * 20) for n in (1, 2, 3, 4))
GID = b"\x07" * 16


class StubClient:
    def __init__(self):
        self.sent = []

    async def send(self, target, payload):
        self.sent.append((target, payload))

    async def close(self):
        pass


def _app(state=None):
    return ChatApp(StubClient(), node_id=ME, state=state)


def _invite(gid, name, roster, tail=b""):
    """An invitation as every version writes it, and what a new one adds."""
    name = name.encode()
    return (bytes([chat._GROUP_INVITE]) + gid + struct.pack("!H", len(name)) + name
            + struct.pack("!H", len(roster)) + b"".join(n.raw for n in roster) + tail)


def _held(app, gid=GID):
    group = app.state.groups.get(gid.hex())
    return group and (group["name"], [NodeID(bytes.fromhex(m)) for m in group["members"]])


class TestWhoMayChangeAGroup:
    def _joined(self):
        app = _app()
        app._dispatch(OWNER, _invite(GID, "team", [OWNER, ME, MEMBER]))
        assert _held(app) == ("team", [OWNER, ME, MEMBER])
        return app

    @pytest.mark.parametrize("who", [MEMBER, OUTSIDER])
    async def test_nobody_but_its_owner(self, who):
        app = self._joined()
        app._dispatch(who, _invite(GID, "mine now", [who, ME]))
        assert _held(app) == ("team", [OWNER, ME, MEMBER])
        assert isinstance(await app.next_event(), GroupInvited) and app._events.empty()

    async def test_the_owner_may_and_who_they_removed_is_out(self):
        app = self._joined()
        app._dispatch(OWNER, _invite(GID, "smaller", [OWNER, ME]))
        assert _held(app) == ("smaller", [OWNER, ME])
        app._dispatch(MEMBER, _invite(GID, "back", [MEMBER, OWNER, ME]))
        app._dispatch(MEMBER, bytes([chat._GROUP_TEXT]) + GID + new_mid() + bytes(16) + b"hi")
        assert _held(app) == ("smaller", [OWNER, ME])
        while not app._events.empty():
            assert not isinstance(app._events.get_nowait(), GroupMessage)

    async def test_a_group_recorded_before_owners_belongs_to_its_founder(self, tmp_path):
        """What 0.4.124 stored: a name and the members, the founder first."""
        import json
        path = tmp_path / "chat.json"
        path.write_text(json.dumps({"groups": {GID.hex(): {
            "name": "old", "members": [n.raw.hex() for n in (OWNER, ME, MEMBER)]}}}))
        app = _app(ChatState(str(path)))
        app._dispatch(MEMBER, _invite(GID, "taken", [MEMBER, ME]))
        assert _held(app)[0] == "old"
        app._dispatch(OWNER, _invite(GID, "renamed", [OWNER, ME]))
        assert _held(app)[0] == "renamed"
        # And the document is still one 0.4.124 reads.
        group = json.loads(path.read_text())["groups"][GID.hex()]
        assert group["name"] == "renamed" and len(group["members"]) == 2

    async def test_the_owner_survives_a_restart(self, tmp_path):
        path = str(tmp_path / "chat.json")
        first = _app(ChatState(path))
        # An owner need not be at the head of the list to be the owner.
        first._dispatch(OWNER, _invite(GID, "team", [MEMBER, OWNER, ME]))
        again = _app(ChatState(path))
        again._dispatch(MEMBER, _invite(GID, "taken", [MEMBER, ME]))
        assert _held(again)[0] == "team"

    @pytest.mark.parametrize("roster", [[ME, MEMBER], [OWNER, MEMBER], []])
    async def test_an_invitation_without_its_sender_or_without_us_is_not_one(self, roster):
        app = _app()
        app._dispatch(OWNER, _invite(GID, "odd", roster))
        assert app.state.groups == {}

    async def test_a_group_this_node_founded_is_not_for_anybody_else(self):
        app = _app()
        gid = await app.create_group("ours", [MEMBER])
        app._dispatch(MEMBER, _invite(gid, "theirs", [MEMBER, ME]))
        assert _held(app, gid) == ("ours", [ME, MEMBER])


class TestTheProofAnInvitationCarries:
    def _founded(self):
        nonce = os.urandom(16)
        return group_id_for(OWNER, nonce), nonce

    async def test_the_founder_takes_the_group_back_from_whoever_invited_first(self):
        app = _app()
        gid, nonce = self._founded()
        app._dispatch(MEMBER, _invite(gid, "squatted", [MEMBER, ME]))
        app._dispatch(OWNER, _invite(gid, "real", [OWNER, ME, MEMBER], nonce))
        assert _held(app, gid) == ("real", [OWNER, ME, MEMBER])

    @pytest.mark.parametrize("tail", [b"", b"\x00" * 16, b"\x01" * 15, "copied"])
    async def test_nobody_else_can_prove_it(self, tail):
        app = _app()
        gid, nonce = self._founded()
        app._dispatch(OWNER, _invite(gid, "real", [OWNER, ME, MEMBER], nonce))
        app._dispatch(MEMBER, _invite(gid, "taken", [MEMBER, ME],
                                      nonce if tail == "copied" else tail))
        assert _held(app, gid)[0] == "real"

    @pytest.mark.parametrize("gid", [GID, group_id_for(OWNER, b"n" * 16)])
    async def test_a_nonce_that_proves_nothing_changes_nothing(self, gid):
        """Against a group nobody proved, which is every group of an old node."""
        app = _app()
        app._dispatch(OWNER, _invite(gid, "real", [OWNER, ME, MEMBER]))
        for nonce in (b"n" * 16, bytes(16), os.urandom(16)):
            app._dispatch(MEMBER, _invite(gid, "taken", [MEMBER, ME], nonce))
        assert _held(app, gid)[0] == "real"

    async def test_what_create_group_sends_proves_it(self):
        founder = ChatApp(StubClient(), node_id=OWNER)
        gid = await founder.create_group("team", [ME, MEMBER, ME])
        app = _app()
        app._dispatch(MEMBER, _invite(gid, "squatted", [MEMBER, ME]))
        app._dispatch(OWNER, next(p for t, p in founder._client.sent if t == ME))
        assert _held(app, gid) == ("team", [OWNER, ME, MEMBER])

    async def test_an_earlier_version_reads_the_same_invitation(self):
        """0.4.78 to 0.4.124 stop at the end of the roster (`off + count * 20 >
        len(body)`), so what follows it changes nothing for them."""
        founder = ChatApp(StubClient(), node_id=OWNER)
        gid = await founder.create_group("team", [ME])
        body = founder._client.sent[0][1][1:]
        assert body[:16] == gid
        (name_len,) = struct.unpack_from("!H", body, 16)
        off = 18 + name_len
        (count,) = struct.unpack_from("!H", body, off)
        assert body[off + 2:off + 2 + count * 20] == OWNER.raw + ME.raw

    def test_a_group_or_an_owner_that_is_not_one_is_refused(self):
        state = ChatState()
        good = OWNER.raw.hex()
        for gid, owner in (("zz", good), ("", good), (GID.hex(), "nobody"), (GID.hex(), "")):
            assert state.join_group(gid, "x", [good], owner) is False
        assert state.groups == {}

    async def test_an_app_that_does_not_know_its_node_still_joins(self):
        app = ChatApp(StubClient())
        app._dispatch(OWNER, _invite(GID, "team", [OWNER, ME]))
        assert _held(app) == ("team", [OWNER, ME])

    async def test_a_file_for_a_group_from_outside_it_is_not_taken(self):
        app = _app()
        app._dispatch(OWNER, _invite(GID, "team", [OWNER, ME]))
        app._dispatch(OUTSIDER, _offer(b"x", GID))
        assert app._transfers == {}
        app._dispatch(OWNER, _offer(b"x", GID))
        assert len(app._transfers) == 1

    def test_what_was_proven_once_stays_proven(self):
        """The founder's next invitation may come from an earlier version of it."""
        state = ChatState()
        owner, other = OWNER.raw.hex(), OUTSIDER.raw.hex()
        assert state.join_group(GID.hex(), "team", [owner], owner, proven=True)
        assert state.join_group(GID.hex(), "renamed", [owner], owner)
        assert not state.join_group(GID.hex(), "taken", [other], other, proven=True)
        assert state.groups[GID.hex()]["name"] == "renamed"

    def test_repeating_an_invitation_proves_nothing(self, tmp_path):
        """Whoever came first is still not the founder, at any number of tries."""
        path = str(tmp_path / "chat.json")
        state = ChatState(path)
        owner, first = OWNER.raw.hex(), OUTSIDER.raw.hex()
        for _ in range(3):
            assert state.join_group(GID.hex(), "taken", [first], first)
        assert state.join_group(GID.hex(), "team", [owner], owner, proven=True)
        again = ChatState(path)                 # and what was proven outlives a restart
        assert not again.join_group(GID.hex(), "taken", [first], first, proven=True)
        assert again.groups[GID.hex()]["name"] == "team"


class TestInvitationsNeverFillTheTable:
    def _flood(self, app, senders, each):
        for i in range(senders):
            who = NodeID(struct.pack("!I", i + 100) + bytes(16))
            for j in range(each):
                app._guard._gates.clear()          # patience, not speed
                app._dispatch(who, _invite(os.urandom(16), "spam", [who, ME]))

    async def test_one_stranger_gets_a_few(self):
        app = _app()
        self._flood(app, 1, 300)
        assert len(app.state.groups) == _MAX_GROUPS_PER_OWNER
        assert app._events.qsize() == _MAX_GROUPS_PER_OWNER    # the refused are not announced

    async def test_many_strangers_leave_room_for_friends_and_for_us(self):
        app = _app()
        app.state.add_contact(OWNER.raw.hex())
        self._flood(app, 100, 3)
        assert len(app.state.groups) == _MAX_STRANGER_GROUPS
        app._dispatch(OWNER, _invite(GID, "friends", [OWNER, ME]))
        assert _held(app)[0] == "friends"
        gid = await app.create_group("ours", [OWNER])
        assert _held(app, gid)[0] == "ours"

    def test_nor_do_contacts_alone(self):
        state = ChatState()
        for i in range(300):
            friend = f"{i:040x}"
            state.add_contact(friend)
            state.join_group(f"{i:032x}", "g", [friend, ME.raw.hex()], friend,
                             me=ME.raw.hex())
        assert len(state.groups) == _MAX_INVITED_GROUPS < _MAX_GROUPS

    async def test_a_group_that_could_not_be_kept_is_not_announced(self):
        app = _app()
        for i in range(_MAX_GROUPS):
            app.state.add_group(f"{i:032x}", "g", [ME.raw.hex()], owner=ME.raw.hex())
        with pytest.raises(ValueError):
            await app.create_group("one more", [MEMBER])
        assert app._client.sent == []


def _bridge(*, group=(OWNER, ME, MEMBER)):
    app = _app()
    bridge = ChatBridge(app)
    app.state.add_group(GID.hex(), "team", [n.raw.hex() for n in group])
    return app, bridge


def _mine(bridge, conv, mid):
    with bridge._lock:
        bridge._add(conv, "me", {**bridge._text_rec(mid, "ours", None), "status": "sent"})


def _record(bridge, mid):
    return next(m for m in bridge.snapshot(0)["messages"] if m["mid"] == mid.hex())


class TestWhoseWordCountsAboutAMessage:
    @pytest.mark.parametrize("kind", [_DELIVERED, _READ])
    async def test_a_receipt_counts_only_from_who_the_message_went_to(self, kind):
        _, bridge = _bridge()
        mid = new_mid()
        _mine(bridge, MEMBER.raw.hex(), mid)
        for liar in (OUTSIDER, OWNER):
            bridge._on_event(Receipt(liar, kind, None, [mid]))
            bridge._on_event(Receipt(liar, kind, GID, [mid]))
        assert _record(bridge, mid)["status"] == "sent"
        bridge._on_event(Receipt(MEMBER, kind, None, [mid]))
        assert _record(bridge, mid)["status"] == {1: "delivered", 2: "read"}[kind]

    async def test_in_a_group_any_member_and_no_outsider(self):
        _, bridge = _bridge()
        mid = new_mid()
        _mine(bridge, "g:" + GID.hex(), mid)
        bridge._on_event(Receipt(OUTSIDER, _READ, GID, [mid]))
        assert _record(bridge, mid)["status"] == "sent"
        bridge._on_event(Receipt(MEMBER, _READ, GID, [mid]))
        assert _record(bridge, mid)["status"] == "read"

    async def test_a_reaction_counts_only_from_the_conversation(self):
        _, bridge = _bridge()
        direct, shared, early = new_mid(), new_mid(), new_mid()
        bridge._on_event(Reaction(OUTSIDER, None, early, "!"))      # before its message
        bridge._on_event(TextMessage(MEMBER, "early", early))
        bridge._on_event(TextMessage(MEMBER, "to us alone", direct))
        bridge._on_event(GroupMessage(GID, MEMBER, "to all", shared))
        for mid in (direct, shared):
            bridge._on_event(Reaction(OUTSIDER, None, mid, "!"))
            bridge._on_event(Reaction(OUTSIDER, GID, mid, "!"))
        bridge._on_event(Reaction(OWNER, None, direct, "!"))
        for mid in (direct, shared, early):
            assert _record(bridge, mid)["reactions"] == {}
        bridge._on_event(Reaction(OWNER, GID, shared, "+"))
        assert _record(bridge, shared)["reactions"] == {"+": [OWNER.raw.hex()]}

    async def test_an_id_already_held_is_not_taken_over(self):
        _, bridge = _bridge()
        mid, picture = new_mid(), new_mid()
        _mine(bridge, MEMBER.raw.hex(), mid)
        bridge._on_event(FileReceived(MEMBER, "a.png", b"real", picture))
        bridge._on_event(TextMessage(OUTSIDER, "mine now", mid))
        bridge._on_event(GroupMessage(GID, OWNER, "mine now", mid))
        bridge._on_event(FileReceived(OUTSIDER, "a.png", b"fake", picture))
        assert _record(bridge, mid)["text"] == "ours"
        assert len(bridge.snapshot(0)["messages"]) == 2
        assert bridge.get_file(picture.hex()) == ("a.png", b"real")
        bridge._on_event(Receipt(OUTSIDER, _READ, None, [mid]))
        assert bridge._by_mid[mid.hex()]["status"] == "sent"

    async def test_a_group_is_spoken_in_only_by_its_members(self):
        app, bridge = _bridge()
        app.add_listener(bridge._on_event)
        body = GID + new_mid() + bytes(16) + b"let me in"
        app._dispatch(OUTSIDER, bytes([chat._GROUP_TEXT]) + body)
        app._dispatch(OUTSIDER, bytes([chat._TYPING]) + GID + b"\x01")
        app._dispatch(OUTSIDER, _offer(b"x", GID))
        assert bridge.snapshot(0)["messages"] == [] and bridge.snapshot(0)["typing"] == {}
        app._dispatch(MEMBER, bytes([chat._GROUP_TEXT]) + body)
        assert [m["conv"] for m in bridge.snapshot(0)["messages"]] == ["g:" + GID.hex()]

    async def test_typing_is_forgotten_when_it_stops(self, monkeypatch):
        _, bridge = _bridge()
        for i in range(50):
            bridge._on_event(Typing(NodeID(struct.pack("!I", i) + bytes(16)), None, True))
        now = chat.time.time()
        monkeypatch.setattr(chat.time, "time", lambda: now + 60)
        bridge._on_event(Typing(MEMBER, None, True))
        assert set(bridge._typing) == {MEMBER.raw.hex()}


def _offer(data, gid=b""):
    import hashlib
    return (bytes([chat._FILE_OFFER]) + new_mid() + bytes(16)
            + chat._OFFER.pack(1, 1, len(data), hashlib.sha256(data).digest(), 1)
            + b"f" + gid)


class TestDifferentVersionsInOneGroup:
    async def test_a_group_founded_by_an_earlier_version_works(self):
        app = _app()
        app._dispatch(OWNER, _invite(GID, "team", [OWNER, ME, MEMBER]))      # no proof
        app._dispatch(MEMBER, bytes([chat._GROUP_TEXT]) + GID + new_mid() + bytes(16) + b"hi")
        assert isinstance(await app.next_event(), GroupInvited)
        assert (await app.next_event()).text == "hi"
        await asyncio.sleep(0)
