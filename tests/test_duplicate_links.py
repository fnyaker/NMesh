"""
One node, one link per medium.

Two nodes that dial each other at the same moment used to end up with two links
each — same pair, same transport, both authenticated, both kept, because nothing
ever looked. The console showed one node twice on one port and half the traffic
went down a link the other end was not using.

What is proved here is the rule that settles it without an exchange: the
canonical link is the one dialled by the **larger** node id, so both ends reach
the same answer from the same two numbers, and neither drops the link the other
kept.
"""
import asyncio
import time

import pytest

from src.node import MeshNode, _Peer, _CROSSED_DIALS
from src.node_id import NodeID
from tests.conftest import FakeTransport, make_manager


def _node() -> MeshNode:
    return MeshNode(transport_manager=make_manager())


def _link(node: MeshNode, target: NodeID, *, outbound: bool,
          uri: str = "fake://a:1", at: float | None = None) -> _Peer:
    """An authenticated link to ``target``, as the handshake would leave it."""
    peer = _Peer(FakeTransport(), is_client_side=outbound)
    peer.authenticated_id = target
    peer.session = object()
    peer.remote_addr = uri
    if at is not None:
        peer.connected_at = at
    node._peers.append(peer)
    return peer


def _bigger_than(node: MeshNode) -> NodeID:
    return NodeID(b"\xff" * 20) if node.id.raw < b"\xff" * 20 else NodeID(b"\x00" * 20)


def _smaller_than(node: MeshNode) -> NodeID:
    return NodeID(b"\x00" * 20) if node.id.raw > b"\x00" * 20 else NodeID(b"\xff" * 20)


