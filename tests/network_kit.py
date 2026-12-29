"""Nodes that belong to one network, for the tests that need one and are not
about how it is made; and nodes that still speak version 1."""
from __future__ import annotations

import asyncio
import os
import time

from src.node import CHALLENGE, E2E_HANDSHAKE, GOV, LINK2, HANDSHAKE
from src.packet import Packet
from src.proto2 import codes
from src.proto2 import documents as docs
from src.proto2 import invitations as inv
from src.proto2.sessions import is_session_message
from src.proto2.wire import key_hash


async def until(ready, timeout: float = 10.0, what: str = "the condition"):
    """Wait on what is observable, never on a fixed time."""
    deadline = time.monotonic() + timeout
    while not (found := ready()):
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{what} did not come")
        await asyncio.sleep(0.01)
    return found


async def found(node, name: str = "test network") -> None:
    """Make ``node`` the root of a network, unless it is in one."""
    if node._registry.authority is None:
        await node.create_network(name)


async def invitation(host, *uris) -> str:
    """A long invitation hosted by ``host`` alone at ``uris``: no witness and no
    choice, which have tests of their own."""
    await found(host)
    addresses = list(uris) or [u for u in host.advertised_uris()] or list(host._addresses)
    made = await host.create_invitation(
        "long", seconds=3600, addresses=addresses[:codes.HOST_ADDRESSES])
    return made["text"]


async def join(guest, host, uri: str | None = None, *, wait: bool = True,
               root=None) -> dict:
    """``guest`` enters the network of ``host`` through ``uri``. ``root`` first
    lets a ``host`` that is an ordinary member invite."""
    if root is not None:
        await designate(root, host)
    text = await invitation(host, *([uri] if uri else []))
    status = await guest.join_and_wait(text, timeout=30)
    assert status["ok"], status
    if wait:
        await until(lambda: linked(guest, host) and linked(host, guest),
                    what="the link both ways")
    return status


async def connect(guest, host, uri: str | None = None, timeout: float = 15.0):
    """A link between two nodes that belong to one network already (``enrol``)."""
    guest._running = True
    guest._ensure_sealing()
    uri = uri or host._addresses[0]
    peer = await guest._open_dial(host.id, host.id.raw.hex(), uri, timeout, False)
    assert peer is not None, guest.handshake_refusals()
    await until(lambda: linked(guest, host) and linked(host, guest),
                what="the link both ways")
    return peer


async def talking(a, b, timeout: float = 15.0) -> None:
    """An end-to-end session of version 2 between two nodes that can reach each
    other, usable from both ends."""
    assert await a._reach_session(b.id, timeout), "no session"
    await until(lambda: b._sessions2.has(a.id.raw), timeout, "the session back")


def linked(a, b) -> bool:
    return any(p.authenticated_id == b.id and p.session is not None
               for p in a._peers)


async def designate(root, *nodes) -> None:
    """Let ``nodes`` invite and ban."""
    await root.change_authority(designate=[
        key_hash(n._identity.dsa_public_key).hex() for n in nodes])
    for node in nodes:
        await until(lambda n=node: n._registry.authority is not None
                    and n._registry.authority.in_office(n._registry.own),
                    what="the designation")


def enrol(root, *nodes) -> None:
    """Put ``nodes`` in the network of ``root`` with no link and no exchange:
    the documents are signed and handed over directly."""
    now = int(time.time())
    if root._registry.authority is None:
        root._registry.sign_authority(root._identity, now,
                                      network_name="test network",
                                      legacy_allowed=False)
    authority = root._registry.authority
    for node in nodes:
        member = root._registry.sign_member(
            root._identity, key_hash(node._identity.dsa_public_key), now)
        if node._registry.authority is None:
            node._registry.adopt_first(authority)
        node._registry.absorb(docs.MEMBER, member.raw, now)
    for node in nodes:                      # and they know one another
        for m in root._registry.members(now):
            node._registry.absorb(docs.MEMBER, m.raw, now)


