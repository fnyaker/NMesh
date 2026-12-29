"""
Inviting and joining, as the node does it (protocol v2, §8).

Three roles, often on three machines: the node that **invites** signs a grant and
shows a code; the **host** answers at a public address and lets the joiner in; a
**witness** says, before anything is shown, that the host really is reachable at
the address the code names. The books they keep are
:mod:`src.proto2.invitations`; the codes :mod:`src.proto2.codes`.
"""
from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from .. import logbook
from ..crypto import Certificate
from ..ip_utils import is_global_ip, split_host_port
from ..node_id import NodeID
from ..proto2 import codes, wire
from ..proto2 import documents as docs
from ..proto2 import exchange as ex
from ..proto2 import invitations as inv
from ..proto2 import sessions as table
from ..proto2.registry import NotAllowed, Registry, clean_name
from ..proto2.wire import Refused, key_hash
from ..routing import _validate_uri
from ..transports import medium
from .codecs import _decode_chain, _encode_chain
from .constants import (V2_INVITE_HOSTS, V2_LONG_SECONDS,
                        V2_LONG_SECONDS_MAX, V2_PROBES_PER_MINUTE,
                        V2_SHORT_SECONDS, V2_SHORT_SECONDS_MAX, _MAX_PEERS)

_PROBE_SECONDS = 8.0            # one address, dialled as a stranger would
_SESSION_SECONDS = 12.0         # to reach a host or a witness
_ANSWER_SECONDS = 8.0           # for its answer once reached
_JOIN_DIAL_SECONDS = 20.0       # one address of an invitation, everything included
_JOIN_ROUNDS = 3                # a host cut in the middle may answer the next time
_JOIN_AT_ONCE = 8               # addresses dialled together
_PROVED_FOR = 60.0              # how long a witness's word is good
_MAILBOX = 64                   # messages waiting for one node to come back
_MAILBOXES = 256
_MAIL_KEPT = 3 * 86400.0
_MAIL_AGAIN = 60.0
_BUNDLE_MAX = 56_000            # what a sealed step carries, some room left
_ENTRY_SECONDS = 30.0           # between two rounds of the configured entry points


class CannotInvite(NotAllowed):
    """``why`` is a key the interface has a sentence for."""

    def __init__(self, why: str, text: str) -> None:
        super().__init__(text, why=why)


@dataclass
class Joining:
    """The invitation a link was opened with."""
    ref: bytes
    k_inv: bytes = field(repr=False)
    k_admit: bytes = field(repr=False)
    net: bytes | None               # None: a short code does not name it
    # Held from our FIN to its answer: one host at a time is shown our identity.
    turn: list = field(default_factory=list)


@dataclass
class _Proof:
    """A link opened only to see who answers there."""
    done: asyncio.Future


def _now() -> int:
    return int(time.time())


def _endpoint(uri: str) -> tuple[str, str, int] | None:
    """``(scheme, host, port)`` of a tcp or udp address."""
    parsed = _validate_uri(uri)
    pair = split_host_port(parsed[1]) if parsed else None
    if pair is None or parsed[0] not in ("tcp", "udp") or not pair[1].isdigit():
        return None
    return parsed[0], pair[0].strip("[]"), int(pair[1])


def _spelled(scheme: str, ip: str, port: int) -> str:
    return f"{scheme}://[{ip}]:{port}" if ":" in ip else f"{scheme}://{ip}:{port}"