class TestWhichLinkSurvives:
    def test_one_link_is_never_redundant(self):
        node = _node()
        peer = _link(node, _bigger_than(node), outbound=True)
        assert node._redundant_links(peer) == []

    def test_the_larger_id_dials(self):
        """We are the smaller one, so the link *they* dialled is the keeper —
        which on this side is the inbound one."""
        node = _node()
        target = _bigger_than(node)
        mine = _link(node, target, outbound=True)
        theirs = _link(node, target, outbound=False, uri="fake://b:2")
        assert node._redundant_links(theirs) == [mine]

    def test_the_smaller_id_answers(self):
        node = _node()
        target = _smaller_than(node)
        mine = _link(node, target, outbound=True)
        theirs = _link(node, target, outbound=False, uri="fake://b:2")
        assert node._redundant_links(mine) == [theirs]

    def test_both_ends_agree(self):
        """The whole point. One pair, two physical links, each seen from both
        sides — and the two nodes must name the same survivor, or the pair ends
        up with none."""
        left, right = _node(), _node()
        # "L" is the link left dialled, "R" the one right dialled. Each is
        # outbound on the side that opened it and inbound on the other.
        left_L = _link(left, right.id, outbound=True, uri="L")
        _link(left, right.id, outbound=False, uri="R")
        right_L = _link(right, left.id, outbound=False, uri="L")
        _link(right, left.id, outbound=True, uri="R")
        dropped_left = _uris(left._redundant_links(left_L))
        dropped_right = _uris(right._redundant_links(right_L))
        assert dropped_left == dropped_right
        assert len(dropped_left) == 1
        # And the survivor is the one the larger id dialled.
        assert dropped_left == ["R" if left.id.raw > right.id.raw else "L"]

    def test_two_links_the_same_way_round_keep_the_older_one(self):
        """We dialled twice. Nothing distinguishes them by direction, so the
        one that was up first wins — an order the far end sees too.

        Seconds apart, because that is what a double dial is: the two attempts
        cross, they do not sit an hour apart."""
        node = _node()
        now = time.monotonic()
        target = _smaller_than(node)          # we are the dialler, both outbound
        _link(node, target, outbound=True, uri="fake://a:1", at=now - 2.0)
        newer = _link(node, target, outbound=True, uri="fake://b:2", at=now)
        assert node._redundant_links(newer) == [newer]

    def test_a_link_the_far_end_no_longer_has_never_wins(self):
        """The bug that stopped the mesh connecting.

        A node restarts and dials us. We still hold the link we had to it — it
        is authenticated, so the rule fired, and the rule keeps the link *we*
        dialled. That link is a ghost: the far end restarted, it has no such
        link, and it is dialling precisely because it has none. Keeping it
        answered a live link by closing it, and left the pair with nothing."""
        node = _node()
        now = time.monotonic()
        target = _smaller_than(node)          # we are the larger id, so we dial
        ghost = _link(node, target, outbound=True, uri="fake://gone:1",
                      at=now - 3600.0)
        fresh = _link(node, target, outbound=False, uri="fake://back:1", at=now)
        assert node._redundant_links(fresh) == [ghost]

    def test_the_rule_still_decides_a_dial_that_crossed(self):
        """The window only rescues a proven link from a ghost. Two links that
        really did cross are still settled by the two identities, or each end
        drops the other's and the pair is left with none."""
        node = _node()
        now = time.monotonic()
        target = _smaller_than(node)
        mine = _link(node, target, outbound=True, uri="fake://a:1",
                     at=now - _CROSSED_DIALS + 1.0)
        theirs = _link(node, target, outbound=False, uri="fake://b:2", at=now)
        assert node._redundant_links(theirs) == [theirs]
        assert mine in node._peers

    @pytest.mark.parametrize("outbound", [True, False])
    def test_a_machine_that_moved_a_moment_after_it_linked(self, outbound):
        """It dials again within the minute, having no link left: closing that
        one kept it out for as long as the dead one looked young."""
        node = _node()
        now = time.monotonic()
        dead = _link(node, _smaller_than(node), outbound=outbound,
                     uri="fake://home:1", at=now - _CROSSED_DIALS - 1.0)
        back = _link(node, _smaller_than(node), outbound=False,
                     uri="fake://cafe:1", at=now)
        assert node._redundant_links(back) == [dead]

    def test_both_ends_order_two_sealed_links_alike(self):
        """Dialled twice by one end: each sees its own order of arrival."""
        from types import SimpleNamespace
        kept = []
        for first, second in ((b"a", b"b"), (b"b", b"a")):
            node = _node()
            now = time.monotonic()
            other = _smaller_than(node)
            links = {}
            for tag, at in ((first, now - 1), (second, now)):
                links[tag] = _link(node, other, outbound=True, uri="fake://a:1", at=at)
                links[tag].sealed = SimpleNamespace(tag=tag)
            gone, = node._redundant_links(links[second])
            kept.append(next(tag for tag, link in links.items() if link is not gone))
        assert kept[0] == kept[1]

    async def test_near_the_limit_one_end_chooses(self, monkeypatch):
        """Ten seconds here are 9.9 there: each closed the other's link."""
        from src import node as node_module
        monkeypatch.setattr(node_module, "_COLLAPSE_LATER", 0.05)
        for theirs, waits in ((_bigger_than, True), (_smaller_than, False)):
            node = _node()
            now = time.monotonic()
            target = theirs(node)
            _link(node, target, outbound=True, uri="fake://a:1",
                  at=now - _CROSSED_DIALS - 0.02)
            back = _link(node, target, outbound=False, uri="fake://b:1", at=now)
            closed = []

            async def stop(peer, _why=""):
                closed.append(peer)
                node._peers.remove(peer)
            node._safe_stop_peer = stop
            assert node._collapse_redundant_links(back)
            await asyncio.sleep(0.01)
            assert bool(closed) is not waits
            await asyncio.sleep(0.1)
            assert len(closed) == 1 and back not in closed

    def test_a_second_medium_is_not_a_duplicate(self):
        """A node reached over two transports holds one link on each, and that
        is the design rather than an accident."""
        node = _node()
        target = _bigger_than(node)
        _link(node, target, outbound=True, uri="fake://a:1")
        other = _link(node, target, outbound=False, uri="udp://a:1")
        assert node._redundant_links(other) == []

    def test_a_different_node_is_not_a_duplicate(self):
        node = _node()
        _link(node, NodeID(b"\x01" * 20), outbound=True)
        peer = _link(node, NodeID(b"\x02" * 20), outbound=False)
        assert node._redundant_links(peer) == []

    def test_an_unauthenticated_link_counts_for_nothing(self):
        node = _node()
        target = _bigger_than(node)
        half = _link(node, target, outbound=True)
        half.session = None                     # handshake still in flight
        peer = _link(node, target, outbound=False, uri="fake://b:2")
        assert node._redundant_links(peer) == []

    def test_a_link_under_measurement_is_left_alone(self):
        """Address steering opens a second link on purpose and closes the loser
        itself; choosing for it would break the measurement."""
        node = _node()
        target = _bigger_than(node)
        _link(node, target, outbound=False)
        candidate = _link(node, target, outbound=True, uri="fake://b:2")
        candidate.probation = True
        assert node._redundant_links(candidate) == []
        incumbent = node._peers[0]
        assert node._redundant_links(incumbent) == []

