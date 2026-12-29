"""
What a wrong code costs, and whom.

The lockout used to be one counter for the whole node: three wrong codes from
anybody shut every invitation for a minute, a right code presented meanwhile was
counted as another failure, and the counter never came back down. One packet a
minute kept a network closed.
"""
import asyncio

import pytest

from src import invite
from src.invite import InviteManager, compute_response
from src.mesh.constants import (
    _INVITE_CODES_MAX, _INVITE_LINK_FAILURES, _INVITE_SLOW_AFTER,
    _INVITE_SOURCE_FAILURES, _INVITE_SOURCE_WINDOW, _INVITE_SOURCES_MAX,
)
from src.mesh.peers import RelayedTransport
from src.node import INVITE, INVITE_ACK, _ACK_ACCEPTED, _ACK_REJECTED
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import FakeTransport, make_node


class _From(FakeTransport):
    """A link whose far end is at an address."""

    def __init__(self, ip: str | None) -> None:
        super().__init__()
        self.ip = ip

    def remote_ip(self):
        return self.ip


async def _present(node, ip: str | None, code: str, who: bytes | None = None):
    """Open a link from ``ip``, present ``code``, return the answer's bytes."""
    link = _From(ip)
    peer = await node._inject_peer(link)
    peer.pending_challenge = node._invite.generate_challenge()
    await node._handle_invite(peer, Packet.create(
        INVITE, who or NodeID.generate().raw, node.id.raw,
        compute_response(code, peer.pending_challenge)))
    answers = [p.payload for p in link.sent if p.type == INVITE_ACK]
    return answers[-1] if answers else b""


class TestNobodyCanShutTheDoorOnSomebodyElse:
    async def test_wrong_codes_from_one_address_cost_another_nothing(self):
        node, _ = await make_node()
        code = node.generate_invite()
        for _ in range(_INVITE_SOURCE_FAILURES * 3):
            await _present(node, "203.0.113.9", "wrong-code")
        assert (await _present(node, "198.51.100.4", code))[0] == _ACK_ACCEPTED
        await node.stop()

    async def test_many_addresses_together_slow_an_answer_and_never_change_it(
            self, monkeypatch):
        monkeypatch.setattr(invite, "_INVITE_SLOW_DELAY", 0.01)
        node, _ = await make_node()
        code = node.generate_invite()
        for index in range(_INVITE_SLOW_AFTER + 5):
            node._invite.record_failure(b"source-%d" % index)
        assert node._invite.work_delay() > 0
        assert (await _present(node, "198.51.100.4", code))[0] == _ACK_ACCEPTED
        await node.stop()

    async def test_the_answer_waits_and_a_link_gone_meanwhile_gets_none(
            self, monkeypatch):
        node, _ = await make_node()
        node._invite.work_delay = lambda: 0.01
        waited = []

        async def sleep(delay):
            waited.append(delay)
            node._peers.clear()
        monkeypatch.setattr("src.node.asyncio.sleep", sleep)
        link = _From("198.51.100.4")
        peer = node._new_peer(link, is_client_side=False)
        node._peers.append(peer)
        peer.pending_challenge = b"c" * 32
        await node._handle_invite(peer, Packet.create(
            INVITE, b"\x01" * 20, node.id.raw,
            compute_response(node.generate_invite(), peer.pending_challenge)))
        assert waited == [0.01]
        assert not link.sent and not peer.invite_accepted

    async def test_reconnecting_does_not_buy_a_fresh_budget(self):
        node, _ = await make_node()
        code = node.generate_invite()
        for _ in range(_INVITE_SOURCE_FAILURES):
            answer = await _present(node, "203.0.113.9", "wrong-code")
            assert answer == bytes([_ACK_REJECTED, invite.WHY_UNKNOWN])
        # Told which of the two it is, so an honest person behind the same
        # address waits instead of hunting for a new code.
        assert await _present(node, "203.0.113.9", code) == bytes(
            [_ACK_REJECTED, invite.WHY_BUSY])
        await node.stop()

    async def test_insisting_with_a_good_code_does_not_extend_the_wait(
            self, monkeypatch):
        node, _ = await make_node()
        code = node.generate_invite()
        for _ in range(_INVITE_SOURCE_FAILURES):
            await _present(node, "203.0.113.9", "wrong-code")
        start = invite.time()
        for step in range(5):
            monkeypatch.setattr(invite, "time", lambda s=step: start + s * 10)
            assert (await _present(node, "203.0.113.9", code))[0] == _ACK_REJECTED
        monkeypatch.setattr(invite, "time",
                            lambda: start + _INVITE_SOURCE_WINDOW + 1)
        assert (await _present(node, "203.0.113.9", code))[0] == _ACK_ACCEPTED
        # …and the count started over: one more mistake is one mistake.
        await _present(node, "203.0.113.9", "wrong-code")
        assert (await _present(node, "203.0.113.9", code))[0] == _ACK_ACCEPTED
        await node.stop()

    def test_a_mistake_now_and_then_never_adds_up(self, monkeypatch):
        """The window runs from the first mistake; one that ran from the last
        would lock out whoever mistypes a code every few minutes."""
        codes, start = InviteManager(), 1000.0
        for step in range(_INVITE_SOURCE_FAILURES * 3):
            monkeypatch.setattr(
                invite, "time",
                lambda s=step: start + s * (_INVITE_SOURCE_WINDOW - 1))
            codes.record_failure(b"somebody")
            assert not codes.is_locked_out(b"somebody")

    async def test_one_link_goes_quiet_after_three_and_comes_back(self, monkeypatch):
        node, link = await make_node()
        code = node.generate_invite()
        peer = node._peers[0]
        peer.pending_challenge = b"c" * 32

        async def say(what):
            before = len(link.sent)
            await node._handle_invite(peer, Packet.create(
                INVITE, b"\x05" * 20, node.id.raw,
                compute_response(what, peer.pending_challenge)))
            return [p.payload for p in link.sent[before:]]

        for _ in range(_INVITE_LINK_FAILURES):
            assert await say("wrong-code")
        assert await say(code) == []
        peer._invite_lockout_ts -= _INVITE_SOURCE_WINDOW + 1
        assert await say("wrong-code")          # one mistake, not a lockout
        assert (await say(code))[0][0] == _ACK_ACCEPTED
        await node.stop()


