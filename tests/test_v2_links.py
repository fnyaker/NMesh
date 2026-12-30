"""
Links of protocol v2 between two nodes, seen from the wire and by who holds it.

The exchange and the frames have tests of their own (``test_proto2_exchange.py``,
``test_proto2_sealed.py``). Here a hostile medium stands between two whole nodes:
what it can read, what it can change, and what each side says when it refuses.
"""
import asyncio
import time

import pytest

import src.node as node_module
from src.mesh.constants import V2_EXCHANGE_SECONDS, V2_INIT_PER_SOURCE
from src.node import CHALLENGE, GOV, LINK2, PING
from src.packet import Packet, SealedFrame, read_frame
from src.proto2 import documents as docs
from src.proto2 import exchange as x
from tests.air import Air
from tests.network_kit import (as_v1, connect, enrol, linked, send_raw, talking, trust_v1,
                               until)

A, B, C = "93.184.216.1", "93.184.216.2", "93.184.216.3"


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


@pytest.fixture
async def loose():
    """A medium where frames may arrive in any order, twice, or from anybody."""
    air = Air(ordered=False)
    yield air
    await air.stop()


async def _pair(air):
    """``b`` listens, ``a`` dials: two members of one network."""
    a, b = air.node(A), air.node(B)
    await air.start()
    enrol(b, a)
    return a, b


async def _dial(a, b, timeout=15.0, uri=None):
    peer = await a._open_dial(b.id, b.id.raw.hex(), uri or b.air_uri, timeout, False)
    if peer is not None:
        await until(lambda: linked(a, b) and linked(b, a), what="the link both ways")
    return peer


def _step(data: bytes) -> int | None:
    """Which step of an exchange these bytes are, in the clear."""
    if data[:1] == b"\x02":
        return None
    packet = read_frame(data)
    return packet.payload[0] if packet.type == LINK2 else None


async def _member_again(node, root):
    now = int(time.time())
    for member in root._registry.members(now):
        node._registry.absorb(docs.MEMBER, member.raw, now)


def _refusals(node) -> str:
    return " ".join(row["reason"] for row in node.handshake_refusals())


class TestWhatTheWireShows:
    async def test_a_link_is_sealed_and_says_nothing(self, air):
        a, b = await _pair(air)
        peer = await _dial(a, b)
        assert peer.sealed is not None and peer.session is peer.sealed
        await talking(a, b)
        await a.send_data(b.id, b"the words themselves")
        sender, words = await asyncio.wait_for(b.receive_data(), 10)
        assert (sender, bytes(words)) == (a.id, b"the words themselves")

        everything = b"".join(data for _side, data in air.passed)
        assert a.id.raw not in everything, "who dials, in the clear"
        # Who is dialled is in the first step, for it to refuse another's, and
        # nowhere else.
        rest = b"".join(d for _side, d in air.passed if _step(d) != x.S_INIT)
        assert b.id.raw not in rest
        for node in (a, b):
            assert node._identity.dsa_public_key[:64] not in everything
        assert b._registry.net not in everything
        assert b"the words" not in everything and b"test network" not in everything

        # Four steps in the clear, and then nothing that is not a sealed frame.
        clear = [data for _side, data in air.passed if data[:1] != b"\x02"]
        kinds = [read_frame(d).type for d in clear]
        assert kinds == [CHALLENGE, LINK2, LINK2, LINK2]
        assert [_step(d) for d in clear[1:]] == [x.S_INIT, x.S_RESP, x.S_FIN]
        for data in clear:
            packet = read_frame(data)
            assert packet.src_id == bytes(20)

    async def test_both_ends_know_who_and_what_the_other_speaks(self, air):
        a, b = await _pair(air)
        await _dial(a, b)
        for one, other in ((a, b), (b, a)):
            peer = next(p for p in one._peers if p.authenticated_id == other.id)
            assert peer.dsa_pub == other._identity.dsa_public_key
            assert "core" in peer.agreed

    async def test_whoever_dials_learns_who_answers_and_nothing_else(self, air):
        # RESP leaves before the server knows who asks. What it speaks, how it
        # sees us and what it runs come after, sealed, to a member.
        a, b = await _pair(air)
        seen = []
        real = x.Client.on_resp
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(x.Client, "on_resp", lambda *args: seen.append(
                real(*args)) or seen[-1])
            await _dial(a, b)
        assert seen[0].pub == b._identity.dsa_public_key
        assert seen[0].params == (frozenset(), None, None, "", b"")

    async def test_the_version_is_told_to_those_it_is_shown_to(self, air):
        a, b = await _pair(air)
        a.running_version = ("7.0.1", bytes(range(32)))
        b.running_version = ("7.0.2", b"")

        async def told():
            await _dial(a, b)
            found = [next(p for p in one._peers if p.authenticated_id == other.id)
                     for one, other in ((b, a), (a, b))]
            air.cut(a)
            await until(lambda: not linked(a, b) and not linked(b, a), what="the cut")
            return [(p.version, p.release) for p in found]

        assert await told() == [("7.0.1", bytes(range(16))), ("7.0.2", b"")]
        a.set_version_shown_to("nobody")
        b.set_version_shown_to("ab" * 20)
        assert await told() == [("", b""), ("", b"")]
        b.set_version_shown_to(f"{'ab' * 20} {a.id.raw.hex()}")
        a.set_version_shown_to("members")
        assert await told() == [("7.0.1", bytes(range(16))), ("7.0.2", b"")]

    async def test_two_links_never_share_a_key_or_a_byte(self, air):
        a, b = await _pair(air)
        await _dial(a, b)
        first = {d for _s, d in air.passed}
        air.cut(a)
        await until(lambda: not linked(a, b) and not linked(b, a), what="the cut")
        await _dial(a, b)
        assert not first & {d for _s, d in air.passed[len(first):]}


