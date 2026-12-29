"""
End-to-end sessions of protocol v2 (§7), and how they live beside v1's (§9.1).

:class:`src.proto2.sessions.SessionTable` holds them and never sends; this routes
what it asks to send, and chooses between v2 and v1 for a node that may speak
only the older one. v1 sessions stay loaded and saved for a network that still
has v1 nodes in it, and end with it.
"""
from __future__ import annotations

import time
from collections import OrderedDict

from .. import features
from ..node_id import NodeID
from ..packet import Packet
from ..proto2 import documents as docs
from ..proto2 import sessions as table
from ..proto2.exchange import encode_params
from ..proto2.registry import NotAllowed
from ..proto2.wire import Refused, key_hash
from .constants import _E2E_RETRY_INTERVAL
from .messages import DATA, E2E_HANDSHAKE

_V1_AFTER = 5.0             # seconds without an answer in v2 before trying v1
_V2_AGAIN = 3600.0          # …and before asking a v1 node for v2 again
_V1_KNOWN_MAX = 1024


class SessionsMixin:
    """The part of ``MeshNode`` that talks end to end."""

    def _init_sessions(self) -> None:
        raw = self._network_parts.get("known") or b""
        known = [raw[i:i + 20] for i in range(0, len(raw) - len(raw) % 20, 20)]
        self._sessions2 = table.SessionTable(
            self._identity, lambda pub, cred, _now: self._judge(pub, cred),
            self._own_credential, lambda: encode_params(features.SPOKEN),
            self._may_be_v2_member, known=known)
        # Since when a node has been asked for a session in v2 with no answer.
        self._v2_asked: OrderedDict[NodeID, float] = OrderedDict()
        # Nodes that answered in v1 only, and when.
        self._v1_only: OrderedDict[NodeID, float] = OrderedDict()
        # Signature checks each sender may cost us: one of them never spends
        # what the others are owed.
        self._gov_budgets: OrderedDict[NodeID, list] = OrderedDict()

    def _may_be_v2_member(self, raw: bytes) -> bool:
        node = NodeID(raw)
        if raw in self._registry.banned_ids():
            return False
        return (any(kh[:20] == raw for kh in self._registry.known_keys())
                or self._cert_store.knows(node))

    def _has_session(self, target: NodeID) -> bool:
        return self._sessions2.has(target.raw) or target in self._e2e_sessions

    # -- sending ------------------------------------------------------------

    def _session_packet(self, out: table.Out) -> Packet:
        if out.kind == table.DATA:
            return Packet(1, DATA, 64, self._id.raw, out.dst, None, out.nonce,
                          out.tag, out.payload)
        return Packet.create(E2E_HANDSHAKE, self._id.raw, out.dst, out.payload)

    async def _send_outs(self, outs, *, blocking: bool = False) -> None:
        for out in outs:
            await self._route_outbound(self._session_packet(out), blocking=blocking)

    async def _send_in_session(self, target: NodeID, content: int, data: bytes, *,
                               blocking: bool = True) -> None:
        """Raises ``NoSession`` when there is none in v2."""
        nonce, tag, payload = self._sessions2.encrypt(
            target.raw, content, data, time.monotonic())
        self._wake_sealing()                    # its echo is due in a while
        await self._route_outbound(
            Packet(1, DATA, 64, self._id.raw, target.raw, None, nonce, tag, payload),
            blocking=blocking)

    async def _send_application(self, target: NodeID, payload: bytes, *,
                                blocking: bool = True) -> bool:
        """On the session there is, v2 first. False when there is none."""
        if self._sessions2.has(target.raw):
            await self._send_in_session(target, table.APPLICATION, payload,
                                        blocking=blocking)
            return True
        session = self._e2e_sessions.get(target)
        if session is None or not self._may_speak_v1(target):
            return False
        await self._route_outbound(
            Packet.create_encrypted(DATA, self._id.raw, target.raw, payload, session),
            blocking=blocking)
        self._ask_for_v2(target)
        return True

    async def _flush_pending(self, target: NodeID) -> None:
        """What waited for a session, on the one that opened."""
        for payload in self._e2e_pending_data.pop(target, []):
            await self._send_application(target, payload, blocking=False)
        self._persist_state()

    # -- opening ------------------------------------------------------------

    def _speaks_v1_only(self, target: NodeID) -> bool:
        """Known not to answer in v2: it did not lately, or our own link to it is
        a v1 one."""
        at = self._v1_only.get(target)
        if at is not None and time.monotonic() - at < _V2_AGAIN:
            return True
        links = self._direct_links_to(target)
        return bool(links) and all(peer.sealed is None for peer in links)

    def _note_v1_only(self, target: NodeID) -> None:
        self._v1_only.pop(target, None)
        while len(self._v1_only) >= _V1_KNOWN_MAX:
            self._v1_only.popitem(last=False)
        self._v1_only[target] = time.monotonic()

    def _ask_for_v2(self, target: NodeID) -> None:
        """While v1 carries the conversation, see whether v2 would by now."""
        if self._speaks_v1_only(target) or self._sessions2.connecting(target.raw):
            return
        self._note_v1_only(target)              # until it answers
        self._spawn_bounded(self._send_outs(
            self._sessions2.connect(target.raw, time.monotonic())))
        self._wake_sealing()

    async def _open_session(self, target: NodeID) -> None:
        """Start, or start again, towards a session: v2, and v1 as well once v2
        has had its chance. Called again until there is one."""
        now = time.monotonic()
        v1 = self._may_speak_v1(target) and not any(
            peer.sealed is not None for peer in self._direct_links_to(target))
        v1_now = v1 and self._speaks_v1_only(target)
        self._e2e_attempt[target] = now
        if not v1_now:
            asked = self._v2_asked.setdefault(target, now)
            while len(self._v2_asked) > _V1_KNOWN_MAX:
                self._v2_asked.popitem(last=False)
            await self._send_outs(self._sessions2.connect(target.raw, now),
                                  blocking=True)
            self._wake_sealing()
            v1_now = v1 and now - asked >= _V1_AFTER
        if v1_now and target not in self._e2e_sessions:
            await self._initiate_e2e_handshake(target)

    def _session_retry(self, target: NodeID) -> float:
        """Seconds between two calls of ``_open_session`` for one target."""
        if self._may_speak_v1(target) and target in self._v2_asked:
            return min(_V1_AFTER, _E2E_RETRY_INTERVAL)
        return _E2E_RETRY_INTERVAL

    # -- receiving ----------------------------------------------------------

    async def _handle_session_message(self, peer, packet: Packet) -> None:
        """A handshake step of v2, in the packet v1 relays carry."""
        src = NodeID(packet.src_id)
        if src.raw in self._registry.banned_ids():
            return
        try:
            done = self._sessions2.on_handshake(
                src.raw, packet.payload, self._rate_key(peer), time.monotonic(),
                direct=peer.sealed is not None and peer.authenticated_id == src)
        except Refused as exc:
            self._log_throttled(("session", str(exc)), "session handshake dropped",
                                topic="handshake", reason=str(exc))
            return
        await self._send_outs(done.out)
        self._wake_sealing()
        if done.opened is not None:
            self._session_opened(src, done.opened)
            await self._flush_pending(src)

    def _session_opened(self, src: NodeID, who) -> None:
        self._v1_only.pop(src, None)
        self._v2_asked.pop(src, None)
        self._e2e_attempt.pop(src, None)
        self._e2e_drop_attempts(src)
        self._routing.add(src, [], who.pub)
        self._network_rev += 1                  # the list of known sessions
        self._wake_state_writer()
        self._note_change("nodes")
        self._invites_session_opened(src, who)

    async def _handle_session_data(self, peer, packet: Packet) -> bool:
        """True when the packet was one of v2's, whatever came of it."""
        now = time.monotonic()
        src = NodeID(packet.src_id)
        try:
            done = self._sessions2.on_data(src.raw, packet.nonce, packet.tag,
                                           packet.payload, now)
        except table.UnknownSession:
            return False
        except Refused:
            return True
        await self._send_outs(done.out)
        if done.content == table.APPLICATION:
            self._deliver(src, done.data)
        elif done.content == table.GOV:
            await self._handle_session_gov(src, done.data)
        elif done.content == table.INVITATION:
            await self._handle_invitation_message(src, done.data)
        elif done.content == table.MEETING:
            self._on_meeting(src, self._session_key_hash(src), done.data)
        return True

    async def _repair_session(self, peer, src: NodeID) -> None:
        """Data for a session we do not have: the other end does, so make one."""
        outs = self._sessions2.repair(src.raw, self._rate_key(peer), time.monotonic())
        await self._send_outs(outs)
        if outs:
            self._wake_sealing()

    async def _handle_session_gov(self, src: NodeID, data: bytes) -> None:
        try:
            renew = isinstance(docs.parse_gov(data), docs.Renew)
        except Refused:
            return
        if renew:
            return await self._renew_for(src)
        async def reply(message) -> None:
            await self._send_in_session(src, table.GOV, message.encode(),
                                        blocking=False)
        for message in self._on_gov(self._gov_budget_of(src), data, None, reply):
            await reply(message)

    def _gov_budget_of(self, src: NodeID) -> list:
        budget = self._gov_budgets.setdefault(src, [0.0, 0.0])
        self._gov_budgets.move_to_end(src)
        while len(self._gov_budgets) > _V1_KNOWN_MAX:
            self._gov_budgets.popitem(last=False)
        return budget

    async def _renew_for(self, src: NodeID) -> None:
        kh = self._session_key_hash(src)
        if kh is None:
            return
        now = int(time.time())
        try:
            held = self._registry.member_of(kh, now)
            member = self._registry.renew(self._identity, kh, now)
        except NotAllowed:
            return
        if member != held:
            if not await self._keep_network():
                return
            self._pass_on(docs.MEMBER, member.raw)
        await self._send_in_session(src, table.GOV,
                                    docs.Put(docs.MEMBER, member.raw).encode(),
                                    blocking=False)

    def _session_key_hash(self, src: NodeID) -> bytes | None:
        """The full name of who holds the session: proved when it was made."""
        pub = self._sessions2.key_of(src.raw)
        return key_hash(pub) if pub else None

    async def _ask_renewal(self) -> None:
        """Our membership is half used, or rests on a host's word: ask for a
        lasting one, of the node that invited us first."""
        now, reg = int(time.time()), self._registry
        own = reg.own_credential(now)
        if own is None:
            return
        if own.kind == docs.PROVISIONAL:
            asked = [own.grant.issuer]
            message = docs.Put(docs.ADMIT, docs.pack_admission(own.grant, own.admit))
        elif reg.wants_renewal(now):
            asked = [key_hash(pub) for pub in reg.inviters()]
            message = docs.Renew()
        else:
            return
        targets = [NodeID(kh[:20]) for kh in asked if kh != reg.own]
        ready = [t for t in targets if self._sessions2.has(t.raw)]
        for target in ready[:1]:
            await self._send_in_session(target, table.GOV, message.encode(),
                                        blocking=False)
        if not ready:
            for target in targets[:3]:
                await self._send_outs(self._sessions2.connect(
                    target.raw, time.monotonic()))

    # -- time ----------------------------------------------------------------

    async def _sessions_pass(self, now: float) -> None:
        outs = self._sessions2.tick(now)
        if outs:
            await self._send_outs(outs)

    def _judge_sessions_again(self) -> None:
        for raw in self._sessions2.rejudge(time.monotonic()):
            self._note_change("nodes")
        for target in list(self._e2e_sessions):
            if not self._may_speak_v1(target):
                del self._e2e_sessions[target]
                self._persist_state()
        for raw in self._registry.banned_ids():
            self._sessions2.forget(raw)


__all__ = ["SessionsMixin"]
