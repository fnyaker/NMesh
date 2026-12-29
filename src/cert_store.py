import hashlib
import json
import os
import time
from collections import Counter, deque
from .node_id import NodeID
from .cert import Certificate
from .lineage import Lineage
from . import faults, revocation
from .state_file import StateFile


# Bounds. Certificates arrive from the network — three handlers absorb them
# (`_handle_handshake`, `_handle_handshake_ack`, `_handle_found_node`) — and a
# post-quantum certificate is ~7 kB. Unbounded, the store grew on demand, and
# `get_chain_to_root` is a BFS over it called once per candidate entry of every
# FIND_NODE: a 28-byte packet buying an unbounded graph walk.
MAX_SUBJECTS = 4096          # distinct subjects we keep certificates for
MAX_PER_SUBJECT = 8          # certificates kept for one subject
# Revocations are kept for issuer/subject pairs whose certificates we may never
# have seen — that is the whole point, since forgetting one means accepting the
# certificate it voided the next time somebody presents it. So this bound is
# separate from the certificates', and revocations signed by a root we trust are
# pinned: an attacker minting revocations of its own members must not be able to
# push out the one that matters.
MAX_REVOCATIONS = 4096
# Above anything the bounds here can produce (~14 kB of hex a certificate), so
# it only ever refuses a file this module did not write.
MAX_FILE = 1024 * 1024 * 1024
BACKUP_SUFFIX = ".bak"
# A moment no certificate has expired at, for walks that ignore dates.
_NO_DATE = 0
# Of those, how many may be signed by a node we cannot place in our network.
# They are kept because the issuer's own certificate may reach us later; they
# are few because minting an identity to sign them with costs nothing.
MAX_STRANGER_REVOCATIONS = 256


def _life(cert) -> float:
    """How long a certificate has left, as a sort key. ``expires_at == 0`` is a
    root: it never dies, so it outranks everything."""
    return float("inf") if cert.expires_at == 0 else float(cert.expires_at)


def _earliest_expiry(chain) -> int:
    """When the first certificate of ``chain`` dies. 0 when none of them does.

    A chain is worth exactly its shortest-lived link: one expired certificate
    and every `verify_chain` on the network refuses the whole thing."""
    stamps = [c.expires_at for c in (chain or ()) if c.expires_at]
    return min(stamps) if stamps else 0