class TestAHostileWire:
    """On a stream, a frame that does not open can only be an attack: the link
    ends. Elsewhere anybody can send one: it is dropped and costs nobody."""

    @staticmethod
    def _flip(data: bytes) -> bytes:
        return data[:-1] + bytes([data[-1] ^ 1])

    async def _spoilt(self, air, monkeypatch, spoil):
        a, b = await _pair(air)
        await _dial(a, b)
        peer = next(p for p in b._peers if p.authenticated_id == a.id)
        heard = []
        real = node_module._HANDLERS[PING]

        async def listen(node, who, packet):
            if node is b:
                heard.append(packet)
            await real(node, who, packet)
        monkeypatch.setitem(node_module._HANDLERS, PING, listen)
        done = []

        def tap(link, data):
            if link.side == "client" and not done:
                done.append(data)
                return spoil(data)
            return [data]
        await until(lambda: not a._detached and not b._detached, what="quiet")
        heard.clear()
        air.tap = tap
        out = next(p for p in a._peers if p.authenticated_id == b.id)
        for n in range(3):
            await out.send(Packet.create(PING, a.id.raw, b.id.raw, bytes([n]) * 8, ttl=1))
        await asyncio.sleep(0.1)
        pings = [p.payload[:1] for p in heard if len(p.payload) == 8]
        return a, b, peer, pings

    async def test_a_changed_frame_ends_a_stream(self, air, monkeypatch):
        a, b, peer, pings = await self._spoilt(air, monkeypatch, lambda d: [self._flip(d)])
        assert pings == []
        await until(lambda: peer not in b._peers, what="the end of the link")
        assert b.abuse_status()["nodes"] == [], "nobody proved they sent it"

    async def test_a_repeated_frame_ends_a_stream(self, air, monkeypatch):
        a, b, peer, pings = await self._spoilt(air, monkeypatch, lambda d: [d, d])
        assert pings == [b"\0"]
        await until(lambda: peer not in b._peers, what="the end of the link")

    async def test_a_missing_frame_ends_a_stream(self, air, monkeypatch):
        a, b, peer, pings = await self._spoilt(air, monkeypatch, lambda d: [])
        assert pings == []
        await until(lambda: peer not in b._peers, what="the end of the link")

    @pytest.mark.parametrize("spoil, read", [
        (lambda d: [TestAHostileWire._flip(d)], [b"\1", b"\2"]),
        (lambda d: [d, d, d], [b"\0", b"\1", b"\2"]),
        (lambda d: [], [b"\1", b"\2"]),
        (lambda d: [b"\x02" + bytes(60), d], [b"\0", b"\1", b"\2"]),
    ], ids=["changed", "repeated", "missing", "injected"])
    async def test_elsewhere_it_is_only_dropped(self, loose, monkeypatch, spoil, read):
        a, b, peer, pings = await self._spoilt(loose, monkeypatch, spoil)
        assert pings == read
        assert peer in b._peers, peer.end_reason
        assert peer._malformed == 0

    async def test_a_packet_in_the_clear_on_a_sealed_link_is_nobody_s(
            self, loose, monkeypatch):
        a, b = await _pair(loose)
        out = await _dial(a, b)
        peer = next(p for p in b._peers if p.authenticated_id == a.id)
        heard = []

        async def listen(node, who, packet):
            heard.append((node, packet.payload))
        monkeypatch.setitem(node_module._HANDLERS, PING, listen)
        forged = Packet.create(PING, a.id.raw, b.id.raw, b"forged", ttl=1)
        await send_raw(out, forged.pack(), sealed=False)
        await send_raw(out, forged.pack())          # the same, under the key
        await until(lambda: heard, what="the sealed one")
        await asyncio.sleep(0.05)
        assert heard == [(b, b"forged")]
        assert peer in b._peers

    async def test_what_overtakes_the_welcome_waits_for_it(self, loose, monkeypatch):
        """The server speaks as soon as it knows us, and on such a medium that
        may arrive before the step that says so."""
        a, b = await _pair(loose)
        kept, order = [], []

        def tap(link, data):
            if link.side == "server" and data[:1] == b"\x02":
                if not kept:                    # WELCOME, its first sealed frame
                    kept.append(data)
                    return []
                order.append(data)
                if len(order) == 3:
                    return [data, kept[0]]
            return [data]
        loose.tap = tap
        got, said = [], []
        real, say = node_module._HANDLERS[GOV], b._send_gov

        async def seen(node, peer, packet):
            if node is a:
                got.append((packet.payload, peer.sealed is not None))
            await real(node, peer, packet)

        async def saying(peer, message):
            said.append(message.encode())
            await say(peer, message)
        monkeypatch.setitem(node_module._HANDLERS, GOV, seen)
        b._send_gov = saying
        assert await _dial(a, b) is not None
        await until(lambda: len(got) >= 3, what="what overtook it")
        assert got[:3] == [(payload, True) for payload in said[:3]]


