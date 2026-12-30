"""
Who belongs to the network, as the node lives it (protocol v2, §4 and §9).

:class:`src.proto2.registry.Registry` decides; this gives it the time, the disk
and the links, and acts on what it says. Nothing here opens a link or a session:
that is ``sealing.py`` and ``sessions.py``.
"""
from __future__ import annotations

import asyncio
import json
import random
import time

from .. import alerts, faults
from ..conduct import FALSE_RECORD
from ..network_store import NetworkStore
from ..node_id import NodeID
from ..packet import Packet
from ..proto2 import documents as docs
from ..proto2.codes import network_mark
from ..proto2.compare import Names
from ..proto2.registry import (HAVE_ORDER, Alert, NotAllowed, Registry,
                               clean_name, may_adopt_first)
from ..proto2.wire import Later, Refused, key_hash
from .codecs import _decode_chain, _encode_chain
from .constants import (V2_GOV_INTERVAL, V2_GOV_VERIFY_PER_SECOND,
                        V2_ORPHAN_SECONDS, _BROADCAST_ID)
from .messages import GOV

# Documents sent in answer to one HAVE. The one who lacks more asks again.
_PUTS_PER_HAVE = 64
_ASK_AGAIN = 3.0            # seconds after something new came, before a new HAVE
_WAITING_MAX = 64           # networks met and not adopted; keys not recognised

# The order a person reads members in: who decides, then everybody else.
_ROLES = ("root", "inviter", "retired", "member", "provisional", "banned")

# A console in another language finds its own sentence by the alert's key:
# `console.alert.<what follows "network:">` in the catalogues.
_ALERTS = {
    Alert.AUTHORITY_CONFLICT: "the network's root key signed two different "
                              "decisions under one number: a restored backup, or a theft",
    Alert.BANS_FULL: "the list of banned machines is full",
    Alert.LIFTS_FULL: "the list of lifted bans is full",
    Alert.SECOND_SUBJECT: "two machines used the same invitation",
}


def _now() -> int:
    return int(time.time())


