"""
The key exchange of protocol v2 on a link, and the life of a sealed one (§3, §5, §6).

The exchange itself is :mod:`src.proto2.exchange` and the frames
:mod:`src.proto2.sealed`, neither of which sends anything. Here is what a node
adds: when to start, whom to refuse, how long to wait, and the one loop that
gives them the time.

An exchange that fails ends its link: nothing it did is kept. The one exception
is a medium where anybody can throw bytes at a port (``ORDERED`` is false): a
message that does not open there is dropped, or one forged packet would end the
exchange of somebody else.
"""
from __future__ import annotations

import asyncio
import time

from .. import features
from ..conduct import REFUSED_HERE
from ..ip_utils import source_key
from ..node_id import NodeID
from ..packet import Packet
from ..proto2 import documents as docs
from ..proto2 import exchange as ex
from ..proto2.registry import Reason
from ..proto2.sealed import SealedLink
from ..proto2.sessions import _Rate
from ..proto2.wire import Refused, key_hash
from ..transports import medium
from .constants import (V2_EXCHANGE_SECONDS, V2_INIT_PER_SOURCE, V2_INIT_WINDOW,
                        _is_ip_address)
from .messages import LINK2

_NOBODY = bytes(20)
_REFUSAL_LINGER = 0.5       # seconds a refusal is given to leave before the close

_WHY = {
    ex.R_BUSY: "the other node is busy",
    ex.R_NOT_EXPECTED: "another node answers at this address",
    ex.R_NO_INVITE: "it has no such invitation: it expired, was withdrawn, or "
                        "never was",
    ex.R_USED: "this invitation was already used by another machine",
    ex.R_BANNED: "this machine is banned from the network",
    ex.R_NOT_MEMBER: "it does not recognise this machine as a member",
    ex.R_TOO_OLD: "it no longer accepts this version",
    ex.R_REFUSED: "it refuses this machine for a while",
}
_CODES = {Reason.BANNED: ex.R_BANNED}


class LinkExchange:
    """One exchange under way on a link."""

    __slots__ = ("side", "started", "join", "hosted", "opening", "held", "who",
                 "verdict")

    def __init__(self, side, join=None) -> None:
        self.side = side                    # exchange.Client or exchange.Server
        self.started = time.monotonic()
        self.join = join                    # the joiner's invitation, client only
        self.hosted = None                  # the one we host, server only
        self.opening: SealedLink | None = None      # client: before WELCOME
        self.held: list[Packet] = []
        self.who = None
        self.verdict = None


