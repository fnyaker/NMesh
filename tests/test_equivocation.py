"""
The one report a stranger can hand over that stands on its own.

Everything else a node hears about another node is an opinion, weighed and
capped precisely because the speaker could be lying (`test_reputation.py` is
mostly about that). An equivocation proof is the exception: two records signed
by **the same key** that cannot both have been meant. Forging one needs the
private key it accuses, so there is nothing to trust the messenger about.

So the tests split in two. What must verify: a genuine contradiction, of each
kind. And — far more of them — what must not, because a proof that accepts a
near-miss is a way to get an honest node blamed. A new version, a node
renaming, one record shown twice, two records from two different keys: none of
those is an equivocation, and each is what an attacker would reach for.
"""
import pytest

from src import equivocation
from src.crypto import CryptoIdentity
from src.node_id import NodeID
from src.pkg_dir import KIND_APP, PackageBook, build_record, parse_record
from src.pseudo_dir import PseudoBook, build_claim, parse_claim

ONE, TWO = b"\x11" * 20, b"\x22" * 20


def _record(identity, version="0.2.0", ts=1000, release=ONE, name="Notes"):
    return build_record(KIND_APP, name, version, release, b"\x33" * 32,
                        identity.dsa_public_key, identity.sign, ts=ts)


def _claim(identity, pseudo="alice", ts=1000):
    return build_claim(pseudo, identity.dsa_public_key, identity.sign, ts)


class TestAGenuineContradiction:
    @pytest.mark.parametrize("second", [
        {"release": TWO}, {"version": "0.2.1"}], ids=["release", "version"])
    def test_one_node_two_packages_one_instant(self, second):
        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PACKAGE,
                                   _record(idn), _record(idn, **second))
        found = equivocation.verify(proof, idn.verify)
        assert found is not None
        assert found["kind_name"] == "package record"
        assert found["subject_pub"] == idn.dsa_public_key
        assert found["subject_id"] == NodeID.from_public_key(idn.dsa_public_key)

    def test_one_node_two_names_one_instant(self):
        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PSEUDO,
                                   _claim(idn, "alice"), _claim(idn, "bob"))
        found = equivocation.verify(proof, idn.verify)
        assert found is not None
        assert found["kind_name"] == "name claim"
        assert found["subject_id"].raw == NodeID.from_public_key(
            idn.dsa_public_key).raw

    def test_the_order_of_the_two_says_nothing(self):
        """Which half arrived first is a fact about the network, never about
        the signer. A proof that depended on it is a proof to argue with."""
        idn = CryptoIdentity()
        first, second = _record(idn), _record(idn, release=TWO)
        one, two = (equivocation.verify(
            equivocation.build(equivocation.KIND_PACKAGE, *pair), idn.verify)
            for pair in ((first, second), (second, first)))
        assert one is not None and one == two


class TestWhatIsNotAContradiction:
    def test_two_nodes_disagreeing_accuse_nobody(self):
        """Nor does lifting an honest record and pairing it with your own."""
        one, two = CryptoIdentity(), CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PACKAGE,
                                   _record(one), _record(two, release=TWO))
        assert equivocation.verify(proof, one.verify) is None

    @pytest.mark.parametrize("second", [
        {"version": "0.2.1", "ts": 1001, "release": TWO},
        {"name": "Sketchpad", "release": TWO},
    ], ids=["a new version", "another app"])
    def test_an_honest_node_says_both(self, second):
        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PACKAGE,
                                   _record(idn), _record(idn, **second))
        assert equivocation.verify(proof, idn.verify) is None

    def test_one_record_shown_twice_is_one_statement(self):
        idn = CryptoIdentity()
        blob = _record(idn)
        proof = equivocation.build(equivocation.KIND_PACKAGE, blob, blob)
        assert equivocation.verify(proof, idn.verify) is None

    def test_a_rename_is_not_an_equivocation(self):
        """A node is entitled to change its name; the book keeps the newest
        claim precisely so it can. Only two names at *one* instant contradict."""
        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PSEUDO,
                                   _claim(idn, "alice", ts=1000),
                                   _claim(idn, "bob", ts=1001))
        assert equivocation.verify(proof, idn.verify) is None

    def test_two_nodes_with_the_same_name_are_not_one_liar(self):
        one, two = CryptoIdentity(), CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PSEUDO,
                                   _claim(one, "alice"), _claim(two, "bob"))
        assert equivocation.verify(proof, one.verify) is None


