"""Protocol v2's signed documents: the reference vectors, and what is refused."""
import json
import pathlib
import sys

import pytest

from src.crypto import CryptoIdentity
from src.proto2 import documents as docs
from src.proto2.documents import (
    Admit, Authority, Ban, Commit, Credential, Designated, Grant, Have, Lift, Member,
    Put, Renew, Sum, parse_gov)
from src.proto2.wire import H, Refused, key_hash, lp, u8, u16, u64
from tests.fuzz.engine import Fuzzer
from tests.fuzz.v2_documents import TARGETS
from tests.vectors.v2 import reference as ref

ALL = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json").read_text())
V = {k: bytes.fromhex(v) if k not in ("network_mark", "valid_at") else v
     for k, v in ALL["documents"].items()}
KINDS = dict(AUTHORITY=Authority, MEMBER=Member, GRANT=Grant, ADMIT=Admit, BAN=Ban,
             LIFT=Lift, COMMIT=Commit)
SIGNERS = dict(AUTHORITY="root", MEMBER="root", GRANT="designated", ADMIT="host",
               BAN="designated", LIFT="root", COMMIT="host")
SIG = bytes(3309)
NET, DESK = key_hash(V["root_pub"]), key_hash(V["designated_pub"])


def refused(parse, data):
    with pytest.raises(Refused):
        parse(data)


# -- the vectors --------------------------------------------------------------

@pytest.mark.parametrize("name", KINDS)
def test_a_reference_document_parses_verifies_and_encodes_back(name):
    doc = KINDS[name].parse(V[name])
    assert doc.raw == V[name]
    assert doc.name == H(V[name][:-3309])
    assert doc.verify(V[SIGNERS[name] + "_pub"])


@pytest.mark.parametrize("name", KINDS)
def test_no_other_key_byte_or_context_verifies(name, monkeypatch):
    doc, pub = KINDS[name].parse(V[name]), V[SIGNERS[name] + "_pub"]
    assert not doc.verify(V["joiner_pub"])
    flipped = bytearray(V[name])
    flipped[-1] ^= 1
    assert not KINDS[name].parse(bytes(flipped)).verify(pub)
    monkeypatch.setattr(KINDS[name], "CONTEXT", b"nmesh2 other")
    assert not doc.verify(pub)


def test_a_document_signed_by_a_key_it_does_not_name_does_not_verify():
    thief = CryptoIdentity()
    body = ref.member_body(NET, NET, b"s" * 32, bytes(16), 1, 2)
    forged = Member.parse(body + thief.sign_as(Member.CONTEXT, H(body)))
    assert not forged.verify(thief.dsa_public_key)


