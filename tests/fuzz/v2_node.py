"""
Protocol v2 as a node hears it: the dispatchers in front of the parsers.

The other ``v2_*`` targets feed one parser each. These feed ``MeshNode`` what a
peer puts in a ``LINK2`` packet, a ``GOV`` one, and an invitation message of a
session, with nothing allowed out: a handler that raises has let an input it does
not understand get past its refusals. Whatever comes, a link must not be
authenticated by it, nor this node's network change.
"""
from __future__ import annotations

import asyncio
import functools

from src.node import GOV, LINK2, MeshNode
from src.node_id import NodeID
from src.packet import Packet
from src.proto2 import documents as docs, exchange as x, invitations as inv
from src.proto2.sealed import SealedLink
from src.proto2.wire import key_hash, lp
from src.transports.manager import TransportManager
from tests.conftest import FakeTransport

from .engine import Target

_C = bytes(24) + b"NMESH2\x00\x01"


class _World:
    """The root of a network, on a loop of its own, and a member of it."""

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        self.node, self.guest = (MeshNode(TransportManager()) for _ in range(2))
        root, member = self.node._registry, self.guest._registry
        root.sign_authority(self.node._identity, 1, network_name="n",
                            legacy_allowed=True)
        self.member = root.sign_member(self.node._identity, member.own, 1)
        member.adopt_first(root.authority)
        member.absorb(docs.MEMBER, self.member.raw, 2)
        self.said: list = []

        def fault(_where, exc) -> None:
            raise exc
        self.node._note_fault = fault
        for name in ("_spawn_bounded", "_spawn_closing"):   # nothing left running
            setattr(self.node, name, lambda coro: coro.close())

    def peer(self, *, client: bool = False):
        peer = self.node._new_peer(FakeTransport(), is_client_side=client)
        self.node._peers[:] = [peer]
        return peer

    def run(self, coro) -> None:
        self.loop.run_until_complete(coro)


@functools.lru_cache(maxsize=1)
def _world() -> _World:
    return _World()


def _heard(peer, ptype: int, src: bytes, data: bytes) -> None:
    world = _world()
    world.run(world.node._handle_packet(
        peer, Packet.create(ptype, src, bytes(20), data, ttl=1)))


@functools.lru_cache(maxsize=1)
def _steps():
    client = x.Client(_world().guest._identity, x.LINK, _C)
    server = x.Server(_world().node._identity, x.LINK, _C)
    server.on_init(client.init, _world().node.id.raw)
    node, guest = _world().node, _world().guest
    resp = server.respond(node._own_credential(), x.encode_params({"core"}))
    client.on_resp(resp)
    return client.init, resp, client.finish(guest._own_credential(),
                                            x.encode_params({"core"}))


def _link2(data: bytes) -> None:
    """A stranger at the door, then a node we dialled, then a neighbour."""
    world, init = _world(), _steps()[0]
    world.node._init_rate.__init__(1 << 30, 10.0)
    door = world.peer()
    door.pending_challenge = _C
    _heard(door, LINK2, bytes(20), data)
    _heard(door, LINK2, bytes(20), data)
    assert door.authenticated_id is None and door.session is None
    dialled = world.peer(client=True)
    world.run(world.node._start_exchange(dialled, _C))
    _heard(dialled, LINK2, bytes(20), data)
    assert dialled.authenticated_id is None and dialled.session is None
    assert init                                 # the door was tried in its format


def _neighbour():
    world = _world()
    peer = world.peer()
    peer.authenticated_id = world.guest.id
    peer.dsa_pub = world.guest._identity.dsa_public_key
    peer.credential = world.guest._own_credential()
    peer.sealed = peer.session = SealedLink(b"r" * 32, False, False)
    return peer


def _sealed_step(data: bytes) -> None:
    peer = _neighbour()
    _heard(peer, LINK2, bytes(20), data)


def _gov(data: bytes) -> None:
    world, peer = _world(), _neighbour()
    before = world.node._registry.authority.raw
    _heard(peer, GOV, world.guest.id.raw, data)
    assert world.node._registry.authority.raw == before
    assert world.node._registry.banned() == () or not world.node._registry.banned()


def _place() -> bytes:
    node = _world().node
    grant = docs.Grant.make(
        node._identity, net=node._registry.net, issuer=node._registry.own,
        invite_id=b"i" * 16, issued_at=1, expires_at=1000,
        hosts=(node._registry.own,))
    return inv.Place(grant.raw, inv.Form.LONG, b"k" * 32).pack()


def _invitation(data: bytes) -> None:
    """From a member who is not in office, so nothing it says is placed."""
    world = _world()
    world.node._session_key_hash = lambda _src: key_hash(
        world.guest._identity.dsa_public_key)

    async def said(*args, **_how) -> None:
        world.said.append(args)
    world.node._send_in_session = said
    world.run(world.node._handle_invitation_message(NodeID(world.guest.id.raw), data))
    world.said.clear()
    assert not world.node._hosted.entries(2)


def _gov_seeds() -> list[bytes]:
    world = _world()
    reg = world.node._registry
    return [docs.Have(docs.MEMBER, reg.have(docs.MEMBER)).encode(),
            docs.Sum(docs.MEMBER, (b"d" * 16,) * 2).encode(),
            docs.Put(docs.AUTHORITY, reg.authority.raw).encode(),
            docs.Put(docs.MEMBER, world.member.raw).encode(), docs.Renew().encode(),
            docs.Put(docs.ADMIT, lp(b"grant") + lp(b"admit")).encode()]


def _invitation_seeds() -> list[bytes]:
    return [_place(), inv.Withdraw(b"i" * 16).pack(),
            inv.Used(b"grant", b"admit").pack(),
            inv.Placed(b"i" * 16, inv.PlaceStatus.OK).pack(),
            inv.Probed(b"t" * 8, inv.ProbeResult.PROVED).pack(),
            inv.Probe(b"t" * 8, b"\x01" * 20, "tcp://192.0.2.1:9000").pack()]


TARGETS = [
    Target("v2_node_link2", _link2, (), lambda: [
        *_steps(), x.encode_refuse(x.R_NO_INVITE), x.encode_welcome(x.SILENT)],
        max_len=8192, slow_seconds=2.0),
    Target("v2_node_sealed_step", _sealed_step, (), lambda: [
        x.JOINED, b"\x09", b"\x06\x01" + bytes(1184), b"\x07\x01" + bytes(1088)],
        max_len=2048, slow_seconds=2.0),
    Target("v2_node_gov", _gov, (), _gov_seeds, max_len=16384, slow_seconds=2.0),
    Target("v2_node_invitation", _invitation, (), _invitation_seeds, max_len=8192,
           slow_seconds=2.0),
]
