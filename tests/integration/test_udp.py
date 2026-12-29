"""
Integration tests for UDP transport — real UDP sockets on localhost.

Tests the full path: invite/handshake over TCP, then UDP transport for
data exchange. Getting through boxes needs boxes: `tests/test_v2_traversal.py`
simulates them and `tests/lab/test_boxes.py` has real ones.

Slower than unit tests: real crypto + real network. Excluded from the
default suite (see pyproject addopts); run explicitly:

    pytest tests/integration/test_udp.py -q
"""
import asyncio
import os
import tempfile

import pytest

from src import MeshNode
from src.node_id import NodeID
from src.transport_manager import TransportManager
from src.tcp_transport import TCPTransport, TCPServer
from src.udp_transport import UDPTransport, UDPServer
from tests.integration import free_port
from tests.network_kit import join


def _mgr() -> TransportManager:
    mgr = TransportManager()
    mgr.register("tcp", TCPTransport, TCPServer)
    mgr.register("udp", UDPTransport, UDPServer)
    return mgr


def make_node() -> MeshNode:
    return MeshNode(_mgr())


async def _recv(node: MeshNode, timeout: float = 10.0) -> tuple[NodeID, bytes]:
    return await asyncio.wait_for(node.receive_data(), timeout=timeout)


# ---------------------------------------------------------------------------
# Basic UDP transport: two nodes communicate over UDP on loopback
# ---------------------------------------------------------------------------

class TestUDPBasicTransport:
    async def test_udp_send_receive(self):
        """Two UDP transports on loopback can exchange packets."""
        port = free_port()
        server = UDPServer()
        accepted: list[UDPTransport] = []
        accepted_event = asyncio.Event()

        async def on_new_conn(t):
            accepted.append(t)
            accepted_event.set()

        server.on_new_connection = on_new_conn
        await server.listen(f"127.0.0.1:{port}")

        client = UDPTransport()
        await client.connect(f"127.0.0.1:{port}")

        from src.packet import Packet
        SRC = bytes(range(20))
        DST = bytes(range(20, 40))
        NONCE = bytes(range(12))
        GCM_TAG = bytes(range(16))

        pkt = Packet(version=1, type=0x01, ttl=64, src_id=SRC,
                     dst_id=DST, msg_id=0, nonce=NONCE,
                     gcm_tag=GCM_TAG, payload=b"hello over udp")
        await client.send(pkt)

        # Wait for the server to accept the connection
        await asyncio.wait_for(accepted_event.wait(), timeout=5.0)
        assert len(accepted) > 0
        received = await asyncio.wait_for(accepted[0].receive(), timeout=5.0)
        assert received.pack() == pkt.pack()

        await client.close()
        await server.close()

    async def test_udp_multiple_packets(self):
        """Multiple packets arrive in order over UDP."""
        port = free_port()
        server = UDPServer()
        accepted: list[UDPTransport] = []
        accepted_event = asyncio.Event()

        async def on_new_conn(t):
            accepted.append(t)
            accepted_event.set()

        server.on_new_connection = on_new_conn
        await server.listen(f"127.0.0.1:{port}")

        client = UDPTransport()
        await client.connect(f"127.0.0.1:{port}")

        from src.packet import Packet
        SRC = bytes(range(20))
        DST = bytes(range(20, 40))
        NONCE = bytes(range(12))
        GCM_TAG = bytes(range(16))

        # Send first packet to trigger transport creation
        pkt0 = Packet(version=1, type=0x01, ttl=64, src_id=SRC,
                      dst_id=DST, msg_id=0, nonce=NONCE,
                      gcm_tag=GCM_TAG, payload=b"msg0")
        await client.send(pkt0)
        await asyncio.wait_for(accepted_event.wait(), timeout=5.0)
        assert len(accepted) > 0

        # Drain the first packet
        first = await asyncio.wait_for(accepted[0].receive(), timeout=5.0)
        assert first.pack() == pkt0.pack()

        # Send remaining packets
        packets = []
        for i in range(1, 10):
            pkt = Packet(version=1, type=0x01, ttl=64, src_id=SRC,
                         dst_id=DST, msg_id=0, nonce=NONCE,
                         gcm_tag=GCM_TAG, payload=f"msg{i}".encode())
            packets.append(pkt)
            await client.send(pkt)

        for expected in packets:
            received = await asyncio.wait_for(accepted[0].receive(), timeout=5.0)
            assert received.pack() == expected.pack()

        await client.close()
        await server.close()


# ---------------------------------------------------------------------------
# Full mesh over UDP: invite → handshake → E2E data
# ---------------------------------------------------------------------------

class TestUDPMeshIntegration:
    async def test_invite_handshake_over_udp(self):
        """A guest joins a host over UDP and establishes a session."""
        port = free_port()
        host = make_node()
        guest = make_node()

        await host.start_udp(port, "127.0.0.1")
        await join(guest, host, f"udp://127.0.0.1:{port}")

        assert guest.session is not None

        await guest.stop()
        await host.stop()

    async def test_e2e_data_over_udp(self):
        """E2E encrypted data flows over a UDP link."""
        port = free_port()
        host = make_node()
        guest = make_node()

        await host.start_udp(port, "127.0.0.1")
        await join(guest, host, f"udp://127.0.0.1:{port}")

        await guest.send_data(host.id, b"hello via udp mesh")
        src, data = await _recv(host, timeout=15.0)
        assert data == b"hello via udp mesh"
        assert src == guest.id

        await guest.stop()
        await host.stop()

    async def test_bidirectional_over_udp(self):
        """Both directions work over UDP."""
        port = free_port()
        host = make_node()
        guest = make_node()

        await host.start_udp(port, "127.0.0.1")
        await join(guest, host, f"udp://127.0.0.1:{port}")

        await guest.send_data(host.id, b"guest to host")
        await host.send_data(guest.id, b"host to guest")

        got_host = (await _recv(host, timeout=15.0))[1]
        got_guest = (await _recv(guest, timeout=15.0))[1]

        assert got_host == b"guest to host"
        assert got_guest == b"host to guest"

        await guest.stop()
        await host.stop()


class TestTheMediumOfALink:
    async def test_peer_scheme_names_a_dialled_udp_link(self):
        """The console can name the medium of a link the registry cannot place.

        `_peer_scheme` falls back to asking a listener which links it owns,
        which has no answer for a dialled transport — the link would show as
        "?" even though its medium is plain UDP. Uses a manager that does not
        register udp, so `scheme_of` cannot answer and the fallback is what
        must name the medium."""
        from src.node import _Peer

        node = MeshNode(TransportManager())  # nothing registered at all
        assert node._transport_manager.scheme_of(UDPTransport()) is None

        dialled = UDPTransport()
        assert getattr(dialled, "_server", None) is None  # nothing owns this

        peer = _Peer(dialled, is_client_side=True)
        peer.remote_addr = ""  # no scheme:// to split, so the fallback runs
        assert node._peer_scheme(peer) == "udp"
