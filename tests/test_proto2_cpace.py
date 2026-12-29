"""CPace (§8.5 of the v2 document), against its draft and against our vectors."""
import json
import pathlib

import pytest

from src.proto2 import cpace, wire

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json")
                     .read_text())


def _hex(text):
    return bytes.fromhex(text)


# draft-irtf-cfrg-cpace, "Test vectors for CPace using group X25519 and hash
# SHA-512". Its ISK covers associated data this protocol leaves empty, so the
# comparison stops at K.
DRAFT_CI = b"oc\x0bB_responder\x0bA_initiator"
DRAFT_SID = _hex("7e4b4791d6a8ef019b936c79fb7f2c57")
DRAFT_YA = _hex("21b4f4bd9e64ed355c3eb676a28ebedaf6d8f17bdc365995b319097153044080")
DRAFT_YB = _hex("848b0779ff415f0af4ea14df9dd1d3c29ac41d836c7808896c4eba19c51ac40a")


def test_the_vectors_of_the_draft():
    assert cpace._generator(b"Password", DRAFT_CI, DRAFT_SID).hex() == (
        "64e8099e3ea682cfdc5cb665c057ebb514d06bf23ebc9f743b51b82242327074")
    a, ya = cpace._start_with(DRAFT_YA, b"Password", DRAFT_SID, DRAFT_CI)
    b, yb = cpace._start_with(DRAFT_YB, b"Password", DRAFT_SID, DRAFT_CI)
    assert ya.hex() == "1b02dad6dbd29a07b6d28c9e04cb2f184f0734350e32bb7e62ff9dbcfdb63d15"
    assert yb.hex() == "20cda5955f82c4931545bcbf40758ce1010d7db4db2a907013d79c7a8fcf957f"
    shared = "f97fdfcfff1c983ed6283856a401de3191ca919902b323c5f950c9703df7297a"
    assert cpace._x25519(a, yb).hex() == cpace._x25519(b, ya).hex() == shared


@pytest.mark.parametrize("name", ["join_short", "join_long"])
def test_our_vectors(name):
    v = {k: _hex(x) for k, x in VECTORS[name]["cpace"].items()}
    client_random = _hex(VECTORS[name]["INIT"])[36:68]
    sid = cpace.sid(_hex(VECTORS[name]["C"]), client_random)
    assert sid == v["sid"]
    assert cpace._generator(v["k_inv"], cpace.CI, sid) == v["g"]
    assert cpace._start_with(v["ya"], v["k_inv"], sid) == (v["ya"], v["Ya"])
    assert cpace._start_with(v["yb"], v["k_inv"], sid) == (v["yb"], v["Yb"])
    assert cpace._x25519(v["ya"], v["Yb"]) == v["K"]
    for scalar, theirs in ((v["ya"], v["Yb"]), (v["yb"], v["Ya"])):
        assert cpace.finish(sid, scalar, theirs, v["Ya"], v["Yb"]) == v["isk"]


def _run(prs_a, prs_b, sid_a=b"s" * 16, sid_b=b"s" * 16):
    a, ya = cpace.start(prs_a, sid_a)
    b, yb = cpace.start(prs_b, sid_b)
    return (cpace.finish(sid_a, a, yb, ya, yb), cpace.finish(sid_b, b, ya, ya, yb))


def test_the_same_secret_agrees_and_nothing_else_does():
    ours, theirs = _run(b"k" * 32, b"k" * 32)
    assert ours == theirs and len(ours) == 64
    assert len(set(_run(b"k" * 32, b"j" * 32))) == 2
    assert len(set(_run(b"k" * 32, b"k" * 32, sid_b=b"t" * 16))) == 2


def test_every_attempt_is_fresh():
    assert cpace.start(b"k" * 32, b"s" * 16) != cpace.start(b"k" * 32, b"s" * 16)


# The low-order points of Curve25519: each gives an all-zero secret.
@pytest.mark.parametrize("point", [
    bytes(32), b"\x01" + bytes(31), b"\xec" + b"\xff" * 30 + b"\x7f",
    b"\xed" + b"\xff" * 30 + b"\x7f", b"\xee" + b"\xff" * 30 + b"\x7f",
    _hex("e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"),
    _hex("5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157"),
])
def test_a_share_that_forces_the_result_is_refused(point):
    scalar, y = cpace.start(b"k" * 32, b"s" * 16)
    with pytest.raises(wire.Refused):
        cpace.finish(b"s" * 16, scalar, point, y, point)


@pytest.mark.parametrize("size", [0, 31, 33])
def test_a_share_of_the_wrong_size_is_refused(size):
    scalar, y = cpace.start(b"k" * 32, b"s" * 16)
    with pytest.raises(wire.Refused):
        cpace.finish(b"s" * 16, scalar, b"\x09" * size, y, y)


def test_long_values_are_counted_in_leb128():
    assert cpace._lv(b"x" * 127)[:2] == b"\x7fx"
    assert cpace._lv(b"x" * 300)[:3] == b"\xac\x02x"
