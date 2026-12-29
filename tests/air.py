"""An internet in memory, for tests that need public addresses, several
machines, and a hand on the wire.

    air = Air()
    a = air.node("93.184.216.1")              # listens on tcp://93.184.216.1:443
    b = air.node("93.184.216.2", listen=False)

Every link carries bytes, exactly those a medium would put on its wire: a tap
sees them, and may change, drop, repeat or reorder them. ``ordered=False`` is a
medium like UDP or a spool, where anybody can throw bytes at a link.
"""
from __future__ import annotations

import asyncio
import os

from src.ip_utils import ip_reachability, split_host_port
from src.node import MeshNode
from src.packet import read_frame
from src.transport import BaseServer, BaseTransport
from src.transport_manager import TransportManager


class Link(BaseTransport):
    """One end of a link. ``side`` is "client" or "server"."""

    SCHEME = "tcp"

    def __init__(self) -> None:
        super().__init__()
        self.other: Link | None = None
        self.queue: asyncio.Queue = asyncio.Queue()
        self.side, self.peer_ip, self.closed = "client", None, False

    async def connect(self, address: str) -> None:
        await self.air.open(self, address)

    async def listen(self, address: str) -> None:
        raise NotImplementedError

    async def send(self, packet) -> None:
        if self.closed or self.other.closed:
            raise ConnectionError("the link is closed")
        data = packet.pack()
        self.air.passed.append((self.side, data))
        for piece in self.air.tap(self, data):
            self.other.queue.put_nowait(piece)

    async def receive(self):
        data = await self.queue.get()
        if data is None:
            raise ConnectionError("the other end closed")
        return read_frame(data)

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            if self.other is not None:
                self.other.queue.put_nowait(None)

    def is_closed(self) -> bool:
        return self.closed

    def remote_ip(self) -> str | None:
        return self.peer_ip


class Server(BaseServer):
    def __init__(self) -> None:
        super().__init__()
        self.at = None

    async def listen(self, address: str) -> None:
        port = split_host_port(address)[1]
        self.at = f"{self.ip}:{port}"
        self.air.servers[self.at] = self

    async def close(self) -> None:
        self.air.servers.pop(self.at, None)

    def reachability(self, uri: str, ctx: dict) -> list[dict]:
        return ip_reachability("tcp", uri, ctx.get("local_ips", []),
                               ctx.get("public_addrs", []),
                               "tcp" in ctx.get("inbound_schemes", ()),
                               "tcp" in ctx.get("public_schemes", ()))


class Air:
    def __init__(self, *, ordered: bool = True) -> None:
        self.ordered = ordered
        self.servers: dict[str, Server] = {}
        self.passed: list[tuple[str, bytes]] = []
        self.links: list[Link] = []
        self.dead: set[str] = set()         # hosts that no longer answer
        self.dialled: list[tuple[str, str]] = []
        self.nodes: list[MeshNode] = []

    @staticmethod
    def untouched(_link: Link, data: bytes):
        return [data]

    tap = untouched

    async def open(self, client: Link, address: str) -> None:
        self.dialled.append((client.ip, address))
        server = self.servers.get(address)
        if server is None or address.rpartition(":")[0] in self.dead:
            raise ConnectionRefusedError(address)
        far = Link()
        far.air, far.ip, far.side = self, server.ip, "server"
        far.ORDERED = client.ORDERED
        client.other, far.other = far, client
        client.peer_ip, far.peer_ip = server.ip, client.ip
        self.links += [client, far]
        accepted = asyncio.get_running_loop().create_task(
            server.on_new_connection(far))
        far.accepting = accepted                # kept from the collector

    def node(self, ip: str, *, listen: bool = True, port: int = 443,
             **stores) -> MeshNode:
        manager = TransportManager()
        ours = {"air": self, "ip": ip}
        manager.register("tcp", type("AirLink", (Link,), {
                             **ours, "ORDERED": self.ordered}),
                         type("AirServer", (Server,), ours))
        node = MeshNode(manager, **stores)
        node.air_ip, node.air_uri = ip, f"tcp://{ip}:{port}" if listen else None
        node._local_ips = [ip]
        self.nodes.append(node)
        return node

    async def start(self, *nodes) -> None:
        """What ``MeshNode.start`` does, without looking at this machine's own
        interfaces or asking anybody outside."""
        for node in nodes or self.nodes:
            node._running = True
            if node.air_uri and node.air_uri not in node._addresses:
                await node._transport_manager.listen(node.air_uri)
                node._addresses.append(node.air_uri)
            node._ensure_sealing()
            node._ensure_link_keepalive()
            node._ensure_e2e_retry()
            node._ensure_reconnect()

    async def stop(self) -> None:
        self.tap = self.untouched
        await asyncio.gather(*(node.stop() for node in self.nodes),
                             return_exceptions=True)

    def cut(self, node) -> None:
        """Every link of ``node`` breaks at once, as a power cut does it."""
        for link in self.links:
            if link.ip == node.air_ip and not link.closed:
                link.closed = link.other.closed = True
                link.queue.put_nowait(None)
                link.other.queue.put_nowait(None)


def stores(tmp_path, name: str) -> dict:
    """Everything a node keeps on disk, in a directory."""
    at = lambda kind: os.path.join(str(tmp_path), f"{name}.{kind}")   # noqa: E731
    return dict(identity_path=at("id"), cert_store_path=at("certs"),
                session_store_path=at("state"), network_store_path=at("network"))
