"""
What a node may ask of us, and what is held against one that misbehaves.

Two promises, and each has its half here. An honest node is never turned away:
not for being fast, not for one bad minute, not because an app complained, not
because its Python is newer. One that keeps sending what no correct node sends
is turned away on every link and through every relay, whatever link it comes
back on, and a person can read why and undo it.
"""
import asyncio
import math
import random
from types import SimpleNamespace

import pytest

from src import conduct
from src.app_guard import AppGuard, Limit
from src.conduct import (DRAIN, FROM_APPS, HOLD, LIMIT, MAX_REASON, MAX_WEIGHT,
                         Budget, Conduct)
from src.crypto import CryptoIdentity
from src.data_connector import ConnectorClient, DataConnector, builtin_id
from src.mesh.messages import (
    CAPABILITIES, CERT_REVOKE, DATA, GOV, HANDSHAKE, LINK_RELEASE, PKG_ANNOUNCE,
    PSEUDO_ANNOUNCE, SPEED_PROBE)
from src.node import MeshNode
from src.node_id import NodeID
from src.packet import Packet
from src.proto2.documents import BAN
from src.proto2.wire import lp, u8
from tests.conftest import FakeTransport, make_manager

A, B = NodeID(b"\xaa" * 20), NodeID(b"\xbb" * 20)


class TestTheBudget:
    def test_so_many_per_window_then_again(self):
        budget = Budget(10)
        assert [budget.allow("k", b"a", 2, 10.0, now) for now in (0, 1, 2, 9.9)] == [
            True, True, False, False]
        assert budget.allow("k", b"a", 2, 10.0, 10.0)

    def test_one_node_or_one_kind_does_not_spend_another_s(self):
        budget = Budget(10)
        assert budget.allow("k", b"a", 1, 10.0, 0)
        assert not budget.allow("k", b"a", 1, 10.0, 0)
        assert budget.allow("k", b"b", 1, 10.0, 0)
        assert budget.allow("other", b"a", 1, 10.0, 0)

    def test_it_is_bounded_and_forgets_what_ran_out_first(self):
        budget = Budget(3)
        assert budget.allow("k", b"spent", 1, 100.0, 0)
        budget.allow("k", b"old", 1, 1.0, 0)
        budget.allow("k", b"old2", 1, 1.0, 0)
        assert budget.allow("k", b"new", 1, 100.0, 50)
        assert len(budget) == 2
        assert not budget.allow("k", b"spent", 1, 100.0, 50)
        for n in range(50):
            budget.allow("k", bytes([n]), 1, 100.0, 50)
        assert len(budget) == 3


class TestTheCount:
    def _fill(self, book, node, now, n=LIMIT):
        return [book.note(node, 1.0, "why", now=now) for _ in range(n)]

    def test_the_limit_refuses_once_and_for_a_while(self):
        book = Conduct()
        assert self._fill(book, A, 0) == [False] * (LIMIT - 1) + [True]
        assert book.refused(A, 0) and book.refused(A, HOLD - 1)
        assert not book.refused(B, 0)
        assert book.note(A, 1.0, now=1) is False, "said once"
        assert not book.refused(A, HOLD)
        assert book.rows(HOLD) == [], "and it starts again from nothing"
        assert self._fill(book, A, HOLD + 1)[-1] is True

    def test_what_happens_while_refused_does_not_make_it_longer(self):
        book = Conduct()
        self._fill(book, A, 0)
        self._fill(book, A, HOLD - 1, 100)
        assert not book.refused(A, HOLD)

    def test_a_fault_now_and_then_never_adds_up(self):
        book = Conduct()
        assert not any(book.note(A, 1.0, now=n * DRAIN) for n in range(10 * LIMIT))
        assert book.rows(10 * LIMIT * DRAIN) == []

    def test_apps_alone_never_refuse_and_count_for_half(self):
        book = Conduct()
        assert not any(book.note(A, MAX_WEIGHT, now=0, from_app=True)
                       for _ in range(100))
        assert book.rows(0)[0]["faults"] == FROM_APPS
        assert self._fill(book, A, 0, LIMIT - FROM_APPS)[-1] is True

    @pytest.mark.parametrize("weight", [0, -5, math.nan, math.inf, "x", None])
    def test_a_weight_that_is_none_is_none(self, weight):
        book = Conduct()
        assert book.note(A, weight, now=0) is False and book.rows(0) == []

    def test_one_report_weighs_so_much_and_no_more(self):
        book = Conduct()
        book.note(A, 1e9, now=0)
        assert book.rows(0)[0]["faults"] == MAX_WEIGHT

    def test_a_person_reads_why_and_undoes_it(self):
        book = Conduct()
        self._fill(book, A, 0)
        book.note(B, 1.0, "x" * 500, now=0)
        first, second = book.rows(10)
        assert (first["node"], first["refused"], first["reason"]) == (
            A.raw.hex(), True, "why")
        assert first["seconds_left"] == HOLD - 10
        assert first["faults"] == first["limit"] == LIMIT
        assert second["refused"] is False and len(second["reason"]) == MAX_REASON
        assert book.forgive(A) and not book.refused(A, 10)
        assert not book.forgive(A)

    def test_a_crowd_of_new_identities_does_not_wash_a_refusal_away(self):
        book = Conduct(most=8)
        self._fill(book, A, 0)
        self._fill(book, B, 0, LIMIT - 1)
        for n in range(200):
            book.note(NodeID(n.to_bytes(20, "big")), 1.0, now=1)
        assert book.refused(A, 1)
        assert len(book.rows(1)) == 8
        assert self._fill(book, B, 1, 1)[-1] is True