class TestHostileInput:
    def test_a_forged_half_does_not_verify(self):
        """The whole argument rests on this: the accuser cannot write either
        half. Both parse, which a yes to every signature shows."""
        idn = CryptoIdentity()
        real = _record(idn)
        proof = equivocation.build(equivocation.KIND_PACKAGE, real,
                                   real.replace(ONE, TWO))
        assert equivocation.verify(proof, lambda *_: True) is not None
        assert equivocation.verify(proof, idn.verify) is None

    def test_a_pair_of_another_kind_is_refused(self):
        """Two contradicting names are not two contradicting packages, and the
        kind of version 1's own releases is not read any more."""
        idn = CryptoIdentity()
        names = equivocation.build(equivocation.KIND_PSEUDO,
                                   _claim(idn, "alice"), _claim(idn, "bob"))
        for kind in (equivocation.KIND_PACKAGE, 1):
            swapped = names[:1] + bytes([kind]) + names[2:]
            assert equivocation.verify(swapped, idn.verify) is None

    @pytest.mark.parametrize("blob", [
        b"", b"\x00", b"\x01", b"\x01\x03\x00\x02ab", b"\xff" * 200,
        bytes(range(256)), "not bytes", None, 42, [],
        b"\x02\x03\x00\x01\x00\x01ab",          # unknown version
        b"\x01\x63\x00\x01\x00\x01ab",          # unknown kind
        b"\x01\x03\x00\x00\x00\x00",            # two empty records
        b"\x01\x03\xff\xff\xff\xffab",          # lengths that do not fit
    ])
    def test_nothing_malformed_ever_raises(self, blob):
        idn = CryptoIdentity()
        assert equivocation.verify(blob, idn.verify) is None

    def test_an_oversized_proof_is_refused_before_any_parsing(self):
        idn = CryptoIdentity()
        assert equivocation.verify(b"\x01\x03\x00\x01\x00\x01"
                                   + b"a" * equivocation.MAX_PROOF,
                                   idn.verify) is None

    def test_a_verifier_that_throws_is_not_a_verdict(self):
        def explode(message, signature, public_key):
            raise RuntimeError("boom")

        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PACKAGE,
                                   _record(idn), _record(idn, release=TWO))
        assert equivocation.verify(proof, explode) is None

    def test_a_verifier_that_says_yes_to_everything_still_needs_a_contradiction(self):
        """A caller cannot be made to accept a pair that does not contradict,
        however broken its signature check is: the two questions are separate."""
        idn = CryptoIdentity()
        proof = equivocation.build(equivocation.KIND_PACKAGE,
                                   _record(idn), _record(idn))
        assert equivocation.verify(proof, lambda *a: True) is None

    def test_build_refuses_what_it_cannot_frame(self):
        with pytest.raises(equivocation.EquivocationError):
            equivocation.build(99, b"a", b"b")
        with pytest.raises(equivocation.EquivocationError):
            equivocation.build(equivocation.KIND_PACKAGE, b"", b"b")
        with pytest.raises(equivocation.EquivocationError):
            equivocation.build(equivocation.KIND_PACKAGE, b"a" * (65 * 1024), b"b")


class TestThePackageBookCatchesIt:
    def _offer(self, book, identity, **changed):
        raw = _record(identity, **changed)
        return book.offer(parse_record(raw, identity.verify), raw)

    def test_the_proof_it_keeps_verifies_and_the_record_does_not_move(self):
        idn, book = CryptoIdentity(), PackageBook()
        node_id = NodeID.from_public_key(idn.dsa_public_key).raw
        self._offer(book, idn)
        assert self._offer(book, idn, release=TWO) is False
        proof = book.equivocated(node_id)
        found = equivocation.verify(proof, idn.verify)
        assert found is not None and found["subject_id"].raw == node_id
        assert [entry["release"] for entry in book.of_node(node_id)] == [ONE]
        # Kept once: what comes later neither replaces it nor clears it.
        self._offer(book, idn, version="0.2.2", release=TWO)
        self._offer(book, idn, version="0.3.0", ts=2000)
        assert book.equivocated(node_id) == proof

    def test_an_honest_node_is_never_recorded(self):
        idn, book = CryptoIdentity(), PackageBook()
        self._offer(book, idn)
        self._offer(book, idn)
        self._offer(book, idn, version="0.2.1", ts=1001, release=TWO)
        self._offer(book, idn, name="Sketchpad", ts=1001, release=TWO)
        assert book.equivocated(
            NodeID.from_public_key(idn.dsa_public_key).raw) is None

    def test_the_table_is_bounded(self, monkeypatch):
        monkeypatch.setattr("src.pkg_dir._MAX_EQUIVOCATIONS", 2)
        book = PackageBook()
        for _ in range(4):
            idn = CryptoIdentity()
            self._offer(book, idn)
            self._offer(book, idn, release=TWO)
        assert len(book._equivocations) == 2