class TestAnExchangeThatFails:
    async def test_another_node_at_the_address(self, air):
        a, b = await _pair(air)
        c = air.node(C)
        await air.start(c)
        enrol(b, c)
        assert await a._open_dial(b.id, b.id.raw.hex(), c.air_uri, 5, False) is None
        assert "another node answers at this address" in _refusals(a)
        assert not linked(a, c) and not linked(c, a)
        # And it was not told whom we wanted, nor who we are.
        assert a.id.raw not in b"".join(d for _s, d in air.passed)

    async def test_a_node_of_another_network_is_left_before_we_say_who_we_are(self, air):
        a, b = air.node(A), air.node(B)
        await air.start()
        enrol(a)
        enrol(b)
        assert await _dial(a, b, 5) is None
        assert "not a member" in _refusals(a)
        assert [_step(d) for _s, d in air.passed if _step(d)] == [x.S_INIT, x.S_RESP]

    async def test_a_stranger_is_refused_and_shown_to_the_operator(self, air):
        a, b = air.node(A), air.node(B)
        await air.start()
        enrol(b)
        a._registry.adopt_first(b._registry.authority)      # says so, proves nothing
        # A machine of version 1 that nobody ticked, and whose certificate ran out.
        a._cert_add(b._cert_store.get_chain_to_root(b.id)[0])
        a._trust_root(b.id)
        a._cert_add(b._identity.issue_cert(a.id, a._identity.dsa_public_key))
        assert await _dial(a, b, 5) is None
        assert not linked(a, b) and not linked(b, a)
        assert "recognise" in _refusals(a)
        [row] = b.network_status()["unrecognised"]
        assert (row["key"], row["address"]) == (a._registry.own.hex(), A)
        await b.accept_member(row["key"])
        assert b.network_status()["unrecognised"] == []
        await _member_again(a, b)
        assert await _dial(a, b) is not None

    async def test_a_node_with_no_network_does_not_say_who_it_is(self, air):
        a, b = air.node(A), air.node(B)
        await air.start()
        enrol(b)
        assert await _dial(a, b, 5) is None
        assert "not a member" in _refusals(a)
        assert not any(_step(d) == x.S_FIN for _s, d in air.passed)

    async def test_a_banned_node_is_told_so_and_gets_nothing_more(self, air):
        a, b = await _pair(air)
        b._registry.sign_ban(b._identity, a._registry.own, int(time.time()))
        assert await _dial(a, b, 5) is None
        assert "banned" in _refusals(a) and "banned" in _refusals(b)
        assert not linked(b, a)

    @pytest.mark.parametrize("silent", [x.S_RESP, x.S_FIN])
    async def test_an_exchange_nobody_finishes_ends(self, air, monkeypatch, silent):
        monkeypatch.setattr("src.mesh.sealing.V2_EXCHANGE_SECONDS", 0.5)
        a, b = await _pair(air)
        air.tap = lambda link, data: [] if _step(data) == silent else [data]
        assert await _dial(a, b, 4) is None
        late = a if silent == x.S_RESP else b
        await until(lambda: "not finished in time" in _refusals(late),
                    what="the reason, where it was missed")
        await until(lambda: not b._peers and not a._peers, what="the end of the link")

    async def test_the_default_leaves_a_slow_link_its_time(self):
        assert V2_EXCHANGE_SECONDS >= 10

    async def test_a_lost_answer_is_not_a_link_for_the_client(self, air, monkeypatch):
        """The server believes the link is up from FIN on; the client may not."""
        monkeypatch.setattr("src.mesh.sealing.V2_EXCHANGE_SECONDS", 0.5)
        a, b = await _pair(air)
        air.tap = lambda link, data: (
            [] if link.side == "server" and data[:1] == b"\x02" else [data])
        assert await _dial(a, b, 4) is None
        assert not linked(a, b)
        await until(lambda: not linked(b, a), what="the server's end closing")

    @pytest.mark.parametrize("step", [x.S_INIT, x.S_RESP, x.S_FIN])
    async def test_a_changed_step_ends_it_on_a_stream(self, air, step):
        a, b = await _pair(air)
        air.tap = lambda link, data: (
            [TestAHostileWire._flip(data)] if _step(data) == step else [data])
        assert await _dial(a, b, 5) is None
        assert not linked(a, b) and not linked(b, a)
        await until(lambda: not a._peers and not b._peers, what="the end of the link")

    @pytest.mark.parametrize("step", [x.S_RESP, x.S_FIN])
    async def test_a_forged_step_elsewhere_does_not_end_it(self, loose, step):
        a, b = await _pair(loose)

        def tap(link, data):
            if _step(data) != step:
                return [data]
            fake = Packet.create(LINK2, bytes(20), bytes(20),
                                 TestAHostileWire._flip(read_frame(data).payload), ttl=1)
            return [fake.pack(), data]
        loose.tap = tap
        assert await _dial(a, b) is not None

    async def test_a_refusal_in_the_clear_proves_nothing_elsewhere(self, loose):
        """Anybody could have written it: it is not the end of the attempt."""
        a, b = await _pair(loose)

        def tap(link, data):
            if _step(data) == x.S_RESP:
                fake = Packet.create(LINK2, bytes(20), bytes(20),
                                     x.encode_refuse(x.R_BANNED), ttl=1)
                return [fake.pack(), data]
            return [data]
        loose.tap = tap
        assert await _dial(a, b) is not None

    async def test_a_source_that_keeps_asking_is_refused(self, air):
        a, b = await _pair(air)
        stranger = air.node(C)
        await air.start(stranger)
        enrol(b, stranger)
        for _ in range(V2_INIT_PER_SOURCE):
            peer = await _dial(stranger, b)
            await stranger._safe_stop_peer(peer, "again")
            await until(lambda: not linked(b, stranger), what="its end")
        assert await _dial(stranger, b, 3) is None
        assert "too many exchanges" in _refusals(b)
        assert await _dial(a, b) is not None, "somebody else paid for it"

    async def test_a_fault_of_ours_is_said_and_ends_the_link(self, air, monkeypatch):
        """An exception nobody expected used to be swallowed by the reader: the
        link stayed, silent, until a deadline."""
        a, b = await _pair(air)
        noted = []
        monkeypatch.setattr(a, "_note_fault", lambda where, exc: noted.append(exc))

        async def broken(*_a):
            raise ZeroDivisionError("a bug of ours")
        monkeypatch.setattr(a, "_on_resp", broken)
        started = time.monotonic()
        assert await _dial(a, b, 8) is None
        assert time.monotonic() - started < 4, "waited for the deadline"
        assert any(isinstance(exc, ZeroDivisionError) for exc in noted)


