"""Boxes in memory: what home routers and mobile networks do to a datagram.

    net = Boxes()
    home = net.box("203.0.113.1", ports="cone", lets_in="port")
    net.plug(node, "192.168.1.10", home)        # a real UDPServer, a fake socket
    net.plug(server, "198.51.100.1")            # nothing in front

``ports`` is how a box chooses the port others see: "keep" the inside one, "cone"
another one but always the same, "each" a random one per conversation, "count" the
next one per conversation. ``lets_in`` is whose datagrams come back in: anybody's
("all"), those of an address written to ("address"), or of an address and port
("port").

The addresses are the documentation's, which the program does not take for public:
:func:`documentation_is_public` makes it."""
from __future__ import annotations

import asyncio
import contextvars
import itertools
import random
import socket

import src.mesh.traversal as traversal
from src.transports.udp import UDPServer

_DOCUMENTATION = ("192.0.2.", "198.51.100.", "203.0.113.", "2001:db8:")


def documentation_is_public(monkeypatch) -> None:
    monkeypatch.setattr(traversal, "is_global_ip",
                        lambda ip: str(ip).startswith(_DOCUMENTATION))


class Box:
    def __init__(self, net, ip: str, ports: str, lets_in: str) -> None:
        self.net, self.ip, self.ports, self.lets_in = net, ip, ports, lets_in
        self.held: dict[tuple, int] = {}        # inside (and to whom) -> port
        self.back: dict[int, tuple] = {}        # port -> inside
        self.written: dict[int, set] = {}       # port -> addresses written to
        self._count = itertools.count(40000)

    def out(self, inside: tuple, to: tuple) -> tuple:
        key = (inside, to) if self.ports in ("each", "count") else (inside,)
        if key not in self.held:
            port = {"keep": lambda: inside[1], "cone": lambda: inside[1] + 20000,
                    "each": lambda: random.choice(range(1024, 65536)),
                    "count": lambda: next(self._count)}[self.ports]()
            while port in self.back:
                port = 1024 + (port - 1023) % 64512
            self.held[key], self.back[port] = port, inside
        port = self.held[key]
        self.written.setdefault(port, set()).add(to)
        return self.ip, port

    def back_in(self, source: tuple, port: int) -> tuple | None:
        to = self.written.get(port, set())
        fine = {"all": bool(to), "address": source[0] in {ip for ip, _ in to},
                "port": source in to}[self.lets_in]
        return self.back.get(port) if fine else None


class _Socket:
    """What `UDPServer` needs of asyncio's datagram transport."""

    def __init__(self, net, node, ip, port, box, family) -> None:
        self.net, self.node, self.ip, self.port, self.box = net, node, ip, port, box
        self.family, self.server, self.closed = family, None, False
        self.context = contextvars.copy_context()

    def get_extra_info(self, _name):
        return self

    def getsockname(self):
        return ("::" if self.family == socket.AF_INET6 else "0.0.0.0", self.port)

    def fileno(self) -> int:
        return -1 if self.closed else 1

    def sendto(self, data: bytes, to) -> None:
        self.net.carry(self, bytes(data), (to[0], to[1]))

    def close(self) -> None:
        self.closed = True

    abort = close


class Boxes:
    def __init__(self) -> None:
        self.sockets: list[_Socket] = []
        self.sent: list[tuple] = []             # (node, bytes, to)
        self.lose = lambda socket, data, to: False

    def box(self, ip: str, ports: str = "keep", lets_in: str = "port") -> Box:
        return Box(self, ip, ports, lets_in)

    def plug(self, node, ip: str, box: Box | None = None, port: int = 9001) -> None:
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        held = _Socket(self, node, ip, port, box, family)
        held.server = server = UDPServer()
        server.on_new_connection = node._on_new_transport
        server.on_raw_datagram = node.handle_udp_datagram
        server._adopt_socket(held)
        node._udp_server, node._local_ips = server, [ip]
        node._stun_servers = ()
        self.sockets.append(held)

    def carry(self, sender: _Socket, data: bytes, to: tuple) -> None:
        self.sent.append((sender.node, data, to))
        if self.lose(sender, data, to):
            return
        inside = (sender.ip, sender.port)
        near = next((s for s in self.sockets if (s.ip, s.port) == to
                     and s.box is sender.box and sender.box is not None), None)
        source = inside
        if near is None:
            if sender.box is not None:
                source = sender.box.out(inside, to)
            near = self._arrives(source, to)
        if near is not None and not near.closed:
            # Each machine lives with its own clock and settings.
            asyncio.get_running_loop().call_later(
                0.001, near.server._dispatch_datagram, data, source,
                context=near.context)

    def _arrives(self, source: tuple, to: tuple) -> _Socket | None:
        for held in self.sockets:
            if held.box is None and (held.ip, held.port) == to:
                return held
        for box in {s.box for s in self.sockets if s.box is not None}:
            if box.ip == to[0]:
                inside = box.back_in(source, to[1])
                return next((s for s in self.sockets if s.box is box
                             and (s.ip, s.port) == inside), None)
        return None