class TestTheNameBookCatchesIt:
    def _offer(self, book, identity, pseudo, ts):
        raw = _claim(identity, pseudo, ts)
        return book.offer(parse_claim(raw, identity.verify), raw)

    def test_two_names_for_one_instant_are_kept(self):
        idn = CryptoIdentity()
        book = PseudoBook()
        self._offer(book, idn, "alice", 1000)
        self._offer(book, idn, "bob", 1000)
        node_id = NodeID.from_public_key(idn.dsa_public_key).raw
        proof = book.equivocated(node_id)
        assert proof is not None
        found = equivocation.verify(proof, idn.verify)
        assert found is not None and found["subject_id"].raw == node_id

    def test_the_name_we_hold_does_not_change(self):
        """Catching the contradiction must not hand the attacker the rename it
        was trying for: the claim is still not newer, so it is still dropped."""
        idn = CryptoIdentity()
        book = PseudoBook()
        self._offer(book, idn, "alice", 1000)
        assert self._offer(book, idn, "bob", 1000) is False
        node_id = NodeID.from_public_key(idn.dsa_public_key).raw
        assert book.pseudo_of(node_id) == "alice"

    def test_renaming_is_not_recorded(self):
        idn = CryptoIdentity()
        book = PseudoBook()
        self._offer(book, idn, "alice", 1000)
        self._offer(book, idn, "bob", 1001)
        assert book.equivocations() == {}

    def test_the_same_claim_twice_is_not_recorded(self):
        idn = CryptoIdentity()
        book = PseudoBook()
        self._offer(book, idn, "alice", 1000)
        self._offer(book, idn, "alice", 1000)
        assert book.equivocations() == {}

    def test_forgetting_the_name_keeps_the_record(self):
        """A node able to clear its own record by renaming twice more would
        have a way to launder it."""
        idn = CryptoIdentity()
        book = PseudoBook()
        self._offer(book, idn, "alice", 1000)
        self._offer(book, idn, "bob", 1000)
        node_id = NodeID.from_public_key(idn.dsa_public_key).raw
        book.forget(node_id)
        assert book.equivocated(node_id) is not None

    def test_the_table_is_bounded(self):
        book = PseudoBook()
        for index in range(12):
            idn = CryptoIdentity()
            self._offer(book, idn, "alice", 1000)
            self._offer(book, idn, "bob", 1000)
        assert len(book.equivocations()) <= 8


class TestTheNodeSaysIt:
    """A proof nobody reads is decoration: it is on the row, and in the feed."""

    @pytest.fixture
    async def node(self):
        from src.node import MeshNode
        from tests.conftest import make_manager
        node = MeshNode(transport_manager=make_manager())
        yield node
        await node.stop()

    async def test_a_package_pair_reaches_the_row_and_the_feed(self, node):
        from src.node import PKG_ANNOUNCE
        honest, liar = CryptoIdentity(), CryptoIdentity()
        for raw in (_record(honest), _record(liar), _record(liar, release=TWO)):
            await self._from_a_peer(node._handle_pkg_announce, PKG_ANNOUNCE, raw)
        flagged = {row["node_id"]: row["equivocated"]
                   for row in node.find_packages("notes")}
        assert flagged == {
            NodeID.from_public_key(honest.dsa_public_key).raw.hex(): False,
            NodeID.from_public_key(liar.dsa_public_key).raw.hex(): True}
        self._said_once(node, liar)

    async def test_a_name_pair_reaches_the_feed_too(self, node):
        from src.node import PSEUDO_ANNOUNCE
        liar = CryptoIdentity()

        async def absorb(peer, packet):
            node._absorb_claim(peer, packet)

        for pseudo in ("alice", "bob"):
            await self._from_a_peer(absorb, PSEUDO_ANNOUNCE, _claim(liar, pseudo))
        self._said_once(node, liar)

    async def _from_a_peer(self, handler, kind, payload):
        from src.packet import Packet
        from tests.test_app_packages_mesh import _FakePeer
        peer = _FakePeer()
        await handler(peer, Packet.create(
            kind, peer.authenticated_id.raw, b"\xff" * 20, payload))

    def _said_once(self, node, liar):
        said = [row for row in node._activity.recent()
                if row["kind"] == "warn" and "contradictory" in row["text"]]
        name = NodeID.from_public_key(liar.dsa_public_key).raw.hex()[:16]
        assert len(said) == 1 and name in said[0]["text"]
