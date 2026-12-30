"""Two real nodes agree on the `msg_id` hash, and data still flows.

The unit tests (`tests/test_msg_id_hash.py`) decide each rule on its own: what a
silent peer is sent, what a receiver accepts, how a relay re-heads a packet.
This proves the rules add up over sockets — the records cross a real link at
their own pace, both ends end up sending BLAKE2b ids, and the gap between the
two records arriving loses nothing.
"""
import asyncio

from src import MeshNode
from src.packet import MSG_ID_BLAKE2B
from src.transport_manager import TransportManager
from src.tcp_transport import TCPTransport, TCPServer
from src.udp_transport import UDPTransport, UDPServer
from tests.integration import free_port
from tests.network_kit import join


def make_node() -> MeshNode:
    manager = TransportManager()
    manager.register("tcp", TCPTransport, TCPServer)
    manager.register("udp", UDPTransport, UDPServer)
    return MeshNode(manager)


async def _agree_and_carry(address: str) -> None:
    host, guest = make_node(), make_node()
    await host.start([address])
    try:
        await join(guest, host, address)
        async with asyncio.timeout(10):
            while not all(peer.msg_id_algorithm() == MSG_ID_BLAKE2B
                          for node in (host, guest) for peer in node._peers):
                await asyncio.sleep(0.02)
        sent = [b"first", b"x" * 50000, b"last"]
        for data in sent:
            await guest.send_data(host.id, data)
        got = []
        async with asyncio.timeout(15):
            while len(got) < len(sent):
                src, data = await host.receive_data()
                if src == guest.id:
                    got.append(data)
        assert got == sent
    finally:
        await guest.stop()
        await host.stop()


async def test_over_tcp():
    port = free_port()
    await _agree_and_carry(f"tcp://127.0.0.1:{port}")


async def test_over_udp():
    port = free_port()
    await _agree_and_carry(f"udp://127.0.0.1:{port}")
