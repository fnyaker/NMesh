"""A first hop nobody has heard back through does not outrank one that works.

Seen with four nodes in a row, A - B - C - D: A's answer from C arrives through
B, and A's next packet to C leaves through a neighbour that has no way there,
because a routed path that was only just opened counts as measured. The relay
drops it, nothing tells the sender, and the first message of a conversation is
gone for good. `python tests/tools/mesh_sim.py --fast --procs 1 --nodes 4
--degree 1 --pairs 1 --settle 1` loses it in about one run out of three.
"""
import os

import pytest

from src.crypto import SessionKey
from src.node import MeshNode, _Peer
from src.node_id import NodeID
from src.packet import Packet
from src.node import DATA
from tests.conftest import FakeTransport, make_manager

TARGET = NodeID(b"\x01" * 20)
# The nearer one by XOR, so that distance alone would pick it.
DEAD_END, WORKING = NodeID(b"\x01" * 19 + b"\x02"), NodeID(b"\xf0" * 20)


def _node() -> MeshNode:
    node = MeshNode(transport_manager=make_manager())
    for node_id in (DEAD_END, WORKING):
        peer = _Peer(FakeTransport())
        peer.authenticated_id = node_id
        peer.session = SessionKey(os.urandom(32))
        node._peers.append(peer)
    return node


def _lead(node) -> NodeID:
    return node._route_candidates(TARGET)[0].authenticated_id


def _heard_through(node, via) -> None:
    peer = next(p for p in node._peers if p.authenticated_id == via)
    node._learn_reverse_path(peer, Packet.create(DATA, TARGET.raw, node.id.raw, b"x"))


async def test_the_way_an_answer_came_leads_while_nothing_is_measured():
    node = _node()
    assert _lead(node) == DEAD_END          # a guess, for want of anything better
    _heard_through(node, WORKING)
    assert _lead(node) == WORKING


async def test_a_path_that_answered_its_probe_leads():
    node = _node()
    _heard_through(node, WORKING)
    path = node._paths.ensure(TARGET, DEAD_END)
    path.sent(1, 10.0)
    path.answered(1, 10.02)
    assert _lead(node) == DEAD_END


@pytest.mark.xfail(strict=True, reason="new: a path never answered for is taken "
                                       "as measured and leads over the hint")
async def test_a_path_nobody_answered_on_does_not():
    node = _node()
    _heard_through(node, WORKING)
    node._paths.ensure(TARGET, DEAD_END).sent(1, 10.0)
    assert _lead(node) == WORKING
