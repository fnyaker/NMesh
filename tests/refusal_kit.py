"""
Valid messages, and the means to spoil exactly one thing in them.

A refusal is only proved against a message that would otherwise have been
accepted. A hand-made "bad" packet usually has three or four things wrong with
it, so the check the test names can be deleted and one of the others still
refuses: the suite stays green over a hole. Everything here is therefore built
from real keys and the node's own encoders, is accepted as it stands, and takes
an override for each field a hostile peer could change.
"""
import asyncio
import os
import time

from src.cert import Certificate
from src.cert_store import CertStore
from src.crypto import CryptoIdentity, SessionKey
from src.node import (
    CERT_REVOKE, E2E_HANDSHAKE, E2E_HANDSHAKE_ACK, FOUND_NODE, HANDSHAKE,
    HANDSHAKE_ACK, _BROADCAST_ID, _QID_LEN, _decode_e2e_handshake,
    _encode_e2e_handshake, _encode_e2e_handshake_ack, _encode_entries,
    _encode_handshake, _encode_handshake_ack,
)
from src.node_id import NodeID
from src.packet import Packet
from src.routing import NodeEntry
from src import revocation
from tests.conftest import FakeTransport, make_node, settle


class Person:
    """An identity and the id that derives from it."""

    def __init__(self) -> None:
        self.identity = CryptoIdentity()
        self.pub = self.identity.dsa_public_key
        self.id = NodeID.from_public_key(self.pub)

    def own_cert(self) -> Certificate:
        return self.identity.self_signed_cert()

    def admits(self, other: 'Person', **kwargs) -> Certificate:
        return self.identity.issue_cert(other.id, other.pub, **kwargs)

    def revokes(self, subject: NodeID, **kwargs) -> bytes:
        return revocation.build(subject, self.pub, self.identity.sign, **kwargs)


def spoil(blob: bytes, at: int = 0) -> bytes:
    """The same bytes with one of them changed."""
    out = bytearray(blob)
    out[at] ^= 0x01
    return bytes(out)


def altered(cert: Certificate, **changes) -> Certificate:
    """A copy with some fields replaced, unchecked: what a forger writes."""
    fields = {name: getattr(cert, name) for name in (
        "subject_id", "subject_pub", "issuer_id", "issuer_pub", "issued_at",
        "expires_at", "signature")}
    fields.update(changes)
    return Certificate(**fields)


class World:
    """A network with one root, and the people who may present themselves.

    ``member`` and ``third`` were admitted by the root and ``deep`` by
    ``middle``, whom the root admitted. ``stranger`` was admitted by nobody.
    ``relay`` is only the neighbour that carries routed packets."""

    def __init__(self) -> None:
        self.root = Person()
        self.member = Person()
        self.third = Person()
        self.middle = Person()
        self.deep = Person()
        self.stranger = Person()
        self.relay = Person()
        self.root_cert = self.root.own_cert()
        self.member_cert = self.root.admits(self.member)
        self.third_cert = self.root.admits(self.third)
        self.middle_cert = self.root.admits(self.middle)
        self.deep_cert = self.middle.admits(self.deep)

    @property
    def member_chain(self) -> list[Certificate]:
        return [self.member_cert, self.root_cert]

    @property
    def third_chain(self) -> list[Certificate]:
        return [self.third_cert, self.root_cert]

    @property
    def deep_chain(self) -> list[Certificate]:
        return [self.deep_cert, self.middle_cert, self.root_cert]

    def store(self) -> CertStore:
        """A store that trusts this network's root and knows nobody else."""
        store = CertStore(NodeID.generate())
        store.add_root(self.root.id)
        return store

    async def node(self):
        """A node of this network, with one link that has not authenticated."""
        node, fake = await make_node()
        node._cert_store.add_root(self.root.id)
        return node, fake

    async def node_behind_relay(self):
        """The same node once that link has authenticated as ``relay``."""
        node, fake = await self.node()
        link_as(node._peers[0], self.relay)
        return node, fake


def link_as(peer, person: Person) -> None:
    peer.authenticated_id = person.id
    peer.dsa_pub = person.pub
    peer.session = SessionKey(os.urandom(32))


