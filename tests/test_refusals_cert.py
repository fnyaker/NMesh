"""
Certificates and chains that must not be believed.

The signature on a certificate and the order of the links are the two things
membership rests on, and both could be deleted without a test noticing: random
bytes fail to parse long before a signature is checked, and every chain the
suite presented was a good one. Each case here is a real certificate or chain
with one thing changed, next to the same one unchanged and accepted.
"""
import pytest

from src.cert import Certificate
from tests.refusal_kit import BAD_CHAINS, Person, World, altered, spoil


@pytest.fixture(scope="module")
def world():
    return World()


def _reparse(cert: Certificate) -> Certificate:
    return Certificate.deserialize(cert.serialize())


def _reload(cert: Certificate) -> Certificate:
    return Certificate.from_json(cert.subject_id.raw.hex(), cert.to_json())


READERS = {"wire": _reparse, "disk": _reload}

#: Each replaces one signed fact and leaves the signature that covered it.
FORGERIES = {
    "signature, first byte":
        lambda w, c: altered(c, signature=spoil(c.signature)),
    "signature, last byte":
        lambda w, c: altered(c, signature=spoil(c.signature, -1)),
    "signature, absent":
        lambda w, c: altered(c, signature=b""),
    "subject":
        lambda w, c: altered(c, subject_id=w.third.id, subject_pub=w.third.pub),
    "issuer":
        lambda w, c: altered(c, issuer_id=w.stranger.id,
                             issuer_pub=w.stranger.pub),
    "issued_at":
        lambda w, c: altered(c, issued_at=c.issued_at + 1),
    "expires_at":
        lambda w, c: altered(c, expires_at=c.expires_at + 365 * 86400),
    "never expires":
        lambda w, c: altered(c, expires_at=0),
}


class TestAForgedCertificate:
    @pytest.mark.parametrize("read", READERS.values(), ids=READERS)
    def test_the_genuine_one_is_read_back(self, world, read):
        assert read(world.member_cert).signature == world.member_cert.signature

    @pytest.mark.parametrize("read", READERS.values(), ids=READERS)
    @pytest.mark.parametrize("forge", FORGERIES.values(), ids=FORGERIES)
    def test_one_signed_field_changed_is_refused(self, world, forge, read):
        with pytest.raises(ValueError, match="invalid certificate signature"):
            read(forge(world, world.member_cert))

    @pytest.mark.parametrize("field, match", [
        ("subject_id", "subject_id does not match"),
        ("issuer_id", "issuer_id does not match"),
    ])
    def test_an_id_that_is_not_its_key_is_refused_even_signed(self, world,
                                                              field, match):
        """The issuer signs the lie itself, so the signature is good and only
        the derivation of the id can refuse it."""
        lie = altered(world.member_cert, **{field: world.third.id})
        lie = altered(lie, signature=world.root.identity.sign(lie.signed_body()))
        with pytest.raises(ValueError, match=match):
            _reparse(lie)


class TestAChainThatDoesNotHold:
    @pytest.mark.parametrize("who", ["member", "deep"])
    def test_the_genuine_one_names_its_root(self, world, who):
        chain = getattr(world, who + "_chain")
        assert world.store().verify_chain(chain) == world.root.id

    @pytest.mark.parametrize("name", [
        # `verify_chain` takes parsed certificates, and parsing is where the
        # signature is checked: see `TestAForgedCertificate`, and
        # `test_refusals_handshake.py` for the same chain off the wire.
        name for name in BAD_CHAINS if name != "a certificate signature is wrong"])
    def test_a_broken_one_is_refused(self, world, name):
        assert world.store().verify_chain(BAD_CHAINS[name](world)) is None

    def test_links_in_the_wrong_order_are_refused(self, world):
        """Every certificate is genuine and the chain still ends on the root."""
        deep, middle, root = world.deep_chain
        assert world.store().verify_chain([middle, deep, root]) is None

    def test_a_link_left_out_is_refused(self, world):
        deep, _middle, root = world.deep_chain
        assert world.store().verify_chain([deep, root]) is None

    def test_an_issuer_key_that_is_not_the_next_subject_key_is_refused(self, world):
        """The ids agree and the keys do not. A parsed certificate cannot be in
        that state; the store does not get to assume it was parsed."""
        other = Person()
        lie = altered(world.member_cert, issuer_pub=other.pub)
        assert world.store().verify_chain([lie, world.root_cert]) is None

    def test_a_link_its_issuer_took_back_voids_what_is_below_it(self, world):
        store = world.store()
        for cert in world.deep_chain:
            store.add(cert)
        assert store.verify_chain(world.deep_chain) is not None
        store.revoke(world.root.revokes(world.middle.id),
                     world.root.identity.verify)
        assert store.verify_chain(world.deep_chain) is None