class TestWhoIsCounted:
    async def test_a_relayed_join_is_counted_against_the_node_that_carries_it(self):
        node, _ = await make_node()
        relay_a, relay_b = [await node._inject_peer(_From(None)) for _ in "ab"]
        relay_a.authenticated_id = NodeID(b"\x0a" * 20)
        relay_b.authenticated_id = NodeID(b"\x0b" * 20)

        def through(relay, seeker):
            return node._new_peer(RelayedTransport(node, NodeID(seeker), relay),
                                  is_client_side=False)

        first = node._invite_source(through(relay_a, b"\x01" * 20))
        assert first == node._invite_source(through(relay_a, b"\x02" * 20))
        assert first != node._invite_source(through(relay_b, b"\x01" * 20))
        await node.stop()

    async def test_a_medium_without_addresses_is_counted_per_link(self):
        node, _ = await make_node()
        one, two = [await node._inject_peer(_From(None)) for _ in "ab"]
        assert node._invite_source(one) != node._invite_source(two)
        await node.stop()

    def test_an_ipv6_customer_is_one_source(self):
        assert (invite.source_key("2001:db8:1:2::1")
                == invite.source_key("2001:db8:1:2:ffff::9"))
        assert (invite.source_key("2001:db8:1:2::1")
                != invite.source_key("2001:db8:1:3::1"))
        assert (invite.source_key("::ffff:192.0.2.1")
                == invite.source_key("192.0.2.1"))
        for junk in (None, "", "somewhere", "192.0.2.1:9000"):
            assert invite.source_key(junk) is None


class TestBounds:
    def test_the_table_of_sources_is_bounded(self):
        manager = InviteManager()
        for index in range(_INVITE_SOURCES_MAX + 50):
            manager.record_failure(b"%d" % index)
        assert len(manager._failures) <= _INVITE_SOURCES_MAX

    def test_codes_are_refused_past_the_cap_rather_than_evicted(self):
        manager = InviteManager()
        first = manager.generate_code()
        for _ in range(_INVITE_CODES_MAX - 1):
            manager.generate_code()
        with pytest.raises(ValueError):
            manager.generate_code()
        with pytest.raises(ValueError):
            manager.generate_seeded_code()
        assert first in manager.live_codes()

    def test_a_refusal_reads_from_any_bytes(self):
        assert invite.refusal_text(b"\x01") == invite.REFUSED_UNSAID   # an old node
        assert invite.refusal_text(b"\x01\xff") == invite.REFUSED_UNSAID
        assert "wait" in invite.refusal_text(bytes([1, invite.WHY_BUSY]))
        assert invite.refusal_text(b"") == invite.REFUSED_UNSAID


class TestTheDelayForEverybody:
    def test_it_starts_at_the_threshold_and_ends_with_the_window(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(invite, "time", lambda: now[0])
        pool = invite.InviteManager()
        for index in range(_INVITE_SLOW_AFTER):
            assert pool.work_delay() == 0
            pool.record_failure(b"%d" % index)
        assert pool.work_delay() > 0
        now[0] += invite._INVITE_SOURCE_WINDOW
        assert pool.work_delay() == 0

    def test_nobody_holds_a_code_that_is_gone(self):
        assert not invite.InviteManager().held_by_another("gone", b"x" * 20)