class CertStore:
    """
    Holds the known certificates and the trusted roots — the whole of what this
    node will accept as proof of membership, in a self-rooted P2P PKI.
    """

    def __init__(self, own_id: NodeID,
                 max_subjects: int = MAX_SUBJECTS,
                 max_per_subject: int = MAX_PER_SUBJECT,
                 max_revocations: int = MAX_REVOCATIONS) -> None:
        self._own_id = own_id
        # Insertion-ordered, oldest first: eviction takes the subject nobody has
        # mentioned for longest. Roots and every subject our own chain runs
        # through are pinned (see `_pinned`) — a bound that can make us unable
        # to authenticate is not a bound, it is an outage.
        self._certs: dict[bytes, list[Certificate]] = {}  # subject_id.raw → [Certificate]
        self._roots: set[bytes] = {own_id.raw}
        self._max_subjects = max_subjects
        self._max_per_subject = max_per_subject
        # `get_chain_to_root` memoised per subject, as (chain, good_until, built_at).
        # Cleared on any change: a stale chain is a chain that no longer
        # verifies, which is worse than recomputing one. `good_until` closes the
        # one way a cached chain can rot with nothing changing — a certificate
        # in it expiring — so the walk is redone once the clock passes it rather
        # than serving a chain every peer now refuses. 0 means "nothing in it
        # expires"; a `None` result is only ever undone by an `add`, which
        # clears the cache anyway.
        #
        # And the clock itself may step back, after a start where it was years
        # ahead: `built_at` retires what was concluded in that future.
        self._chains: dict[
            bytes, tuple[list[Certificate] | None, int, int]] = {}
        self._memberships_memo: list[Certificate] | None = None
        # (issuer_id.raw, subject_id.raw) → {"issued_at", "reason", "record"}.
        # The raw record is kept so the revocation can be re-gossiped verbatim:
        # re-signing somebody else's statement is not something we could do, and
        # a revocation nobody passes on protects only the node that heard it.
        self._revoked: dict[tuple[bytes, bytes], dict] = {}
        self._bounding = True
        self._max_revocations = max_revocations
        self._max_stranger_revocations = min(MAX_STRANGER_REVOCATIONS,
                                             max_revocations)
        # The issuers each member we signed directly had been vouched through,
        # so their revocation still reaches it (`lineage.py`). Empty everywhere
        # but on a root that has shortened chains.
        self.lineage = Lineage()
        self._file: StateFile | None = None
        self._backup: StateFile | None = None
        self._backed_up = b""          # digest of what the backup holds

    def _forget_chains(self) -> None:
        """The graph or the anchors changed: nothing walked from them holds."""
        self._chains.clear()
        self._memberships_memo = None

    def add_root(self, node_id: NodeID) -> None:
        self._roots.add(node_id.raw)
        self._forget_chains()

    def is_root(self, node_id: NodeID) -> bool:
        return node_id.raw in self._roots

    def remove_root(self, node_id: NodeID) -> bool:
        """Stop trusting an anchor. Returns whether it was one.

        The counterpart to a revocation, and the only thing that works on a
        root: a root's certificate is self-signed, so the one node entitled to
        revoke it is itself — no use when the point is that it has gone bad.
        There is nobody above a root to appeal to, so distrusting one is a
        decision by whoever runs this node and nobody else. Our own id is not
        removable: a node that is not its own root can no longer present
        anything at all."""
        if node_id == self._own_id or node_id.raw not in self._roots:
            return False
        self._roots.discard(node_id.raw)
        self._forget_chains()
        return True

    def roots(self) -> list[str]:
        """The anchors this node trusts, as hex. For the console."""
        return sorted(raw.hex() for raw in self._roots)

    def root_count(self) -> int:
        return len(self._roots)

    # -- revocation -------------------------------------------------------

    def revoke(self, record: bytes, verify) -> dict | None:
        """Absorb a signed revocation. Returns the parsed record if it told us
        something new, ``None`` if it was invalid, stale or already known.

        "New" is what decides whether the caller re-gossips, so an epidemic dies
        out instead of circulating for ever — the same shape as a pseudo claim.
        And like a pseudo claim, a revocation may only move **forward** in time
        per issuer/subject pair: replaying an older one must not walk back a
        newer statement by the same issuer.

        Two more answers come with it. Anybody can sign "I no longer vouch for
        this node", so a good signature alone decides nothing:

        ``reaches``  the issuer had vouched for this subject, as far as we can
                     see, so the statement takes something back.
        ``known``    the issuer is a member of our network, so the statement is
                     worth passing on to nodes that may see more than we do."""
        parsed = revocation.parse(record, verify)
        if parsed is None:
            return None
        key = (parsed["issuer_id"].raw, parsed["subject_id"].raw)
        held = self._revoked.get(key)
        if held is not None and parsed["issued_at"] <= held["issued_at"]:
            return None
        self._revoked[key] = {"issued_at": parsed["issued_at"],
                              "reason": parsed["reason"],
                              "record": bytes(record)}
        self._forget_chains()
        # Drop what it just voided. Filtering them out of every walk would be
        # enough to be *correct*, but they would go on occupying slots in a
        # bounded list and being written to disk for ever — the same reason
        # `prune_expired` exists.
        voided = [c for c in self._certs.get(parsed["subject_id"].raw, ())
                  if self.is_revoked(c)]
        if voided:
            live = [c for c in self._certs[parsed["subject_id"].raw]
                    if c not in voided]
            if live:
                self._certs[parsed["subject_id"].raw] = live
            else:
                del self._certs[parsed["subject_id"].raw]
            self._forget_chains()
        parsed["reaches"] = bool(voided) or self.lineage.vouched(
            parsed["issuer_id"].raw, parsed["subject_id"].raw)
        parsed["known"] = self.places(parsed["issuer_id"])
        if self._bounding:
            self._enforce_revocation_bound()
        return parsed

    def places(self, node_id: NodeID) -> bool:
        """Is this node a member of our network, as far as we can prove?"""
        return (node_id.raw in self._roots
                or self.get_chain_to_root(node_id) is not None)

    def _enforce_revocation_bound(self) -> None:
        """Make room at the expense of whoever is taking it up.

        Strangers first, within their own small share. Then the member that
        said the most, its oldest first: evicting the oldest of everybody let
        one member mint revocations of nodes that never existed until the one
        that mattered fell out, and the node it named came back. What a trusted
        root said is never dropped."""
        if len(self._revoked) <= self._max_stranger_revocations:
            return
        placed: dict[bytes, bool] = {}
        for issuer, _subject in self._revoked:
            if issuer not in placed:
                placed[issuer] = self.places(NodeID(issuer))
        strangers = deque(k for k in self._revoked if not placed[k[0]])
        while strangers and (len(strangers) > self._max_stranger_revocations
                             or len(self._revoked) > self._max_revocations):
            del self._revoked[strangers.popleft()]
        while len(self._revoked) > self._max_revocations:
            said = Counter(k[0] for k in self._revoked
                           if k[0] not in self._roots)
            if not said:
                return          # everything left was said by an anchor we trust
            loudest = said.most_common(1)[0][0]
            del self._revoked[next(k for k in self._revoked if k[0] == loudest)]

    def is_revoked(self, cert: Certificate) -> bool:
        """Has this certificate's issuer taken it back?

        A revocation names a **moment**, not a certificate: everything that
        issuer signed for that subject at or before it is void. Naming one
        certificate would leave whichever copy the attacker kept quiet about,
        and a subject may hold several from one issuer. A certificate issued
        *after* the revocation stands — an issuer that changes its mind does so
        by signing again, which keeps readmission a deliberate act."""
        held = self._revoked.get((cert.issuer_id.raw, cert.subject_id.raw))
        return held is not None and cert.issued_at <= held["issued_at"]

    def revocation_for(self, subject: NodeID) -> dict | None:
        """The most recent revocation held against a subject, whoever issued
        it — what the console shows and what a link check asks."""
        best = None
        for (_issuer, subject_raw), held in self._revoked.items():
            if subject_raw != subject.raw:
                continue
            if best is None or held["issued_at"] > best["issued_at"]:
                best = held
        return best

    def is_disowned(self, subject: NodeID) -> bool:
        """Was this node's membership taken back, and has it no other?

        `revocation_for` alone answers "did anybody say so", and anybody can."""
        return (self.revocation_for(subject) is not None
                and self.get_chain_to_root(subject) is None)

    def took_back(self, issuer: NodeID, cert: Certificate) -> bool:
        """Has ``issuer`` disowned this certificate's subject since it was
        signed, whoever signed it?"""
        held = self._revoked.get((issuer.raw, cert.subject_id.raw))
        return held is not None and cert.issued_at <= held["issued_at"]

    def revocations(self) -> list[bytes]:
        """Every record we hold, verbatim."""
        return [held["record"] for held in self._revoked.values()]

    def revocations_to_share(self, limit: int) -> list[bytes]:
        """For catching a peer up: what members of our network said, the roots'
        first. A stranger's is ours to keep, not to spread."""
        issuers = {issuer for issuer, _subject in self._revoked}
        placed = {raw for raw in issuers if self.places(NodeID(raw))}
        rows = [(key[0] not in self._roots, held["record"])
                for key, held in self._revoked.items() if key[0] in placed]
        rows.sort(key=lambda row: row[0])       # stable: heard order within
        return [record for _, record in rows[:limit]]

    def ancestors(self, node_id: NodeID) -> set[bytes]:
        """Who vouched for this node, directly or through however many hands.

        The certificate store has always been a graph of who vouched for whom,
        and nothing has ever queried it as one. This is the cheap half: the
        chain we would present for a node already names its whole line of
        descent, and it is memoised, so an ancestry lookup costs a dictionary
        hit. Roots are excluded — everybody in a network shares its root, so
        "they have a common ancestor" is only ever interesting below it."""
        chain = self.get_chain_to_root(node_id)
        if not chain:
            return set()
        line = {cert.issuer_id.raw for cert in chain}
        line.discard(node_id.raw)
        return line - self._roots

    def shared_ancestor(self, node_ids) -> tuple[bytes | None, int]:
        """The issuer the most of these nodes descend from, and how many.

        ``(None, 0)`` when they have nothing below a root in common — which is
        what a set of genuinely unrelated nodes looks like, and the answer that
        should reassure. What the caller does with a high count is never to
        accuse the nodes: a family is not a conspiracy. It is to notice that
        several voices it was about to count as independent are one."""
        counts: dict[bytes, int] = {}
        for node_id in node_ids:
            for ancestor in self.ancestors(node_id):
                counts[ancestor] = counts.get(ancestor, 0) + 1
        if not counts:
            return None, 0
        best = max(counts, key=counts.get)
        return best, counts[best]

    def family(self, node_id: NodeID) -> bytes | None:
        """The identity at the top of this node's line, just below a root.

        `ancestors` answers "who vouched for this node, at any depth"; this
        answers "whose *side* is it on", which is the question you have to ask
        before counting several nodes as several voices. A node certified
        directly by a root is its own family — a root's direct children are as
        independent as the network can make them. Anything deeper belongs to
        the identity the root vouched for, however many hands the membership
        passed through afterwards: an attacker who inserts levels to look like
        several families still had to get *one* membership from the root, and
        that is the cost the grouping is meant to charge.

        ``None`` for a node whose chain we cannot walk, which the callers read
        as "no family" and never as "the same family as somebody else"."""
        chain = self.get_chain_to_root(node_id)
        if not chain:
            return None
        # The chain runs node → … → root, so the certificate before the root's
        # own is the one the root issued: its subject heads the line.
        return chain[-2].subject_id.raw if len(chain) >= 2 else node_id.raw

    def subjects(self) -> list[NodeID]:
        """The nodes a certificate here names, ourselves included."""
        return [NodeID(raw) for raw in self._certs]

    def certs_for(self, node_id: NodeID) -> list[Certificate]:
        """Every certificate held for one subject, expired ones included. A
        copy: the caller must not be able to edit the store by iterating it."""
        return list(self._certs.get(node_id.raw, ()))

    def fingerprints(self, limit: int) -> list[bytes]:
        """Short names for the certificates we hold, most recently useful first.

        Sent with a lookup so the answer can refer to one instead of shipping it
        again: a post-quantum certificate is ~7 kB, chains overwhelmingly end on
        the same root, and a node re-learning the same handful of them every
        lookup round was the single largest thing on an idle node's wire.

        Most recently useful first because the list is capped and `_touch`
        already orders subjects that way — the certificates a chain to us runs
        through are the ones an answer will name."""
        out: list[bytes] = []
        if limit <= 0:
            return out
        for certs in reversed(list(self._certs.values())):
            for cert in certs:
                out.append(cert.fingerprint())
                if len(out) >= limit:
                    return out
        return out

    def by_fingerprint(self, fingerprint: bytes) -> Certificate | None:
        """The certificate with this short name, if we hold it.

        Nothing arriving from the network can put a certificate here — this only
        ever finds one we already verified and stored, which is what makes it
        safe to let a peer name one instead of sending it."""
        for certs in self._certs.values():
            for cert in certs:
                if cert.fingerprint() == fingerprint:
                    return cert
        return None

    def knows(self, node_id: NodeID) -> bool:
        """Do we hold any certificate at all for this subject?

        Asked on the path that absorbs a routing answer (rule A1 counts
        subjects that are new *to us*), so it answers from the index and never
        builds the list `certs_for` returns."""
        return bool(self._certs.get(node_id.raw))

    def has_issued(self) -> bool:
        """Has this node ever vouched for somebody else?

        What separates a network's founder from a node that never joined:
        both are their own root and trust nobody else, so a chain of one
        self-signed certificate is all either can present — and the founder's
        authenticates everywhere its members are, while the fresh node's
        authenticates nowhere. Nothing else in the store tells them apart, and
        an operator shown the same sentence for both cannot act on it."""
        own = self._own_id.raw
        return any(cert.issuer_id.raw == own and not cert.is_self_signed
                   for certs in self._certs.values() for cert in certs)

    def add(self, cert: Certificate) -> bool:
        # An expired certificate proves nothing and never will again, but it
        # still costs a slot in a bounded list — so a peer replaying old
        # certificates could crowd out the live one for a subject it chose.
        return not cert.is_expired() and self._insert(cert)

    def _insert(self, cert: Certificate) -> bool:
        if self.is_revoked(cert):
            return False
        key = cert.subject_id.raw
        existing = self._certs.setdefault(key, [])
        for e in existing:
            if e.signature == cert.signature:
                self._touch(key)
                return True  # already present
        existing.append(cert)
        # Cleared before the bounds run, not after: both of them ask what our
        # own chain is made of, and a chain computed from the graph as it was a
        # certificate ago can name the wrong certificates to keep.
        self._forget_chains()
        # Oldest first within a subject: a peer presenting chain after chain
        # cannot make one subject's list grow without end. The certificates our
        # own memberships run through are not candidates; when there is nothing
        # else, it is the newcomer that goes.
        kept = True
        if len(existing) > self._max_per_subject:
            load_bearing = self._chain_signatures()
            while len(existing) > self._max_per_subject:
                victim = next((c for c in existing
                               if c.signature not in load_bearing), existing[-1])
                existing.remove(victim)
                kept = kept and victim is not cert
            self._forget_chains()
        self._touch(key)
        self._enforce_bounds()
        return kept

    def _touch(self, key: bytes) -> None:
        entry = self._certs.pop(key, None)
        if entry is not None:
            self._certs[key] = entry

    def _chain_signatures(self) -> set[bytes]:
        """The certificates our own chains are made of. Memoised with them."""
        return {c.signature for c in self._own_chain()}

    def _own_chain(self) -> list[Certificate]:
        """What we present today, and every membership we hold whatever today's
        date is: a clock that is ahead must not make ours evictable."""
        return ((self.get_chain_to_root(self._own_id) or [])
                + self._memberships())

    def _memberships(self) -> list[Certificate]:
        if self._memberships_memo is None:
            self._memberships_memo = self._find_memberships()
        return self._memberships_memo

    def _find_memberships(self) -> list[Certificate]:
        """Every chain from us to an anchor, dates ignored: per issuer, the
        longest-lived certificate it gave us and the chain above it. At most
        `MAX_PER_SUBJECT` chains. Changes nothing, so a writer thread may ask."""
        newest: dict[bytes, Certificate] = {}
        for cert in list(self._certs.get(self._own_id.raw, ())):
            held = newest.get(cert.issuer_id.raw)
            if (not cert.is_self_signed and not self.is_revoked(cert)
                    and (held is None or _life(cert) > _life(held))):
                newest[cert.issuer_id.raw] = cert
        found: list[Certificate] = []
        for cert in newest.values():
            above = self._build_chain_to_root(cert.issuer_id, _NO_DATE)
            if above:
                found += [cert, *above]
        return found

    def _own_chain_subjects(self) -> set[bytes]:
        """Every subject our own chain runs through.

        Not just us and the root: the issuers in between are what joins the two.
        Losing one leaves us presenting a chain that stops short of a root,
        which no peer can verify — we would go on authenticating everyone else
        while nobody could authenticate us, and no error would be raised
        anywhere. Memoised with the chain, so this costs a lookup."""
        chain = self._own_chain()
        subjects = {c.subject_id.raw for c in chain}
        subjects.update(c.issuer_id.raw for c in chain)
        subjects.add(self._own_id.raw)
        return subjects

    def _pinned(self, key: bytes) -> bool:
        """Subjects eviction may never take: the roots, and our own chain.

        Losing a root means every chain anchored there stops verifying; losing
        any link of our own chain means we can no longer present one at all."""
        return key in self._roots or key in self._own_chain_subjects()

    def _enforce_bounds(self) -> None:
        while len(self._certs) > self._max_subjects:
            victim = next((k for k in self._certs if not self._pinned(k)), None)
            if victim is None:
                return          # everything left is load-bearing
            del self._certs[victim]

    def add_all(self, certs) -> None:
        """Absorb a chain in one go — one bound check, one cache clear."""
        for cert in certs:
            self.add(cert)

    def get_chain_to_root(self, target: NodeID,
                          now: int | None = None) -> list[Certificate] | None:
        """
        A BFS over the issuance graph, looking for a path from target up to a
        known root.

        ``now`` answers "what would we present at that moment?" — the renewal
        sweep and the console use it to see an expiry coming. It bypasses the
        cache rather than poisoning it with an answer for another time.

        We prefer a chain anchored on an **external** root (the network): a node
        that joined a network is also its own self-signed root, but presenting
        ``[own_self_signed_cert]`` authenticates nothing to peers (nobody trusts
        that root). The network chain (through the issuer that invited us) is
        the only one others can verify; the self-root is kept only as a
        fallback.

        Returns [cert_target, ..., cert_root_self_signed] or None.

        **Expired certificates are not walked.** A chain carrying one is refused
        by every `verify_chain` on the network, so returning it is not a
        degraded answer, it is a wrong one: the node would go on presenting a
        chain nobody accepts while a shorter live path sat unused beside it.

        **Of the live ones, the longest-lived wins.** A renewal arrives beside
        the certificate it replaces, both valid; walking insertion order kept
        presenting the old one until the day it died, so the renewal changed
        nothing an operator could see, the countdown never moved, and the sweep
        went on asking every six hours for the rest of the old one's life.

        Memoised per subject: this is a BFS over the issuance graph and
        `_handle_find_node` runs it once per candidate it considers (up to
        `_FIND_NODE_SCAN`), so recomputing it per query made one small packet
        buy a great deal of walking. The cache is dropped whenever the graph or
        the root set changes, and expires with the earliest certificate in it.
        """
        if now is not None:
            return self._build_chain_to_root(target, now)
        now = int(time.time())
        cached = self._chains.get(target.raw)
        if (cached is not None and now >= cached[2]
                and (cached[1] == 0 or now <= cached[1])):
            return cached[0]
        chain = self._build_chain_to_root(target, now)
        self._chains[target.raw] = (chain, _earliest_expiry(chain), now)
        return chain

    def chain_expires_at(self, target: NodeID) -> int | None:
        """When the chain we would present for ``target`` stops verifying.

        ``0`` for a chain nothing expires (a bare self-signed root), ``None``
        when there is no chain at all. This is what tells a node its own
        membership is running out while it can still do something about it —
        the alternative is finding out from peers that stop authenticating it,
        which looks exactly like a network fault."""
        chain = self.get_chain_to_root(target)
        if chain is None:
            return None
        return _earliest_expiry(chain)

    def prune_expired(self, now: int | None = None) -> int:
        """Drop the certificates that have expired. Returns how many went.

        **Except ours.** The date is this machine's opinion, and a clock that
        came up years ahead would otherwise delete our membership for good: no
        chain means no link to ask for another on. What we were given last by
        each issuer, and the chains above it, are kept until something better
        than a date replaces them — a renewal, or a revocation. They verify for
        nobody meanwhile: `_usable` still asks the clock. For the same reason a
        founder keeps one certificate it issued (`has_issued`).

        Nothing verifies against them any more, but `save` wrote them back for
        ever and they still counted against `MAX_PER_SUBJECT` — so a subject
        whose certificate had been renewed a few times could fill its own slot
        list with corpses and start evicting the live one."""
        stamp = int(time.time()) if now is None else now
        removed = 0
        keep: set[bytes] | None = None
        for key, certs in list(self._certs.items()):
            if not any(c.is_expired(stamp) for c in certs):
                continue
            if keep is None:
                keep = self._outlives_its_date(stamp)
            live = [c for c in certs
                    if not c.is_expired(stamp) or c.signature in keep]
            if len(live) == len(certs):
                continue
            removed += len(certs) - len(live)
            if live:
                self._certs[key] = live
            else:
                del self._certs[key]
        if removed:
            self._forget_chains()
        return removed

    def _outlives_its_date(self, stamp: int) -> set[bytes]:
        """Signatures `prune_expired` leaves alone. Bounded by our own list."""
        newest: dict[bytes, Certificate] = {}
        for cert in self._certs.get(self._own_id.raw, ()):
            held = newest.get(cert.issuer_id.raw)
            if held is None or _life(cert) > _life(held):
                newest[cert.issuer_id.raw] = cert
        keep = {c.signature for c in (*newest.values(), *self._memberships())}
        issued = [c for certs in self._certs.values() for c in certs
                  if c.issuer_id == self._own_id and not c.is_self_signed]
        if issued and all(c.is_expired(stamp) for c in issued):
            keep.add(max(issued, key=_life).signature)
        return keep

    def _build_chain_to_root(self, target: NodeID,
                             now: int | None = None) -> list[Certificate] | None:
        now = int(time.time()) if now is None else now
        target_certs = [c for c in self._certs.get(target.raw, ())
                        if self._usable(c, now)]
        if not target_certs:
            return None

        visited: set[bytes] = {target.raw}
        # An external issuer first (the network chain is the only one a peer can
        # verify), then the longest-lived — a renewal must take over from the
        # certificate it replaces, not wait for it to die.
        sorted_certs = sorted(
            target_certs, key=lambda c: (1 if c.is_self_signed else 0, -_life(c)))
        queue: deque[tuple[bytes, list[Certificate]]] = deque(
            (c.issuer_id.raw, [c]) for c in sorted_certs
        )
        self_anchored: list[Certificate] | None = None  # fallback: our own root

        while queue:
            current_raw, path = queue.popleft()

            if current_raw in self._roots:
                last = path[-1]
                if last.is_self_signed:
                    chain = path
                else:
                    chain = None
                    for rc in self._live(current_raw, now):
                        if rc.is_self_signed:
                            chain = path + [rc]
                            break
                    if chain is None:
                        # Root known but no self-signed cert yet — keep BFS going
                        if current_raw not in visited:
                            visited.add(current_raw)
                            for cert in self._live(current_raw, now):
                                queue.append((cert.issuer_id.raw, path + [cert]))
                        continue
                if current_raw != self._own_id.raw:
                    return chain            # anchored on the network root — best
                if self_anchored is None:
                    self_anchored = chain   # only good if nothing external exists
                continue

            if current_raw in visited:
                continue
            visited.add(current_raw)

            for cert in self._live(current_raw, now):
                queue.append((cert.issuer_id.raw, path + [cert]))

        return self_anchored

    def _usable(self, cert: Certificate, now: int) -> bool:
        """Is this certificate worth walking? One predicate, asked everywhere
        the graph is traversed: an expired or revoked certificate is refused by
        every `verify_chain` on the network, so a chain built on one is not a
        weaker answer but a wrong one."""
        return not cert.is_expired(now) and not self.is_revoked(cert)

    def _live(self, key: bytes, now: int) -> list[Certificate]:
        """The certificates held for one subject that are still worth
        presenting, longest-lived first — so a walk that stops at the first
        usable one stops at the best one."""
        return sorted((c for c in self._certs.get(key, ())
                       if self._usable(c, now)), key=_life, reverse=True)

    def verify_chain(self, chain: list[Certificate]) -> NodeID | None:
        """
        Verify a chain presented by a peer.
        Returns the anchor (the root's NodeID) if it is valid, None otherwise.

        Invariants:
          1. Every cert holds its own invariants (already checked at parse time).
          2. Unbroken issuance links.
          3. The last cert is self-signed.
          4. The last cert.subject_id is in roots.
          5. No expired cert, and none its issuer has taken back.

        A revoked link anywhere voids the whole chain, not just the hop it sits
        on: everything below it was vouched for *through* the node that has just
        been disowned.
        """
        if not chain:
            return None

        now = int(time.time())
        for cert in chain:
            if not self._usable(cert, now):
                return None

        for i in range(len(chain) - 1):
            if not self._issued_by(chain[i], chain[i + 1]):
                return None

        last = chain[-1]
        if not last.is_self_signed:
            return None
        if last.subject_id.raw not in self._roots:
            return None

        return last.subject_id

    def verify_chain_of(self, holder: NodeID,
                        chain: list[Certificate]) -> NodeID | None:
        """`verify_chain`, for a chain somebody **presents as their own**.

        Chains travel in the clear and are handed out in every routing answer,
        so a valid one proves that some node is a member and nothing about who
        is holding it out. The first certificate has to be the holder's: its
        subject id is the hash of the key the holder just signed with. Every
        handshake asks this one and never `verify_chain`."""
        if not chain or chain[0].subject_id != holder:
            return None
        return self.verify_chain(chain)

    def once_led_to(self, holder: NodeID, chain: list[Certificate],
                    root: bytes) -> bool:
        """Whether this chain is the holder's own and led to ``root``, whatever
        its dates. It lets nobody in: it says a machine is worth showing."""
        return (bool(chain) and chain[0].subject_id == holder
                and all(self._issued_by(one, above)
                        for one, above in zip(chain, chain[1:]))
                and chain[-1].is_self_signed and chain[-1].subject_id.raw == root)

    @staticmethod
    def _issued_by(cert: Certificate, above: Certificate) -> bool:
        return (cert.issuer_id == above.subject_id
                and cert.issuer_pub == above.subject_pub)

    # -- on disk ----------------------------------------------------------

    def _document(self) -> tuple[dict, bytes]:
        """``(what the file says, a digest of what cannot be re-learned)``.

        Runs on a writer thread while the loop goes on changing the tables, so
        each is copied in one step first, never walked."""
        certs = [(raw, list(held)) for raw, held in list(self._certs.items())]
        roots = sorted(list(self._roots))
        revocations = [held["record"] for held in list(self._revoked.values())]
        lineage = self.lineage.to_json()
        digest = hashlib.sha256(json.dumps([
            [r.hex() for r in roots], sorted(r.hex() for r in revocations), lineage,
            sorted(c.signature.hex() for c in self._find_memberships()),
        ]).encode("utf-8")).digest()
        return {"roots": [r.hex() for r in roots],
                "certs": {raw.hex(): [c.to_json() for c in held]
                          for raw, held in certs},
                "revocations": [r.hex() for r in revocations],
                "lineage": lineage}, digest

    def save(self, path: str) -> None:
        """Write the store, or raise ``OSError`` and leave the file as it was.

        A second copy beside it (``.bak``) follows whenever something in it
        that no peer could give back has changed: our membership, the anchors,
        the revocations. Not at every write — other nodes' certificates come
        and go, and they present them again themselves."""
        if self._file is None or self._file.path != path:
            self._file = StateFile(path, MAX_FILE)
            self._backup = StateFile(path + BACKUP_SUFFIX, MAX_FILE)
        document, digest = self._document()
        blob = json.dumps(document)
        self._file.write(blob)
        if digest != self._backed_up:
            try:
                self._backup.write(blob)
                self._backed_up = digest
            except OSError as exc:
                faults.note("certificate store backup", exc)

    def _absorb(self, data: bytes) -> bool:
        """Take in one file's content, treating it as hostile. Returns whether
        all of it was usable; what was is kept either way."""
        from .crypto import verify_signature
        try:
            document = json.loads(data)
        except (ValueError, RecursionError):
            return False
        if not isinstance(document, dict):
            return False
        whole = True

        def table(name, kind):
            nonlocal whole
            value = document.get(name, kind())
            if isinstance(value, kind):
                return value
            whole = False
            return kind()

        for root_hex in table("roots", list):
            try:
                raw = bytes.fromhex(root_hex)
                if len(raw) != len(self._own_id.raw):
                    raise ValueError("not a node id")
                self._roots.add(raw)
            except (TypeError, ValueError):
                whole = False
        for record_hex in table("revocations", list):
            try:
                record = bytes.fromhex(record_hex)
                if revocation.parse(record, verify_signature) is None:
                    raise ValueError("not a revocation")
                self.revoke(record, verify_signature)
            except (TypeError, ValueError):
                whole = False
        for subject, chain in Lineage.from_json(table("lineage", dict)).items():
            self.lineage.record(subject, chain)
        for subject_hex, cert_list in table("certs", dict).items():
            if not isinstance(cert_list, list):
                whole = False
                continue
            for cert_data in cert_list:
                try:
                    cert = Certificate.from_json(subject_hex, cert_data)
                except Exception:       # any shape at all may be in there
                    whole = False
                    continue
                # Not `add`: it refuses what has expired, and whether our own
                # membership has is a question for a clock that may be wrong.
                self._insert(cert)
        return whole

    @classmethod
    def load(cls, path: str, own_id: NodeID) -> 'CertStore':
        """Read a store back, treating the file as hostile. **Never raises**: a
        node that will not start is a worse answer than one that starts on its
        backup, and says so.

        A damaged file is moved aside and replaced by what could be read of it
        plus the backup copy; one that cannot be read at all is left alone, not
        written over, and the backup serves for this run. A missing file with
        a backup beside it is a lost file, not a new node.

        **Revocations are read before the certificates**, and re-verified like
        everything else here. A revocation that only took effect while the
        process happened to be running would be undone by a restart, which is
        the one moment a compromised member most wants us to have."""
        store = cls(own_id)
        # Who a revocation's issuer is cannot be told before the certificates
        # are in, and bounding the table without knowing would drop real ones.
        store._bounding = False
        store._file = file = StateFile(path, MAX_FILE)
        store._backup = backup = StateFile(path + BACKUP_SUFFIX, MAX_FILE)
        rewrite = False
        try:
            data = file.read()
        except OSError:
            data = None                     # noted, and never written over
        whole = data is not None and store._absorb(data)
        if data is not None and not whole:
            file.set_aside("not a complete certificate store")
        if whole:
            if not os.path.exists(backup.path):
                try:
                    backup.write(data)      # the first start that keeps one
                except OSError as exc:
                    faults.note("certificate store backup", exc)
        else:
            try:
                saved = backup.read()
            except OSError:
                saved = None
            if saved is not None:
                if not store._absorb(saved):
                    backup.set_aside("not a complete certificate store")
                faults.note("certificate store", OSError(
                    f"{path}: using the backup copy {backup.path}"))
            rewrite = data is not None or saved is not None
        store._bounding = True
        store._enforce_revocation_bound()
        store.prune_expired()
        if rewrite and not file.blocked:
            try:
                store.save(path)            # not left for the next change
            except OSError as exc:
                faults.note("certificate store save", exc)
        return store
