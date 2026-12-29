"""
End-to-end sessions of protocol v2 between whole nodes, through a relay.

``test_proto2_sessions.py`` holds the table to the specification. This holds the
node to what it adds: opening one because something waits to be sent, making one
again when an end forgot it, new keys while data flows, and v1 beside it for as
long as a network allows that.
"""
import asyncio
import time

import pytest

import src.mesh.sessions as node_sessions
from src.node import DATA, E2E_HANDSHAKE
from src.node_id import NodeID
from src.packet import Packet
from src.proto2 import documents as docs
from src.proto2 import sessions as table
from src.proto2.sessions import is_session_message
from tests.air import Air, stores
from tests.network_kit import as_v1, connect, enrol, linked, talking, trust_v1, until

A, B, R = "93.184.216.1", "93.184.216.2", "93.184.216.3"


@pytest.fixture
async def air():
    air = Air()
    yield air
    await air.stop()


async def _through(air, old=()):
    """``a`` and ``b``, each linked to the relay ``r`` and not to one another."""
    a, b, r = (air.node(ip) for ip in (A, B, R))
    if "a" in old:
        as_v1(a)
    if "b" in old:
        as_v1(b)
    await air.start()
    if old:
        trust_v1(a, b, r)
    else:
        enrol(r, a, b)
    for node in (a, b):
        await connect(node, r, r.air_uri)
        node._routing.remove(b.id if node is a else a.id)
    for node, other in ((a, b), (b, a)):            # nobody dials the other
        node._known_addresses = lambda _node: []
        assert not linked(node, other)
    return a, b, r


async def _get(node, timeout=10.0):
    sender, data = await asyncio.wait_for(node.receive_data(), timeout)
    return sender, bytes(data)


def _seen(node, monkeypatch, ptype):
    """What ``node`` carries for others."""
    carried = []
    forward = node._forward_packet

    async def look(peer, packet, key):
        if packet.type == ptype:
            carried.append(packet)
        await forward(peer, packet, key)
    monkeypatch.setattr(node, "_forward_packet", look)
    return carried


class TestItOpensByItself:
    async def test_data_waits_for_it_and_the_relay_reads_none(self, air, monkeypatch):
        a, b, r = await _through(air)
        carried = _seen(r, monkeypatch, DATA)
        steps = _seen(r, monkeypatch, E2E_HANDSHAKE)
        await a.send_data(b.id, b"the first words")
        assert await _get(b) == (a.id, b"the first words")
        await b.send_data(a.id, b"and the answer")
        assert await _get(a) == (b.id, b"and the answer")
        assert steps and all(is_session_message(p.payload) for p in steps)
        assert carried
        assert not any(b"words" in p.payload or b"answer" in p.payload for p in carried)
        assert not r._sessions2.has(a.id.raw)

    async def test_what_a_relay_changes_is_not_delivered(self, air, monkeypatch):
        a, b, r = await _through(air)
        await talking(a, b)
        forward = r._forward_packet
        spoilt = []

        async def spoil(peer, packet, key):
            if packet.type == DATA and not spoilt and len(packet.payload) > 60:
                spoilt.append(packet)
                payload = packet.payload[:-1] + bytes([packet.payload[-1] ^ 1])
                packet = Packet(1, DATA, packet.ttl, packet.src_id, packet.dst_id,
                                None, packet.nonce, packet.tag, payload)
                key = packet.replay_key()
            await forward(peer, packet, key)
        monkeypatch.setattr(r, "_forward_packet", spoil)
        await a.send_data(b.id, b"x" * 80)
        await a.send_data(b.id, b"after it")
        assert await _get(b) == (a.id, b"after it")
        assert spoilt

    async def test_what_a_relay_repeats_is_delivered_once(self, air, monkeypatch):
        a, b, r = await _through(air)
        await talking(a, b)
        forward = r._forward_packet

        async def twice(peer, packet, key):
            await forward(peer, packet, key)
            if packet.type == DATA:                 # past the dedup of anybody
                again = Packet(1, DATA, 32, packet.src_id, packet.dst_id, None,
                               packet.nonce, packet.tag, packet.payload)
                await forward(peer, again, again.replay_key())
        monkeypatch.setattr(r, "_forward_packet", twice)
        monkeypatch.setattr(b, "_is_seen", lambda key: False)
        await a.send_data(b.id, b"once")
        await a.send_data(b.id, b"twice")
        assert [(await _get(b))[1], (await _get(b))[1]] == [b"once", b"twice"]
        with pytest.raises(TimeoutError):
            await _get(b, 0.3)

    async def test_the_two_opening_at_once_can_both_speak(self, air):
        a, b, r = await _through(air)
        await asyncio.gather(a.send_data(b.id, b"from a"), b.send_data(a.id, b"from b"))
        assert await _get(b) == (a.id, b"from a")
        assert await _get(a) == (b.id, b"from b")

    async def test_somebody_outside_the_network_gets_none(self, air):
        a, b, r = await _through(air)
        stranger = air.node("93.184.216.4")
        await air.start(stranger)
        enrol(stranger)
        stranger._registry.sign_authority(stranger._identity, int(time.time()))
        for out in stranger._sessions2.connect(b.id.raw, time.monotonic()):
            await b._handle_session_message(
                b._peers[0], stranger._session_packet(out))
        await asyncio.sleep(0.1)
        assert not b._sessions2.has(stranger.id.raw)