def used(node) -> list[inv.Issued]:
    return list(node._issued.entries(int(time.time()))) if node._issued else []


class _Raw:
    """Bytes given to a medium as a sealed link gives it a packet."""

    def __init__(self, pack, size: int) -> None:
        self.pack, self.wire_len = pack, size


async def send_raw(peer, data: bytes, *, sealed: bool = True) -> None:
    """Put ``data`` on the link of ``peer``: under its key, or as it is."""
    if sealed:
        await peer.transport.send(_Raw(
            lambda: peer.sealed.seal(data, time.monotonic()), len(data) + 26))
    else:
        await peer.transport.send(_Raw(lambda: data, len(data)))


# -- version 1 ---------------------------------------------------------------

def trust_v1(*nodes) -> None:
    """Each trusts the others' own certificate, so that a v1 handshake holds in
    either direction. Nothing is founded and nobody is a member of anything."""
    for one in nodes:
        for other in nodes:
            if one is not other:
                one._cert_add(other._identity.self_signed_cert())
                one._trust_root(other.id)


def v1_members(root, *nodes) -> None:
    """The network a v1 mesh was: ``root`` signed a certificate for each."""
    for node in nodes:
        cert = root._identity.issue_cert(node.id, node._identity.dsa_public_key)
        root._cert_add(cert)
        node._cert_add(root._identity.self_signed_cert())
        node._trust_root(root.id)
        node._cert_add(cert)


def as_v1(node):
    """``node`` behaving as a build from before version 2, on the wire: its
    greeting carries no marker, it reads none, and it drops what it cannot know.
    Call it before the node opens or accepts anything."""
    new_peer, handle = node._new_peer, node._handle_packet

    def plain_peer(transport, **how):
        peer = new_peer(transport, **how)
        send = peer.send

        async def greeting(packet, *args, **kwargs):
            if getattr(packet, "type", None) == CHALLENGE:
                peer.pending_challenge = os.urandom(32)
                packet = Packet.create(CHALLENGE, node.id.raw, packet.dst_id,
                                       peer.pending_challenge)
            return await send(packet, *args, **kwargs)
        peer.send = greeting
        return peer

    async def deaf(peer, packet):
        if packet.type in (LINK2, GOV) or (
                packet.type == E2E_HANDSHAKE and packet.dst_id == node.id.raw
                and is_session_message(packet.payload)):
            return
        if packet.type == CHALLENGE and peer.is_client_side:
            peer.received_challenge = packet.payload
            await node._announce_capabilities(peer)
            return await node.initiate_handshake(peer)
        await handle(peer, packet)

    async def open_session(target):
        await node._initiate_e2e_handshake(target)
    node._new_peer, node._handle_packet = plain_peer, deaf
    node._open_session, node._ask_for_v2 = open_session, lambda target: None
    return node


async def v1_link(node_a, fake_a, node_b, fake_b, peer_a=None, peer_b=None) -> None:
    """A v1 handshake between two injected transports, ``node_a`` dialling."""
    peer_a, peer_b = peer_a or node_a._peers[0], peer_b or node_b._peers[0]
    trust_v1(node_a, node_b)
    challenge = os.urandom(32)          # no marker: a v1 server's
    peer_b.is_client_side, peer_b.pending_challenge = False, challenge
    before = len(fake_b.sent)
    await node_a._handle_packet(peer_a, Packet.create(
        CHALLENGE, node_b.id.raw, node_a.id.raw, challenge))
    fake_b.inject(next(p for p in fake_a.sent if p.type == HANDSHAKE))
    await until(lambda: peer_b.authenticated_id is not None, what="the handshake")
    for packet in fake_b.sent[before:]:
        fake_a.inject(packet)
    await until(lambda: peer_a.authenticated_id is not None, what="its answer")
