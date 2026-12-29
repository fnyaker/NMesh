"""
A relayed path towards a node we talk to is upgraded to a direct link, in the
background, bounded and rate-limited: no storm of dials. How a node nobody can
dial is reached is `test_v2_traversal.py`.
"""
import asyncio
import os

from src.crypto import SessionKey
from src.node import MeshNode
from src.node_id import NodeID
from src.packet import Packet
from tests.conftest import make_node


def _authed_peer(node: MeshNode, nid: NodeID) -> None:
    """Mark the node's injected peer as an authenticated session with *nid*."""
    peer = node._peers[0]
    peer.authenticated_id = nid
    peer.session = SessionKey(os.urandom(32))
    return peer


class TestPathUpgrade:
    async def test_relayed_send_schedules_upgrade(self, monkeypatch):
        node, fake = await make_node()
        relay_id = NodeID(b"\x02" * 20)
        target_id = NodeID(b"\x03" * 20)
        _authed_peer(node, relay_id)

        calls = []
        async def fake_ensure(target, timeout=5.0):
            calls.append(target)
        monkeypatch.setattr(node, "_ensure_route_to", fake_ensure)

        pkt = Packet.create(0x00, node.id.raw, target_id.raw, b"x")
        await node._route_outbound(pkt)
        await asyncio.sleep(0.05)
        # sent via the relay, and an upgrade attempt was scheduled
        assert fake.sent and calls == [target_id]

    async def test_upgrade_is_rate_limited_per_target(self, monkeypatch):
        node, _ = await make_node()
        target_id = NodeID(b"\x03" * 20)
        calls = []
        async def fake_ensure(target, timeout=5.0):
            calls.append(target)
        monkeypatch.setattr(node, "_ensure_route_to", fake_ensure)

        for _ in range(10):
            node._maybe_upgrade_path(target_id)
        await asyncio.sleep(0.05)
        assert calls == [target_id]  # one attempt within the cooldown window

        node._upgrade_last.clear()   # cooldown elapsed (simulated)
        node._maybe_upgrade_path(target_id)
        await asyncio.sleep(0.05)
        assert len(calls) == 2

    async def test_upgrade_table_is_bounded(self, monkeypatch):
        node, _ = await make_node()
        async def fake_ensure(target, timeout=5.0):
            pass
        monkeypatch.setattr(node, "_ensure_route_to", fake_ensure)
        for i in range(1000):
            node._maybe_upgrade_path(NodeID(i.to_bytes(20, "big")))
        assert len(node._upgrade_last) <= 256

    async def test_no_upgrade_for_direct_peer(self, monkeypatch):
        node, fake = await make_node()
        target_id = NodeID(b"\x03" * 20)
        _authed_peer(node, target_id)  # the peer IS the target

        calls = []
        async def fake_ensure(target, timeout=5.0):
            calls.append(target)
        monkeypatch.setattr(node, "_ensure_route_to", fake_ensure)

        pkt = Packet.create(0x00, node.id.raw, target_id.raw, b"x")
        await node._route_outbound(pkt)
        await asyncio.sleep(0.05)
        assert calls == []  # direct link — nothing to upgrade