class InvitesMixin:
    """The part of ``MeshNode`` that lets machines in, and gets itself in."""

    def _init_invites(self) -> None:
        parts = self._network_parts
        try:
            self._hosted = (inv.HostBook.load(parts["hosted"])
                            if parts.get("hosted") else inv.HostBook())
            self._issued = (inv.IssuerBook.load(parts["issued"])
                            if parts.get("issued") else None)
        except Refused as exc:
            self._network_store.set_aside(str(exc))
            self._hosted, self._issued = inv.HostBook(), None
        # Answers waited for: {(NodeID, reference): future}.
        self._invite_waits: dict[tuple[bytes, bytes], asyncio.Future] = {}
        # Messages for a node there is no session with yet, and until when.
        self._mail: OrderedDict[NodeID, deque] = OrderedDict()
        self._mail_next = 0.0
        self._proved: dict[tuple[bytes, str], float] = {}
        self._witness_calls: dict[bytes, deque] = {}
        self._entry_uris: tuple[str, ...] = ()
        self._entry_next = 0.0
        self._entry_task: asyncio.Task | None = None

    def _issued_dump(self) -> bytes:
        return self._issued.dump() if self._issued is not None else b""

    def _forget_invitations(self) -> None:
        self._hosted, self._issued = inv.HostBook(), None
        self._mail.clear()

    def _issuer_book(self) -> inv.IssuerBook:
        if self._issued is None:
            self._issued = inv.IssuerBook(self._registry.net)
        return self._issued

    # -- talking to one node (§8.4) -----------------------------------------

    async def _reach_session(self, target: NodeID, timeout: float) -> bool:
        """A v2 session with ``target``, opened if need be."""
        deadline = time.monotonic() + timeout
        asked = 0.0
        while not self._sessions2.has(target.raw):
            now = time.monotonic()
            if now >= deadline:
                return False
            if now - asked >= 3.0:
                asked = now
                await self._send_outs(self._sessions2.connect(target.raw, now))
                self._wake_sealing()
            await asyncio.sleep(0.05)
        return True

    async def _ask_node(self, target: NodeID, message, ref: bytes, timeout: float):
        """Send one message and wait for the answer that carries ``ref``. None
        when the node or its answer did not come."""
        if not await self._reach_session(target, _SESSION_SECONDS):
            return None
        key = target.raw, ref
        future = self._invite_waits[key] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(timeout):
                await self._send_in_session(target, table.INVITATION, message.pack())
                return await future
        except (TimeoutError, table.NoSession, OSError):
            return None
        finally:
            self._invite_waits.pop(key, None)

    def _tell(self, kh: bytes, message) -> None:
        """Send now, or when the node is back within three days."""
        target = NodeID(kh[:20])
        if target == self._id:
            return
        box = self._mail.setdefault(target, deque(maxlen=_MAILBOX))
        while len(self._mail) > _MAILBOXES:
            self._mail.popitem(last=False)
        box.append((message.pack(), time.monotonic() + _MAIL_KEPT))
        self._spawn_bounded(self._post_mail(target))

    async def _post_mail(self, target: NodeID) -> None:
        """What waits for ``target``, if there is a session to carry it."""
        if not self._sessions2.has(target.raw):
            await self._send_outs(self._sessions2.connect(
                target.raw, time.monotonic()))
            self._wake_sealing()
            return
        box = self._mail.pop(target, ())
        now = time.monotonic()
        for index, (data, until) in enumerate(list(box)):
            if now >= until:
                continue
            try:
                await self._send_in_session(target, table.INVITATION, data,
                                            blocking=False)
            except table.NoSession:
                left = deque(list(box)[index:], maxlen=_MAILBOX)
                left.extend(self._mail.pop(target, ()))
                self._mail[target] = left
                return

    def _invites_session_opened(self, src: NodeID, who) -> None:
        if src in self._mail:
            self._spawn_bounded(self._post_mail(src))

    async def _handle_invitation_message(self, src: NodeID, data: bytes) -> None:
        """One message of §8.4. Reached from a receive loop: whatever dials or
        waits goes to a task."""
        kh = self._session_key_hash(src)
        authority = self._registry.authority
        if kh is None or authority is None:
            return
        try:
            message = inv.read_message(data)
            if isinstance(message, (inv.Placed, inv.Probed)):
                ref = getattr(message, "invite_id", None) or message.token
                future = self._invite_waits.get((src.raw, ref))
                if future is not None and not future.done():
                    future.set_result(message)
            elif isinstance(message, inv.Place):
                await self._on_place(src, kh, message)
            elif isinstance(message, inv.Withdraw):
                if self._hosted.withdraw(message.invite_id, kh):
                    self._network_changed()
            elif isinstance(message, inv.Used):
                self._on_gov(self._gov_budget_of(src), docs.Put(
                    docs.ADMIT, wire.lp(message.grant) + wire.lp(message.admit)
                ).encode(), None)
            elif isinstance(message, inv.Probe):
                self._spawn_bounded(self._on_probe(src, kh, message))
        except Refused:
            return

    # -- the host -----------------------------------------------------------

    async def _on_place(self, src: NodeID, kh: bytes, message: inv.Place) -> None:
        answer = self._place_here(kh, message)
        if answer.status == inv.PlaceStatus.OK and not await self._keep_network():
            answer = inv.Placed(answer.invite_id, inv.PlaceStatus.REFUSED)
        await self._send_in_session(src, table.INVITATION, answer.pack(),
                                    blocking=False)

    def _place_here(self, peer: bytes, message: inv.Place) -> inv.Placed:
        authority, own = self._registry.authority, self._registry.own
        grant = docs.Grant.parse(message.grant)
        pub = authority.issuer(grant.issuer, grant.issued_at)
        if (grant.net != authority.net or grant.issuer != peer or pub is None
                or not authority.in_office(peer) or self._registry.is_banned(peer)
                or not grant.verify(pub)):
            return inv.Placed(grant.invite_id, inv.PlaceStatus.REFUSED)
        return self._hosted.place(message, grant, peer=peer, own=own,
                                  office=authority.in_office(own), now=_now())

    def _hosted_invitation(self, ref: bytes) -> inv.Hosted | None:
        if self._registry.authority is None:
            return None
        return self._hosted.lookup(ref, _now())

    async def _admit_joiner(self, hosted: inv.Hosted, who) -> tuple[bytes, bytes]:
        """§8.5: ``(the bundle, the credential it gives them)``. Raises
        ``ex.Denied`` with the reason to tell them."""
        reg, now = self._registry, _now()
        authority, subject = reg.authority, key_hash(who.pub)
        mac = who.params.joiner_mac
        if docs.Credential.parse(who.credential).kind != docs.JOINING or mac is None:
            raise ex.Denied("not the messages of a joiner")
        grant = docs.Grant.parse(hosted.grant)
        issuer = authority.issuer(grant.issuer, grant.issued_at) if authority else None
        if (issuer is None or grant.net != authority.net
                or reg.is_banned(grant.issuer) or not grant.verify(issuer)):
            raise ex.Denied("whoever made this invitation no longer may",
                            ex.R_NO_INVITE)
        if reg.is_banned(subject) or subject[:20] in reg.banned_ids():
            raise ex.Denied("the joiner is banned", ex.R_BANNED)
        try:
            held = self._hosted.reserve(hosted.invite_id, subject, now)
        except (inv.NoInvitation, inv.AlreadyUsed) as exc:
            raise ex.Denied(str(exc), exc.code) from None
        admit_raw = held.admit
        if not admit_raw:
            admit = docs.Admit.make(
                self._identity, net=authority.net, grant=grant.name,
                host_pub=self._identity.dsa_public_key, subject=subject,
                admitted_at=now, joiner_mac=mac)
            admit_raw = admit.raw
            self._hosted.keep_admit(hosted.invite_id, subject, admit_raw, now)
        # The reservation is on disk before a word of it leaves: a second key
        # must find it taken even if this machine is cut now.
        if not await self._keep_network():
            raise ex.Denied("the disk refused the reservation", ex.R_BUSY)
        points = self._entry_points()
        cert, chain = self._v1_welcome(who.pub)
        bundle = inv.Bundle(grant.raw, admit_raw, points, cert, chain).pack()
        if len(bundle) > _BUNDLE_MAX:
            bundle = inv.Bundle(grant.raw, admit_raw, points).pack()
        return bundle, docs.Credential(
            docs.PROVISIONAL, authority, grant=grant,
            admit=docs.Admit.parse(admit_raw)).encode()

    def _v1_welcome(self, pub: bytes) -> tuple[bytes, bytes]:
        """What lets the joiner talk to the nodes still in version 1."""
        if not self._registry.legacy_allowed:
            return b"", b""
        chain = self._cert_store.get_chain_to_root(self._id) or []
        if not chain or chain[-1].subject_id.raw != self._registry.net[:20]:
            return b"", b""
        cert = self._identity.issue_cert(NodeID.from_public_key(pub), pub)
        self._cert_add(cert)
        return cert.serialize(), _encode_chain(chain)

    async def _joiner_arrived(self, peer, hosted: inv.Hosted) -> None:
        """JOINED: it is in. The inviter and the other hosts hear of it, from us
        directly and through everybody."""
        subject = key_hash(peer.dsa_pub)
        if not self._hosted.mark_used(hosted.invite_id, subject):
            return
        self._network_changed()
        try:
            cred = docs.Credential.parse(peer.credential)
        except Refused:
            return
        if cred.kind != docs.PROVISIONAL:
            return
        raw = docs.pack_admission(cred.grant, cred.admit)
        self.log("a machine joined through this one", source="network",
                 topic="network", node=subject[:8].hex())
        self._on_gov([float(V2_INVITE_HOSTS), time.monotonic()],
                     docs.Put(docs.ADMIT, raw).encode(), None)
        used = inv.Used(cred.grant.raw, cred.admit.raw)
        for kh in {cred.grant.issuer, *cred.grant.hosts} - {self._registry.own}:
            self._tell(kh, used)

    def _withdraw_hosted_by(self, node_id: NodeID) -> None:
        for held in self._hosted.entries(_now()):
            if held.issuer[:20] == node_id.raw:
                self._hosted.withdraw(held.invite_id, held.issuer)
                self._network_changed()

    # -- the witness --------------------------------------------------------

    async def _on_probe(self, src: NodeID, kh: bytes, message: inv.Probe) -> None:
        result = inv.ProbeResult.REFUSED
        calls = self._witness_calls.setdefault(kh, deque())
        now = time.monotonic()
        while calls and now - calls[0] >= 60.0:
            calls.popleft()
        if (self._registry.authority.in_office(kh)
                and len(calls) < V2_PROBES_PER_MINUTE):
            calls.append(now)
            result = await self._prove_address(NodeID(message.node_id), message.uri)
        try:
            await self._send_in_session(src, table.INVITATION,
                                        inv.Probed(message.token, result).pack())
        except table.NoSession:
            pass

    async def _numeric(self, uri: str) -> str | None:
        """The same address with a number in place of a name."""
        parts = _endpoint(uri)
        if parts is None:
            return None
        scheme, host, port = parts
        try:
            ipaddress.ip_address(host)
        except ValueError:
            try:
                async with asyncio.timeout(5.0):
                    found = await asyncio.get_running_loop().getaddrinfo(
                        host, port, type=socket.SOCK_STREAM)
            except (OSError, TimeoutError, UnicodeError):
                return None
            found.sort(key=lambda row: row[0] != socket.AF_INET)
            if not found:
                return None
            host = found[0][4][0]
        return _spelled(scheme, host, port)

    async def _prove_address(self, target: NodeID, uri: str) -> inv.ProbeResult:
        """Dial ``uri`` as a stranger would and see whether ``target`` proves
        itself there. Never sends our own identity, and opens no lasting link."""
        parts = _endpoint(uri)
        if (parts is None or not is_global_ip(parts[1]) or self._own.knows(parts[1])
                or target == self._id):
            return inv.ProbeResult.REFUSED
        for peer in self._peers:            # we are there already, by that address
            if (peer.authenticated_id == target and peer.is_client_side
                    and peer.sealed is not None and peer.remote_addr == uri):
                return inv.ProbeResult.PROVED
        if (len(self._peers) >= _MAX_PEERS
                or not self._transport_manager.is_supported(parts[0])):
            return inv.ProbeResult.REFUSED
        return await self._dial_proof(target, uri)

    async def _dial_proof(self, target: NodeID, uri: str) -> inv.ProbeResult:
        """The dial itself; the caller has checked that ``uri`` may be dialled."""
        proof = _Proof(asyncio.get_running_loop().create_future())
        peer = None
        try:
            async with asyncio.timeout(_PROBE_SECONDS):
                transport = await self._transport_manager.connect(uri)
                peer = self._new_peer(transport, is_client_side=True)
                peer.expected_id, peer.remote_addr = target, uri
                peer.proof = proof
                self._peers.append(peer)
                await peer.start(self._handle_packet)
                while not proof.done.done() and peer in self._peers:
                    await asyncio.sleep(0.05)
                if proof.done.done() and proof.done.result():
                    return inv.ProbeResult.PROVED
                return inv.ProbeResult.SOMEBODY_ELSE
        except Exception:                       # noqa: BLE001 — nobody there
            return inv.ProbeResult.UNREACHABLE
        finally:
            if peer is not None:
                await self._safe_stop_peer(peer, "it was only a check of an address")

    # -- choosing the hosts (§8.4) ------------------------------------------

    def invitation_hosts(self) -> list[dict]:
        """Who could host an invitation, for the operator to tick from."""
        authority = self._registry.authority
        if authority is None:
            return []
        now, ticked = _now(), self._ticked_hosts()
        rows = []
        subjects = {m.subject for m in self._registry.members(now)}
        subjects |= {key_hash(p) for p in self._registry.inviters()}
        for kh in subjects | {self._registry.own}:
            office = authority.in_office(kh)
            addresses = self._addresses_of(kh)
            if not addresses and not office:
                continue
            node = NodeID(kh[:20])
            rows.append({"key": kh.hex(), "node": node.raw.hex(),
                         "name": self.pseudo_of(node), "self": node == self._id,
                         "office": office, "ticked": kh in ticked,
                         "addresses": addresses})
        return sorted(rows, key=lambda r: (not r["office"], r["name"] or r["node"]))

    def _ticked_hosts(self) -> set[bytes]:
        found = set()
        for text in self._network_notes.get("hosts", ())[:V2_INVITE_HOSTS]:
            try:
                found.add(bytes.fromhex(text))
            except (ValueError, TypeError):
                continue
        return found

    def set_invitation_hosts(self, keys) -> None:
        """The members that may host long invitations, besides those in office."""
        chosen = [self._key(k).hex() for k in keys][:V2_INVITE_HOSTS]
        self._network_notes["hosts"] = chosen
        self._network_changed()

    def _addresses_of(self, kh: bytes) -> list[str]:
        """Public addresses it could answer at, best first; four at most."""
        node = NodeID(kh[:20])
        if node == self._id:
            rows = [r for r in self.reachability() if r.get("scope") == "world"
                    and isinstance(r.get("address"), str)]
            rank = {"configured": 0, "interface": 1}
            rows.sort(key=lambda r: (not r.get("confirmed"),
                                     rank.get(r.get("source"), 2)))
            found = [r["address"] for r in rows]
        else:
            entry = self._routing.get(node)
            verified = set(entry.verified) if entry is not None else set()
            found = sorted(self._known_addresses(node),
                           key=lambda a: a not in verified)
        good = []
        for uri in found:
            parts = _endpoint(uri)
            if parts is None or uri in good:
                continue
            try:
                if not is_global_ip(str(ipaddress.ip_address(parts[1]))):
                    continue
            except ValueError:
                if node != self._id:            # a name: only our operator's own
                    continue
            good.append(uri)
        good.sort(key=lambda a: not a.startswith("tcp://"))
        return good[:codes.HOST_ADDRESSES]

    def _online_for(self, kh: bytes) -> float:
        now = time.monotonic()
        if kh == self._registry.own:
            return now - self._started_at
        return max((now - p.connected_at
                    for p in self._direct_links_to(NodeID(kh[:20]))), default=0.0)

    def _witnesses_for(self, candidate: NodeID, ip: str) -> list[NodeID]:
        """Members that could dial ``ip`` from elsewhere, neighbours first."""
        found = []
        for peer in self._sealed_peers():
            node = peer.authenticated_id
            seen = medium.remote_ip(peer.transport)
            if node != candidate and node not in found and seen != ip:
                found.append(node)
        for raw in self._sessions2.peers():
            node = NodeID(raw)
            if node != candidate and node not in found and all(
                    medium.remote_ip(p.transport) != ip
                    for p in self._direct_links_to(node)):
                found.append(node)
        return found

    async def _witnessed(self, kh: bytes, uri: str) -> bool | None:
        """Is this node reachable there, seen from elsewhere? None: nobody could
        look."""
        candidate = NodeID(kh[:20])
        numeric = await self._numeric(uri)
        if numeric is None or not is_global_ip(_endpoint(numeric)[1]):
            return False
        key = candidate.raw, numeric
        if time.monotonic() - self._proved.get(key, -_PROVED_FOR) < _PROVED_FOR:
            return True
        ip = _endpoint(numeric)[1]
        answers = []
        if candidate != self._id and not self._own.knows(ip):
            answers.append(await self._prove_address(candidate, numeric))
        else:
            for witness in self._witnesses_for(candidate, ip)[:3]:
                token = os.urandom(inv.TOKEN_LEN)
                got = await self._ask_node(
                    witness, inv.Probe(token, candidate.raw, numeric), token,
                    _PROBE_SECONDS + 2.0)
                if got is not None and got.result != inv.ProbeResult.REFUSED:
                    answers.append(got.result)
                    break
        answers = [a for a in answers if a != inv.ProbeResult.REFUSED]
        if not answers:
            return None
        if answers[-1] != inv.ProbeResult.PROVED:
            return False
        while len(self._proved) >= 256:
            del self._proved[next(iter(self._proved))]
        self._proved[key] = time.monotonic()
        return True

    async def _choose_hosts(self, short: bool) -> list[tuple[bytes, list[str], bool]]:
        """``(key hash, addresses, seen by a witness)``, best first."""
        reg = self._registry
        wanted = {key_hash(p) for p in reg.inviters()} | {reg.own}
        if not short:
            wanted |= self._ticked_hosts() & {
                m.subject for m in reg.members(_now())}
        elif not reg.authority.in_office(reg.own):
            wanted.discard(reg.own)
        wanted = {kh for kh in wanted if not reg.is_banned(kh)}
        checks, order = [], []
        for kh in sorted(wanted, key=self._online_for, reverse=True):
            for uri in self._addresses_of(kh):
                if short and not uri.startswith("tcp://"):
                    continue
                order.append((kh, uri))
                checks.append(self._witnessed(kh, uri))
        seen = await asyncio.gather(*checks)
        hosts: dict[bytes, tuple[list, bool]] = {}
        for (kh, uri), proved in zip(order, seen):
            if proved:
                known = hosts.get(kh)
                if known is None or not known[1]:
                    hosts[kh] = known = ([], True)
                known[0].append(uri)
            elif proved is None and not hosts.get(kh, ((), False))[1]:
                hosts.setdefault(kh, ([], False))[0].append(uri)
        out = [(kh, uris, proved) for kh, (uris, proved) in hosts.items()]
        out.sort(key=lambda row: (not row[2], short and not any(
            _endpoint(u)[2] == codes.DEFAULT_PORT for u in row[1])))
        return out

    def _local_host(self) -> tuple[bytes, list[str], bool] | None:
        rows = [r["address"] for r in self.reachability()
                if r.get("scope") == "lan" and _endpoint(str(r.get("address")))]
        rows.sort(key=lambda a: not a.startswith("tcp://"))
        rows = [u for u in dict.fromkeys(rows)
                if not is_global_ip(_endpoint(u)[1])]
        return ((self._registry.own, rows[:codes.HOST_ADDRESSES], True)
                if rows else None)

    # -- inviting -----------------------------------------------------------

    async def create_invitation(self, form: str, *, label: str = "",
                                seconds: int | None = None,
                                lan: bool = False, addresses=()) -> dict:
        """Make one, place it with its hosts, and only then show it (§8.4).
        ``form`` is "short" or "long". ``addresses`` are where the operator says
        this very machine answers: it is then the only host, and nothing is
        checked. Raises :class:`CannotInvite`."""
        reg, short = self._registry, form == "short"
        if form not in ("short", "long"):
            raise CannotInvite("form", "an invitation is short or long")
        if reg.authority is None:
            raise CannotInvite("no_network", "this machine belongs to no network "
                               "of version 2 yet: create it first")
        if not reg.authority.in_office(reg.own) or reg.is_banned(reg.own):
            raise CannotInvite("not_allowed", "this machine may not invite")
        most = V2_SHORT_SECONDS_MAX if short else V2_LONG_SECONDS_MAX
        seconds = int(seconds or (V2_SHORT_SECONDS if short else V2_LONG_SECONDS))
        if not 60 <= seconds <= most:
            raise CannotInvite("duration", f"between 60 and {most} seconds")
        if addresses:
            given = [u for u in addresses if isinstance(u, str) and _validate_uri(u)]
            if len(given) != len(addresses):
                raise CannotInvite("form", "not addresses a machine can dial")
            hosts = [(reg.own, given[:codes.HOST_ADDRESSES], False)]
        elif lan:
            local = self._local_host()
            hosts = [local] if local else []
            if not hosts:
                raise CannotInvite("no_lan", "this machine listens on no address "
                                   "of a local network")
        else:
            hosts = await self._choose_hosts(short)
            if not hosts:
                raise CannotInvite("no_host", "no node of the network can be "
                                   "reached from the Internet")
            if short:
                hosts = [h for h in hosts if h[2]]
                if not hosts:
                    raise CannotInvite("no_witness", "no other node could check "
                                       "that the address works")
        make = self._make_short if short else self._make_long
        return await make(hosts, str(label), seconds, lan)

    def _grant(self, invite_id: bytes, seconds: int, hosts) -> docs.Grant:
        now = _now()
        return docs.Grant.make(
            self._identity, net=self._registry.net, issuer=self._registry.own,
            invite_id=invite_id, issued_at=now, expires_at=now + seconds,
            hosts=tuple(hosts))

    async def _place_at(self, kh: bytes, message: inv.Place, ref: bytes):
        if kh == self._registry.own:
            return self._place_here(kh, message)
        return await self._ask_node(NodeID(kh[:20]), message, ref, _ANSWER_SECONDS)

    async def _record(self, grant: docs.Grant, form: inv.Form, k_admit: bytes,
                      hosts, label: str) -> None:
        self._issuer_book().add(grant.invite_id, form, k_admit, grant.expires_at,
                                hosts, label, _now())
        self._network_changed()
        if not await self._keep_network():
            raise CannotInvite("disk", "the disk refused to keep the invitation")

    async def _make_short(self, hosts, label: str, seconds: int, lan: bool) -> dict:
        why = "host_silent"
        for kh, uris, proved in hosts:
            endpoint = None
            for uri in sorted(uris, key=lambda u: _endpoint(u)[2]
                              != codes.DEFAULT_PORT):
                parts = _endpoint(await self._numeric(uri) or "")
                if uri.startswith("tcp://") and parts and ":" not in parts[1]:
                    endpoint = parts
                    break
            if endpoint is None:
                why = "no_ipv4"
                continue
            _scheme, ip, port = endpoint
            secret = int.from_bytes(os.urandom(7), "big") >> 6
            k_inv, k_admit = await asyncio.to_thread(codes.short_keys, secret, ip, port)
            grant = self._grant(os.urandom(inv.INVITE_ID_LEN), seconds, [kh])
            placed = await self._place_at(
                kh, inv.Place(grant.raw, inv.Form.SHORT, k_inv), grant.invite_id)
            if placed is None or placed.status != inv.PlaceStatus.OK:
                why = self._why_not_placed(placed)
                continue
            await self._record(grant, inv.Form.SHORT, k_admit, [kh], label)
            return self._made(grant, "short", codes.make_short(
                placed.slot, ip, port, secret), [(kh, [_spelled("tcp", ip, port)],
                                                  proved)], lan)
        raise CannotInvite(why, "no host took the invitation: " + why)

    async def _make_long(self, hosts, label: str, seconds: int, lan: bool) -> dict:
        hosts = hosts[:V2_INVITE_HOSTS]
        secret = os.urandom(codes.SECRET_LEN)
        grant = self._grant(codes.invite_id(secret), seconds,
                            [kh for kh, _uris, _proved in hosts])
        answers = await asyncio.gather(*(self._place_at(
            kh, inv.Place(grant.raw, inv.Form.LONG,
                          codes.k_inv_for(secret, kh[:20])), grant.invite_id)
            for kh, _uris, _proved in hosts))
        took = [host for host, placed in zip(hosts, answers)
                if placed is not None and placed.status == inv.PlaceStatus.OK]
        if not took:
            why = self._why_not_placed(answers[0])
            raise CannotInvite(why, "no host took the invitation: " + why)
        await self._record(grant, inv.Form.LONG, codes.k_admit(secret),
                           [kh for kh, _uris, _proved in took], label)
        text = codes.make_long(
            secret, self._registry.net, grant.expires_at // 60,
            [codes.Host(kh[:20], tuple(uris)) for kh, uris, _proved in took])
        return self._made(grant, "long", text, took, lan)

    @staticmethod
    def _why_not_placed(placed) -> str:
        if placed is None:
            return "host_silent"
        return {inv.PlaceStatus.CLOCK: "clock", inv.PlaceStatus.FULL: "host_full"
                }.get(placed.status, "host_refused")

    def _made(self, grant, form: str, text: str, hosts, lan: bool) -> dict:
        authority = self._registry.authority
        out = {"id": grant.invite_id.hex(), "form": form, "text": text,
               "expires_at": grant.expires_at, "lan": lan,
               "network": clean_name(authority.network_name),
               "mark": codes.network_mark(authority.net),
               "hosts": [{"node": kh[:20].hex(),
                          "name": self.pseudo_of(NodeID(kh[:20])),
                          "addresses": list(uris), "checked": proved and not lan}
                         for kh, uris, proved in hosts]}
        if form == "long":
            until = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(grant.expires_at))
            out["file"] = codes.file_text(
                f"NMesh invitation to the network \"{out['network']}\" "
                f"({out['mark']}).\nIt lets one machine in, until {until}. Keep it "
                "private.\nOpen it with NMesh, or paste it in Join.", text)
        return out

    def invitations(self) -> list[dict]:
        """Those this node made, newest last."""
        if self._issued is None:
            return []
        return [{"id": e.invite_id.hex(), "form": e.form.name.lower(),
                 "label": e.label, "expires_at": e.expires_at,
                 "status": e.status.name.lower(),
                 "subject": e.subject[:20].hex() if e.subject else "",
                 "name": self.pseudo_of(NodeID(e.subject[:20])) if e.subject else "",
                 "hosts": [kh[:20].hex() for kh in e.hosts]}
                for e in self._issued.entries(_now())]

    def withdraw_invitation(self, invite_id: str) -> bool:
        """False when somebody is in already, which takes a ban to undo."""
        try:
            raw = bytes.fromhex(invite_id)
        except ValueError:
            raise NotAllowed("not an invitation") from None
        entry = next((e for e in self._issued.entries(_now())
                      if e.invite_id == raw), None) if self._issued else None
        if entry is None:
            raise NotAllowed("no such invitation")
        if not self._issued.withdraw(raw):
            return False
        for kh in entry.hosts:
            if kh == self._registry.own:
                self._hosted.withdraw(raw, kh)
            else:
                self._tell(kh, inv.Withdraw(raw))
        self._network_changed()
        return True

    def _admission_heard(self, document: bytes, reply=None) -> None:
        """An ADMIT, whoever brought it: hosts mark it used, and the node that
        made the invitation gives the lasting membership, to all its links and by
        ``reply``. The registry has judged it."""
        try:
            grant, admit = docs.parse_admission(document)
        except Refused:
            return
        now, reg = _now(), self._registry
        if grant.issuer != reg.own:
            if self._hosted.mark_used(grant.invite_id, admit.subject):
                self._network_changed()
            return
        if self._issued is None:
            return
        try:
            entry = self._issued.accept(grant.invite_id, admit.subject,
                                        admit.joiner_mac, now)
            held = reg.member_of(admit.subject, now)
            member = reg.complete_admission(grant, admit, entry.k_admit,
                                            self._identity, now,
                                            short=entry.form == inv.Form.SHORT)
        except inv.SecondSubject:
            from ..proto2.registry import Alert
            self._raise_alerts([Alert.SECOND_SUBJECT])
            return
        except NotAllowed as exc:
            if exc.alert is not None:
                self._raise_alerts([exc.alert])
            self.log("an admission was not confirmed", source="network",
                     level=logbook.WARN, topic="network", reason=str(exc))
            return
        except Refused:
            return
        self._issued.complete(grant.invite_id)
        # Only now: another host can make an ADMIT up, but not the joiner's proof.
        self._hosted.mark_used(grant.invite_id, admit.subject)
        if member != held:
            self._network_changed()
        self._spawn_bounded(self._spread_member(member, member != held, reply))

    async def _spread_member(self, member: docs.Member, new: bool, reply) -> None:
        """Not a word of it before the disk has it: one key for an invitation, for
        ever, also after this machine was cut."""
        if self._network_dirty and not await self._keep_network():
            return
        if new:
            self._pass_on(docs.MEMBER, member.raw)
        if reply is not None:
            try:
                await reply(docs.Put(docs.MEMBER, member.raw))
            except Exception:                   # noqa: BLE001 — it asks again
                pass

    def _entry_points(self) -> tuple[codes.Host, ...]:
        """Where a newcomer can come back to: ourselves, then those in office,
        then the members seen at a public address."""
        reg = self._registry
        order = [reg.own, *(key_hash(p) for p in reg.inviters()),
                 *(key_hash(p.dsa_pub) for p in self._sealed_peers()),
                 *(m.subject for m in reg.members(_now()))]
        hosts = []
        for kh in dict.fromkeys(order):
            addresses = self._addresses_of(kh) if not reg.is_banned(kh) else ()
            if addresses:
                hosts.append(codes.Host(kh[:20], tuple(addresses)))
            if len(hosts) == V2_INVITE_HOSTS:
                break
        return tuple(hosts)

    # -- joining (§8.5) -----------------------------------------------------

    def _answer_host(self, peer, join: Joining, who) -> tuple[bytes, bytes]:
        """The host proved the code: check it is a node of the network named, and
        answer. ``(our credential, our parameters)``."""
        credential = docs.Credential.parse(who.credential)
        authority = credential.authority
        if authority is None or (join.net is not None and authority.net != join.net):
            raise ex.Denied("the node there belongs to another network")
        if (self._registry.authority is not None
                and self._registry.net != authority.net):
            raise ex.Denied("this machine belongs to another network already")
        if join.net is None and not authority.in_office(key_hash(who.pub)):
            raise ex.Denied("the node there may not host a short code")
        if not self._holds_together(authority, who):
            raise ex.Denied("the node there does not prove it is a member")
        if join.turn and join.turn[0] is not peer:
            raise ex.Denied("another host is already answering")
        join.turn[:] = [peer]
        mac = codes.joiner_mac(join.k_admit, authority.net, self._registry.own)
        return (docs.Credential(docs.JOINING).encode(),
                self._link_params(peer, mac))

    def _holds_together(self, authority: docs.Authority, who) -> bool:
        """Is the host a member under the AUTHORITY it carries? Asked of an empty
        registry: nothing of it enters ours before we are in."""
        if not authority.verify(authority.root_pub):
            return False
        trial = Registry(self._identity.dsa_public_key)
        trial.adopt_first(authority)
        return trial.judge(who.pub, who.credential, _now(),
                           legacy=lambda _chain, _pub: False,
                           trusted_v1_roots=()).ok

    async def _accept_bundle(self, peer, going, bundle: bytes) -> None:
        """We are in: check it, adopt the network, and write it before saying so."""
        now, reg = _now(), self._registry
        given = inv.read_bundle(bundle)
        authority = docs.Credential.parse(going.who.credential).authority
        admission = wire.lp(given.grant) + wire.lp(given.admit)
        trial = Registry(self._identity.dsa_public_key)
        trial.adopt_first(authority)
        trial.absorb(docs.ADMIT, admission, now)
        if trial.own_credential(now) is None:
            raise Refused("what the host gave does not make us a member; check "
                          "this machine's clock")
        fresh = reg.authority is None
        if fresh:
            reg.adopt_first(authority)
            self._network_offers.clear()
        else:
            reg.absorb(docs.AUTHORITY, authority.raw, now)
        reg.absorb(docs.ADMIT, admission, now)
        if not await self._keep_network():
            if fresh:
                reg.forget_network()
            raise Refused("this machine's disk refused to keep the membership")
        host = NodeID.from_public_key(going.who.pub)
        self._take_v1_welcome(host, given, authority)
        self._routing.add(host, [peer.remote_addr] if peer.remote_addr else [],
                          going.who.pub, verified=True)
        for point in given.entry_points:
            if point.node_id not in (host.raw, self._id.raw):
                self._routing.add(NodeID(point.node_id), list(point.addresses),
                                  source=host.raw)
        await self._keep_membership()
        self.log("this machine joined a network", source="network", topic="network",
                 network=clean_name(authority.network_name),
                 mark=codes.network_mark(authority.net))
        self._network_changed()

    def _take_v1_welcome(self, host: NodeID, given: inv.Bundle,
                         authority: docs.Authority) -> None:
        """The v1 half. Worth nothing by itself: a mistake in it is skipped."""
        if not given.v1_cert or not authority.legacy_allowed:
            return
        try:
            cert = Certificate.deserialize(given.v1_cert)
            chain = _decode_chain(given.v1_chain)
        except Exception:                       # noqa: BLE001 — a peer's bytes
            return
        if (cert.issuer_id != host or cert.subject_id != self._id
                or cert.subject_pub != self._identity.dsa_public_key
                or cert.is_expired() or not chain
                or not self._chain_holds(chain, host)
                or chain[-1].subject_id.raw != authority.net[:20]):
            return
        for each in chain:
            self._cert_add(each)
        self._trust_root(chain[-1].subject_id)
        self._cert_add(cert)

    @staticmethod
    def read_invitation(text: str) -> dict:
        """What somebody typed or pasted, explained and not acted on."""
        found = codes.classify(str(text)[:200_000])
        if isinstance(found, codes.BadCode):
            return {"ok": False, "why": found.why.value, "count": found.count,
                    "character": found.character}
        if isinstance(found, codes.ShortCode):
            return {"ok": True, "form": "short", "text": found.text,
                    "address": f"{found.ip}:{found.port}", "lan": found.private,
                    "corrected": list(found.corrected)}
        return {"ok": True, "form": "long", "expires_at": found.expires_at,
                "mark": codes.network_mark(found.net), "corrected": [],
                "hosts": [{"node": h.node_id.hex(), "addresses": list(h.addresses)}
                          for h in found.hosts]}

    def join_network(self, text: str, *, confirmed: bool = False) -> dict:
        """Start joining; :meth:`join_status` says how it goes. A short code that
        had to be corrected is given back first, to be confirmed."""
        found = codes.classify(str(text)[:200_000])
        about = self.read_invitation(text)
        if not about["ok"]:
            return about
        if about["corrected"] and not confirmed:
            return dict(about, ok=False, why="confirm")
        if self._join_task is not None and not self._join_task.done():
            return {"ok": False, "why": "running"}
        reg = self._registry
        net = getattr(found, "net", None)
        if reg.authority is not None and (net is None or net != reg.net):
            return {"ok": False, "why": "has_network",
                    "network": clean_name(reg.authority.network_name)}
        other = self._leading_v1_root()
        if reg.authority is None and other is not None and (
                net is None or net[:20].hex() != other):
            return {"ok": False, "why": "has_network", "network": other[:16]}
        self._join_status = {"running": True, "tried": [], "connected": None,
                             "node": "", "why": "", "detail": "", "network": "",
                             "mark": ""}
        self._running = True
        self._ensure_sealing()
        self._ensure_link_keepalive()
        self._ensure_e2e_retry()
        self._ensure_links()
        self._join_task = asyncio.create_task(self._join_run(found))
        return dict(about, running=True)

    async def join_and_wait(self, text: str, *, confirmed: bool = False,
                            timeout: float = 90.0) -> dict:
        started = self.join_network(text, confirmed=confirmed)
        if not started["ok"]:
            return started
        await asyncio.wait({self._join_task}, timeout=timeout)
        return self.join_status()

    def join_status(self) -> dict:
        status = dict(self._join_status or {
            "running": False, "tried": [], "connected": None, "node": "",
            "why": "", "detail": "", "network": "", "mark": ""})
        status["ok"] = bool(status["connected"])
        status["tried"] = [dict(row) for row in status["tried"]]
        return status

    async def _join_run(self, found) -> None:
        status = self._join_status
        try:
            if isinstance(found, codes.ShortCode):
                k_inv, k_admit = await asyncio.to_thread(
                    codes.short_keys, found.secret, found.ip, found.port)
                turn: list = []
                targets = [(None, _spelled("tcp", found.ip, found.port), Joining(
                    bytes([found.slot]), k_inv, k_admit, None, turn))]
            else:
                ref, k_admit = codes.invite_id(found.secret), codes.k_admit(found.secret)
                turn = []
                targets = [(NodeID(h.node_id), uri, Joining(
                    ref, codes.k_inv_for(found.secret, h.node_id), k_admit,
                    found.net, turn))
                    for h in found.hosts for uri in h.addresses
                    if h.node_id != self._id.raw]
            await self._join_rounds(targets, turn, status)
        except Exception as exc:                # noqa: BLE001 — a join never raises
            self._note_fault("joining a network", exc)
            status["why"] = status["why"] or "failed"
        finally:
            status["running"] = False
            self._note_change("network")

    async def _join_rounds(self, targets, turn: list, status: dict) -> None:
        targets = [t for t in targets if self._transport_manager.is_supported(
            t[1].partition("://")[0])]
        for _round in range(_JOIN_ROUNDS):
            gate = asyncio.Semaphore(_JOIN_AT_ONCE)

            async def attempt(target):
                async with gate:
                    return None if status["connected"] else await self._join_one(
                        *target, status)
            answers = await asyncio.gather(*map(attempt, targets))
            if status["connected"]:
                return
            turn.clear()
            final = {ex.R_USED, ex.R_BANNED}
            if any(code in final for code, _proved in filter(None, answers)):
                return
            # Worth another round: only those cut in the middle.
            targets = [t for t, a in zip(targets, answers)
                       if a is not None and a[0] is None and a[1]]
            if not targets:
                return

    async def _join_one(self, node_id: NodeID | None, uri: str, join: Joining,
                        status: dict) -> tuple[int | None, bool]:
        """``(refusal code, worth another try)``."""
        peer, detail, why, again = None, "", "unreachable", False
        try:
            async with asyncio.timeout(_JOIN_DIAL_SECONDS):
                transport = await self._transport_manager.connect(uri)
                peer = self._new_peer(transport, is_client_side=True)
                peer.expected_id, peer.remote_addr = node_id, uri
                peer.invitation = join
                self._peers.append(peer)
                await peer.start(self._handle_packet)
                why = "no_answer"
                while True:
                    # Asked before the link's presence: a node we already had a
                    # link with may close this one the moment it let us in.
                    if peer.authenticated_id is not None and peer.sealed is not None:
                        authority = self._registry.authority
                        status.update(
                            connected=uri, node=peer.authenticated_id.raw.hex(),
                            network=clean_name(authority.network_name), why="", detail="",
                            mark=codes.network_mark(authority.net))
                        return None, False
                    if peer not in self._peers:
                        break
                    await asyncio.sleep(0.05)
        except TimeoutError:
            again = peer is not None and bool(join.turn)
        except Exception as exc:                # noqa: BLE001 — a dead address
            detail = type(exc).__name__
        code = peer.refusal_code if peer is not None else None
        if peer is not None:
            if join.turn and join.turn[0] is peer:
                join.turn.clear()
            if peer.refusal:
                detail = peer.refusal
                why = _JOIN_WHY.get(code, "refused")
                again = code is None
            if peer.authenticated_id is None:
                await self._safe_stop_peer(peer, "the invitation did not open here")
        status["tried"].append({"uri": uri, "why": why, "detail": detail[:200]})
        if status["connected"] is None and (
                not status["why"] or why not in ("unreachable", "no_answer")):
            status["why"], status["detail"] = why, detail[:200]
        return code, again

    # -- coming back ---------------------------------------------------------

    def set_entry_points(self, uris) -> list[str]:
        """Addresses the operator gives where some member can always be found:
        the way back in when every address we knew has changed."""
        good = tuple(dict.fromkeys(
            u for u in uris if isinstance(u, str) and _validate_uri(u)))
        self._entry_uris = good[:V2_INVITE_HOSTS]
        self._entry_next = 0.0
        self._wake_sealing()
        return list(self._entry_uris)

    async def _try_entry_points(self) -> None:
        for uri in self._entry_uris:
            if any(p.authenticated_id is not None for p in self._peers):
                return
            if await self._open_dial(None, "", uri, 10.0, False) is not None:
                return

    def _invites_busy(self) -> bool:
        """What :meth:`_invites_pass` does with no link at all: messages to
        send, and the way back in for a node that is alone."""
        return bool(self._mail) or bool(self._entry_uris) and not any(
            p.authenticated_id is not None for p in self._peers)

    async def _invites_pass(self, now: float) -> None:
        """About once a second, from the sealing loop."""
        if self._mail and now >= self._mail_next:
            self._mail_next = now + _MAIL_AGAIN
            for target in list(self._mail):
                box = self._mail[target]
                while box and now >= box[0][1]:
                    box.popleft()
                if box:
                    self._spawn_bounded(self._post_mail(target))
                else:
                    del self._mail[target]
        for kh in [k for k, calls in self._witness_calls.items()
                   if not calls or now - calls[-1] >= 60.0]:
            del self._witness_calls[kh]
        if (self._entry_uris and now >= self._entry_next
                and (self._entry_task is None or self._entry_task.done())
                and not any(p.authenticated_id is not None for p in self._peers)):
            self._entry_next = now + _ENTRY_SECONDS
            self._entry_task = asyncio.create_task(self._try_entry_points())


_JOIN_WHY = {
    ex.R_BUSY: "busy", ex.R_NOT_EXPECTED: "somebody_else",
    ex.R_NO_INVITE: "no_invitation", ex.R_USED: "used", ex.R_BANNED: "banned",
    ex.R_NOT_MEMBER: "refused", ex.R_TOO_OLD: "too_old",
    ex.R_REFUSED: "refused_for_now",
}

__all__ = ["CannotInvite", "InvitesMixin", "Joining"]