#: Chains a peer whose own certificate is ``member``'s may not present.
#: Every one ends on the trusted root or is otherwise as whole as it can be.
BAD_CHAINS = {
    "issued by somebody not in the chain":
        lambda w: [w.stranger.admits(w.member), w.root_cert],
    "a link is missing":
        lambda w: [w.middle.admits(w.member), w.root_cert],
    "a certificate signature is wrong":
        lambda w: [altered(w.member_cert,
                           signature=spoil(w.member_cert.signature)),
                   w.root_cert],
    "an unknown root":
        lambda w: [w.stranger.admits(w.member), w.stranger.own_cert()],
    "stops before the root":
        lambda w: [w.member_cert],
    "expired":
        lambda w: [w.root.admits(w.member, ttl_seconds=-60), w.root_cert],
    "empty":
        lambda w: [],
}


class Carrier:
    """One message that presents a certificate chain, and what it changes.

    ``deliver`` builds it valid, applies the overrides, and hands it to a fresh
    node through ``_handle_packet``. ``accepted`` is the whole effect a valid
    one has; ``untouched`` is the absence of every part of it, which is
    stronger than "not accepted" and is what a refusal has to leave."""

    accepted = False
    untouched = False
    reasons: list[str] = []

    async def deliver(self, world: World, who: Person, chain,
                      *, src: NodeID | None = None, signer: Person | None = None,
                      signature=None) -> 'Carrier':
        self.world, self.who, self.chain = world, who, chain
        self.src = who.id if src is None else src
        self._sign = (signer or who).identity.sign
        self._signature = signature
        try:
            await self._run()
        finally:
            await self.node.stop()
        return self

    def _signed(self, body: bytes) -> bytes:
        made = self._sign(body)
        return made if self._signature is None else self._signature(made)

    def _judge(self, *effects: bool) -> None:
        learned = [c for c in self.chain
                   if self.node._cert_store.by_fingerprint(c.fingerprint())]
        effects = (*effects, bool(learned))
        self.accepted = all(effects)
        self.untouched = not any(effects)
        self.reasons = [r["reason"] for r in self.node.handshake_refusals()]


class Handshake(Carrier):
    replayed_challenge = False

    async def _run(self) -> None:
        self.node, fake = await self.world.node()
        peer = self.node._peers[0]
        peer.pending_challenge = os.urandom(32)
        kem_pub, _secret = self.who.identity.generate_kem_keypair()
        challenge = (os.urandom(32) if self.replayed_challenge
                     else peer.pending_challenge)
        payload = _encode_handshake(
            kem_pub, self.who.pub, self.chain,
            self._signed(challenge + kem_pub + self.who.pub))
        await self.node._handle_packet(peer, Packet.create(
            HANDSHAKE, self.src.raw, _BROADCAST_ID, payload))
        self._judge(peer.authenticated_id is not None, peer.session is not None,
                    any(p.type == HANDSHAKE_ACK for p in fake.sent),
                    self.node._routing.contains(self.who.id))


class HandshakeAck(Carrier):
    replayed_challenge = False

    async def _run(self) -> None:
        self.node, fake = await self.world.node()
        peer = self.node._peers[0]
        peer.received_challenge = os.urandom(32)
        await self.node.initiate_handshake(peer)
        from src.node import _split_handshake
        kem_pub = _split_handshake(fake.sent[-1].payload)[0]
        ciphertext, _shared = self.who.identity.kem_encapsulate(kem_pub)
        challenge = (os.urandom(32) if self.replayed_challenge
                     else peer.received_challenge)
        payload = _encode_handshake_ack(
            ciphertext, self.who.pub, self.chain, None,
            self._signed(challenge + ciphertext + self.who.pub))
        await self.node._handle_packet(peer, Packet.create(
            HANDSHAKE_ACK, self.src.raw, self.node.id.raw, payload))
        self._judge(peer.authenticated_id is not None, peer.session is not None,
                    self.node._routing.contains(self.src))


class E2EHandshake(Carrier):
    async def _run(self) -> None:
        self.node, fake = await self.world.node_behind_relay()
        nonce = os.urandom(32)
        kem_pub, _secret = self.who.identity.generate_kem_keypair()
        payload = _encode_e2e_handshake(
            nonce, kem_pub, self.who.pub, self.chain,
            self._signed(nonce + kem_pub + self.who.pub))
        await self.node._handle_packet(self.node._peers[0], Packet.create(
            E2E_HANDSHAKE, self.src.raw, self.node.id.raw, payload))
        self.chain = []          # an E2E handshake teaches the store nothing
        answered = any(p.type == E2E_HANDSHAKE_ACK for p in fake.sent)
        self._judge_e2e(answered)

    def _judge_e2e(self, *effects: bool) -> None:
        effects = (*effects, self.src in self.node._e2e_sessions)
        self.accepted, self.untouched = all(effects), not any(effects)