class TestTwoLinksToOneNode:
    async def test_a_dial_each_way_leaves_one_usable_link(self, air):
        a, b = await _pair(air)
        await asyncio.gather(
            a._open_dial(b.id, b.id.raw.hex(), b.air_uri, 10, False),
            b._open_dial(a.id, a.id.raw.hex(), a.air_uri, 10, False))
        await until(lambda: linked(a, b) and linked(b, a), what="a link")
        await until(lambda: sum(p.authenticated_id == b.id for p in a._peers) == 1
                    and sum(p.authenticated_id == a.id for p in b._peers) == 1,
                    what="the spare one going")
        await talking(a, b)
        await b.send_data(a.id, b"still here")
        assert bytes((await asyncio.wait_for(a.receive_data(), 10))[1]) == b"still here"


class TestBesideVersion1:
    async def _mixed(self, air):
        """``old`` is a build from before v2; ``new`` still accepts it."""
        old, new = as_v1(air.node(A)), air.node(B)
        await air.start()
        trust_v1(old, new)
        return old, new

    async def test_a_v1_node_and_a_v2_one_still_link(self, air):
        old, new = await self._mixed(air)
        assert await _dial(old, new) is not None
        [peer] = [p for p in new._peers if p.authenticated_id == old.id]
        assert peer.sealed is None and peer.session is not None

    async def test_and_the_other_way_round(self, air):
        old, new = await self._mixed(air)
        peer = await _dial(new, old)
        assert peer is not None and peer.sealed is None

    async def test_a_network_without_v1_refuses_it(self, air):
        old, new = await self._mixed(air)
        enrol(new)
        assert new._registry.legacy_allowed is False
        assert await _dial(old, new, 3) is None
        assert not linked(new, old)

    async def test_closing_v1_drops_the_links_it_had(self, air):
        old, new = await self._mixed(air)
        now = int(time.time())
        new._registry.sign_authority(new._identity, now, network_name="n",
                                     legacy_allowed=True)
        assert await _dial(old, new) is not None
        helper = air.node(C)                        # the closing asks for a second
        await air.start(helper)
        enrol(new, helper)
        await connect(new, helper, helper.air_uri)
        await new.change_authority(designate=[helper._registry.own.hex()])
        assert linked(new, old)
        missing = [kh for kh in new.network_status()["not_ready"]]
        await new.change_authority(legacy_allowed=False, given_up=[*missing, old.id.raw.hex()])
        await until(lambda: not linked(new, old), what="the v1 link ending")

    async def test_an_attacker_who_hides_the_marker_gets_no_v1(self, air):
        """Both speak v2. Changing the challenge so that it looks like a v1 one
        must not bring v1 back: the network refuses it."""
        a, b = await _pair(air)

        def tap(link, data):
            if data[:1] != b"\x02" and read_frame(data).type == CHALLENGE:
                return [Packet.create(CHALLENGE, b.id.raw, b"\xff" * 20,
                                      bytes(32)).pack()]
            return [data]
        air.tap = tap
        assert await _dial(a, b, 3) is None
        assert not linked(a, b) and not linked(b, a)