class TestAnEndThatForgot:
    async def test_a_restart_is_repaired_by_what_the_other_sends(
            self, air, tmp_path, monkeypatch):
        """Keys are never on disk: the restarted node cannot read what comes, and
        makes a new session with whoever sent it. Nor can it read what a relay
        kept from before, though the table that would know it is gone too."""
        a, r = air.node(A), air.node(R)
        b = air.node(B, **stores(tmp_path, "b"))
        await air.start()
        enrol(r, a, b)
        await b._keep_network()
        await connect(a, r, r.air_uri)
        await connect(b, r, r.air_uri)
        for node in (a, b):
            node._known_addresses = lambda _node: []
        await talking(a, b)
        kept = _seen(r, monkeypatch, DATA)
        await a.send_data(b.id, b"said before")
        assert await _get(b) == (a.id, b"said before")
        assert kept
        await until(lambda: a.id.raw in b._sessions2.known(), what="its name kept")
        await b.stop()
        air.nodes.remove(b)

        again = air.node(B, **stores(tmp_path, "b"))
        assert again.id == b.id
        assert not again._sessions2.has(a.id.raw), "a key came back from the disk"
        assert a.id.raw in again._sessions2.known()
        await air.start(again)
        await connect(again, r, r.air_uri)
        again._known_addresses = lambda _node: []
        assert a._sessions2.has(again.id.raw)       # it does not know yet
        await a.send_data(again.id, b"lost with the old keys")
        await until(lambda: again._sessions2.has(a.id.raw), what="the repair")
        [towards] = [p for p in r._peers if p.authenticated_id == again.id
                     and p.session is not None]
        for old in list(kept):
            await towards.send(Packet(1, DATA, 32, old.src_id, old.dst_id, None,
                                      old.nonce, old.tag, old.payload))
        await a.send_data(again.id, b"on the new ones")
        got = [(await _get(again))[1]]
        while got[-1] != b"on the new ones":
            got.append((await _get(again))[1])
        assert b"said before" not in got
        await again.send_data(a.id, b"heard")
        assert await _get(a) == (again.id, b"heard")

    async def test_a_repair_is_not_a_way_to_make_us_knock_on_doors(self, air):
        """Data under a claimed name asks for one exchange with it, then none for
        a while, and never with somebody who is no member."""
        a, b, r = await _through(air)
        peer = b._peers[0]
        asked = []
        b._send_outs = lambda outs, **_kw: _note(asked, outs)

        async def _note(into, outs):
            into.extend(outs)
        for _ in range(20):
            await b._repair_session(peer, a.id)
        assert [out.dst for out in asked] == [a.id.raw]
        for n in range(20):
            await b._repair_session(peer, NodeID(bytes([n + 1]) * 20))
        assert len(asked) == 1