class TestCollapsing:
    async def test_the_loser_is_closed_and_dropped(self):
        node = _node()
        target = _bigger_than(node)
        mine = _link(node, target, outbound=True)
        theirs = _link(node, target, outbound=False, uri="fake://b:2")
        node._collapse_redundant_links(theirs)
        for _ in range(50):
            if mine not in node._peers:
                break
            await asyncio.sleep(0)
        assert mine not in node._peers
        assert theirs in node._peers

    async def test_collapsing_keeps_the_route_hints_of_the_node(self):
        """The node is still reachable — only one of two links to it went. A
        teardown that forgot the routes through it would cost real traffic."""
        node = _node()
        target = _bigger_than(node)
        via = NodeID(b"\x07" * 20)
        node._route_hints[via] = (target, 0.0)
        mine = _link(node, target, outbound=True)
        theirs = _link(node, target, outbound=False, uri="fake://b:2")
        node._collapse_redundant_links(theirs)
        for _ in range(50):
            if mine not in node._peers:
                break
            await asyncio.sleep(0)
        assert via in node._route_hints


class TestWhatALosingLinkIsOwed:
    """Nothing. It is about to close.

    A fresh link is owed the capability record and the four catch-up syncs, and
    the handshake handlers handed them out before anyone asked whether the link
    would still be there. On a node that kept redialling a peer it already held
    — the far end owned the canonical link, so every new one lost — that was
    ~60 kB out and ~33 kB in resent per attempt, five attempts in twenty
    seconds, to a peer that already had all of it. Two thirds of everything the
    node sent."""

    def test_the_keeper_is_reported_kept(self):
        node = _node()
        target = _bigger_than(node)
        _link(node, target, outbound=True)
        theirs = _link(node, target, outbound=False, uri="fake://b:2")
        assert node._collapse_redundant_links(theirs) is True

    def test_the_loser_is_reported_superseded(self):
        """We are the smaller id, so the link we dialled loses to theirs."""
        node = _node()
        target = _bigger_than(node)
        _link(node, target, outbound=False, uri="fake://b:2")
        mine = _link(node, target, outbound=True)
        assert node._collapse_redundant_links(mine) is False

    def test_a_lone_link_is_always_kept(self):
        node = _node()
        peer = _link(node, _bigger_than(node), outbound=True)
        assert node._collapse_redundant_links(peer) is True

    def test_two_links_we_dialled_keep_the_older_one(self):
        """The shape a redial storm makes: both ours, so the oldest is the
        agreed survivor and the new one is owed nothing."""
        node = _node()
        target = _bigger_than(node)
        now = time.monotonic()
        old = _link(node, target, outbound=True, uri="fake://a:1", at=now - 5)
        new = _link(node, target, outbound=True, uri="fake://b:2", at=now)
        assert node._collapse_redundant_links(new) is False
        assert old in node._peers


def _uris(peers):
    return sorted(peer.remote_addr for peer in peers)
