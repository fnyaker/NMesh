"""What a node knows of its network, and what follows from it (§4, §9.2 to §9.4).

No socket, no clock, no task: the node hands over bytes and the time, and acts
on the answers. Everything a peer sends goes through :meth:`Registry.judge` or
:meth:`Registry.absorb`, which never raise; what the operator of an inviting
node asks for goes through the ``sign_*`` methods, which raise
:class:`NotAllowed` with a reason to show.

Only documents that count are held: signed, by an issuer the present AUTHORITY
recognises. A change of AUTHORITY drops the others at once.
"""
from __future__ import annotations

import enum
import unicodedata
from collections import Counter
from dataclasses import dataclass

from ..mesh.constants import (
    V2_ADMITS, V2_ADMITS_PER_HOST, V2_ADMITS_PER_INVITE, V2_AHEAD_MAX, V2_BANS,
    V2_BANS_PER_DESIGNATED, V2_CLOCK_TOLERANCE, V2_COMMITS, V2_DESIGNATED,
    V2_LIFTS, V2_LONG_SECONDS_MAX, V2_MEMBER_DAYS, V2_MEMBER_DAYS_MAX, V2_MEMBERS,
    V2_MEMBERS_PER_DESIGNATED, V2_PROVISIONAL_SECONDS)
from . import documents as docs
from .codes import joiner_mac
from .documents import (
    ACTIVE, ADMIT, AUTHORITY, BAN, BANNED, COMMIT, DIRECT, JOINING, LEGACY, LIFT,
    LIFTED, MEMBER, NO_INVITE, OFFICE, PROVISIONAL, RETIRED, STOLEN, Admit,
    Authority, Ban, Commit, Credential, Designated, Grant, Lift, Member)
from .wire import (
    H, ID_LEN, KH_LEN, Reader, Refused, key_hash, lp, node_id, same, u8, u32, u64)

DAY = 86400
_BANS_FOR_ROOT = V2_BANS - V2_DESIGNATED * V2_BANS_PER_DESIGNATED

# The order to announce tables in: a MEMBER before the AUTHORITY that would cut
# the link it arrives on, and a LIFT before the ban it cancels.
HAVE_ORDER = (MEMBER, AUTHORITY, LIFT, BAN, ADMIT, COMMIT)


class Reason(enum.Enum):
    OK = "ok"
    LEGACY = "legacy"                   # accepted, on its v1 chain only
    JOINING = "joining"                 # no credential: join mode only
    BANNED = "banned"
    NOT_MEMBER = "not_member"
    WRONG_NETWORK = "wrong_network"
    NO_AUTHORITY = "no_authority"       # good under an AUTHORITY we did not adopt
    MALFORMED = "malformed"


class Alert(enum.Enum):
    AUTHORITY_CONFLICT = "authority_conflict"   # the root key signed one epoch twice
    BANS_FULL = "bans_full"
    LIFTS_FULL = "lifts_full"
    SECOND_SUBJECT = "second_subject"           # two keys redeemed one invitation


FAILED = "failed"