def _node(**kwargs):
    return MeshNode(transport_manager=make_manager(), **kwargs)


async def _linked(node, who, sealed=True):
    transport = FakeTransport()
    peer = await node._inject_peer(transport)
    peer.authenticated_id, peer.session, peer.sealed = who, object(), sealed
    return peer, transport


def _refuse(node, who, reason=conduct.FALSE_RECORD):
    for _ in range(LIMIT + 1):
        node._hold_against(who, reason)
    assert node._conduct.refused(who)


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0)


class TestTheNode:
    async def test_every_link_of_a_refused_node_is_cut_and_no_other(self):
        node = _node()
        one, _ = await _linked(node, A)
        two, _ = await _linked(node, A)
        honest, _ = await _linked(node, B)
        closed = []
        for peer in node._peers:
            peer.transport.close = lambda link=peer: closed.append(link) or asyncio.sleep(0)
        for _ in range(LIMIT + 1):
            node._charge_abuse(one)
        await _settle()
        assert node._peers == [honest]
        assert len(closed) == 2 and one in closed and two in closed
        assert node.abuse_status()["nodes"][0]["node"] == A.raw.hex()
        await node.stop()

    async def test_what_still_arrives_on_a_cut_link_is_not_read(self):
        node = _node()
        peer, _ = await _linked(node, A)
        for cut in (True, False):
            peer.cut = cut
            await node._handle_packet(peer, Packet.create(
                PSEUDO_ANNOUNCE, A.raw, b"\xff" * 20, b"junk"))
            assert bool(node.abuse_status()["nodes"]) is not cut
        await node.stop()

    async def test_on_a_link_in_the_clear_the_link_alone_answers(self):
        """Version 1: anybody on the path can write a message in its name."""
        node = _node()
        peer, _ = await _linked(node, A, sealed=None)
        for _ in range(LIMIT + 1):
            node._charge_abuse(peer)
        await _settle()
        assert peer.cut and peer not in node._peers
        assert node.abuse_status()["nodes"] == [] and not node._conduct.refused(A)
        await node.stop()

    @pytest.mark.parametrize("kind, body, charged", [
        (PSEUDO_ANNOUNCE, b"\x03" + b"x" * 60, False),
        (PSEUDO_ANNOUNCE, b"\x03" + b"x" * 30000, False),
        (PSEUDO_ANNOUNCE, b"\x02" + b"x" * 60, True),
        (PKG_ANNOUNCE, b"\x03" + b"x" * 60, False),
        (PKG_ANNOUNCE, b"\x02\x09\x00" + bytes(60), False),      # a kind
        (PKG_ANNOUNCE, b"\x02\x01\x80" + bytes(60), False),      # a flag
        (PKG_ANNOUNCE, b"\x02\x01\x00" + b"x" * 60, True),
        (CERT_REVOKE, b"\x02" + b"x" * 60, False),
        (CERT_REVOKE, b"\x01" + b"x" * 60, True),
        (GOV, b"\x07" + b"x" * 60, False),                      # an operation
        (GOV, b"\x02\x63" + b"x" * 60, False),                  # a kind
        (GOV, u8(2) + u8(BAN) + lp(b"\x02x"), False),                  # a version
        (GOV, u8(2) + u8(BAN) + lp(b"\x01x"), True),
        (SPEED_PROBE, b"x" * 60000, False), (SPEED_PROBE, b"", True),
        (CAPABILITIES, b"x" * 60000, False),
        (LINK_RELEASE, b"and why", False),
    ])
    async def test_what_a_newer_version_says_is_not_held_against_it(
            self, kind, body, charged):
        """A neighbour updated before us verified what we cannot read: charging it
        for each record it hands over refused it within one catching up."""
        node = _node()
        peer, _ = await _linked(node, A)
        await node._handle_packet(peer, Packet.create(kind, A.raw, node.id.raw, body))
        await _settle()
        assert bool(node.abuse_status()["nodes"]) is charged
        await node.stop()

    async def test_a_refusal_that_falls_during_an_exchange_ends_it(self):
        node, who = _node(), CryptoIdentity()
        them = NodeID.from_public_key(who.dsa_public_key)
        peer = await node._inject_peer(FakeTransport())
        _refuse(node, them)
        ended = []
        node._end_exchange = lambda link, why, **_: ended.append((link, why))
        node._sealed_up(peer, SimpleNamespace(who=SimpleNamespace(
            pub=who.dsa_public_key)), "answered its exchange")
        assert ended == [(peer, conduct.REFUSED_HERE)] and peer.authenticated_id is None
        await node.stop()

    async def test_through_a_relay_it_reaches_us_no_more_and_others_still(self):
        node = _node()
        relay, _ = await _linked(node, B)
        _refuse(node, A)
        to_us = Packet.create(DATA, A.raw, node.id.raw, b"x")
        beyond = Packet.create(DATA, A.raw, b"\xcc" * 20, b"x")
        assert node._refuse_routed(relay, to_us) is True
        assert node._refuse_routed(relay, beyond) is False, "for others it is theirs to say"
        assert node._refuse_routed(relay, Packet.create(
            DATA, b"\xcc" * 20, node.id.raw, b"x")) is False
        await node.stop()

    async def test_going_over_a_budget_is_dropped_and_held_against_nobody(self):
        node = _node()
        peer, _ = await _linked(node, A)
        allowed = sum(node._pseudo_allowed(peer) for _ in range(5000))
        assert 0 < allowed < 5000
        assert node.abuse_status()["nodes"] == [] and not peer.cut
        await node.stop()

    async def test_a_fresh_link_does_not_give_a_fresh_budget(self):
        node = _node()
        peer, _ = await _linked(node, A)
        while node._pseudo_allowed(peer):
            pass
        again, _ = await _linked(node, A)
        assert not node._pseudo_allowed(again)
        other, _ = await _linked(node, B)
        assert node._pseudo_allowed(other)
        await node.stop()

    async def test_never_against_ourselves(self):
        node = _node()
        for _ in range(LIMIT * 3):
            node._hold_against(node.id, conduct.MALFORMED)
        assert node.abuse_status()["nodes"] == []
        await node.stop()

    async def test_the_operator_clears_it(self):
        node = _node()
        _refuse(node, A)
        assert node._never_dialled(A)
        assert node.console_forgive(A.raw.hex())
        assert not node._never_dialled(A) and not node._conduct.refused(A)
        assert not node.console_forgive(A.raw.hex())
        assert not node.console_forgive("zz")
        await node.stop()

    async def test_messages_of_the_old_rules_are_ignored_and_cost_nothing(self):
        """0x25 accused a third node and 0x33 asked a relay to stop: a node of
        an earlier version may still say them."""
        node = _node()
        peer, wire = await _linked(node, A)
        for number in (0x25, 0x33) * 100:
            await node._handle_packet(peer, Packet.create(
                number, A.raw, b"\xff" * 20, random.randbytes(60)))
        assert wire.sent == [] and peer._malformed == 0 and peer in node._peers
        assert node.abuse_status()["nodes"] == []
        await node.stop()

    async def test_a_version_1_handshake_from_it_is_refused_with_the_reason(self):
        from src.mesh.codecs import _encode_handshake
        node, who = _node(), CryptoIdentity()
        them = NodeID.from_public_key(who.dsa_public_key)
        _refuse(node, them)
        peer = await node._inject_peer(FakeTransport())
        peer.pending_challenge = b"c" * 32
        node._may_speak_v1 = lambda _who: True
        await node._handle_packet(peer, Packet.create(
            HANDSHAKE, them.raw, b"\xff" * 20,
            _encode_handshake(b"k" * 1184, who.dsa_public_key, [], b"s" * 3309)))
        assert peer.authenticated_id is None
        assert [row["reason"] for row in node.handshake_refusals()] == [
            conduct.REFUSED_HERE]
        await node.stop()


class TestAnAppsReport:
    async def test_it_arrives_is_shown_and_cuts_nobody(self):
        """All the way: the guard an app holds, its connector, the node. It used
        to raise in a task of the app's and reach nobody."""
        node = _node()
        peer, _ = await _linked(node, A)
        connector = DataConnector(node, host="127.0.0.1", port=0, token="t" * 32)
        await connector.start()
        client = ConnectorClient(connector.host, connector.port, "t" * 32,
                                 builtin_id("chat"))
        await client.connect()
        tasks = []
        guard = AppGuard(client, {"offers": Limit(1, 0.001, weight=8)},
                         spawn=lambda coro: tasks.append(asyncio.ensure_future(coro)))
        for n in range(200):
            guard.allow("offers", A, now=float(n))
            guard.allow("offers", A, now=float(n))
        await asyncio.gather(*tasks)
        assert len(tasks) == 200
        for _ in range(100):
            if node.abuse_status()["nodes"]:
                break
            await asyncio.sleep(0.02)
        row, = node.abuse_status()["nodes"]
        assert row["reason"] == conduct.FROM_APP and row["refused"] is False
        assert peer in node._peers and not peer.cut
        await client.close()
        await connector.stop()
        await node.stop()