class SealingMixin:
    """The part of ``MeshNode`` that makes links sealed ones."""

    def _init_sealing(self) -> None:
        self._sealing_task: asyncio.Task | None = None
        self._sealing_wakeup = asyncio.Event()
        self._init_rate = _Rate(V2_INIT_PER_SOURCE, V2_INIT_WINDOW)

    # -- small things -------------------------------------------------------

    def _step_packet(self, payload: bytes) -> Packet:
        """The identities are inside: outside there is nobody."""
        return Packet.create(LINK2, _NOBODY, _NOBODY, payload, ttl=1)

    def _end_exchange(self, peer, why: str, *, refusal: int | None = None) -> None:
        """It failed: say so when there is somebody proved to say it to, and close."""
        peer.refusal, peer.refusal_code = why, refusal
        self._note_refusal(why, peer)
        if peer in self._peers:
            self._peers.remove(peer)
            self._note_change("links")
        self._spawn_closing(self._safe_stop_peer(peer, why))

    async def _refuse(self, peer, code: int) -> None:
        """Tell them, then close. Sealed once somebody proved something; before
        that only for the reasons that are a hint for a display."""
        self._note_refusal(REFUSED_HERE if code == ex.R_REFUSED
                           else _WHY[code] + " (said to it)", peer)
        if peer in self._peers:
            self._peers.remove(peer)

        async def _last_word() -> None:
            try:
                async with asyncio.timeout(_REFUSAL_LINGER):
                    await peer.send(self._step_packet(ex.encode_refuse(code)))
            except Exception:                   # noqa: BLE001 — closing anyway
                pass
            await asyncio.sleep(_REFUSAL_LINGER)
            await self._safe_stop_peer(peer, _WHY[code])
        self._spawn_closing(_last_word())

    def _note_refusal(self, why: str, peer) -> None:
        who = peer.authenticated_id or peer.expected_id
        self._refuse_handshake_from(who.raw if who else b"", why)

    # -- the client ---------------------------------------------------------

    async def _start_exchange(self, peer, challenge: bytes) -> None:
        if peer.exchange is not None or peer.authenticated_id is not None:
            return
        expected = peer.expected_id.raw if peer.expected_id is not None else None
        join = peer.invitation
        client = ex.Client(self._identity, ex.LINK, challenge, expected=expected,
                           join=(join.ref, join.k_inv) if join else None)
        peer.exchange = LinkExchange(client, join)
        self._wake_sealing()
        await peer.send(self._step_packet(client.init))

    async def _on_resp(self, peer, going: LinkExchange, msg: bytes) -> None:
        who = going.side.on_resp(msg)
        peer.answered_as = NodeID.from_public_key(who.pub)
        if self._conduct.refused(peer.answered_as):
            raise ex.Denied(REFUSED_HERE)
        if peer.proof is not None:              # a witness: that was the question
            if not peer.proof.done.done():
                peer.proof.done.set_result(True)
            return
        if going.join is not None:
            credential, params = self._answer_host(peer, going.join, who)
        else:
            verdict = going.verdict = self._judge(who.pub, who.credential)
            if not verdict.ok:
                raise ex.Denied(f"the node there is not a member: "
                                f"{verdict.reason.value}", ex.R_NOT_MEMBER)
            stranger = verdict.reason is Reason.LEGACY or verdict.offered is not None
            credential = self._own_credential(v1=stranger and not
                                              self._known_to(who.credential))
            params = self._link_params(peer, to=peer.answered_as)
        going.who = who
        fin = going.side.finish(credential, params)
        # Before FIN leaves: WELCOME may be back before the send returns.
        going.opening = SealedLink(going.side.root_key, True, peer.ordered)
        peer.opening = going.opening
        await peer.send(self._step_packet(fin))

    def _known_to(self, credential: bytes) -> bool:
        """Does the node that shows this credential hold our own network?"""
        try:
            theirs = docs.Credential.parse(credential).authority
        except Refused:
            return False
        return theirs is not None and theirs.net == self._registry.net

    async def _on_welcome(self, peer, going: LinkExchange, msg: bytes) -> None:
        params, update, bundle = ex.parse_welcome(msg, going.join is not None)
        going.who = going.who._replace(params=params)
        if going.join is not None:
            # Writes to disk: nothing sent on this link is read meanwhile.
            await self._accept_bundle(peer, going, bundle)
        elif update:
            self._take_update(update)
        peer.sealed, peer.opening = going.opening, None
        if going.join is not None:
            # First: this link may be a second one to that node, and closed next.
            await peer.send(self._step_packet(ex.JOINED))
        if going.join is None and not self._judged_since(going):
            raise ex.Denied("the node there is no longer a member", ex.R_NOT_MEMBER)
        self._sealed_up(peer, going, "our exchange was answered")
        for packet in going.held:
            await self._handle_packet(peer, packet)

    def _take_update(self, update: bytes) -> None:
        """The MEMBER a verifier held for us and we did not (§4.3, step 4)."""
        try:
            given = docs.Credential.parse(update)
        except Refused:
            return
        if given.kind != docs.DIRECT:
            return
        now, news = int(time.time()), False
        for kind, doc in ((docs.AUTHORITY, given.authority),
                          (docs.MEMBER, given.member)):
            done = self._registry.absorb(kind, doc.raw, now)
            news = news or done.new
            if done.offered is not None:
                self._consider_network(done.offered)
        if news:
            self._network_changed()

    # -- the server ---------------------------------------------------------

    async def _on_init(self, peer, msg: bytes) -> None:
        server = ex.Server(self._identity, ex.LINK, peer.pending_challenge)
        try:
            info = server.on_init(msg, self._id.raw)
        except ex.Denied as exc:
            if exc.code is not None:
                return await self._refuse(peer, exc.code)
            raise
        # Counted once it repeated our challenge, so once somebody reads what we
        # send there: a forged source would spend the allowance of its owner.
        now = time.monotonic()
        source = source_key(medium.remote_ip(peer.transport)) or b"link"
        if self._init_rate.full(source, now):
            raise ex.Denied("too many exchanges from one address")
        self._init_rate.add(source, now)
        going = LinkExchange(server)
        k_inv = None
        if info.mode == ex.JOIN:
            going.hosted = self._hosted_invitation(info.ref)
            if going.hosted is None:
                return await self._refuse(peer, ex.R_NO_INVITE)
            k_inv = going.hosted.k_inv
        peer.exchange = going
        self._wake_sealing()
        await peer.send(self._step_packet(server.respond(
            self._own_credential(), ex.SILENT, k_inv)))

    async def _on_fin(self, peer, going: LinkExchange, msg: bytes) -> None:
        who = going.who = going.side.on_fin(msg)
        # From here on they proved an identity, or the code: answers are sealed.
        peer.sealed = SealedLink(going.side.root_key, False, peer.ordered)
        their_id = NodeID.from_public_key(who.pub)
        if self._conduct.refused(their_id):
            return await self._refuse(peer, ex.R_REFUSED)
        update, bundle = b"", None
        if going.hosted is not None:
            try:
                bundle, given = await self._admit_joiner(going.hosted, who)
                going.who = who._replace(credential=given)
            except ex.Denied as exc:
                return await self._refuse(peer, exc.code or ex.R_NO_INVITE)
            going.verdict = None
        else:
            verdict = going.verdict = self._judge(who.pub, who.credential)
            if not verdict.ok:
                self._note_unrecognised(
                    who, medium.remote_ip(peer.transport) or "")
                return await self._refuse(peer, _CODES.get(verdict.reason,
                                                           ex.R_NOT_MEMBER))
            if verdict.handover is not None:
                update = docs.Credential(docs.DIRECT, self._registry.authority,
                                         member=verdict.handover).encode()
        # Before anything else, the collapse of duplicates above all: v1 once
        # closed the very link this answer was on.
        await peer.send(self._step_packet(ex.encode_welcome(
            self._link_params(peer, to=their_id), update, bundle)))
        if going.hosted is None and not self._judged_since(going):
            return self._end_exchange(peer, "it is no longer a member")
        self._sealed_up(peer, going, "answered its exchange")

    # -- both ---------------------------------------------------------------

    def _link_params(self, peer, joiner_mac: bytes | None = None, *,
                     to: NodeID | None = None) -> bytes:
        """``to`` is who proved to be there, a member: only they are told which
        version runs here, and only when they are among those it is shown to."""
        seen = medium.remote_ip(peer.transport)
        shown = to is not None and self.shows_version_to(to.raw)
        return ex.encode_params(
            features.SPOKEN, seen if seen and _is_ip_address(seen) else None,
            joiner_mac, self.running_version if shown else None)

    async def _handle_link2(self, peer, packet: Packet) -> None:
        """One step. ``packet`` came sealed whenever the link is."""
        msg, going = packet.payload, peer.exchange
        if not msg or peer not in self._peers:
            return
        step = msg[0]
        try:
            if peer.authenticated_id is not None:
                await self._on_sealed_step(peer, step, msg)
            elif peer.is_client_side:
                await self._on_client_step(peer, going, step, msg)
            elif step == ex.S_INIT and going is None and peer.pending_challenge:
                await self._on_init(peer, msg)
            elif step == ex.S_FIN and going is not None and peer.sealed is None:
                await self._on_fin(peer, going, msg)
        except ex.Denied as exc:
            self._end_exchange(peer, str(exc), refusal=exc.code)
        except Refused as exc:
            if peer.ordered:
                self._end_exchange(peer, str(exc))
        except Exception as exc:                # noqa: BLE001 — a fault of ours
            self._note_fault("a step of a key exchange", exc)
            if peer.authenticated_id is None:
                self._end_exchange(peer, "a fault of ours")

    async def _on_client_step(self, peer, going, step: int, msg: bytes) -> None:
        if going is None:
            return
        sealed = going.opening is not None
        if step == ex.S_RESP and not sealed:
            await self._on_resp(peer, going, msg)
        elif step == ex.S_WELCOME and sealed:
            await self._on_welcome(peer, going, msg)
        elif step == ex.S_REFUSE:
            code = ex.parse_refuse(msg)
            # Unsealed, anybody on the path can have written it: on a stream it
            # ends this attempt and proves nothing, elsewhere it is not even that.
            peer.refusal, peer.refusal_code = _WHY[code], code
            if sealed or peer.ordered:
                self._end_exchange(peer, _WHY[code], refusal=code)

    async def _on_sealed_step(self, peer, step: int, msg: bytes) -> None:
        if peer.sealed is None:
            return
        if step == ex.S_JOINED and msg == ex.JOINED:
            hosted = peer.exchange.hosted if peer.exchange else None
            if hosted is not None:
                await self._joiner_arrived(peer, hosted)
                self._collapse_redundant_links(peer)    # held back until now
            return
        if step in (ex.S_WELCOME, ex.S_REFUSE):
            return
        for payload in peer.sealed.on_link2(msg, time.monotonic()):
            await peer.send(self._step_packet(payload))

    def _sealed_up(self, peer, going: LinkExchange, how: str) -> None:
        who = going.who
        their_id = NodeID.from_public_key(who.pub)
        if self._conduct.refused(their_id):     # since it was asked, on another link
            return self._end_exchange(peer, REFUSED_HERE)
        peer.pending_challenge = None
        peer.authenticated_id = their_id
        peer.dsa_pub, peer.credential = who.pub, who.credential
        peer.session = peer.sealed
        peer.judge_at = going.verdict.expires_at if going.verdict else None
        # Signed, and so the record that counts: CAPABILITIES is not sent here.
        peer.features = who.params.features
        peer.agreed = features.agree(who.params.features)
        peer.version, peer.release = who.params.version, who.params.release
        self._registry.connected.add(key_hash(who.pub))
        self._v1_only.pop(peer.authenticated_id, None)
        self._link_is_up(peer, how)
        if who.params.address:
            self._learn_observed(peer, who.params.address)
        self._spawn_bounded(self._gov_have(peer))
        self._wake_sealing()

    # -- time ----------------------------------------------------------------

    def _ensure_sealing(self) -> None:
        if self._sealing_task is None or self._sealing_task.done():
            self._sealing_task = asyncio.create_task(self._sealing_loop())

    def _wake_sealing(self) -> None:
        self._sealing_wakeup.set()

    async def _stop_sealing(self) -> None:
        task, self._sealing_task = self._sealing_task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _sealing_busy(self) -> bool:
        return (bool(self._sessions2.peers()) or bool(self._v2_asked)
                or self._invites_busy()
                or any(p.sealed is not None or p.exchange is not None
                       for p in self._peers))

    async def _sealing_loop(self) -> None:
        """New keys, exchanges that never finished, session echoes and the lists
        of members: once a second while there is one to look after, and
        not at all otherwise."""
        job = self._activity.register(
            "sealing", "renews link and session keys, and compares the lists of "
            "members and bans with the neighbours", "a sealed link or a session opened")
        while self._running:
            self._sealing_wakeup.clear()
            if not self._sealing_busy():
                await self._sealing_wakeup.wait()
                continue
            job.ran()
            try:
                await self._sealing_pass(time.monotonic())
            except Exception as exc:            # noqa: BLE001 — never stops the loop
                self._note_fault("the sealing pass", exc)
            await asyncio.sleep(1.0)

    async def _sealing_pass(self, now: float) -> None:
        for peer in list(self._peers):
            going = peer.exchange
            if peer.authenticated_id is None:
                if going is not None and now - going.started >= V2_EXCHANGE_SECONDS:
                    self._end_exchange(
                        peer, "the exchange was not finished in time")
                continue
            if peer.sealed is None:
                continue
            try:
                payloads = peer.sealed.tick(now)
            except Refused as exc:
                self._end_link(peer, str(exc))
                continue
            for payload in payloads:
                # A link too full to take it is asked again in a second.
                self._spawn_bounded(self._send_step(peer, payload))
        self._registry.connected = {key_hash(p.dsa_pub) for p in self._peers
                                    if p.sealed is not None and p.dsa_pub}
        self._init_rate.purge(now)
        for target, asked in list(self._v2_asked.items()):
            if target not in self._e2e_pending_data:
                del self._v2_asked[target]
        await self._sessions_pass(now)
        await self._gov_pass(now)
        await self._invites_pass(now)

    async def _send_step(self, peer, payload: bytes) -> None:
        try:
            await peer.send(self._step_packet(payload))
        except Exception:                       # noqa: BLE001 — sent again by tick
            pass


__all__ = ["LinkExchange", "SealingMixin"]
