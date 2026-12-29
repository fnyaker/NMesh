"""The signing key kept on disk under a passphrase: what opens it, and what an
altered or hostile file gets."""
import os

import pytest

from src import publisher_key
from src.crypto import CryptoError, CryptoIdentity
from src.publisher_key import PublisherKeyError

# The real cost is about 128 MiB a call. It is stored in the file, so a test may
# write a cheap one.
CHEAP = {"n": 1 << 8, "r": 8, "p": 1}
PUBLIC, SECRET = b"p" * 40, b"s" * 40


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "publisher.key")


@pytest.fixture
def saved(path):
    publisher_key.save(path, PUBLIC, SECRET, "correct horse", **CHEAP)
    return path


def _altered(path, index, value):
    with open(path, "r+b") as stream:
        blob = bytearray(stream.read())
        blob[index] = value(blob[index])
        stream.seek(0)
        stream.write(blob)


class TestPublisherKey:
    def test_round_trip(self, saved):
        assert publisher_key.load(saved, "correct horse") == (PUBLIC, SECRET)

    def test_the_wrong_passphrase_does_not_open_it(self, saved):
        with pytest.raises(PublisherKeyError):
            publisher_key.load(saved, "wrong")

    @pytest.mark.parametrize("index", [-1, publisher_key._HDR.size],
                             ids=["the sealed half", "the public half"])
    def test_an_altered_file_does_not_open(self, saved, index):
        _altered(saved, index, lambda byte: byte ^ 1)
        with pytest.raises(PublisherKeyError):
            publisher_key.load(saved, "correct horse")

    def test_the_whole_header_is_under_the_tag(self, saved, monkeypatch):
        """Were it not, whoever can edit the file could lower the cost of
        guessing. The derivation is held still so only the tag can refuse."""
        monkeypatch.setattr(publisher_key, "_derive", lambda *_a: b"k" * 32)
        publisher_key.save(saved, PUBLIC, SECRET, "x", **CHEAP)
        assert publisher_key.load(saved, "x") == (PUBLIC, SECRET)
        _altered(saved, 5, lambda _log_n: 1)
        with pytest.raises(PublisherKeyError):
            publisher_key.load(saved, "x")

    def test_the_public_half_needs_no_passphrase(self, saved):
        assert publisher_key.public_of(saved) == PUBLIC

    def test_the_file_is_created_unreadable_to_others(self, saved):
        assert os.stat(saved).st_mode & 0o777 == 0o600

    @pytest.mark.parametrize("blob", [
        b"", b"NMPK", b"XXXX" + b"\x00" * 60, b"NMPK\x02" + b"\x00" * 60,
        b"NMPK\x01\x08\x00\x08\x00\x01" + b"\x00" * 40,
        b"NMPK\x01\x1f\x00\x08\x00\x01" + b"\x01" * 200,        # 2^31 of work
    ])
    def test_a_hostile_file_raises_nothing_else(self, path, blob):
        with open(path, "wb") as stream:
            stream.write(blob)
        for read in (publisher_key.public_of, lambda p: publisher_key.load(p, "x")):
            with pytest.raises(PublisherKeyError):
                read(path)

    def test_a_missing_file_says_so(self, path):
        with pytest.raises(PublisherKeyError, match="does not exist"):
            publisher_key.load(path, "pass")

    @pytest.mark.parametrize("public,secret,passphrase", [
        (PUBLIC, SECRET, ""), (b"", SECRET, "x"), (PUBLIC, b"", "x")])
    def test_what_cannot_protect_a_key_is_refused(self, path, public, secret,
                                                  passphrase):
        with pytest.raises(PublisherKeyError):
            publisher_key.save(path, public, secret, passphrase, **CHEAP)
        assert not os.path.exists(path)

    def test_a_mismatched_pair_is_refused(self):
        """It would sign things nobody can verify."""
        one, two = CryptoIdentity(), CryptoIdentity()
        with pytest.raises(CryptoError):
            CryptoIdentity.from_pair(one.dsa_public_key,
                                     two._signer.export_secret_key())