class TestKeysChange:
    async def test_while_data_flows_nothing_is_lost(self, air, monkeypatch):
        """A new exchange replaces the keys after so many packets. What was
        under way on the old ones still arrives."""
        monkeypatch.setattr(table, "V2_REKEY_FRAMES", 40)
        a, b, r = await _through(air)
        await talking(a, b)
        first = a._sessions2._sessions[b.id.raw][-1]
        sent = []
        for n in range(60):
            sent.append(b"%d" % n)
            await a.send_data(b.id, sent[-1])
            await asyncio.sleep(0.04)
        got = [(await _get(b))[1] for _ in sent]
        assert sorted(got, key=int) == sent
        assert a._sessions2._sessions[b.id.raw][-1] is not first, "the keys stayed"

    async def test_a_session_that_answers_nothing_is_let_go(self, air, monkeypatch):
        a, b, r = await _through(air)
        await talking(a, b)
        monkeypatch.setattr(a._sessions2, "_wait", 0.6)     # its echoes follow it

        async def gone(*_a):
            return None
        monkeypatch.setattr(r, "_forward_packet", gone)
        await a.send_data(b.id, b"to nobody")
        await until(lambda: not a._sessions2.has(b.id.raw), 15, "the end of it")


class TestBesideVersion1:
    async def test_a_node_that_answers_in_v1_only_gets_v1(self, air, monkeypatch):
        """Nobody can tell a node that has no v2 from one that is slow: v2 is
        asked first, alone, and v1 after a while."""
        monkeypatch.setattr(node_sessions, "_V1_AFTER", 1.0)
        a, b, r = await _through(air, old=("b",))
        steps = _seen(r, monkeypatch, E2E_HANDSHAKE)
        started = time.monotonic()
        await a.send_data(b.id, b"in the old way")
        assert await _get(b, 20) == (a.id, b"in the old way")
        assert time.monotonic() - started >= 0.9
        assert is_session_message(steps[0].payload)
        assert not is_session_message(steps[-1].payload)
        assert b.id in a._e2e_sessions and not a._sessions2.has(b.id.raw)
        await b.send_data(a.id, b"and back")
        assert await _get(a) == (b.id, b"and back")

    async def test_the_wait_is_the_one_the_design_names(self):
        assert node_sessions._V1_AFTER == 5.0

    async def test_a_v1_node_can_open_one_towards_us(self, air):
        a, b, r = await _through(air, old=("a",))
        await a.send_data(b.id, b"hello from before")
        assert await _get(b, 20) == (a.id, b"hello from before")

    async def test_a_node_committed_to_v2_is_never_spoken_to_in_v1(self, air):
        """§9.3: somebody who holds its v1 certificate, and blocks v2, would
        otherwise get everybody to speak to it in v1."""
        a, b, r = air.node(A), air.node(B), air.node(R)
        await air.start()
        trust_v1(a, b, r)
        now = int(time.time())
        r._registry.sign_authority(r._identity, now, network_name="n",
                                   legacy_allowed=True)
        enrol(r, a, b)
        assert a._may_speak_v1(b.id)
        committed = b._registry.sign_commit(b._identity, now, on=True)
        a._registry.absorb(docs.COMMIT, committed.raw, now)
        assert not a._may_speak_v1(b.id)
        assert a._may_speak_v1(r.id)

    async def test_closing_v1_ends_its_sessions(self, air, monkeypatch):
        monkeypatch.setattr(node_sessions, "_V1_AFTER", 0.5)
        a, b, r = await _through(air, old=("b",))
        await a.send_data(b.id, b"x")
        await _get(b, 20)
        assert b.id in a._e2e_sessions
        a._registry.sign_authority(a._identity, int(time.time()), network_name="n",
                                   legacy_allowed=False)
        a._judge_again_soon()
        await until(lambda: b.id not in a._e2e_sessions, what="its end")


class TestABanEndsThem:
    async def test_with_a_node_we_have_no_link_to(self, air):
        a, b, r = await _through(air)
        await talking(a, b)
        await r.ban_member(b.id.raw.hex())
        await until(lambda: not a._sessions2.has(b.id.raw), what="the ban")
        await b._send_outs(b._sessions2.connect(a.id.raw, time.monotonic()))
        await asyncio.sleep(0.2)
        assert not a._sessions2.has(b.id.raw)
