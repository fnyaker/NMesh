"""
What a new link is told (`src/mesh/catchup.py`): what the other end lacks, and
nothing it said it had.
"""
import asyncio

import pytest

from src import features
from src.mesh import catchup
from src.mesh.constants import _HAVE_NAMES
from src.mesh.messages import CATALOG_ANNOUNCE, CERT_REVOKE, HAVE, PSEUDO_ANNOUNCE
from src.node import MeshNode
from src.node_id import NodeID
from src.packet import Packet
from tests.air import Air
from tests.conftest import FakeTransport, make_manager
from tests.network_kit import connect, enrol, until


def test_what_is_said_is_what_is_read():
    raw = catchup.encode_have([(0x18, [b"a", b"b"]), (0x24, [])])
    assert raw == (b"\x18\0\2" + catchup.name_of(b"a") + catchup.name_of(b"b")
                   + b"\x24\0\0")
    assert catchup.parse_have(raw) == {
        0x18: {catchup.name_of(b"a"), catchup.name_of(b"b")}, 0x24: frozenset()}
    assert catchup.parse_have(b"") == {}
    for bad in (raw[:-1], raw + b"\0", raw[:10], raw + raw[:19], b"\x18\xff\xff"):
        assert catchup.parse_have(bad) is None


def test_a_list_is_cut_and_a_longer_one_refused():
    many = [b"%d" % n for n in range(_HAVE_NAMES + 1)]
    assert len(catchup.parse_have(catchup.encode_have([(1, many)]))[1]) == _HAVE_NAMES
    names = b"".join(map(catchup.name_of, many))
    assert catchup.parse_have(catchup._HEAD.pack(1, len(many)) + names) is None


def _known(node, *names):
    node._pseudo_book.recent = lambda limit: [n.encode() for n in names]
    node._catalog.releases = lambda: [b"app"]


def _neighbour(node, speaks=features.SPOKEN):
    peer = node._new_peer(FakeTransport(), is_client_side=False)
    peer.authenticated_id, peer.session = NodeID(b"\x07" * 20), object()
    peer.features = speaks
    peer.agreed = None if speaks is None else features.agree(speaks)
    node._peers.append(peer)
    return peer


async def _settled(node):
    for _ in range(20):
        await asyncio.sleep(0)


def _said(peer, kind=None):
    return [p.payload for p in peer.transport.sent if kind in (None, p.type)]


async def test_only_what_it_lacks_is_sent_and_once():
    node = MeshNode(make_manager())
    node._running = True
    _known(node, "ann", "bob")
    peer = _neighbour(node)
    node._catch_up(peer)
    await _settled(node)
    assert [p.type for p in peer.transport.sent] == [HAVE]
    assert catchup.parse_have(_said(peer)[0])[PSEUDO_ANNOUNCE] == {
        catchup.name_of(b"ann"), catchup.name_of(b"bob")}
    theirs = Packet.create(HAVE, peer.authenticated_id.raw, b"\xff" * 20,
                           catchup.encode_have([(PSEUDO_ANNOUNCE, [b"ann"])]))
    for _ in range(3):
        await node._handle_packet(peer, theirs)
        await _settled(node)
    assert _said(peer, PSEUDO_ANNOUNCE) == [b"bob"]
    assert _said(peer, CATALOG_ANNOUNCE) == [b"app"]


@pytest.mark.parametrize("speaks", [None, features.SPOKEN - {features.HAVE}])
async def test_one_that_does_not_know_have_is_sent_everything(speaks):
    node = MeshNode(make_manager())
    node._running = True
    _known(node, "ann", "bob")
    peer = _neighbour(node, speaks)
    node._catch_up(peer)
    await _settled(node)
    assert _said(peer, HAVE) == []
    assert _said(peer, PSEUDO_ANNOUNCE) == [b"ann", b"bob"]


async def test_a_plane_it_does_not_speak_stays_unsaid():
    node = MeshNode(make_manager())
    _known(node, "ann")
    peer = _neighbour(node, features.SPOKEN - {features.PSEUDO})
    await node._send_missing(peer, {})
    assert _said(peer, PSEUDO_ANNOUNCE) == [] and _said(peer, CATALOG_ANNOUNCE)


async def test_nonsense_is_charged_and_answered_with_nothing():
    node = MeshNode(make_manager())
    peer = _neighbour(node)
    _known(node, "ann")
    await node._handle_packet(peer, Packet.create(
        HAVE, peer.authenticated_id.raw, b"\xff" * 20, b"\x18\0\5"))
    await _settled(node)
    assert peer._malformed == 1 and _said(peer) == [] and not peer.caught_up


async def test_filing_again_waits_for_twice_the_links():
    node = MeshNode(make_manager())
    filed = []
    for count in range(1, 10):
        _neighbour(node).authenticated_id = NodeID(bytes([count]) * 20)
        node._directory_wake.clear()
        node._links_grew()
        if node._directory_wake.is_set():
            filed.append(count)
            node._directory_filed_with = count
    assert filed == [1, 2, 4, 8]


async def test_two_real_ends_level_up_and_then_say_almost_nothing():
    air = Air()
    try:
        one, two = air.node("93.184.216.1"), air.node("93.184.216.2")
        await air.start()
        enrol(one, two)
        for node, name in ((one, "ann"), (two, "bob")):
            node.set_pseudo(name)
        await connect(two, one, one.air_uri)
        await until(lambda: one.pseudo_of(two.id) == "bob"
                    and two.pseudo_of(one.id) == "ann", what="both names")
        for node in (one, two):
            for peer in list(node._peers):
                node._end_link(peer, "cut by the test")
        sent = []
        original = two._handle_pseudo_announce

        async def counted(peer, packet):
            sent.append(packet)
            await original(peer, packet)

        from src import node as node_module
        table = node_module._HANDLERS
        table[PSEUDO_ANNOUNCE], kept = (
            lambda self, peer, packet: (counted if self is two else kept.__get__(self))(
                peer, packet)), table[PSEUDO_ANNOUNCE]
        try:
            two._directory_filed_with = one._directory_filed_with = 9
            await until(lambda: any(p.caught_up for p in two._peers),
                        what="the link back")
            await asyncio.sleep(0.5)
        finally:
            table[PSEUDO_ANNOUNCE] = kept
        assert sent == []
    finally:
        await air.stop()
