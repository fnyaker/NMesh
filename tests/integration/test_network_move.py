"""
Integration: a laptop changes network while another node it knows is switched
off, and is back with the first one in under ten seconds.

Real sockets on loopback and the real handshake. What is simulated is the only
thing loopback cannot do — losing the address a link ran from.
"""
import asyncio
import time

import pytest

from src import MeshNode, ip_utils
from src import node as node_module
from src.crypto import CryptoIdentity
from src.mesh.links import LOST
from src.node_id import NodeID
from src.tcp_transport import TCPServer, TCPTransport
from src.transport_manager import TransportManager
from tests.conftest import owe
from tests.integration import free_port
from tests.network_kit import join

pytestmark = pytest.mark.xdist_group("network_move")

HOME, AWAY = "192.0.2.10", "198.51.100.10"


def _node() -> MeshNode:
    manager = TransportManager()
    manager.register("tcp", TCPTransport, TCPServer)
    node = MeshNode(manager)

    async def _none():
        return None

    node.discover_public_ip = _none
    return node


async def test_back_in_under_ten_seconds(monkeypatch):
    where, gone = [HOME], False

    async def _probe():
        return list(where)

    monkeypatch.setattr(node_module, "local_ip_addresses", lambda: list(where),
                        raising=False)
    monkeypatch.setattr(node_module, "probe_local_ip_addresses", _probe,
                        raising=False)
    monkeypatch.setattr(node_module, "route_addresses", lambda: list(where),
                        raising=False)
    monkeypatch.setattr(ip_utils, "is_local_address", lambda ip: not gone,
                        raising=False)

    # The node that is off: its addresses take a connection and say nothing.
    async def _mute(_reader, writer):
        try:
            await asyncio.sleep(60)
        finally:
            writer.close()

    mutes = [await asyncio.start_server(_mute, "127.0.0.1", 0) for _ in range(3)]
    silent = [f"tcp://127.0.0.1:{m.sockets[0].getsockname()[1]}" for m in mutes]
    port = free_port()
    home, laptop = _node(), _node()
    await home.start([f"tcp://127.0.0.1:{port}"])
    await laptop.start([])
    try:
        await join(laptop, home, f"tcp://127.0.0.1:{port}")
        before = laptop._link_to(home.id)

        pub = CryptoIdentity().dsa_public_key
        absent = NodeID.from_public_key(pub)
        laptop._routing.add(absent, silent, pub)
        owe(laptop, absent, LOST, attempts=9, due_in=290.0, urgent=False)

        gone, started = True, time.monotonic()
        where[:] = [AWAY]

        def _back() -> bool:
            link = laptop._link_to(home.id)
            return link is not None and link is not before

        while not _back() and time.monotonic() - started < 10.0:
            if before not in laptop._peers:
                gone = False              # the new address is a good one
            await asyncio.sleep(0.02)
        assert _back()
        assert laptop._link_book.wants(absent, LOST)
        # Dialled and proved: nobody else's word takes this address away.
        assert laptop._routing.get(home.id).verified == (f"tcp://127.0.0.1:{port}",)
    finally:
        for mute in mutes:
            mute.close()
        await laptop.stop()
        await home.stop()