@pytest.mark.parametrize("name", KINDS)
def test_every_length_but_the_right_one_is_refused(name):
    raw = V[name]
    refused(KINDS[name].parse, raw + b"\0")
    refused(KINDS[name].parse, b"\x02" + raw[1:])
    for n in {0, 1, 2, 33, len(raw) // 2, len(raw) - 3309, len(raw) - 1}:
        refused(KINDS[name].parse, raw[:n])


def test_the_fields_are_the_reference_s():
    a = Authority.parse(V["AUTHORITY"])
    assert (a.net, a.epoch, a.legacy_allowed, a.member_days, a.network_name) == (
        V["NET"], 1, True, 365, "maison")
    assert a.listed == (Designated(V["designated_pub"]),)
    grant, admit = Grant.parse(V["GRANT"]), Admit.parse(V["ADMIT"])
    assert admit.grant == grant.name and admit.host in grant.hosts
    assert admit.subject == key_hash(V["joiner_pub"])
    assert Lift.parse(V["LIFT"]).cancels(DESK) == 1


# -- what §2 refuses ----------------------------------------------------------

def authority(flags=1, days=365, listed=(), name="n"):
    return ref.authority_body(V["root_pub"], 1, 1, flags, days, name, listed) + SIG


def test_an_authority_out_of_the_document_s_limits():
    pubs = [u8(i) * 1952 for i in range(17)]
    good = [
        authority(days=1), authority(days=400), authority(flags=0),
        authority(name="é" * 32), authority(name=""),
        authority(listed=[(p, 1, 0) for p in pubs[:16]]),
        authority(listed=[(pubs[0], 2, 5)])]
    for raw in good:
        assert Authority.parse(raw).raw == raw
    assert len(good[5]) < Authority.MOST == len(
        authority(name="x" * 64, listed=[(p, 1, 0) for p in pubs[:16]]))
    for raw in (
            authority(days=0), authority(days=401), authority(flags=2),
            authority(flags=3), authority(name="x" * 65),
            authority(listed=[(p, 1, 0) for p in pubs]),
            authority(listed=[(pubs[0], 0, 0)]), authority(listed=[(pubs[0], 3, 0)]),
            authority(listed=[(pubs[0], 1, 7)]),            # active, yet retired
            authority(listed=[(pubs[0], 1, 0), (pubs[0], 2, 5)]),
            authority(listed=[(V["root_pub"], 1, 0)]),
            authority(name="ab").replace(b"\x02ab", b"\x02\xff\xfe")):
        refused(Authority.parse, raw)


def test_repeated_absent_or_too_many_entries():
    def grant(hosts):
        return ref.grant_body(NET, DESK, b"i" * 16, 1, 2, hosts) + SIG

    def lift(pairs):
        return ref.lift_body(NET, DESK, 1, pairs) + SIG

    h = [u8(i) * 32 for i in range(17)]
    assert len(Grant.parse(grant(h[:16])).hosts) == 16
    assert len(Lift.parse(lift([(x, 1) for x in h[:16]])).pairs) == 16
    for hosts in ([], h, [h[0], h[0]]):
        refused(Grant.parse, grant(hosts))
    for pairs in ([], [(x, 1) for x in h], [(h[0], 1), (h[0], 2)]):
        refused(Lift.parse, lift(pairs))


def test_unknown_states_are_refused_and_an_unknown_reason_is_not():
    assert Ban.parse(ref.ban_body(NET, NET, DESK, 1, 1, 77, 1) + SIG).reason == 77
    refused(Ban.parse, ref.ban_body(NET, NET, DESK, 1, 2, 0, 1) + SIG)
    refused(Commit.parse, ref.commit_body(NET, V["host_pub"], 1, 2) + SIG)


# -- making them --------------------------------------------------------------

def test_what_is_made_is_what_the_reference_would_write():
    me = CryptoIdentity()
    kh = key_hash(me.dsa_public_key)
    ban = Ban.make(me, net=NET, issuer=kh, subject=DESK, seq=3, state=1, reason=2, at=9)
    assert ban.body == ref.ban_body(NET, kh, DESK, 3, 1, 2, 9)
    assert Ban.parse(ban.raw) == ban and ban.verify(me.dsa_public_key)


@pytest.mark.parametrize("wrong", [
    dict(seq=2 ** 64), dict(seq=-1), dict(state=2), dict(subject=b"short"),
    dict(subject=b"s" * 40), dict(reason=256), dict(issuer=NET)])
def test_nothing_our_own_parser_refuses_is_signed(wrong):
    me = CryptoIdentity()
    values = dict(net=NET, issuer=key_hash(me.dsa_public_key), subject=DESK, seq=3,
                  state=1, reason=2, at=9)
    with pytest.raises(Refused):
        Ban.make(me, **(values | wrong))


# -- credentials --------------------------------------------------------------

@pytest.mark.parametrize("kind,names", [
    (1, ("AUTHORITY", "MEMBER")), (2, ("AUTHORITY", "GRANT", "ADMIT")),
    (3, ("AUTHORITY",)), (255, ())])
def test_credentials_are_the_reference_s(kind, names):
    raw = ref.credential(kind, *(V[n] for n in names))
    got = Credential.parse(raw)
    assert got.kind == kind and got.encode() == raw
    refused(Credential.parse, raw + b"\0")
    refused(Credential.parse, raw + lp(b""))
    for name in names:
        refused(Credential.parse, raw.replace(V[name], V[name][:-1]))
    if names:
        refused(Credential.parse, ref.credential(kind, *(V[n] for n in names[1:])))


def test_a_legacy_chain_is_opaque_and_bounded():
    raw = ref.credential(0, b"anything")
    assert Credential.parse(raw).chain == b"anything"
    assert Credential.parse(raw).encode() == raw
    refused(Credential.parse, ref.credential(0, bytes(49153)))
    for kind in (4, 100, 254):
        refused(Credential.parse, u8(kind))
    refused(Credential.parse, b"")


# -- GOV ----------------------------------------------------------------------

def test_the_gov_message():
    names = (b"a" * 8, b"b" * 8)
    whole = u8(0) + u8(0) + b"\x80"             # no answer, one part, that one
    have = u8(1) + u8(3) + whole + u16(2) + b"".join(names)
    assert parse_gov(have) == Have(3, names) and Have(3, names).encode() == have
    # "a" and "b" are 0x61 and 0x62: in the second quarter.
    part = Have(3, names, 2, frozenset((1, 3)), True)
    cut = u8(1) + u8(3) + u8(1) + u8(2) + b"\x50" + u16(2) + b"".join(names)
    assert part.encode() == cut and parse_gov(cut) == part
    two = Sum(3, (b"x" * 16, b"y" * 16))
    assert two.encode() == u8(4) + u8(3) + u8(1) + b"x" * 16 + b"y" * 16
    assert parse_gov(two.encode()) == two
    put = u8(2) + u8(3) + lp(V["BAN"])
    assert parse_gov(put) == Put(3, V["BAN"]) and Put(3, V["BAN"]).encode() == put
    both = lp(V["GRANT"]) + lp(V["ADMIT"])
    assert parse_gov(u8(2) + u8(4) + both) == Put(4, both)
    assert Put(4, both).encode() == u8(2) + u8(4) + both
    assert docs.pack_admission(*docs.parse_admission(both)) == both
    assert parse_gov(u8(3)) == Renew() and Renew().encode() == u8(3)
    for bad in (b"", u8(0), u8(4) + u8(1), u8(3) + b"\0", have + b"\0", have[:-1],
                u8(5) + u8(3),
                u8(1) + u8(0) + whole + u16(0), u8(1) + u8(7) + whole + u16(0),
                u8(1) + u8(3) + whole + u16(2) + b"a" * 16,         # one name twice
                u8(1) + u8(1) + whole + u16(2) + b"".join(names),   # two authorities
                u8(1) + u8(3) + whole + u16(4609) + b"".join(map(u64, range(4609))),
                u8(1) + u8(3) + u8(2) + u8(0) + b"\x80" + u16(0),   # neither yes nor no
                u8(1) + u8(3) + u8(0) + u8(0) + b"\x00" + u16(0),   # of no part
                u8(1) + u8(3) + u8(0) + u8(0) + b"\xc0" + u16(0),   # of one too many
                u8(1) + u8(3) + u8(0) + u8(2) + b"\x80" + u16(1) + names[0],    # elsewhere
                u8(1) + u8(3) + u8(0) + u8(11) + bytes(256) + u16(0),
                u8(4) + u8(3) + u8(11) + bytes(16 << 11),
                two.encode()[:-1], two.encode() + b"\0", u8(4) + u8(7) + u8(0) + bytes(16),
                put + b"\0", put[:-1], u8(2) + u8(9) + lp(b""),
                u8(2) + u8(3) + lp(bytes(Ban.MOST + 1)),
                u8(2) + u8(4) + lp(V["GRANT"])):
        refused(parse_gov, bad)
    full = u8(1) + u8(3) + whole + u16(4608) + b"".join(map(u64, range(4608)))
    assert len(parse_gov(full).names) == 4608


# -- fuzzing ------------------------------------------------------------------

@pytest.mark.parametrize("target", TARGETS, ids=lambda t: t.name)
def test_the_fuzz_targets_hold(target):
    for seed in target.seeds():
        target.run(seed)                # a seed is a valid input, exactly
    if not hasattr(sys, "monitoring"):
        return                          # the engine wants Python 3.12+
    report = Fuzzer(target, seed=7).run(iterations=300)
    assert not report.findings, report.findings[0].detail