class NetworkMixin:
    """The part of ``MeshNode`` that knows who is a member."""

    def _init_network(self, path: str | None) -> None:
        self._network_store = NetworkStore(path, self._identity) if path else None
        parts = self._network_store.load() if self._network_store else {}
        own = self._identity.dsa_public_key
        try:
            self._registry = (Registry.load(parts["registry"], own)
                              if parts.get("registry") else Registry(own))
        except Refused as exc:
            self._network_store.set_aside(str(exc))
            parts, self._registry = {}, Registry(own)
        self._network_parts = parts     # read by the other mixins at their start
        try:
            notes = json.loads(parts.get("notes") or b"{}")
        except ValueError:
            notes = {}
        self._network_notes: dict = notes if isinstance(notes, dict) else {}
        # What changed, what of it is on disk, what the disk refused (`_keep_network`).
        self._network_rev = self._network_saved = 0
        # Networks an AUTHORITY of which reached us, and that nothing here chose.
        self._network_offers: dict[bytes, docs.Authority] = {}
        # Keys proved to us that no document vouches for: {KH: (address, at)}.
        self._unrecognised: dict[bytes, tuple[str, int]] = {}
        self._judged_bans: frozenset[bytes] = self._registry.banned_ids()
        self._gov_next = 0.0
        self._names_held: dict[int, tuple[int, Names]] = {}     # kind: (rev, names)

    # -- on disk ------------------------------------------------------------

    @property
    def _network_dirty(self) -> bool:
        return self._network_rev != self._network_saved

    def _network_taken(self) -> tuple[int, dict[str, bytes]]:
        """Everything the network store saves, copied on the loop, and its number."""
        return self._network_rev, {"registry": self._registry.dump(),
                "hosted": self._hosted.dump(), "issued": self._issued_dump(),
                "known": b"".join(self._sessions2.known()),
                "notes": json.dumps(self._network_notes).encode()}

    def _write_network_now(self, taken: tuple | None = None) -> bool:
        """Whether what was taken is on disk, by this write or a later one."""
        rev, parts = self._network_taken() if taken is None else taken
        with self._disk_lock:
            # Two threads may come here in either order: never an older copy
            # over a newer one.
            if rev <= self._network_saved:
                return True
            try:
                if self._network_store is not None:
                    self._network_store.save(parts)
            except Exception as exc:            # noqa: BLE001 — the disk refused
                self._write_failed = True
                faults.note("writing the network store", exc)
                return False
            self._network_saved = rev
            return True

    def _network_changed(self) -> None:
        self._network_rev += 1
        self._wake_state_writer()
        self._note_change("network")

    async def _keep_network(self) -> bool:
        """On disk before a word of it leaves. False when the disk refused."""
        self._network_rev += 1
        return await asyncio.to_thread(self._write_network_now, self._network_taken())

    # -- v1, for as long as it is allowed (§9) ------------------------------

    def _may_speak_v1(self, node_id: NodeID | None) -> bool:
        """Whether v1 is still accepted, and with this node in particular."""
        if not self._registry.legacy_allowed:
            return False
        return node_id is None or not (
            node_id.raw in self._registry.committed_ids()
            or node_id.raw in self._registry.banned_ids())

    def _v1_roots(self) -> list[bytes]:
        return [bytes.fromhex(root) for root in self._cert_store.roots()]

    def _v1_chain_holds(self, chain_bytes: bytes, pub: bytes) -> bool:
        """Kind 0: a v1 chain that is the bearer's own, to a root we trust, with
        nobody banned in it. Never raises."""
        try:
            chain = _decode_chain(chain_bytes)
        except Exception:                       # noqa: BLE001 — hostile bytes
            return False
        if self._cert_store.verify_chain_of(NodeID.from_public_key(pub), chain) is None:
            return False
        banned = self._registry.banned_ids()
        if any(cert.subject_id.raw in banned for cert in chain):
            return False
        for cert in chain:
            self._cert_add(cert)
        return True

    def _own_credential(self, *, v1: bool = False) -> bytes:
        """What we show. ``v1``: to somebody whose network we do not know."""
        found = None if v1 else self._registry.own_credential(_now())
        if found is None:
            chain = self._cert_store.get_chain_to_root(self._id) or []
            found = docs.Credential(docs.LEGACY, chain=_encode_chain(chain))
        return found.encode()

    # -- judging ------------------------------------------------------------

    def _judge(self, pub: bytes, credential: bytes):
        """§4.3, with everything that follows from it but the links."""
        verdict = self._registry.judge(
            pub, credential, _now(), legacy=self._v1_chain_holds,
            trusted_v1_roots=self._v1_roots())
        for kind, raw in verdict.learned:
            self._pass_on(kind, raw)
            if kind == docs.ADMIT:
                self._admission_heard(raw)
        if verdict.adopted is not None:
            self._pass_on(docs.AUTHORITY, verdict.adopted.raw)
        if verdict.learned or verdict.adopted is not None:
            self._network_changed()
        self._raise_alerts(verdict.alerts)
        if verdict.offered is not None:
            self._consider_network(verdict.offered)
        if verdict.changed:
            self._judge_again_soon()
        return verdict

    def _raise_alerts(self, found) -> None:
        for alert in found:
            self.alert(f"network:{alert.value}", _ALERTS[alert],
                       level=alerts.ERROR, source="network")

    def _note_unrecognised(self, who, address: str = "") -> None:
        """A proved key no document vouches for. Listed when its own v1 chain or
        its MEMBER, expired or not, is of our network: whoever makes keys would
        otherwise push the one machine to recognise off the list."""
        try:
            shown = docs.Credential.parse(who.credential)
            chain = _decode_chain(shown.chain) if shown.kind == docs.LEGACY else []
        except Exception:                       # noqa: BLE001 — hostile bytes
            return
        kh, net = key_hash(who.pub), self._registry.net
        if net is None or not (
                self._cert_store.once_led_to(NodeID(kh[:20]), chain, net[:20])
                or self._registry.once_member(kh, shown)):
            return
        self._unrecognised.pop(kh, None)
        while len(self._unrecognised) >= _WAITING_MAX:
            del self._unrecognised[next(iter(self._unrecognised))]
        self._unrecognised[kh] = (address, _now())

    def _judge_again_soon(self) -> None:
        """Every link and session, once, after what is being handled now."""
        if self._judging_again:
            return
        self._judging_again = True
        # Not `_spawn_bounded`, which drops what is over its count: one at a time
        # is bound enough, and a pass that is dropped cuts nobody, ever.
        self._detach(self._judge_again())

    _judging_again = False

    async def _judge_again(self) -> None:
        self._judging_again = False
        banned = self._registry.banned_ids()
        for raw in banned - self._judged_bans:
            self._enforce_ban(NodeID(raw))
        self._judged_bans = banned
        now = time.monotonic()
        for peer in list(self._peers):
            if peer.authenticated_id is None:
                continue
            if peer.sealed is None:
                if not self._may_speak_v1(peer.authenticated_id):
                    self._end_link(peer, "version 1 is no longer accepted with it")
                continue
            verdict = self._judge(peer.dsa_pub, peer.credential)
            peer.judge_at = verdict.expires_at
            if verdict.ok:
                peer.orphan_until = None
            elif verdict.orphan and (peer.orphan_until is None
                                     or now < peer.orphan_until):
                # Its new MEMBER may be on its way over this very link.
                if peer.orphan_until is None:
                    peer.orphan_until = now + V2_ORPHAN_SECONDS
                    self._spawn_bounded(self._gov_have(peer))
            else:
                self._end_link(peer, f"no longer a member: {verdict.reason.value}")
        self._judge_sessions_again()
        self._note_change("nodes")

    def _judged_since(self, going) -> bool:
        """Still a member, now that its exchange ends: the other end chooses how
        long that takes, and nothing judges a link that is not up yet."""
        verdict = going.verdict = self._judge(going.who.pub, going.who.credential)
        return verdict.ok

    def _enforce_ban(self, subject: NodeID) -> None:
        if subject == self._id:
            self.alert("network:banned", "this machine was banned from the network",
                       level=alerts.ERROR, source="network")
            return
        self._withdraw_hosted_by(subject)
        held = self._cert_store.certs_for(subject)
        if any(cert.issuer_id == self._id for cert in held):
            self.console_revoke_member(subject.raw.hex())
        self._enforce_revocation(subject)

    # -- which network ------------------------------------------------------

    def _consider_network(self, authority: docs.Authority) -> None:
        """An AUTHORITY arrived and we have none: adopt it when only one answer
        is possible, ask otherwise (§9.2)."""
        if self._registry.authority is not None:
            return
        answer = may_adopt_first(authority, self._v1_roots(), self._id.raw)
        if answer == "yes":
            self._adopt_network(authority)
        elif answer == "ask":
            known = self._network_offers.get(authority.net)
            if known is None or known.epoch < authority.epoch:
                if known is None and len(self._network_offers) >= _WAITING_MAX:
                    return
                self._network_offers[authority.net] = authority
            self.alert("network:choose", "more than one network could be this "
                       "machine's: choose it on the Network page",
                       level=alerts.WARN, source="network")
            self._note_change("network")

    def _adopt_network(self, authority: docs.Authority) -> None:
        self._registry.adopt_first(authority)
        self._network_offers.clear()
        self.log("network adopted", source="network", topic="network",
                 network=clean_name(authority.network_name),
                 mark=network_mark(authority.net))
        self._network_changed()
        self._pass_on(docs.AUTHORITY, authority.raw)
        self._judge_again_soon()
        for peer in self._sealed_peers():
            self._spawn_bounded(self._gov_have(peer))

    # -- GOV (§4.5) ---------------------------------------------------------

    def _sealed_peers(self) -> list:
        return [p for p in self._peers
                if p.authenticated_id is not None and p.sealed is not None]

    async def _send_gov(self, peer, message) -> None:
        await peer.send(Packet.create(GOV, self._id.raw, _BROADCAST_ID,
                                      message.encode(), ttl=1))

    def _names_of(self, kind: int) -> Names:
        """What we hold of a kind, cut up once for each change of the registry."""
        rev, held = self._names_held.get(kind, (None, None))
        if rev != self._network_rev:
            held = Names(kind, self._registry.have(kind))
            self._names_held[kind] = self._network_rev, held
        return held

    async def _gov_have(self, peer, *, whole: bool = False) -> None:
        """Compare what we hold with a peer; what either lacks follows. Never
        raises. What goes out is a digest: the lists are the same nearly always.
        ``whole`` sends the names at once, for who waits for the answer: what we
        lack is then one round trip away, not two."""
        kinds = HAVE_ORDER if self._registry.authority else (docs.AUTHORITY,)
        try:
            for kind in kinds:
                names = self._names_of(kind)
                await self._send_gov(peer, names.whole() if whole else names.opening())
        except Exception:                       # noqa: BLE001 — the link went
            pass

    def _pass_on(self, kind: int, raw: bytes, exclude=None) -> None:
        for peer in self._sealed_peers():
            if peer is not exclude:
                self._spawn_bounded(self._put(peer, kind, raw))

    async def _put(self, peer, kind: int, raw: bytes) -> None:
        try:
            await self._send_gov(peer, docs.Put(kind, raw))
        except Exception:                       # noqa: BLE001 — the link went
            pass

    async def _handle_gov(self, peer, packet: Packet) -> None:
        if peer.sealed is None:
            return
        # Not awaited here: 64 documents are more than a slow link takes at once,
        # and this is its receive loop.
        answer = self._on_gov(peer.gov_budget, packet.payload, peer)
        if not answer:
            return
        # One task for a link, and as many answers waiting as there are lists:
        # HAVE costs its sender nothing, and each may ask for 64 documents.
        if len(peer.gov_answers) < len(HAVE_ORDER):
            peer.gov_answers.append(answer)
        if not peer.gov_answering:
            peer.gov_answering = True
            self._spawn_bounded(self._send_answers(peer))

    async def _send_answers(self, peer) -> None:
        try:
            while peer.gov_answers:
                for message in peer.gov_answers.popleft():
                    await self._send_gov(peer, message)
        except Exception:                       # noqa: BLE001 — the link went
            peer.gov_answers.clear()
        finally:
            peer.gov_answering = False

    def _on_gov(self, budget: list, payload: bytes, peer, reply=None) -> list:
        """One GOV message; what to answer. In a session ``peer`` is None, and
        ``reply`` sends there what can only be said later."""
        try:
            message = docs.parse_gov(payload)
        except Refused as exc:
            if peer is not None and not isinstance(exc, Later):
                self._charge_abuse(peer)
            return []
        if (isinstance(message, (docs.Sum, docs.Have)) and message.kind != docs.AUTHORITY
                and self._registry.authority is None):
            return []                           # nothing to compare it with yet
        if isinstance(message, docs.Sum):
            said = self._names_of(message.kind).answer_sum(message)
            return [] if said is None else [said]
        if isinstance(message, docs.Have):
            ours = self._names_of(message.kind)
            left = (name for name in ours.names if not message.covers(name))
            lacks = self._registry.missing_from(
                message.kind, {*message.names, *left}, _now(),
                key_hash(peer.dsa_pub) if peer is not None else None)
            if len(lacks) > _PUTS_PER_HAVE and message.kind != docs.AUTHORITY:
                # Not always the same ones: those it refuses would hide the rest.
                lacks = random.sample(lacks, _PUTS_PER_HAVE)
            puts = [docs.Put(kind, raw) for kind, raw in lacks[:_PUTS_PER_HAVE]]
            asked = ours.answer_have(message)
            return puts if asked is None else [asked, *puts]
        if not isinstance(message, docs.Put):
            return []                           # RENEW: only inside a session
        now = time.monotonic()
        budget[0] = min(V2_GOV_VERIFY_PER_SECOND * 4.0,
                        budget[0] + (now - budget[1]) * V2_GOV_VERIFY_PER_SECOND)
        budget[1] = now
        if budget[0] < 1:
            self._ask_again(peer)               # it will be offered again
            return []
        done = self._registry.absorb(message.kind, message.document, _now())
        budget[0] -= done.verified
        self._raise_alerts(done.alerts)
        if done.hostile and peer is not None:
            self._charge_abuse(peer, FALSE_RECORD)
        if done.offered is not None:
            self._consider_network(done.offered)
        if done.new:
            self._network_changed()
            self._pass_on(message.kind, message.document, exclude=peer)
            self._ask_again(peer)
        if done.changed or done.new and message.kind == docs.MEMBER:
            self._judge_again_soon()
        if message.kind == docs.ADMIT and not done.refused:
            self._admission_heard(message.document, reply)
        return []

    def _ask_again(self, peer) -> None:
        """Our lists compared once more in a moment: an answer is cut at
        ``_PUTS_PER_HAVE``, and what came over budget was dropped."""
        if peer is None or peer.gov_asked_at is not None:
            return
        peer.gov_asked_at = time.monotonic() + _ASK_AGAIN
        self._wake_sealing()

    async def _gov_pass(self, now: float) -> None:
        """Called about once a second by the sealing loop."""
        everybody = now >= self._gov_next
        if everybody:
            self._gov_next = now + V2_GOV_INTERVAL
        for peer in self._sealed_peers():
            if everybody or (peer.gov_asked_at is not None
                             and now >= peer.gov_asked_at):
                peer.gov_asked_at = None
                await self._gov_have(peer)
        if everybody:
            await self._ask_renewal()
        wall = _now()
        if any(p.judge_at is not None and wall >= p.judge_at
               or p.orphan_until is not None and now >= p.orphan_until
               for p in self._sealed_peers()) or self._sessions2.expired(wall):
            self._judge_again_soon()

    # -- what the operator decides ------------------------------------------

    def network_status(self) -> dict:
        """For the console and ``nmeshctl``. No secret in it."""
        reg, now = self._registry, _now()
        authority = reg.authority
        offers = [{"net": net.hex(), "name": clean_name(a.network_name),
                   "mark": network_mark(net)}
                  for net, a in self._network_offers.items()]
        if authority is None:
            others = self._other_v1_members()
            return {"adopted": False, "offers": offers, "legacy": bool(others),
                    "known": self._named(others),
                    "other_root": self._leading_v1_root(),
                    "is_root": False, "may_invite": False}
        own = reg.own
        ends = {member.subject: member.expires_at for member in reg.members(now)}
        # A retired node is listed until the root drops it, member or not: what
        # it signed still counts, and only the root can end that.
        roles = {kh: "inviter" if authority.in_office(kh) else "retired"
                 for kh in authority.by_hash if not reg.is_banned(kh)}
        roles[authority.net] = "root"
        members = [self._member_row(kh, roles.get(kh, "member"), ends.get(kh))
                   for kh in {**roles, **ends}]
        # In on one machine's word, who may have made them up: shown with it.
        members += [{**self._member_row(kh, "provisional", until),
                     "host": self.pseudo_of(NodeID(host[:20])) or host[:20].hex()}
                    for kh, (host, until) in reg.provisional(now).items()
                    if kh not in roles]
        credential = reg.own_credential(now)
        return {
            "adopted": True, "offers": offers, "net": authority.net.hex(),
            "name": clean_name(authority.network_name),
            "mark": network_mark(authority.net), "epoch": authority.epoch,
            "legacy_allowed": authority.legacy_allowed,
            "member_days": authority.member_days,
            "is_root": own == authority.net, "may_invite": authority.in_office(own),
            "banned": reg.is_banned(own),
            "membership": credential.kind if credential else None,
            "inviters": len(reg.inviters()),
            "members": sorted(members, key=self._reading_order),
            "bans": sorted((self._member_row(kh, "banned", None)
                            for kh in reg.banned()), key=self._reading_order),
            "committed": reg.is_committed(own),
            # Machines only a version-1 certificate speaks for: still to be let in.
            "known": self._named(self._only_in_v1()) if authority.legacy_allowed else [],
            "not_ready": sorted(kh.hex() for kh in reg.not_ready(now)),
            "unrecognised": [{"key": kh.hex(), "address": address, "at": at}
                             for kh, (address, at) in self._unrecognised.items()],
        }

    @staticmethod
    def _reading_order(row: dict) -> tuple:
        """By role, then by name, those without one last."""
        return (_ROLES.index(row["role"]), not row["name"], row["name"].casefold(),
                row["node"])

    def _named(self, nodes) -> list[dict]:
        return sorted(({"node": node.raw.hex(), "name": self.pseudo_of(node)}
                       for node in nodes),
                      key=lambda row: (not row["name"], row["name"].casefold(),
                                       row["node"]))

    def _member_row(self, kh: bytes, role: str, expires_at: int | None) -> dict:
        node, authority = NodeID(kh[:20]), self._registry.authority
        return {"key": kh.hex(), "node": node.raw.hex(), "role": role,
                # Still on the root's list with no office, a banned one included.
                "retired": kh in authority.by_hash and kh != authority.net
                and not authority.in_office(kh),
                "name": self.pseudo_of(node), "expires_at": expires_at,
                "committed": self._registry.is_committed(kh),
                "self": node == self._id}

    def _other_v1_members(self) -> dict[NodeID, bytes]:
        """The nodes we know a v1 certificate of, and their keys, ourselves and
        the revoked left out."""
        found = {}
        for node_id in self._cert_store.subjects():
            if node_id != self._id and self._cert_store.get_chain_to_root(node_id):
                found[node_id] = self._cert_store.certs_for(node_id)[0].subject_pub
        return found

    def _only_in_v1(self) -> list[NodeID]:
        """The machines only a version-1 certificate lets in today, one whose
        membership ran out included."""
        reg = self._registry
        moved = reg.in_now(_now()) | set(reg.banned())
        return [node for node, pub in self._other_v1_members().items()
                if key_hash(pub) not in moved]

    def _leading_v1_root(self) -> str | None:
        """The root our own v1 chain leads to, when it is not ourselves."""
        chain = self._cert_store.get_chain_to_root(self._id) or []
        root = chain[-1].subject_id if chain else self._id
        return None if root == self._id else root.raw.hex()

    async def create_network(self, name: str, members=()) -> dict:
        """Make this node the root of its network (§9.2). ``members`` are the
        NodeIDs, in hex, the operator recognised among the v1 members.

        A node that never had a neighbour starts a network with no v1 in it."""
        other = self._leading_v1_root()
        if other is not None:
            raise NotAllowed(f"this machine belongs to the network of {other[:16]}: "
                             "create it there", why="elsewhere")
        if self._registry.authority is not None:
            raise NotAllowed("this machine already belongs to a network",
                             why="has_network")
        known = self._other_v1_members()
        wanted = {str(m).lower() for m in members}
        if wanted - {n.raw.hex() for n in known}:
            raise NotAllowed("one of these machines is not known here",
                             why="unknown")
        now = _now()
        out = self._registry.sign_authority(
            self._identity, now, network_name=name, legacy_allowed=bool(known))
        for node_id, pub in known.items():
            if node_id.raw.hex() in wanted:
                out.insert(0, (docs.MEMBER, self._registry.sign_member(
                    self._identity, key_hash(pub), now)))
        return await self._publish(out)

    async def _publish(self, signed) -> dict:
        """Written first, then spread, then applied here."""
        kept = await self._keep_network()
        for kind, doc in signed:
            self._pass_on(kind, doc.raw)
        self._judge_again_soon()
        self._note_change("network")
        return {"ok": True, "on_disk": kept, "documents": len(signed)}

    async def _latest_word(self) -> None:
        """Before signing a number: what the others hold, or a restored backup
        signs what everybody ignores (§4.2)."""
        peers = self._sealed_peers()
        for peer in peers:
            await self._gov_have(peer, whole=True)
        if peers:
            await asyncio.sleep(1.0)

    def _key(self, text: str) -> bytes:
        """A machine as the operator names it: its key's hash, or its NodeID when
        we hold its key's hash from a document."""
        try:
            raw = bytes.fromhex(str(text))
        except ValueError:
            raise NotAllowed("not the identifier of a machine",
                             why="unknown") from None
        if len(raw) == 32:
            return raw
        if len(raw) == 20:
            for kh in self._registry.known_keys():
                if kh[:20] == raw:
                    return kh
            entry = self._routing.get(NodeID(raw))
            if entry is not None and entry.dsa_pub:
                return key_hash(entry.dsa_pub)
            # Known by its version-1 certificate alone, and perhaps switched off.
            for cert in self._cert_store.certs_for(NodeID(raw)):
                return key_hash(cert.subject_pub)
        raise NotAllowed("this machine is not known here", why="unknown")

    def _pub(self, text: str) -> bytes:
        kh = self._key(text)
        entry = self._routing.get(NodeID(kh[:20]))
        if entry is not None and entry.dsa_pub and key_hash(entry.dsa_pub) == kh:
            return entry.dsa_pub
        for peer in self._peers:
            if peer.dsa_pub and key_hash(peer.dsa_pub) == kh:
                return peer.dsa_pub
        for cert in self._cert_store.certs_for(NodeID(kh[:20])):
            if key_hash(cert.subject_pub) == kh:
                return cert.subject_pub
        raise NotAllowed("its public key is not known here: connect to it first",
                         why="no_key")

    async def ban_member(self, who: str, reason: int = 0, *, lift: bool = False) -> dict:
        await self._latest_word()
        kh, reg = self._key(who), self._registry
        if lift and reg.own == reg.net:
            signed = reg.sign_lift(self._identity, kh, _now())
        else:
            signed = [(docs.BAN, reg.sign_ban(self._identity, kh, _now(),
                                              reason=reason, lift=lift))]
        return await self._publish(signed)

    async def accept_member(self, who: str) -> dict:
        """Sign for a key by the operator's own decision: an unrecognised one, or
        one whose inviter is gone."""
        kh = self._key(who)
        member = self._registry.sign_member(self._identity, kh, _now())
        self._unrecognised.pop(kh, None)
        return await self._publish([(docs.MEMBER, member)])

    async def change_authority(self, *, designate=(), retire=(), remove=(), drop=(),
                               keep=(), name: str | None = None,
                               member_days: int | None = None,
                               legacy_allowed: bool | None = None,
                               given_up=()) -> dict:
        """The root's next decision. ``keep`` names the members of a removed node
        that the operator recognises: they are signed for before it falls.

        Closing version 1 cuts off whoever has not moved. ``given_up`` names
        them, those known by a version-1 certificate alone too: one that showed
        up since the operator looked is not in it, and the closing is refused."""
        await self._latest_word()
        reg, now, signed = self._registry, _now(), []
        given_up = {self._key(w) for w in given_up}
        if legacy_allowed is False and reg.legacy_allowed:
            left = [node for node in self._only_in_v1()
                    if self._key(node.raw.hex()) not in given_up]
            if left:
                raise NotAllowed(f"{len(left)} known by a version 1 certificate "
                                 "alone would be cut off", why="cuts_off")
        for who in keep:
            signed.append((docs.MEMBER, reg.sign_member(
                self._identity, self._key(who), now)))
        signed += reg.sign_authority(
            self._identity, now, network_name=name, member_days=member_days,
            legacy_allowed=legacy_allowed, designate=[self._pub(w) for w in designate],
            retire=[self._key(w) for w in retire], remove=[self._key(w) for w in remove],
            drop=[self._key(w) for w in drop], given_up=given_up)
        return await self._publish(signed)

    def network_falls_with(self, who: str) -> dict:
        members, bans = self._registry.falls_with(self._key(who), _now())
        return {"members": [self._member_row(m.subject, "member", m.expires_at)
                            for m in members],
                "bans": [self._member_row(b.subject, "banned", None) for b in bans]}

    async def commit_v2(self, on: bool = True) -> dict:
        """§9.3: ask everybody to refuse v1 with this node, or take it back."""
        await self._latest_word()
        signed = self._registry.sign_commit(self._identity, _now(), on=on)
        return await self._publish([(docs.COMMIT, signed)])

    def forget_commit(self, who: str) -> None:
        self._registry.forget_commit(self._key(who))
        self._network_changed()

    def adopt_network(self, net_hex: str) -> None:
        """The operator's answer to "which network is mine"."""
        authority = self._network_offers.get(bytes.fromhex(net_hex))
        if authority is None:
            raise NotAllowed("no such network was offered", why="unknown")
        self._adopt_network(authority)

    def forget_network(self) -> None:
        """Leave, in both versions: the anchors of the version-1 network go with
        it, or this machine would still hold a place where it said it left."""
        self._registry.forget_network()
        for root in self._cert_store.roots():
            if root != self._id.raw.hex():
                self.console_remove_root(root)
        self._forget_invitations()
        self._network_changed()
        self._judge_again_soon()