# Controls, marks of direction and other invisible characters, surrogates, private
# and unassigned characters, line and paragraph separators.
_UNSEEN = frozenset(("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))


class NotAllowed(Exception):
    """What was asked for here would break a rule. The text is for the log; ``why``
    is a key every interface has a sentence for. One key for each thing there is
    to do about it, not for each rule (``FAILED``: nothing but try again)."""

    def __init__(self, text: str, alert: Alert | None = None, *,
                 why: str = FAILED) -> None:
        super().__init__(text)
        self.alert = alert
        self.why = why


def clean_name(text: str) -> str:
    """A network's name as it may be shown: whoever made the network chose it, and
    what cannot be seen, or turns a line around, stands out as U+FFFD."""
    return "".join("\ufffd" if unicodedata.category(c) in _UNSEEN else c for c in text)


@dataclass(frozen=True)
class Verdict:
    reason: Reason
    expires_at: int | None = None       # when to judge again
    handover: Member | None = None      # what saved the bearer, who lacks it
    adopted: Authority | None = None    # store it and pass it on
    changed: bool = False               # judge every link and session again
    offered: Authority | None = None    # verified, but we have adopted none yet
    orphan: bool = False                # an existing link gets V2_ORPHAN_SECONDS
    learned: tuple[tuple[int, bytes], ...] = ()     # new here: store, pass on
    alerts: tuple[Alert, ...] = ()

    @property
    def ok(self) -> bool:
        return self.reason in (Reason.OK, Reason.LEGACY)


@dataclass(frozen=True)
class Absorbed:
    new: bool = False                   # store it and pass it on
    changed: bool = False               # judge every link and session again
    refused: str | None = None          # for the log
    hostile: bool = False               # nothing honest sends this
    verified: int = 0                   # signatures checked, for the peer's account
    alerts: tuple[Alert, ...] = ()
    offered: Authority | None = None    # a first AUTHORITY: see may_adopt_first


def may_adopt_first(authority: Authority, trusted_v1_roots, own_id: bytes) -> str:
    """``"yes"``, ``"ask"`` the operator, or ``"no"`` (§9.2). 20-byte ids.

    Every v1 node trusts itself as a root, so its own id never vouches for
    somebody else's authority, and says nothing about how many roots there are."""
    root = node_id(authority.root_pub)
    if root == own_id:
        return "yes"
    others = {bytes(r) for r in trusted_v1_roots} - {own_id}
    if root not in others:
        return "no"
    return "ask" if len(others) > 1 else "yes"


_NO_ISSUER = "its issuer has no right to sign"
_NO_ROOM = "no room"
# A limit on the length of what is signed is one only if the start is bounded
# too. Wide, because a machine whose clock is late must still get in to correct it.
_AHEAD = "dated too far ahead"


def _void_member(authority: Authority, member: Member, now: int) -> str | None:
    """Why a MEMBER is void, signature aside; the issuer is looked at last, so
    that ``_NO_ISSUER`` means nothing else is wrong."""
    if member.net != authority.net:
        return "another network"
    if member.expires_at - member.issued_at > V2_MEMBER_DAYS_MAX * DAY:
        return "a membership too long"
    if member.issued_at - now > V2_AHEAD_MAX:
        return _AHEAD
    if now >= member.expires_at:
        return "expired"
    if authority.issuer(member.issuer, member.issued_at) is None:
        return _NO_ISSUER
    return None


def _admit_ends(grant: Grant) -> int:
    return grant.expires_at + V2_PROVISIONAL_SECONDS


def _void_admission(authority: Authority, grant: Grant, admit: Admit,
                    now: int) -> str | None:
    """The same for a GRANT and its ADMIT, bans and other subjects aside."""
    if grant.net != authority.net or admit.net != authority.net:
        return "another network"
    if admit.grant != grant.name or admit.host not in grant.hosts:
        return "the host was not given this invitation"
    if grant.invite_id == NO_INVITE:
        return "no invitation"
    if grant.expires_at - grant.issued_at > V2_LONG_SECONDS_MAX:
        return "an invitation too long"
    if grant.issued_at - now > V2_AHEAD_MAX:
        return _AHEAD
    if not (grant.issued_at - V2_CLOCK_TOLERANCE <= admit.admitted_at
            <= grant.expires_at + V2_CLOCK_TOLERANCE):
        return "admitted outside the dates of the invitation"
    if now >= _admit_ends(grant):
        return "expired"
    if authority.issuer(grant.issuer, grant.issued_at) is None:
        return _NO_ISSUER
    return None


def _rank(doc) -> tuple:
    """Which of two documents about the same thing counts. The name settles the
    ties the document leaves open, so that all nodes keep the same one."""
    if isinstance(doc, Member):
        return doc.expires_at, doc.name
    if isinstance(doc, Ban):
        return doc.seq, doc.state == BANNED, doc.name
    if isinstance(doc, Commit):
        return doc.seq, not doc.on, doc.name
    if isinstance(doc, Lift):
        return doc.seq, doc.name
    return doc.epoch, doc.name


class Registry:
    """The documents of one node, whose own public key is ``own_pub``.

    The node keeps ``connected`` up to date: the ``KH`` of the peers it has a
    link with, whose MEMBER is never dropped to make room. It writes
    :meth:`dump` to disk whenever an answer says something was learned."""

    def __init__(self, own_pub: bytes) -> None:
        self.own = key_hash(own_pub)
        self.connected: set[bytes] = set()
        self._clear()

    def _clear(self) -> None:
        self.authority: Authority | None = None
        self._members: dict[tuple[bytes, bytes], Member] = {}   # subject, issuer
        self._bans: dict[tuple[bytes, bytes], Ban] = {}         # subject, issuer
        self._lifts: dict[bytes, Lift] = {}                     # subject
        self._admits: dict[tuple[bytes, bytes], tuple[Grant, Admit]] = {}
        #                  invite_id, subject; in the order first seen
        self._commits: dict[bytes, Commit] = {}                 # node
        self._forgotten: set[bytes] = set()     # COMMITs the operator set aside
        # Who we signed for, by invitation, and until when that matters.
        self._redeemed: dict[bytes, tuple[bytes, int]] = {}
        self._banned: set[bytes] = set()        # derived: the bans in force
        self._banned_ids: frozenset[bytes] | None = None

    # -- what is known ------------------------------------------------------

    @property
    def net(self) -> bytes | None:
        return self.authority.net if self.authority else None

    @property
    def legacy_allowed(self) -> bool:
        return self.authority is None or self.authority.legacy_allowed

    def inviters(self) -> tuple[bytes, ...]:
        """The public keys that may invite and ban, the root first."""
        if self.authority is None:
            return ()
        return (self.authority.root_pub,
                *(d.pub for d in self.authority.listed if d.status == ACTIVE))

    def is_banned(self, kh: bytes) -> bool:
        return kh in self._banned

    def banned_ids(self) -> frozenset[bytes]:
        """The NodeIDs under a ban, to drop packets by; built once per change."""
        if self._banned_ids is None:
            self._banned_ids = frozenset(kh[:ID_LEN] for kh in self._banned)
        return self._banned_ids

    def is_committed(self, kh: bytes) -> bool:
        """Whether v1 is refused with this node."""
        held = self._commits.get(kh)
        return held is not None and held.on and kh not in self._forgotten

    def committed_ids(self) -> frozenset[bytes]:
        """The NodeIDs v1 is refused with."""
        return frozenset(kh[:ID_LEN] for kh in self._commits if self.is_committed(kh))

    def banned(self) -> list[bytes]:
        return sorted(self._banned)

    def known_keys(self) -> set[bytes]:
        """Every key a document here speaks of."""
        return {*self._issuers(), *self._banned, *self._commits,
                *(subject for subject, _issuer in self._members),
                *(subject for _invite, subject in self._admits)}

    def forget_commit(self, kh: bytes) -> None:
        """``link forget-v2``: until its next v2 exchange or a higher ``seq``."""
        if kh in self._commits:
            self._forgotten.add(kh)

    def member_of(self, kh: bytes, now: int) -> Member | None:
        """The valid MEMBER held for this key that lasts longest, ban aside."""
        held = [m for m in self._held_for(kh)
                if _void_member(self.authority, m, now) is None]
        return max(held, key=_rank, default=None)

    def issuer_of(self, node: bytes, now: int) -> bytes | None:
        """Who let this NodeID in: the issuer of its MEMBER, or itself when it
        is in office. None when it is no member, or banned."""
        if node in self.banned_ids() or self.authority is None:
            return None
        for kh in self._issuers():
            if kh[:ID_LEN] == node and self.authority.in_office(kh):
                return kh
        for subject in {s for s, _i in self._members if s[:ID_LEN] == node}:
            member = self.member_of(subject, now)
            if member is not None:
                return member.issuer
        return None

    def provisional(self, now: int) -> dict[bytes, tuple[bytes, int]]:
        """Who is in on a host's word alone: ``{key: (host, until when)}``. A
        host can invent them, so a person has to be able to see them."""
        lasting = {m.subject for m in self.members(now)}
        found = {}
        for (_invite, subject), (grant, admit) in self._admits.items():
            if (subject not in lasting and not self.is_banned(subject)
                    and not self.authority.in_office(subject)
                    and self._admission(grant, admit, now) is None):
                found[subject] = admit.host, _admit_ends(grant)
        return found

    def in_now(self, now: int) -> set[bytes]:
        """Everybody a valid document lets in today."""
        return {*(m.subject for m in self.members(now)), *self.provisional(now),
                *(key_hash(pub) for pub in self.inviters())}

    def members(self, now: int) -> list[Member]:
        """One MEMBER for each member that has one, the banned left out."""
        subjects = dict.fromkeys(subject for subject, _issuer in self._members)
        found = (self.member_of(kh, now) for kh in subjects if not self.is_banned(kh))
        return [m for m in found if m is not None]

    def not_ready(self, now: int) -> set[bytes]:
        """The nodes that closing v1 would leave behind: no COMMIT held (§9.4).

        A machine still in v1 with no valid MEMBER is not known here: the node
        asks about those it knows by a v1 certificate (`change_authority`)."""
        everybody = {m.subject for m in self.members(now)}
        everybody |= {key_hash(pub) for pub in self.inviters()}
        return {kh for kh in everybody if not self.is_committed(kh)}

    def falls_with(self, kh: bytes, now: int) -> tuple[list[Member], list[Ban]]:
        """What only this issuer upholds: void as soon as the root removes it."""
        self._need_authority()
        members = [m for m in self.members(now) if all(
            other.issuer == kh or _void_member(self.authority, other, now)
            for other in self._held_for(m.subject))]
        bans = [ban for (subject, issuer), ban in self._bans.items()
                if issuer == kh and self._upholders(subject) == [kh]]
        return members, bans

    def own_credential(self, now: int) -> Credential | None:
        """What to present: office, the longest MEMBER, or the ADMIT. ``None``
        leaves the v1 chain. Presented even under a ban: the AUTHORITY in it may
        be the one that frees us."""
        authority = self.authority
        if authority is None:
            return None
        if authority.in_office(self.own):
            return Credential(OFFICE, authority)
        member = self.member_of(self.own, now)
        if member is not None:
            return Credential(DIRECT, authority, member=member)
        for (_invite, subject), (grant, admit) in self._admits.items():
            if subject == self.own and self._admission(grant, admit, now) is None:
                return Credential(PROVISIONAL, authority, grant=grant, admit=admit)
        return None

    def wants_renewal(self, now: int) -> bool:
        """Past half the life of our own MEMBER: ask any inviting node."""
        if self.authority is None or self.authority.in_office(self.own):
            return False
        member = self.member_of(self.own, now)
        return member is not None and self._due(member, now)

    @staticmethod
    def _due(member: Member, now: int) -> bool:
        return 2 * now >= member.issued_at + member.expires_at

    def _issuers(self):
        return (self.authority.net, *self.authority.by_hash) if self.authority else ()

    def _held_for(self, kh: bytes) -> list[Member]:
        found = (self._members.get((kh, issuer)) for issuer in self._issuers())
        return [m for m in found if m is not None]

    # -- bans ---------------------------------------------------------------

    def _upholders(self, kh: bytes) -> list[bytes]:
        """The issuers whose ban on this key stands, whether or not its office
        shields it for now."""
        lift = self._lifts.get(kh)
        out = []
        for issuer in self._issuers():
            ban = self._bans.get((kh, issuer))
            if ban is not None and ban.state == BANNED and not (
                    lift is not None and ban.seq <= lift.cancels(issuer)):
                out.append(issuer)
        return out

    def _weigh(self, kh: bytes) -> bool:
        """Recompute one ban; whether that changed anything."""
        banned = not self.authority.in_office(kh) and bool(self._upholders(kh))
        if banned == (kh in self._banned):
            return False
        (self._banned.add if banned else self._banned.discard)(kh)
        self._banned_ids = None
        return True

    # -- admissions ---------------------------------------------------------

    def _taken(self, invite_id: bytes, subject: bytes) -> bool:
        """Somebody else has a MEMBER from this invitation."""
        return invite_id != NO_INVITE and any(
            m.invite_id == invite_id and m.subject != subject
            for m in self._members.values())

    def _admission(self, grant: Grant, admit: Admit, now: int) -> str | None:
        """Why an ADMIT is void, signatures aside. As in the functions it uses,
        ``_NO_ISSUER`` is said only when nothing else is wrong."""
        why = _void_admission(self.authority, grant, admit, now)
        if why not in (None, _NO_ISSUER):
            return why
        if self.is_banned(admit.host):
            return "the host is banned"
        if self._taken(grant.invite_id, admit.subject):
            return "the invitation was used by another"
        return why

    def _crowded(self, grant: Grant, subject: bytes, now: int) -> bool:
        """Two others stand on this invitation already. One whose host was banned
        since does not count, or a bad host could use the places up."""
        others = [pair for (invite, other), pair in self._admits.items()
                  if invite == grant.invite_id and other != subject]
        return sum(self._admission(*pair, now) is None
                   for pair in others) >= V2_ADMITS_PER_INVITE

    # -- AUTHORITY ----------------------------------------------------------

    def _consider(self, new: Authority) -> Absorbed:
        """An AUTHORITY of our own network: adopt it if it is a later word."""
        held = self.authority
        if new.epoch < held.epoch or new.name == held.name:
            return Absorbed()
        if not new.verify(new.root_pub):
            return _forged(1)
        alerts = (Alert.AUTHORITY_CONFLICT,) if new.epoch == held.epoch else ()
        if _rank(new) < _rank(held):
            return Absorbed(verified=1, alerts=alerts)
        self._adopt(new)
        return Absorbed(new=True, changed=True, verified=1, alerts=alerts)

    def _adopt(self, new: Authority) -> None:
        self.authority = new
        self._members = {key: m for key, m in self._members.items()
                         if new.issuer(m.issuer, m.issued_at)}
        self._bans = {key: b for key, b in self._bans.items()
                      if new.issuer(b.issuer, b.at)}
        self._admits = {key: pair for key, pair in self._admits.items()
                        if new.issuer(pair[0].issuer, pair[0].issued_at)}
        self._weigh_all()

    def _weigh_all(self) -> None:
        self._banned, self._banned_ids = set(), None
        for subject in {subject for subject, _issuer in self._bans}:
            self._weigh(subject)

    def adopt_first(self, authority: Authority) -> None:
        """Join a network. The caller has asked :func:`may_adopt_first`, or its
        operator, or has just redeemed an invitation."""
        if self.authority is not None:
            if self.authority.net != authority.net:
                raise NotAllowed("this node already belongs to a network", why="has_network")
            self._consider(authority)
            return
        if not authority.verify(authority.root_pub):
            raise NotAllowed("the authority is not signed by its root")
        self._adopt(authority)

    def forget_network(self) -> None:
        """``network forget``: undo the adoption, and all that came with it."""
        self._clear()

    # -- judging a bearer (§4.3) --------------------------------------------

    def judge(self, bearer_pub: bytes, credential_bytes: bytes, now: int, *,
              legacy=None, trusted_v1_roots=()) -> Verdict:
        """Whether the key that signed the handshake is a member.

        The caller has checked that signature: the first step of the order of
        judgement. ``legacy(chain, bearer_pub) -> bool`` decides on a v1 chain
        and must not raise; it is asked only while v1 is allowed.
        ``trusted_v1_roots`` (20-byte ids) serves only until we adopt an
        AUTHORITY: a credential good under one of theirs passes, for the link."""
        try:
            cred = Credential.parse(credential_bytes)
        except Refused:
            return Verdict(Reason.MALFORMED)
        if self.authority is None:
            return self._judge_unadopted(bearer_pub, cred, now, legacy,
                                         trusted_v1_roots)
        bearer, carried = key_hash(bearer_pub), cred.authority
        ours = carried is not None and carried.net == self.net
        step = self._consider(carried) if ours else Absorbed()
        found = dict(adopted=carried if step.new else None, changed=step.changed,
                     alerts=step.alerts)
        if self.is_banned(bearer):
            return Verdict(Reason.BANNED, **found)
        if cred.kind == JOINING:
            return Verdict(Reason.JOINING)

        why, ends, learned = "no credential", None, ()
        if ours and not step.hostile:
            why, ends, learned, changed = self._weigh_credential(bearer, cred, now)
            found["changed"] = step.changed or changed
        if why is None:
            self._forgotten.discard(bearer)
            return Verdict(Reason.OK, ends, learned=learned, **found)
        stored = self.member_of(bearer, now)
        if stored is not None:
            self._forgotten.discard(bearer)
            return Verdict(Reason.OK, stored.expires_at, handover=stored, **found)
        if cred.kind == LEGACY:
            passes = (self.legacy_allowed and legacy is not None
                      and legacy(cred.chain, bearer_pub))
            return Verdict(Reason.LEGACY if passes else Reason.NOT_MEMBER)
        if not ours:
            return Verdict(Reason.WRONG_NETWORK)
        return Verdict(Reason.NOT_MEMBER, orphan=(
            why == _NO_ISSUER and self._was_member(cred, now)), **found)

    def _judge_unadopted(self, bearer_pub, cred, now, legacy, roots) -> Verdict:
        if cred.kind == JOINING:
            return Verdict(Reason.JOINING)
        if cred.kind == LEGACY:
            passes = legacy is not None and legacy(cred.chain, bearer_pub)
            return Verdict(Reason.LEGACY if passes else Reason.NOT_MEMBER)
        if not cred.authority.verify(cred.authority.root_pub):
            return Verdict(Reason.NOT_MEMBER)
        trial = Registry(bearer_pub)
        trial._adopt(cred.authority)
        verdict = trial.judge(bearer_pub, cred.encode(), now)
        known = node_id(cred.authority.root_pub) in {bytes(r) for r in roots}
        reason = verdict.reason
        if verdict.ok and not known:
            reason = Reason.NO_AUTHORITY
        return Verdict(reason, verdict.expires_at, offered=cred.authority)

    def _weigh_credential(self, bearer: bytes, cred: Credential, now: int):
        """``(why it is void or None, when it ends, what it taught us, whether
        that may cost others their place)``"""
        if cred.kind == OFFICE:
            void = None if self.authority.in_office(bearer) else "no office"
            return void, None, (), False
        doc = cred.member if cred.kind == DIRECT else cred.admit
        if doc.subject != bearer:
            return "somebody else's credential", None, (), False
        if cred.kind == DIRECT:
            taken, void = self._take_member(cred.member, now)
            kind, raw, ends = MEMBER, cred.member.raw, cred.member.expires_at
        else:
            taken, void = self._take_admission(cred.grant, cred.admit, now)
            kind, ends = ADMIT, _admit_ends(cred.grant)
            raw = docs.pack_admission(cred.grant, cred.admit)
        return void, ends, ((kind, raw),) if taken.new else (), taken.changed

    def once_member(self, bearer: bytes, cred: Credential) -> bool:
        """Whether an issuer still listed signed for this key, whatever the date
        of its membership now. It lets nobody in."""
        member = cred.member if cred.kind == DIRECT else None
        issuer = (self.authority.issuer(member.issuer, member.issued_at)
                  if member is not None and self.authority is not None else None)
        return (issuer is not None and member.subject == bearer
                and member.net == self.net and member.verify(issuer))

    def _was_member(self, cred: Credential, now: int) -> bool:
        """Whether the credential was good under the AUTHORITY it carries, whose
        issuer the root has since dropped from the list."""
        then = cred.authority
        issuer = (cred.member or cred.grant).issuer
        if issuer in self.authority.by_hash or not then.verify(then.root_pub):
            return False
        if cred.kind == DIRECT:
            return (_void_member(then, cred.member, now) is None
                    and cred.member.verify(then.by_hash[issuer].pub))
        return (_void_admission(then, cred.grant, cred.admit, now) is None
                and cred.grant.verify(then.by_hash[issuer].pub)
                and cred.admit.verify(cred.admit.host_pub))

    # -- taking documents in (§4.5) -----------------------------------------

    def absorb(self, kind: int, data: bytes, now: int) -> Absorbed:
        """One document from a peer's ``PUT``. The caller limits what a peer may
        cost (``V2_GOV_VERIFY_PER_SECOND``) by adding up ``verified``."""
        try:
            doc = (docs.parse_admission(data) if kind == ADMIT
                   else docs.parse_document(kind, data))
        except Refused as exc:
            return Absorbed(refused=str(exc), hostile=True)
        if self.authority is None:
            if kind != AUTHORITY:
                return Absorbed(refused="no authority adopted yet")
            if not doc.verify(doc.root_pub):
                return _forged(1)
            return Absorbed(refused="not adopted yet", verified=1, offered=doc)
        if (doc[0] if kind == ADMIT else doc).net != self.net:
            return Absorbed(refused="another network")
        if kind == AUTHORITY:
            return self._consider(doc)
        if kind == MEMBER:
            return self._take_member(doc, now)[0]
        if kind == ADMIT:
            return self._take_admission(*doc, now)[0]
        return {BAN: self._take_ban, LIFT: self._take_lift,
                COMMIT: self._take_commit}[kind](doc)

    def _take_member(self, new: Member, now: int) -> tuple[Absorbed, str | None]:
        """``(what happened, why it is void or None)``: a MEMBER can be good and
        not worth keeping."""
        void = _void_member(self.authority, new, now)
        if void:
            return Absorbed(refused=void), void
        key = new.subject, new.issuer
        held = self._members.get(key)
        if held is not None and held.name == new.name:
            return Absorbed(), None
        if not new.verify(self.authority.issuer(new.issuer, new.issued_at)):
            return _forged(1), "a false signature"
        if held is not None and _rank(new) <= _rank(held):
            return Absorbed(verified=1), None
        if held is None and not self._room_for_member(new):
            return Absorbed(refused=_NO_ROOM, verified=1), None
        self._members[key] = new
        # Provisional members of the same invitation fall with this.
        changed = any(invite == new.invite_id and subject != new.subject
                      for invite, subject in self._admits)
        return Absorbed(new=True, changed=changed, verified=1), None

    def _room_for_member(self, new: Member) -> bool:
        share = V2_MEMBERS if new.issuer == self.net else V2_MEMBERS_PER_DESIGNATED
        kept = self.connected | {self.own}
        return _room(self._members, V2_MEMBERS, share,
                     lambda m: m.issuer == new.issuer, lambda m: m.expires_at,
                     lambda m: m.subject in kept, new)

    def _take_admission(self, grant: Grant, admit: Admit,
                        now: int) -> tuple[Absorbed, str | None]:
        void = self._admission(grant, admit, now)
        if void:
            return Absorbed(refused=void), void
        key = grant.invite_id, admit.subject
        held = self._admits.get(key)
        if held is not None and held[1].name == admit.name:
            return Absorbed(), None
        if self._crowded(grant, admit.subject, now):
            void = "the invitation was used by two others"
            return Absorbed(refused=void), void
        if not grant.verify(self.authority.issuer(grant.issuer, grant.issued_at)):
            return _forged(1), "a false signature"
        if not admit.verify(admit.host_pub):
            return _forged(2), "a false signature"
        if held is not None and self._admission(*held, now) is None:
            return Absorbed(verified=2), None   # the same key through another host
        if not self._room_for_admission(grant, admit, now):
            # Refused as a bearer too: a subject not remembered is not counted.
            return Absorbed(refused=_NO_ROOM, verified=2), _NO_ROOM
        self._admits[key] = grant, admit
        return Absorbed(new=True, verified=2), None

    def _room_for_admission(self, grant: Grant, admit: Admit, now: int) -> bool:
        self._admits.pop((grant.invite_id, admit.subject), None)    # void by now
        others = [key for key in self._admits if key[0] == grant.invite_id]
        if len(others) >= V2_ADMITS_PER_INVITE:     # and not crowded: one is void
            del self._admits[next(key for key in others if self._admission(
                *self._admits[key], now) is not None)]
        return _room(self._admits, V2_ADMITS, V2_ADMITS_PER_HOST,
                     lambda pair: pair[1].host == admit.host,
                     lambda pair: _admit_ends(pair[0]),
                     lambda pair: pair[1].subject == self.own, (grant, admit))

    def _take_ban(self, new: Ban) -> Absorbed:
        if new.subject == self.net:
            return Absorbed(refused="the root cannot be banned")
        pub = self.authority.issuer(new.issuer, new.at)
        if pub is None:
            return Absorbed(refused=_NO_ISSUER)
        key = new.subject, new.issuer
        held = self._bans.get(key)
        if held is not None and _rank(new) <= _rank(held):
            return Absorbed()
        if not new.verify(pub):
            return _forged(1)
        if held is None:
            share = _BANS_FOR_ROOT if new.issuer == self.net else V2_BANS_PER_DESIGNATED
            if sum(b.issuer == new.issuer for b in self._bans.values()) >= share:
                return Absorbed(refused=_NO_ROOM, verified=1,
                                alerts=(Alert.BANS_FULL,))
        self._bans[key] = new
        return Absorbed(new=True, changed=self._weigh(new.subject), verified=1)

    def _take_lift(self, new: Lift) -> Absorbed:
        held = self._lifts.get(new.subject)
        if held is not None and _rank(new) <= _rank(held):
            return Absorbed()
        if not new.verify(self.authority.root_pub):
            return _forged(1)
        if held is None and len(self._lifts) >= V2_LIFTS:
            return Absorbed(refused=_NO_ROOM, verified=1, alerts=(Alert.LIFTS_FULL,))
        self._lifts[new.subject] = new
        return Absorbed(new=True, changed=self._weigh(new.subject), verified=1)

    def _has_place(self, kh: bytes) -> bool:
        """Whose COMMIT is worth keeping: the listed, and who has a MEMBER."""
        return kh in self._issuers() or bool(self._held_for(kh))

    def _take_commit(self, new: Commit) -> Absorbed:
        if not self._has_place(new.node):
            return Absorbed(refused="not a known member")
        held = self._commits.get(new.node)
        if held is not None and _rank(new) <= _rank(held):
            return Absorbed()
        if not new.verify(new.node_pub):
            return _forged(1)
        if held is None and len(self._commits) >= V2_COMMITS:
            # Those of nodes that are members no more have no claim to a place.
            gone = next((kh for kh in self._commits if not self._has_place(kh)), None)
            if gone is None:
                return Absorbed(refused=_NO_ROOM, verified=1)
            del self._commits[gone]
            self._forgotten.discard(gone)
        if held is not None and new.seq > held.seq:
            self._forgotten.discard(new.node)
        self._commits[new.node] = new
        return Absorbed(new=True, verified=1)

    # -- comparing with a peer (§4.5) ---------------------------------------

    def _table(self, kind: int) -> list[tuple[bytes, bytes, int | None]]:
        """``(name, bytes of a PUT, when it ends)`` of every document of a kind."""
        if kind == AUTHORITY:
            return [(a.name, a.raw, None) for a in (self.authority,) if a]
        if kind == MEMBER:
            return [(m.name, m.raw, m.expires_at) for m in self._members.values()]
        if kind == ADMIT:
            return [(a.name, docs.pack_admission(g, a), _admit_ends(g))
                    for g, a in self._admits.values()]
        table = {BAN: self._bans, LIFT: self._lifts, COMMIT: self._commits}[kind]
        return [(d.name, d.raw, None) for d in table.values()
                if kind != COMMIT or self._has_place(d.node)]

    def have(self, kind: int) -> tuple[bytes, ...]:
        """The names for a ``HAVE``, eight bytes each."""
        return tuple(dict.fromkeys(name[:docs.SHORT_NAME]
                                   for name, _raw, _ends in self._table(kind)))

    def missing_from(self, kind: int, their_names, now: int,
                     peer: bytes | None = None) -> list[tuple[int, bytes]]:
        """What a peer's ``HAVE`` shows it lacks, as ``(kind, document)`` to PUT.

        An AUTHORITY is preceded by the MEMBER of each end of the link (``peer``
        is the other's ``KH``): without it, the new AUTHORITY could close the very
        link that brings the repair."""
        theirs = set(their_names)
        out = [(kind, raw) for name, raw, ends in self._table(kind)
               if name[:docs.SHORT_NAME] not in theirs and (ends is None or now < ends)]
        if kind == AUTHORITY and out:
            first = (self.member_of(kh, now) for kh in (peer, self.own) if kh)
            out[:0] = [(MEMBER, m.raw) for m in first if m is not None]
        return out

    # -- signing (§4.2 to §4.4) ---------------------------------------------
    #
    # The caller first asks its peers what they hold (HAVE), so that "highest
    # known + 1" is not what a restored backup remembers.

    def _need_authority(self) -> Authority:
        if self.authority is None:
            raise NotAllowed("this node has adopted no authority", why="no_network")
        return self.authority

    def _signer(self, identity, *, root: bool = False) -> bytes:
        authority, kh = self._need_authority(), key_hash(identity.dsa_public_key)
        if root and kh != authority.net:
            raise NotAllowed("only the root can do this", why="root_only")
        if not authority.in_office(kh):
            raise NotAllowed("this node may not invite or ban", why="not_allowed")
        return kh

    def _make(self, cls, identity, **values):
        try:
            return cls.make(identity, **values)
        except Refused as exc:
            raise NotAllowed(str(exc)) from None

    def _hold(self, kind: int, doc, now: int):
        """Our own signature goes through the same gate as a peer's."""
        done = self.absorb(kind, doc.raw, now)
        if done.refused:
            raise NotAllowed(done.refused, next(iter(done.alerts), None),
                             why="full" if done.refused == _NO_ROOM else FAILED)
        return doc

    def sign_member(self, identity, subject: bytes, now: int, *,
                    invite_id: bytes | None = None) -> Member:
        """Without ``invite_id``, the one the subject came in with is repeated:
        a renewal must not make its invitation look unused."""
        issuer = self._signer(identity)
        if self.is_banned(subject):
            raise NotAllowed("this key is banned", why="banned")
        if invite_id is None:
            invite_id = next((m.invite_id for m in self._held_for(subject)
                              if m.invite_id != NO_INVITE), NO_INVITE)
        return self._hold(MEMBER, self._make(
            Member, identity, net=self.net, issuer=issuer, subject=subject,
            invite_id=invite_id, issued_at=now,
            expires_at=now + self.authority.member_days * DAY), now)

    def may_renew(self, subject: bytes, now: int) -> bool:
        return (self.authority is not None and not self.is_banned(subject)
                and self.member_of(subject, now) is not None)

    def renew(self, identity, subject: bytes, now: int) -> Member:
        """The answer to a ``RENEW``: a new MEMBER, or the one held if that is
        not half used, so that asking again costs no signature."""
        self._signer(identity)
        if not self.may_renew(subject, now):
            raise NotAllowed("no valid membership to renew")
        held = self.member_of(subject, now)
        # One that would end no later is refused by everybody, us first: it is
        # what every question would cost once the root shortened memberships.
        ends = now + self.authority.member_days * DAY
        if not self._due(held, now) or ends <= held.expires_at:
            return held
        return self.sign_member(identity, subject, now)

    def _next_ban(self, subject: bytes, issuer: bytes) -> int:
        """Above what we know of, a LIFT included: it cancels up to its number."""
        ban, lift = self._bans.get((subject, issuer)), self._lifts.get(subject)
        return 1 + max(ban.seq if ban else 0,
                       lift.cancels(issuer) if lift else 0)

    def _ban(self, identity, subject, now, state, reason) -> Ban:
        issuer = key_hash(identity.dsa_public_key)
        return self._hold(BAN, self._make(
            Ban, identity, net=self.net, issuer=issuer, subject=subject,
            seq=self._next_ban(subject, issuer), state=state, reason=reason,
            at=now), now)

    def sign_ban(self, identity, subject: bytes, now: int, *, reason: int = 0,
                 lift: bool = False) -> Ban:
        """Ban a key, or with ``lift`` take back one's own ban."""
        issuer = self._signer(identity)
        if lift:
            held = self._bans.get((subject, issuer))
            if held is None or held.state != BANNED:
                raise NotAllowed("this node has not banned that key", why="not_banned")
        elif subject == self.net:
            raise NotAllowed("the root cannot be banned", why="root")
        elif self.authority.in_office(subject):
            raise NotAllowed("only the root can remove a designated node", why="root_only")
        return self._ban(identity, subject, now, LIFTED if lift else BANNED, reason)

    def sign_lift(self, identity, subject: bytes, now: int) -> list:
        """The root cancels every ban on a key. Its own it takes back with a BAN,
        which leaves the LIFT enough places for all sixteen others."""
        root = self._signer(identity, root=True)
        if not self._upholders(subject):
            raise NotAllowed("this key is not banned", why="not_banned")
        old, pairs, out = self._lifts.get(subject), [], []
        for issuer in self._issuers():
            ban = self._bans.get((subject, issuer))
            seq = max(ban.seq if ban and ban.state == BANNED else -1,
                      old.cancels(issuer) if old else -1)
            if seq < 0:
                continue
            if issuer == root:
                out.append((BAN, self._ban(identity, subject, now, LIFTED, 0)))
            else:
                pairs.append((issuer, seq))
        if pairs:
            out.append((LIFT, self._hold(LIFT, self._make(
                Lift, identity, net=self.net, subject=subject,
                seq=old.seq + 1 if old else 1, pairs=tuple(pairs)), now)))
        return out

    def sign_authority(self, identity, now: int, *, network_name: str | None = None,
                       member_days: int | None = None,
                       legacy_allowed: bool | None = None, designate=(), retire=(),
                       remove=(), drop=(), given_up=()) -> list:
        """The first AUTHORITY, or the next: ``[(kind, document)]`` in the order to
        spread them, the AUTHORITY last.

        ``designate`` takes public keys; the others take ``KH``. ``retire`` ends
        an office on good terms and gives the node the MEMBER it now needs.
        ``remove`` is for a stolen machine: all it signed is void, and it is
        banned; sign again what :meth:`falls_with` shows first. ``drop`` takes a
        retired node off the list, once its signatures were renewed. Clearing
        ``legacy_allowed`` closes v1 (§9.4); ``given_up`` names the nodes of
        :meth:`not_ready` the operator leaves behind."""
        held, out = self.authority, []
        if held is not None:
            self._signer(identity, root=True)
        elif network_name is None:
            raise NotAllowed("a new network needs a name", why="name")
        if network_name is not None and (
                not network_name.strip() or clean_name(network_name) != network_name
                or len(network_name.encode()) > docs.NAME_MAX):
            raise NotAllowed("a name that is empty, too long, or holds characters "
                             "nobody can see", why="name")
        listed = dict(held.by_hash) if held else {}
        retire, remove, drop = set(retire), set(remove), set(drop)
        if (len(retire | remove | drop) != len(retire) + len(remove) + len(drop)
                or (retire | remove | drop) & {key_hash(pub) for pub in designate}):
            raise NotAllowed("two decisions about one node", why="changed")
        for pub in designate:
            kh = key_hash(pub)
            if kh == key_hash(identity.dsa_public_key):
                raise NotAllowed("the root needs no designation", why="root")
            if self._upholders(kh):
                raise NotAllowed("this key is banned: lift the ban first", why="banned")
            listed[kh] = Designated(bytes(pub))
        for kh in retire:
            if kh not in listed or listed[kh].status != ACTIVE:
                raise NotAllowed("not an active designated node", why="changed")
            if self._upholders(kh):
                raise NotAllowed("a ban would apply to it: lift the ban first", why="banned")
            listed[kh] = Designated(listed[kh].pub, RETIRED, now)
        for kh in remove | drop:
            if kh not in listed or (kh in drop and listed[kh].status == ACTIVE):
                raise NotAllowed("not a designated node, or still an active one", why="changed")
            del listed[kh]
        if len(listed) > V2_DESIGNATED:
            raise NotAllowed("too many designated nodes", why="full")
        was_open = held is None or held.legacy_allowed
        if legacy_allowed is None:
            legacy_allowed = was_open
        # A network that never had a v1 node starts closed.
        if held is not None and was_open and not legacy_allowed:
            if not any(d.status == ACTIVE for d in listed.values()):
                raise NotAllowed("two nodes able to invite are required", why="alone")
            if self.not_ready(now) - set(given_up):
                raise NotAllowed("some nodes are not ready for the closing", why="not_ready")
        authority = self._make(
            Authority, identity, root_pub=identity.dsa_public_key,
            epoch=held.epoch + 1 if held else 1, issued_at=now,
            legacy_allowed=legacy_allowed,
            member_days=(member_days if member_days is not None
                         else held.member_days if held else V2_MEMBER_DAYS),
            network_name=held.network_name if network_name is None else network_name,
            listed=tuple(listed.values()))
        # Only now that the AUTHORITY is known to be a good one.
        out += [(MEMBER, self.sign_member(identity, kh, now)) for kh in sorted(retire)]
        out += [(BAN, self._ban(identity, kh, now, BANNED, STOLEN))
                for kh in sorted(remove)]
        self.adopt_first(authority)
        return out + [(AUTHORITY, authority)]

    def sign_commit(self, identity, now: int, *, on: bool = True) -> Commit:
        self._need_authority()
        held = self._commits.get(key_hash(identity.dsa_public_key))
        return self._hold(COMMIT, self._make(
            Commit, identity, net=self.net, node_pub=identity.dsa_public_key,
            seq=held.seq + 1 if held else 1, on=on), now)

    def complete_admission(self, grant: Grant, admit: Admit, k_admit: bytes,
                           identity, now: int, *, short: bool) -> Member:
        """The durable MEMBER for whom our invitation let in (§4.3).

        ``short`` says the invitation was a short code. One key per invitation,
        ever: the caller MUST write :meth:`dump` before the MEMBER leaves."""
        issuer = self._signer(identity)
        subject, invite = admit.subject, grant.invite_id
        if grant.issuer != issuer:
            raise NotAllowed("another node made this invitation")
        # Before any bound: a host can invent an ADMIT, not this.
        if not same(joiner_mac(k_admit, grant.net, subject), admit.joiner_mac):
            raise NotAllowed("the joiner did not prove the code")
        held = self._members.get((subject, issuer))
        if (held is not None and held.invite_id == invite and now < held.expires_at
                and not self.is_banned(subject)):
            return held             # said again, at no signature check
        if not grant.verify(identity.dsa_public_key):
            raise NotAllowed("another node made this invitation")
        why = _void_admission(self.authority, grant, admit, now)
        if why is None and self.is_banned(admit.host):
            why = "the host is banned"
        if why is None and short and not self.authority.in_office(admit.host):
            why = "the host of a short code has lost its office"
        if why is None and self.is_banned(subject):
            why = "this key is banned"
        if why is None and not admit.verify(admit.host_pub):
            why = "a false signature"
        if why is not None:
            raise NotAllowed(why)
        signed_for = self._redeemed.get(invite, (subject,))[0]
        if signed_for != subject or self._taken(invite, subject):
            raise NotAllowed("another key redeemed this invitation",
                             Alert.SECOND_SUBJECT)
        if held is not None and held.invite_id == invite:
            raise NotAllowed("the membership has expired: a new invitation is due")
        if invite not in self._redeemed and len(self._redeemed) >= V2_MEMBERS:
            old = min(self._redeemed, key=lambda key: self._redeemed[key][1])
            if self._redeemed[old][1] > now:
                raise NotAllowed("too many invitations redeemed at once")
            del self._redeemed[old]
        member = self.sign_member(identity, subject, now, invite_id=invite)
        self._redeemed[invite] = subject, _admit_ends(grant)
        return member

    # -- on disk ------------------------------------------------------------

    def dump(self) -> bytes:
        out = [u8(1), lp(self.authority.raw if self.authority else b"")]
        for table in (self._members, self._bans, self._lifts, self._commits):
            out += [u32(len(table)), *(lp(d.raw) for d in table.values())]
        out += [u32(len(self._admits)),
                *(docs.pack_admission(*pair) for pair in self._admits.values())]
        out += [u32(len(self._redeemed)), *(
            invite + subject + u64(until)
            for invite, (subject, until) in self._redeemed.items())]
        out += [u32(len(self._forgotten)), *sorted(self._forgotten)]
        data = b"".join(out)
        return data + H(data)

    @classmethod
    def load(cls, data: bytes, own_pub: bytes, *, trusted: bool = False) -> Registry:
        """Read :meth:`dump` back; :class:`Refused` if it is not exactly that.

        ``trusted`` skips the signatures, never the shape nor the issuers. The
        hash at the end finds damage; it does not stop who can write the file."""
        if len(data) < 32 or H(data[:-32]) != data[-32:]:
            raise Refused("the file is damaged")
        self, r = cls(own_pub), Reader(data[:-32])
        r.version()
        raw = r.lp(Authority.MOST)
        authority = Authority.parse(raw) if raw else None
        self.authority = authority

        def check(doc, pub):
            if authority is None or doc.net != authority.net or pub is None:
                raise Refused("a document of no known issuer")
            if not trusted and not doc.verify(pub):
                raise Refused("a false signature")
            return doc

        def fill(most, read) -> dict:
            n, table = r.u32(), {}
            if n > most:
                raise Refused("a table is too long")
            for _ in range(n):
                key, value = read()
                if key in table:
                    raise Refused("a repeated entry")
                table[key] = value
            return table

        def member():
            m = Member.parse(r.lp(Member.MOST))
            return (m.subject, m.issuer), check(m, authority and authority.issuer(
                m.issuer, m.issued_at))

        def ban():
            b = Ban.parse(r.lp(Ban.MOST))
            return (b.subject, b.issuer), check(b, authority and authority.issuer(
                b.issuer, b.at))

        def lift():
            x = Lift.parse(r.lp(Lift.MOST))
            return x.subject, check(x, authority and authority.root_pub)

        def commit():
            c = Commit.parse(r.lp(Commit.MOST))
            return c.node, check(c, c.node_pub)

        def admission():
            g, a = Grant.parse(r.lp(Grant.MOST)), Admit.parse(r.lp(Admit.MOST))
            check(g, authority and authority.issuer(g.issuer, g.issued_at))
            if a.grant != g.name or a.host not in g.hosts:
                raise Refused("an admission without its invitation")
            return (g.invite_id, a.subject), (g, check(a, a.host_pub))

        if authority is not None:
            check(authority, authority.root_pub)
        self._members = fill(V2_MEMBERS, member)
        self._bans = fill(V2_BANS, ban)
        self._lifts = fill(V2_LIFTS, lift)
        self._commits = fill(V2_COMMITS, commit)
        self._admits = fill(V2_ADMITS, admission)
        self._redeemed = fill(V2_MEMBERS, lambda: (
            r.take(docs.INVITE_LEN), (r.take(KH_LEN), r.u64())))
        forgotten = list(fill(V2_COMMITS, lambda: (r.take(KH_LEN), None)))
        r.end()
        if forgotten != sorted(forgotten) or not self._commits.keys() >= set(forgotten):
            raise Refused("not a list of known nodes")
        self._forgotten = set(forgotten)
        self._check_shares()
        self._weigh_all()
        return self

    def _check_shares(self) -> None:
        bans = Counter(b.issuer for b in self._bans.values())
        members = Counter(m.issuer for m in self._members.values())
        hosts = Counter(a.host for _g, a in self._admits.values())
        invites = Counter(invite for invite, _subject in self._admits)
        if (bans.pop(self.net, 0) > _BANS_FOR_ROOT
                or any(subject == self.net for subject, _issuer in self._bans)
                or max(bans.values(), default=0) > V2_BANS_PER_DESIGNATED
                or members.pop(self.net, 0) > V2_MEMBERS
                or max(members.values(), default=0) > V2_MEMBERS_PER_DESIGNATED
                or max(hosts.values(), default=0) > V2_ADMITS_PER_HOST
                or max(invites.values(), default=0) > V2_ADMITS_PER_INVITE):
            raise Refused("a table over its bounds")


def _forged(verified: int) -> Absorbed:
    return Absorbed(refused="a false signature", hostile=True, verified=verified)


def _room(table: dict, total: int, share: int, mine, ends, kept, new) -> bool:
    """Make a place for ``new`` by dropping the first to expire, in its issuer's
    or host's share first. ``new`` may itself be the first, and is then refused."""
    for limit, counted in ((share, mine), (total, lambda _value: True)):
        among = [key for key, value in table.items() if counted(value)]
        if len(among) < limit:
            continue
        victim = min((key for key in among if not kept(table[key])),
                     key=lambda key: ends(table[key]), default=None)
        if victim is None or (ends(table[victim]) > ends(new) and not kept(new)):
            return False
        del table[victim]
    return True