class E2EHandshakeAck(E2EHandshake):
    async def _run(self) -> None:
        self.node, fake = await self.world.node_behind_relay()
        await self.node._initiate_e2e_handshake(self.src)
        sent = next(p for p in fake.sent if p.type == E2E_HANDSHAKE)
        nonce, kem_pub, *_rest = _decode_e2e_handshake(sent.payload)
        ciphertext, _shared = self.who.identity.kem_encapsulate(kem_pub)
        payload = _encode_e2e_handshake_ack(
            nonce, ciphertext, self.who.pub, self.chain,
            self._signed(nonce + ciphertext + self.who.pub))
        await self.node._handle_packet(self.node._peers[0], Packet.create(
            E2E_HANDSHAKE_ACK, self.src.raw, self.node.id.raw, payload))
        # A refused answer must not spend the attempt it names either.
        self._judge_e2e(self.src not in self.node._e2e_pending_nonce)


class FoundNode(Carrier):
    async def _run(self) -> None:
        self.node, _fake = await self.world.node_behind_relay()
        query = os.urandom(_QID_LEN)
        found: asyncio.Future = asyncio.get_running_loop().create_future()
        self.node._pending_finds[query] = found
        entry = NodeEntry(self.src, ["fake://198.51.100.9:9000"], b"",
                          self.chain)
        await self.node._handle_packet(self.node._peers[0], Packet.create(
            FOUND_NODE, self.world.relay.id.raw, self.node.id.raw,
            query + _encode_entries([entry])))
        # Answered either way: a refusal voids the entry, not the reply.
        assert found.done()
        self._judge(bool(found.result()), self.node._routing.contains(self.src))


CARRIERS = {c.__name__: c for c in (Handshake, HandshakeAck, E2EHandshake,
                                    E2EHandshakeAck, FoundNode)}
SIGNED_CARRIERS = {k: v for k, v in CARRIERS.items() if v is not FoundNode}


class Membership:
    """A node of the network holding everything a revocation takes away: a live
    link to ``member``, an E2E session with it, and its routing entry. ``relay``
    is a second link, and the one the record arrives on."""

    def __init__(self, world: World, node) -> None:
        self.world, self.node = world, node
        self.member_link, self.relay_link = node._peers

    @classmethod
    async def make(cls, world: World) -> 'Membership':
        node, _fake = await world.node()
        await node._inject_peer(FakeTransport())
        link_as(node._peers[0], world.member)
        link_as(node._peers[1], world.relay)
        for cert in world.member_chain:
            node._cert_store.add(cert)
        node._e2e_sessions[world.member.id] = SessionKey(os.urandom(32))
        node._routing.add(world.member.id, ["fake://198.51.100.9:9000"],
                          world.member.pub)
        return cls(world, node)

    async def hears(self, record: bytes) -> None:
        await self.node._handle_packet(self.relay_link, Packet.create(
            CERT_REVOKE, self.world.relay.id.raw, _BROADCAST_ID, record))
        await settle(self.node)

    def keeps(self) -> dict[str, bool]:
        member = self.world.member.id
        return {
            "link": any(p.authenticated_id == member for p in self.node._peers),
            "session": member in self.node._e2e_sessions,
            "route": self.node._routing.contains(member),
            "chain": self.node._cert_store.verify_chain(
                self.world.member_chain) is not None,
        }


def punch_datagram(kind: str, sender: Person, recipient: NodeID, *,
                   signer: Person | None = None, minutes_ago: int = 0,
                   signed_as: str | None = None, signature=None) -> bytes:
    """A signed hole-punch ``probe`` or ``ack``, valid unless overridden."""
    from src.node import (_PUNCH_ACK_MAGIC, _PUNCH_PROBE_MAGIC,
                          _build_punch_ack, _build_punch_probe,
                          _punch_signed_blob)
    magic = {"probe": _PUNCH_PROBE_MAGIC, "ack": _PUNCH_ACK_MAGIC}
    build = {"probe": _build_punch_probe, "ack": _build_punch_ack}[kind]
    nonce = os.urandom(16)
    made = (signer or sender).identity.sign(_punch_signed_blob(
        magic[signed_as or kind], sender.id.raw, recipient.raw, nonce,
        int(time.time() // 60) - minutes_ago))
    if signature is not None:
        made = signature(made)
    return build(sender.id.raw, nonce, made)
