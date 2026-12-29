"""
Mesh-native public-IP discovery: a peer that accepts our connection tells us the
source IP it saw (OBSERVED_ADDR). We record it, validated and bounded, and it
feeds address advertisement.
"""
import os

import pytest

from src.node import OBSERVED_ADDR, _MAX_EXTRA_ADDRS
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import make_node


async def _authed(node):
    peer = node._peers[0]
    peer.authenticated_id = NodeID(os.urandom(20))
    return peer


def _observed(peer, ip: bytes) -> Packet:
    return Packet.create(OBSERVED_ADDR, peer.authenticated_id.raw,
                         b"\xff" * 20, ip)


class TestObservedAddr:
    async def test_valid_ip_recorded(self):
        node, _ = await make_node()
        peer = await _authed(node)
        await node._handle_packet(peer, _observed(peer, b"93.184.216.7"))
        assert "93.184.216.7" in node._own.external()
        await node.stop()

    async def test_ipv6_recorded(self):
        node, _ = await make_node()
        peer = await _authed(node)
        await node._handle_packet(peer, _observed(peer, b"2606:2800:220:1::1234"))
        assert "2606:2800:220:1::1234" in node._own.external()
        await node.stop()

    async def test_garbage_ignored(self):
        node, _ = await make_node()
        peer = await _authed(node)
        await node._handle_packet(peer, _observed(peer, b"not-an-ip"))
        await node._handle_packet(peer, _observed(peer, b"\xff\xfe\x00"))
        assert node._own.external() == []
        await node.stop()

    async def test_unauthenticated_ignored(self):
        node, _ = await make_node()
        peer = node._peers[0]              # authenticated_id is None
        pkt = Packet.create(OBSERVED_ADDR, os.urandom(20), b"\xff" * 20, b"203.0.113.1")
        await node._handle_packet(peer, pkt)
        assert node._own.external() == []     # DIRECT type dropped before the handler
        await node.stop()

    async def test_bounded(self):
        """One slot per peer, and a bounded number of peers. The first eight
        addresses used to win for good, and one peer could send all eight."""
        node, _ = await make_node()
        peer = await _authed(node)
        for i in range(1, 6):
            await node._handle_packet(peer, _observed(peer, f"93.184.216.{i}".encode()))
        assert node._own.external() == ["93.184.216.5"]
        for i in range(10, 10 + _MAX_EXTRA_ADDRS + 5):
            peer.authenticated_id = NodeID(os.urandom(20))
            await node._handle_packet(peer, _observed(peer, f"93.184.216.{i}".encode()))
        assert len(node._own.external()) == _MAX_EXTRA_ADDRS
        await node.stop()

    async def test_feeds_advertised_once_the_listener_is_proved(self):
        """An observed IP is where somebody saw us *come from*. Pairing it with
        our own listening port is a claim that the NAT forwards that port, and
        until something proves it the address is not announced — two nodes
        behind one public IP used to announce the same URI and strike each
        other's entry off over it."""
        node, _ = await make_node()
        peer = await _authed(node)
        node._addresses = ["tcp://0.0.0.0:9000"]
        node._local_ips = []
        await node._handle_packet(peer, _observed(peer, b"93.184.216.7"))
        assert "93.184.216.7" in node._own.external()      # learned…
        assert node.advertised_uris() == []             # …but not claimed
        node._note_public_scheme("tcp")
        assert node.advertised_uris() == []             # one peer's word only
        node._own.learn("93.184.216.7", "http")         # …which a probe confirms
        assert "tcp://93.184.216.7:9000" in node.advertised_uris()
        await node.stop()
