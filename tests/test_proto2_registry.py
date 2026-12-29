"""Protocol v2: who is a member, who may say so, and what is kept (§4, §9)."""
import json
import pathlib

import pytest

from src.mesh.constants import V2_AHEAD_MAX
from src.crypto import CryptoIdentity
from src.proto2 import documents as docs
from src.proto2 import registry as reg
from src.proto2.documents import (
    ADMIT, AUTHORITY, BAN, COMMIT, LIFT, MEMBER, Admit, Authority, Ban, Commit,
    Credential, Designated, Grant, Lift, Member)
from src.proto2.registry import (
    Alert, NotAllowed, Reason, Registry, joiner_mac, may_adopt_first)
from src.proto2.wire import H, Refused, key_hash, node_id

ALL = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json").read_text())
V = {k: bytes.fromhex(v) if k not in ("network_mark", "valid_at") else v
     for k, v in ALL["documents"].items()}

T0, DAY = 1_800_000_000, 86400
INVITE, SECRET = b"\x05" * 16, b"\x09" * 32


class Key:
    def __init__(self):
        self.id = CryptoIdentity()
        self.pub = self.id.dsa_public_key
        self.kh = key_hash(self.pub)


ROOT, DESK, DESK2, HOST, ANN, BOB, CAT, OTHER = (Key() for _ in range(8))
NET = ROOT.kh


# -- documents signed as somebody would, right or wrong -----------------------

def authority(epoch=1, listed=((DESK, 1, 0),), legacy=True, by=ROOT, name="maison",
              at=T0, days=365):
    return Authority.make(
        by.id, root_pub=by.pub, epoch=epoch, issued_at=at, legacy_allowed=legacy,
        member_days=days, network_name=name,
        listed=tuple(Designated(k.pub, s, r) for k, s, r in listed))


def member(subject, by=ROOT, at=T0, days=365, net=NET, invite=bytes(16), end=None):
    return Member.make(by.id, net=net, issuer=by.kh, subject=subject.kh,
                       invite_id=invite, issued_at=at,
                       expires_at=at + days * DAY if end is None else end)


def ban(subject, by=DESK, seq=1, state=1, at=T0):
    return Ban.make(by.id, net=NET, issuer=by.kh, subject=subject.kh, seq=seq,
                    state=state, reason=1, at=at)


def lift(subject, pairs, seq=1, by=ROOT):
    return Lift.make(by.id, net=NET, subject=subject.kh, seq=seq,
                     pairs=tuple((k.kh, n) for k, n in pairs))


def commit(node, seq=1, on=True):
    return Commit.make(node.id, net=NET, node_pub=node.pub, seq=seq, on=on)


def admission(subject, host=HOST, by=DESK, at=T0, start=T0, end=T0 + DAY,
              invite=INVITE, hosts=(HOST, DESK), k_admit=SECRET):
    grant = Grant.make(by.id, net=NET, issuer=by.kh, invite_id=invite, issued_at=start,
                       expires_at=end, hosts=tuple(h.kh for h in hosts))
    return grant, Admit.make(host.id, net=NET, grant=grant.name, host_pub=host.pub,
                             subject=subject.kh, admitted_at=at,
                             joiner_mac=joiner_mac(k_admit, NET, subject.kh))


def direct(a, m):
    return Credential(docs.DIRECT, a, member=m).encode()


def provisional(a, pair):
    return Credential(docs.PROVISIONAL, a, grant=pair[0], admit=pair[1]).encode()


def office(a):
    return Credential(docs.OFFICE, a).encode()


KIND = {Authority: AUTHORITY, Member: MEMBER, Ban: BAN, Lift: LIFT, Commit: COMMIT}


def put(r, doc, now=T0):
    if isinstance(doc, tuple):
        return r.absorb(ADMIT, docs.pack_admission(*doc), now)
    return r.absorb(KIND[type(doc)], doc.raw, now)


def node(a=None, own=OTHER, *held):
    r = Registry(own.pub)
    r.adopt_first(a or authority())
    for doc in held:
        assert put(r, doc).new, doc
    return r


def why(r, bearer, credential, now=T0, **kw):
    return r.judge(bearer.pub, credential, now, **kw).reason


# -- the vectors --------------------------------------------------------------

def test_the_reference_network_in_one_go():
    now = V["valid_at"]
    r = Registry(V["host_pub"])
    a = Authority.parse(V["AUTHORITY"])
    r.adopt_first(a)
    both = docs.pack_admission(Grant.parse(V["GRANT"]), Admit.parse(V["ADMIT"]))
    joiner = r.judge(V["joiner_pub"], Credential(
        docs.PROVISIONAL, a, grant=Grant.parse(V["GRANT"]),
        admit=Admit.parse(V["ADMIT"])).encode(), now)
    assert joiner.ok and joiner.learned == ((ADMIT, both),)
    assert joiner.expires_at == Grant.parse(V["GRANT"]).expires_at + 30 * DAY
    assert r.absorb(MEMBER, V["MEMBER"], now).new
    assert r.absorb(COMMIT, V["COMMIT"], now).new
    assert r.is_committed(key_hash(V["host_pub"]))
    done = r.absorb(BAN, V["BAN"], now)
    assert done.new and done.changed
    assert r.is_banned(key_hash(V["joiner_pub"]))
    assert r.banned_ids() == {node_id(V["joiner_pub"])}
    assert r.absorb(LIFT, V["LIFT"], now).changed and not r.banned_ids()
    assert r.own_credential(now).member.raw == V["MEMBER"]


def test_the_mac_is_the_reference_s():
    long = ALL["long"]
    assert joiner_mac(bytes.fromhex(long["K_admit"]), V["NET"], key_hash(
        V["joiner_pub"])).hex() == long["joiner_mac"]


# -- direct membership --------------------------------------------------------

def test_a_member_and_nobody_else_with_the_same_paper():
    r, a, m = node(), authority(), member(ANN)
    got = r.judge(ANN.pub, direct(a, m), T0)
    assert got.ok and got.expires_at == m.expires_at and got.handover is None
    assert got.learned == ((MEMBER, m.raw),)
    assert r.judge(ANN.pub, direct(a, m), T0).learned == ()
    assert why(r, BOB, direct(a, m)) is Reason.NOT_MEMBER      # a copy


def test_the_dates_of_a_membership():
    a = authority()
    m = member(ANN)
    assert why(node(), ANN, direct(a, m), m.expires_at - 1) is Reason.OK
    assert why(node(), ANN, direct(a, m), m.expires_at) is Reason.NOT_MEMBER
    assert why(node(), ANN, direct(a, member(ANN, days=400))) is Reason.OK
    long = member(ANN, end=T0 + 400 * DAY + 1)
    assert why(node(), ANN, direct(a, long)) is Reason.NOT_MEMBER
    # A machine with a late clock still connects.
    assert why(node(), ANN, direct(a, m), T0 - 10 * DAY) is Reason.OK


def test_only_an_issuer_in_office_makes_members():
    a = authority()
    assert why(node(), ANN, direct(a, member(ANN, by=DESK))) is Reason.OK
    assert why(node(), ANN, direct(a, member(ANN, by=BOB))) is Reason.NOT_MEMBER
    forged = Member.parse(member(ANN).raw[:-1] + b"\0")
    r = node()
    assert why(r, ANN, direct(a, forged)) is Reason.NOT_MEMBER
    done = put(r, forged)
    assert done.hostile and done.verified == 1 and not done.new and not r.have(MEMBER)


def test_a_retired_issuer_counts_up_to_its_date():
    a = authority(listed=((DESK, 2, T0 + 100),))
    assert why(node(a), ANN, direct(a, member(ANN, by=DESK, at=T0 + 100))) is Reason.OK
    late = member(ANN, by=DESK, at=T0 + 101)
    got = node(a).judge(ANN.pub, direct(a, late), T0 + 101)
    assert got.reason is Reason.NOT_MEMBER and not got.orphan
    r = node(a)
    assert put(r, ban(BOB, at=T0 + 100)).changed
    assert put(r, ban(CAT, at=T0 + 101)).refused and not r.is_banned(CAT.kh)
    assert why(r, DESK, office(a)) is Reason.NOT_MEMBER


def test_office_is_the_root_and_the_active_ones():
    a = authority(listed=((DESK, 1, 0), (DESK2, 2, T0)))
    r = node(a)
    assert why(r, ROOT, office(a)) is Reason.OK
    assert r.judge(DESK.pub, office(a), T0).expires_at is None
    assert why(r, DESK2, office(a)) is Reason.NOT_MEMBER
    assert why(r, ANN, office(a)) is Reason.NOT_MEMBER
    assert r.inviters() == (ROOT.pub, DESK.pub)


def test_joining_and_noise():
    r = node(None, OTHER, member(ANN))
    joining = Credential(docs.JOINING).encode()
    assert why(r, ANN, joining) is why(r, BOB, joining) is Reason.JOINING
    put(r, ban(BOB))
    assert why(r, BOB, joining) is Reason.BANNED
    for noise in (b"", b"\x01", b"\x09abc", office(authority()) + b"\0"):
        assert why(r, ANN, noise) is Reason.MALFORMED


# -- which AUTHORITY ----------------------------------------------------------

def test_a_later_authority_is_adopted_whoever_brings_it():
    """A thief's ban cuts ANN off; the root's decision that ANN carries frees it."""
    r = node(None, OTHER, member(ANN), ban(ANN))
    old = direct(authority(), member(ANN))
    assert why(r, ANN, old) is Reason.BANNED
    new = authority(2, listed=())
    got = r.judge(ANN.pub, direct(new, member(ANN)), T0)
    assert got.ok and got.adopted == new and got.changed and r.authority == new
    assert not r.have(BAN)

    # A bearer that stays banned, or has a void paper, still brings it.
    r = node(None, OTHER, ban(ANN, by=ROOT))
    got = r.judge(ANN.pub, direct(new, member(ANN)), T0)
    assert got.reason is Reason.BANNED and got.adopted == new and r.authority == new
    r = node()
    got = r.judge(BOB.pub, direct(new, member(ANN)), T0)
    assert got.reason is Reason.NOT_MEMBER and r.authority == new


def test_an_older_authority_never_decides():
    new = authority(5, listed=())
    r = node(new)
    got = r.judge(DESK.pub, office(authority(1)), T0)
    assert got.reason is Reason.NOT_MEMBER and got.adopted is None
    assert not put(r, authority(4)).new and r.authority == new
    assert put(r, authority(4)).verified == 0


def test_a_forged_authority_changes_nothing():
    r = node(None, OTHER, member(ANN))
    forged = Authority.parse(authority(9, listed=()).raw[:-1] + b"\0")
    got = r.judge(DESK.pub, office(forged), T0)
    assert got.reason is Reason.NOT_MEMBER and r.authority.epoch == 1
    done = put(r, forged)
    assert done.hostile and done.verified == 1 and r.authority.epoch == 1


def test_one_epoch_signed_twice_keeps_the_greater_and_says_so():
    low, high = sorted((authority(2, name="x"), authority(2, name="y")),
                       key=lambda a: a.name)
    r = node(low)
    done = put(r, high)
    assert done.new and done.alerts == (Alert.AUTHORITY_CONFLICT,)
    done = put(r, low)
    assert not done.new and done.alerts == (Alert.AUTHORITY_CONFLICT,)
    assert r.authority == high
    assert not put(r, authority(3)).alerts
    r = node(low)
    assert r.judge(ROOT.pub, office(high), T0).alerts == (Alert.AUTHORITY_CONFLICT,)


def test_another_network_is_never_adopted_here():
    foreign = authority(99, by=BOB)
    r = node(None, OTHER, member(CAT))
    assert why(r, BOB, office(foreign)) is Reason.WRONG_NETWORK
    assert put(r, foreign).refused and r.net == NET
    with pytest.raises(NotAllowed):
        r.adopt_first(foreign)
    # Known here all the same: it only has to be told.
    assert r.judge(CAT.pub, office(foreign), T0).handover.subject == CAT.kh
    mixed = Member.make(ROOT.id, net=b"n" * 32, issuer=ROOT.kh, subject=ANN.kh,
                        invite_id=bytes(16), issued_at=T0, expires_at=T0 + DAY)
    assert why(r, ANN, direct(authority(), mixed)) is Reason.NOT_MEMBER


def test_the_first_authority_is_asked_for_apart():
    a, own = authority(), node_id(OTHER.pub)
    root = node_id(ROOT.pub)
    assert may_adopt_first(a, {root}, own) == "yes"
    assert may_adopt_first(a, {root, own}, own) == "yes"
    assert may_adopt_first(a, {root, node_id(BOB.pub)}, own) == "ask"
    assert may_adopt_first(a, {node_id(BOB.pub)}, own) == "no"
    assert may_adopt_first(a, set(), own) == may_adopt_first(a, {own}, own) == "no"
    assert may_adopt_first(a, set(), root) == "yes"

    r = Registry(OTHER.pub)
    done = put(r, a)
    assert done.offered == a and not done.new and r.authority is None
    assert put(r, member(ANN)).refused
    assert put(r, Authority.parse(a.raw[:-1] + b"\0")).offered is None
    with pytest.raises(NotAllowed):
        r.adopt_first(Authority.parse(a.raw[:-1] + b"\0"))
    r.adopt_first(a)
    r.forget_network()
    assert r.authority is None and r.legacy_allowed and r.own_credential(T0) is None


def test_before_adopting_a_trusted_v1_root_is_enough_for_the_link():
    r, good = Registry(OTHER.pub), direct(authority(), member(ANN))
    got = r.judge(ANN.pub, good, T0, trusted_v1_roots={node_id(ROOT.pub)})
    assert got.ok and got.offered.net == NET
    assert r.authority is None and not r.have(MEMBER)
    got = r.judge(ANN.pub, good, T0, trusted_v1_roots={node_id(BOB.pub)})
    assert got.reason is Reason.NO_AUTHORITY and got.offered is not None
    assert why(r, BOB, good, trusted_v1_roots={node_id(ROOT.pub)}) is Reason.NOT_MEMBER
    forged = office(Authority.parse(authority().raw[:-1] + b"\0"))
    got = r.judge(ROOT.pub, forged, T0, trusted_v1_roots={node_id(ROOT.pub)})
    assert not got.ok and got.offered is None


# -- the fourth step, and the minute of grace ---------------------------------

def test_a_stored_member_saves_its_bearer_and_is_handed_over():
    new = authority(2, listed=())
    fresh = member(ANN)
    r = node(new, OTHER, fresh)
    stale = direct(authority(), member(ANN, by=DESK))
    got = r.judge(ANN.pub, stale, T0)
    assert got.ok and got.handover == fresh and got.expires_at == fresh.expires_at
    expired = direct(new, member(ANN, at=T0 - 400 * DAY, days=10))
    assert r.judge(ANN.pub, expired, T0).handover == fresh
    assert why(r, BOB, stale) is Reason.NOT_MEMBER
    assert why(r, ANN, stale, fresh.expires_at) is Reason.NOT_MEMBER
    put(r, ban(ANN, by=ROOT))
    assert why(r, ANN, stale) is Reason.BANNED


def test_the_longest_of_several_members_is_the_one_handed_over():
    short, long = member(ANN, days=10), member(ANN, by=DESK, days=20)
    r = node(None, OTHER, short, long)
    assert r.member_of(ANN.kh, T0) == long
    assert r.member_of(ANN.kh, T0 + 10 * DAY) == long
    assert put(r, authority(2, listed=())).changed
    assert r.member_of(ANN.kh, T0) == short


def test_only_a_link_whose_issuer_was_removed_is_an_orphan():
    old = authority()
    r = node(authority(2, listed=()))

    def orphan(bearer, cred, now=T0):
        got = r.judge(bearer.pub, cred, now)
        assert not got.ok
        return got.orphan

    good = member(ANN, by=DESK)
    assert orphan(ANN, direct(old, good))
    assert orphan(ANN, provisional(old, admission(ANN)))
    assert not orphan(BOB, direct(old, good))
    assert not orphan(ANN, direct(old, good), good.expires_at)
    assert not orphan(ANN, direct(old, Member.parse(good.raw[:-1] + b"\0")))
    assert not orphan(ANN, direct(old, member(ANN, by=BOB)))    # never an issuer
    forged = Authority.parse(old.raw[:-1] + b"\0")
    assert not orphan(ANN, direct(forged, good))
    put(r, ban(ANN, by=ROOT))
    assert not orphan(ANN, direct(old, good))


# -- legacy -------------------------------------------------------------------

def test_a_v1_chain_is_the_node_s_to_judge_while_v1_is_allowed():
    chain, asked = Credential(docs.LEGACY, chain=b"chain").encode(), []

    def legacy(data, pub):
        asked.append((data, pub))
        return pub == ANN.pub

    for r in (Registry(OTHER.pub), node()):
        assert why(r, ANN, chain, legacy=legacy) is Reason.LEGACY
        assert why(r, BOB, chain, legacy=legacy) is Reason.NOT_MEMBER
        assert why(r, ANN, chain) is Reason.NOT_MEMBER
    assert asked == [(b"chain", ANN.pub), (b"chain", BOB.pub)] * 2
    r = node(None, OTHER, ban(ANN))
    assert why(r, ANN, chain, legacy=legacy) is Reason.BANNED

    # Closed: the chain is not even looked at, the stored MEMBER still serves.
    asked.clear()
    r = node(authority(legacy=False), OTHER, member(CAT))
    assert not r.legacy_allowed
    assert why(r, ANN, chain, legacy=legacy) is Reason.NOT_MEMBER
    got = r.judge(CAT.pub, chain, T0, legacy=legacy)
    assert got.reason is Reason.OK and got.handover and not asked


# -- provisional members ------------------------------------------------------

def test_the_dates_and_the_host_of_an_admission():
    a, end = authority(), T0 + DAY

    def reason(now=T0, **kw):
        return why(node(), ANN, provisional(a, admission(ANN, **kw)), now)

    assert reason() is reason(host=DESK) is Reason.OK
    assert reason(at=T0 - 600) is reason(at=end + 600) is Reason.OK
    assert reason(at=T0 - 601) is reason(at=end + 601) is Reason.NOT_MEMBER
    assert reason(end + 30 * DAY - 1) is Reason.OK
    assert reason(end + 30 * DAY) is Reason.NOT_MEMBER
    assert reason(host=BOB) is Reason.NOT_MEMBER            # not in the grant
    assert reason(by=BOB) is Reason.NOT_MEMBER              # no right to invite
    assert reason(end=T0 + 30 * DAY) is Reason.OK
    assert reason(end=T0 + 30 * DAY + 1) is Reason.NOT_MEMBER
    assert reason(invite=bytes(16)) is Reason.NOT_MEMBER


def test_an_admission_binds_its_grant_its_bearer_and_both_signatures():
    a, (grant, admit) = authority(), admission(ANN)
    other_grant = admission(ANN, end=T0 + 2 * DAY)[0]
    assert why(node(), BOB, provisional(a, (grant, admit))) is Reason.NOT_MEMBER
    assert why(node(), ANN, provisional(a, (other_grant, admit))) is Reason.NOT_MEMBER
    for spoiled, cost in (((Grant.parse(grant.raw[:-1] + b"\0"), admit), 1),
                          ((grant, Admit.parse(admit.raw[:-1] + b"\0")), 2)):
        r = node()
        done = put(r, spoiled)
        assert done.hostile and done.verified == cost and not r.have(ADMIT)
        assert why(r, ANN, provisional(a, spoiled)) is Reason.NOT_MEMBER


def test_a_third_subject_of_one_invitation_is_refused():
    a = authority()
    r = node()
    for who in (ANN, BOB):
        assert why(r, who, provisional(a, admission(who))) is Reason.OK
    assert why(r, CAT, provisional(a, admission(CAT))) is Reason.NOT_MEMBER
    done = put(r, admission(CAT))
    assert done.refused and done.verified == 0
    assert why(r, ANN, provisional(a, admission(ANN, host=DESK))) is Reason.OK
    assert len(r.have(ADMIT)) == 2
    # Another invitation is another matter.
    assert why(r, CAT, provisional(a, admission(CAT, invite=b"\x06" * 16))) is Reason.OK


def test_a_banned_host_s_false_members_leave_their_places():
    a = authority()
    r = node(None, OTHER, admission(ANN), admission(BOB))
    assert put(r, ban(HOST)).changed
    assert why(r, ANN, provisional(a, admission(ANN))) is Reason.NOT_MEMBER
    assert put(r, admission(CAT, host=DESK)).new
    before = r.have(ADMIT)
    assert why(r, ANN, provisional(a, admission(ANN, host=DESK))) is Reason.OK
    assert why(r, BOB, provisional(a, admission(BOB, host=DESK))) is Reason.NOT_MEMBER
    assert len(r.have(ADMIT)) == 2 and r.have(ADMIT) != before   # the good one is kept
    # The same key again, through a good host: it takes the void one's place.
    r = node(None, OTHER, admission(ANN), ban(HOST))
    good = admission(ANN, host=DESK)
    assert put(r, good).new and r.have(ADMIT) == (good[1].name[:8],)


def test_a_durable_member_ends_the_others_of_its_invitation():
    r = node(None, OTHER, admission(ANN), admission(BOB))
    done = put(r, member(ANN, by=DESK, invite=INVITE))
    assert done.new and done.changed
    cred = provisional(authority(), admission(BOB))
    assert why(r, BOB, cred) is Reason.NOT_MEMBER
    assert why(r, ANN, provisional(authority(), admission(ANN))) is Reason.OK
    assert not put(r, member(CAT)).changed


# -- bans ---------------------------------------------------------------------

def test_the_highest_number_counts_and_banned_wins_a_tie():
    r = node(None, OTHER, ban(ANN, seq=5))
    assert not put(r, ban(ANN, seq=4, state=0)).new and r.is_banned(ANN.kh)
    assert not put(r, ban(ANN, seq=5, state=0)).new and r.is_banned(ANN.kh)
    done = put(r, ban(ANN, seq=6, state=0))
    assert done.changed and not r.is_banned(ANN.kh) and not r.banned_ids()
    assert put(r, ban(ANN, seq=6)).changed and r.is_banned(ANN.kh)
    assert len(r.have(BAN)) == 1


def test_any_issuer_holds_a_ban_and_lifts_only_its_own():
    a = authority(listed=((DESK, 1, 0), (DESK2, 1, 0)))
    r = node(a, OTHER, ban(ANN), ban(ANN, by=DESK2))
    assert not put(r, ban(ANN, seq=2, state=0)).changed and r.is_banned(ANN.kh)
    assert put(r, ban(ANN, by=DESK2, seq=2, state=0)).changed
    assert put(r, ban(BOB, by=CAT)).refused and not r.is_banned(BOB.kh)
    forged = put(r, Ban.parse(ban(BOB).raw[:-1] + b"\0"))
    assert forged.hostile and not r.is_banned(BOB.kh)


def test_a_lift_cancels_what_it_names_and_never_a_later_ban():
    a = authority(listed=((DESK, 1, 0), (DESK2, 1, 0)))
    r = node(a, OTHER, ban(ANN, seq=3), ban(ANN, by=DESK2, seq=1))
    assert not put(r, lift(ANN, [(DESK, 3)])).changed       # DESK2's still stands
    assert put(r, lift(ANN, [(DESK, 3), (DESK2, 1)], seq=2)).changed
    assert put(r, ban(ANN, seq=4)).changed and r.is_banned(ANN.kh)
    # The highest LIFT alone counts, and an older one does not come back.
    assert not put(r, lift(ANN, [(DESK, 9), (DESK2, 9)], seq=1)).new
    assert put(r, lift(ANN, [(DESK2, 1)], seq=3)).new and r.is_banned(ANN.kh)
    # It counts whichever arrives first, and only from the root.
    r = node(a, OTHER, lift(BOB, [(DESK, 2)]))
    assert put(r, ban(BOB, seq=2)).new and not r.is_banned(BOB.kh)
    body = lift(BOB, [(DESK, 9)], seq=9).body
    stolen = Lift.parse(body + DESK.id.sign_as(Lift.CONTEXT, H(body)))
    assert put(r, stolen).hostile


def test_the_root_is_not_banned_and_a_designated_node_only_later():
    r = node(authority(listed=((DESK, 1, 0), (DESK2, 1, 0))))
    done = put(r, ban(ROOT))
    assert done.refused and done.verified == 0 and not r.have(BAN)
    done = put(r, ban(DESK2))
    assert done.new and not done.changed and not r.is_banned(DESK2.kh)
    assert why(r, DESK2, office(r.authority)) is Reason.OK
    put(r, authority(2))
    assert r.is_banned(DESK2.kh) and r.banned_ids() == {node_id(DESK2.pub)}
    put(r, authority(3, listed=((DESK, 1, 0), (DESK2, 1, 0))))
    assert not r.is_banned(DESK2.kh)


def test_removing_an_issuer_voids_all_it_signed():
    r = node(None, OTHER, member(ANN, by=DESK), member(BOB), ban(CAT), admission(HOST))
    done = put(r, authority(2, listed=()))
    assert done.changed and done.new
    assert not r.is_banned(CAT.kh) and r.member_of(ANN.kh, T0) is None
    assert not r.have(BAN) and not r.have(ADMIT) and len(r.have(MEMBER)) == 1
    assert put(r, ban(CAT)).refused


def test_retiring_an_issuer_voids_what_it_signed_afterwards():
    r = node(None, OTHER, member(ANN, by=DESK, at=T0), member(BOB, by=DESK, at=T0 + 9),
             ban(CAT, at=T0), ban(HOST, at=T0 + 9))
    put(r, authority(2, listed=((DESK, 2, T0 + 5),)))
    assert r.member_of(ANN.kh, T0) and not r.member_of(BOB.kh, T0)
    assert r.is_banned(CAT.kh) and not r.is_banned(HOST.kh)
    assert len(r.have(MEMBER)) == len(r.have(BAN)) == 1


# -- bounds -------------------------------------------------------------------

def nobody(n):
    """A subject nobody has the key of: enough to fill a table."""
    out = object.__new__(Key)
    out.kh = H(b"%d" % n)
    return out


def test_the_ban_table_refuses_and_never_forgets(monkeypatch):
    monkeypatch.setattr(reg, "V2_BANS_PER_DESIGNATED", 3)
    monkeypatch.setattr(reg, "_BANS_FOR_ROOT", 2)
    r = node(None, OTHER, *(ban(nobody(i)) for i in range(3)))
    full = put(r, ban(ANN))
    assert full.refused and full.alerts == (Alert.BANS_FULL,) and not r.is_banned(ANN.kh)
    assert not put(r, Ban.parse(ban(ANN).raw[:-1] + b"\0")).alerts   # no false alarm
    assert put(r, ban(nobody(0), seq=2, state=0)).new                # the same place
    assert put(r, ban(ANN, by=ROOT)).new                             # the root's share
    assert put(r, ban(BOB, by=ROOT)).new
    assert put(r, ban(CAT, by=ROOT)).alerts == (Alert.BANS_FULL,)
    assert all(r.is_banned(nobody(i).kh) for i in (1, 2))


def test_the_ban_shares_fit_the_table():
    assert reg._BANS_FOR_ROOT == 512


def test_the_lift_table_refuses(monkeypatch):
    monkeypatch.setattr(reg, "V2_LIFTS", 2)
    r = node(None, OTHER, *(lift(nobody(i), [(DESK, 1)]) for i in range(2)))
    assert put(r, lift(ANN, [(DESK, 1)])).alerts == (Alert.LIFTS_FULL,)
    assert put(r, lift(nobody(1), [(DESK, 2)], seq=2)).new


def test_the_member_table_drops_the_first_to_expire(monkeypatch):
    monkeypatch.setattr(reg, "V2_MEMBERS_PER_DESIGNATED", 3)
    monkeypatch.setattr(reg, "V2_MEMBERS", 5)
    r = node(None, OTHER, member(OTHER, by=DESK, days=1), member(ANN, by=DESK, days=2),
             member(BOB, by=DESK, days=3))
    r.connected = {ANN.kh}
    assert put(r, member(CAT, by=DESK, days=4)).new      # BOB: not ours, not connected
    assert r.member_of(BOB.kh, T0) is None
    assert r.member_of(OTHER.kh, T0) and r.member_of(ANN.kh, T0)
    # One that would be the first to go takes nobody's place, and is still good.
    early = member(BOB, by=DESK, days=3)
    assert put(r, early).refused and len(r.have(MEMBER)) == 3
    assert why(r, BOB, direct(authority(), early)) is Reason.OK
    # The root's fill the rest, then drop from the whole table.
    for i in range(2):
        assert put(r, member(nobody(i), days=5 + i)).new
    assert put(r, member(nobody(9), days=9)).new and len(r.have(MEMBER)) == 5
    assert r.member_of(CAT.kh, T0) is None
    # Our own is kept even when it comes last and ends first.
    r = node(None, OTHER, *(member(nobody(i), by=DESK, days=5) for i in range(3)))
    assert put(r, member(OTHER, by=DESK, days=1)).new and len(r.have(MEMBER)) == 3


def test_the_admission_table(monkeypatch):
    monkeypatch.setattr(reg, "V2_ADMITS_PER_HOST", 2)
    monkeypatch.setattr(reg, "V2_ADMITS", 3)

    def from_invite(n, host=HOST, days=2):
        return admission(nobody(n), host=host, invite=b"%016d" % n, end=T0 + days * DAY)

    r = node(None, OTHER, from_invite(1), from_invite(2, days=3))
    early = from_invite(3, days=1)
    assert put(r, early).refused
    assert put(r, from_invite(4, days=4)).new and len(r.have(ADMIT)) == 2
    assert put(r, from_invite(5, host=DESK, days=5)).new
    assert put(r, from_invite(6, host=DESK, days=6)).new and len(r.have(ADMIT)) == 3
    # A bearer nobody could count is not let in either.
    ann = admission(ANN, invite=b"\x07" * 16, end=T0 + DAY)
    assert why(r, ANN, provisional(authority(), ann)) is Reason.NOT_MEMBER


def test_commits_are_for_known_nodes(monkeypatch):
    monkeypatch.setattr(reg, "V2_COMMITS", 2)
    r = node(None, OTHER, member(ANN))
    done = put(r, commit(BOB))
    assert done.refused and done.verified == 0
    assert put(r, commit(ANN)).new and put(r, commit(DESK)).new
    assert put(r, commit(ROOT)).refused
    assert put(r, commit(ANN, seq=2, on=False)).new and not r.is_committed(ANN.kh)
    # DESK leaves the list: its place is free again.
    put(r, authority(2, listed=()))
    assert put(r, commit(ROOT)).new and not r.is_committed(DESK.kh)


# -- COMMIT -------------------------------------------------------------------

def test_withdrawn_wins_a_tie_and_a_higher_number_wins():
    r = node(None, OTHER, member(ANN), commit(ANN))
    assert r.is_committed(ANN.kh)
    assert put(r, commit(ANN, on=False)).new and not r.is_committed(ANN.kh)
    assert not put(r, commit(ANN)).new
    assert put(r, commit(ANN, seq=2)).new and r.is_committed(ANN.kh)
    assert put(r, Commit.parse(commit(ANN, seq=3).raw[:-1] + b"\0")).hostile


def test_a_commit_set_aside_by_hand_comes_back_by_itself():
    r = node(None, OTHER, member(ANN), commit(ANN))
    r.forget_commit(ANN.kh)
    assert not r.is_committed(ANN.kh) and not put(r, commit(ANN)).new
    assert not Registry.load(r.dump(), OTHER.pub).is_committed(ANN.kh)
    assert why(r, ANN, direct(authority(), member(ANN))) is Reason.OK
    assert r.is_committed(ANN.kh)
    r.forget_commit(ANN.kh)
    put(r, commit(ANN, seq=2))
    assert r.is_committed(ANN.kh)


# -- spreading ----------------------------------------------------------------

def test_two_nodes_end_up_with_the_same_documents():
    a = authority()
    left = node(a, OTHER, member(ANN), ban(BOB), admission(CAT), commit(ANN),
                lift(BOB, [(DESK, 1)]))
    right = node(a, HOST, member(DESK2, by=DESK), member(ANN, days=300))
    for _ in range(2):
        for x, y in ((left, right), (right, left)):
            for kind in reg.HAVE_ORDER:
                for k, raw in x.missing_from(kind, y.have(kind), T0, y.own):
                    done = y.absorb(k, raw, T0)
                    assert not done.hostile
    for kind in reg.HAVE_ORDER:
        assert set(left.have(kind)) == set(right.have(kind)), kind
        assert left.missing_from(kind, right.have(kind), T0) == []
    assert all(len(n) == 8 for n in left.have(MEMBER)) and len(left.have(MEMBER)) == 2


def test_the_members_of_both_ends_go_before_the_authority():
    new = authority(2, listed=())
    mine, theirs = member(OTHER), member(ANN)
    r = node(new, OTHER, mine, theirs, member(BOB))
    sent = r.missing_from(AUTHORITY, [authority().name[:8]], T0, ANN.kh)
    assert sent == [(MEMBER, theirs.raw), (MEMBER, mine.raw), (AUTHORITY, new.raw)]
    assert r.missing_from(AUTHORITY, [new.name[:8]], T0, ANN.kh) == []
    assert len(r.missing_from(MEMBER, [], T0)) == 3
    assert r.missing_from(MEMBER, [], T0 + 365 * DAY) == []     # expired: useless


def test_what_absorb_refuses_never_raises():
    r = node()
    for kind in range(9):
        for raw in (b"", b"\x01" * 50, V["MEMBER"], authority().raw + b"\0"):
            done = r.absorb(kind, raw, T0)
            assert done.refused and not done.new
    assert r.absorb(MEMBER, b"", T0).hostile
    assert not r.absorb(MEMBER, V["MEMBER"], T0).hostile        # another network
    # What this version does not know is refused, and is not a lie.
    assert not r.absorb(9, b"\x01", T0).hostile
    assert not r.absorb(MEMBER, b"\x02" + V["MEMBER"][1:], T0).hostile


# -- signing ------------------------------------------------------------------

def test_only_an_office_signs_and_the_guard_rails():
    r = node(authority(listed=((DESK, 1, 0), (DESK2, 2, T0))), OTHER, member(ANN))
    for bad in (
            lambda: r.sign_member(ANN.id, BOB.kh, T0),
            lambda: r.sign_member(DESK2.id, BOB.kh, T0),
            lambda: r.sign_ban(ANN.id, BOB.kh, T0),
            lambda: r.sign_ban(ROOT.id, ROOT.kh, T0),
            lambda: r.sign_ban(DESK.id, ROOT.kh, T0),
            lambda: r.sign_ban(ROOT.id, DESK.kh, T0),
            lambda: r.sign_ban(DESK.id, DESK.kh, T0),
            lambda: r.sign_ban(DESK.id, BOB.kh, T0, lift=True),
            lambda: r.sign_lift(DESK.id, BOB.kh, T0),
            lambda: r.sign_lift(ROOT.id, BOB.kh, T0),
            lambda: r.sign_authority(DESK.id, T0),
            lambda: r.sign_commit(BOB.id, T0),
            lambda: Registry(ROOT.pub).sign_member(ROOT.id, BOB.kh, T0),
            lambda: Registry(ROOT.pub).sign_commit(ROOT.id, T0),
            lambda: Registry(ROOT.pub).sign_authority(ROOT.id, T0)):
        with pytest.raises(NotAllowed):
            bad()
    assert not r.have(BAN) and r.authority.epoch == 1
    r.sign_ban(DESK.id, BOB.kh, T0)
    with pytest.raises(NotAllowed):
        r.sign_member(ROOT.id, BOB.kh, T0)
    r.sign_ban(DESK.id, DESK2.kh, T0)       # retired: like anybody
    assert r.is_banned(DESK2.kh)


def test_a_signature_goes_above_the_highest_number_known():
    r = node(None, OTHER, ban(ANN, seq=7), commit(DESK, seq=4))
    off = r.sign_ban(DESK.id, ANN.kh, T0, lift=True)
    assert (off.seq, off.state) == (8, 0) and not r.is_banned(ANN.kh)
    assert r.sign_commit(DESK.id, T0, on=False).seq == 5 and not r.is_committed(DESK.kh)
    # Restored from a backup, but told of the LIFT: 21 or it would be cancelled.
    r = node(None, OTHER, lift(ANN, [(DESK, 20)]))
    assert r.sign_ban(DESK.id, ANN.kh, T0).seq == 21 and r.is_banned(ANN.kh)


def test_the_root_lifts_everybody_s_ban():
    a = authority(listed=((DESK, 1, 0), (DESK2, 1, 0)))
    r = node(a, OTHER, ban(ANN, seq=3), ban(ANN, by=ROOT, seq=2))
    out = r.sign_lift(ROOT.id, ANN.kh, T0)
    assert [kind for kind, _doc in out] == [BAN, LIFT] and not r.is_banned(ANN.kh)
    assert out[1][1].pairs == ((DESK.kh, 3),)
    # Elsewhere too, and the next one repeats what still matters.
    far = node(a, HOST, ban(ANN, seq=3), ban(ANN, by=ROOT, seq=2), ban(ANN, by=DESK2))
    for _kind, doc in out:
        assert put(far, doc).new
    assert far.is_banned(ANN.kh)
    put(r, ban(ANN, by=DESK2))
    (_, second), = r.sign_lift(ROOT.id, ANN.kh, T0)
    assert second.seq == 2 and dict(second.pairs) == {DESK.kh: 3, DESK2.kh: 1}
    assert put(far, second).changed and not far.is_banned(ANN.kh)


def test_sixteen_designated_and_the_root_can_all_be_lifted():
    desks = [Key() for _ in range(16)]
    r = node(authority(listed=[(k, 1, 0) for k in desks]), OTHER, ban(ANN, by=ROOT),
             *(ban(ANN, by=k) for k in desks))
    r.sign_lift(ROOT.id, ANN.kh, T0)
    assert not r.is_banned(ANN.kh)
    with pytest.raises(NotAllowed):
        r.sign_authority(ROOT.id, T0, designate=[ANN.pub])


def test_founding_then_designating_retiring_and_removing():
    r = Registry(ROOT.pub)
    (kind, first), = r.sign_authority(ROOT.id, T0, network_name="maison")
    assert kind == AUTHORITY and first.epoch == 1 and first.legacy_allowed
    assert first.member_days == 365 and r.authority == first
    r.sign_authority(ROOT.id, T0, designate=[DESK.pub, DESK2.pub], member_days=30)
    assert r.inviters() == (ROOT.pub, DESK.pub, DESK2.pub)
    far = node(r.authority, HOST)

    out = r.sign_authority(ROOT.id, T0 + 5, retire=[DESK.kh])
    assert [k for k, _ in out] == [MEMBER, AUTHORITY]
    assert out[0][1].subject == DESK.kh and out[0][1].expires_at == T0 + 5 + 30 * DAY
    assert out[1][1].by_hash[DESK.kh] == Designated(DESK.pub, 2, T0 + 5)

    put(r, member(ANN, by=DESK2)), put(r, member(BOB, by=DESK2)), put(r, member(BOB))
    put(r, ban(CAT, by=DESK2))
    members, bans = r.falls_with(DESK2.kh, T0 + 5)
    assert [m.subject for m in members] == [ANN.kh]
    assert [b.subject for b in bans] == [CAT.kh]
    more = r.sign_authority(ROOT.id, T0 + 6, remove=[DESK2.kh], drop=[DESK.kh])
    assert [k for k, _ in more] == [BAN, AUTHORITY]
    assert r.is_banned(DESK2.kh) and not r.is_banned(DESK.kh)
    assert r.inviters() == (ROOT.pub,) and r.authority.epoch == 4
    for _k, doc in out + more:
        assert put(far, doc, T0 + 6).new
    assert far.authority == r.authority and far.is_banned(DESK2.kh)


def test_an_authority_that_contradicts_itself_is_not_signed(monkeypatch):
    r = node(authority(listed=((DESK, 1, 0), (DESK2, 2, T0))), ROOT, ban(ANN),
             ban(DESK, by=ROOT))
    for kw in (dict(designate=[ROOT.pub]), dict(designate=[ANN.pub]),
               dict(retire=[DESK2.kh]), dict(retire=[BOB.kh]), dict(remove=[BOB.kh]),
               dict(retire=[DESK.kh]),              # the ban waiting would apply
               dict(drop=[DESK.kh]), dict(remove=[DESK.kh], retire=[DESK.kh]),
               dict(remove=[DESK.kh], designate=[DESK.pub]), dict(member_days=401),
               dict(member_days=0), dict(network_name="x" * 65),
               dict(designate=[bytes([i]) * 1952 for i in range(15)])):
        with pytest.raises(NotAllowed):
            r.sign_authority(ROOT.id, T0, **kw)
    assert r.authority.epoch == 1 and r.have(MEMBER) == () and len(r.have(BAN)) == 2


def test_closing_v1_wants_two_inviters_and_everybody_ready():
    r = node(authority(listed=()), ROOT, member(ANN), commit(ROOT), commit(ANN))
    with pytest.raises(NotAllowed, match="two nodes"):
        r.sign_authority(ROOT.id, T0, legacy_allowed=False)
    r.sign_authority(ROOT.id, T0, designate=[DESK.pub])
    put(r, member(BOB))
    assert r.not_ready(T0) == {DESK.kh, BOB.kh}
    with pytest.raises(NotAllowed, match="not ready"):
        r.sign_authority(ROOT.id, T0, legacy_allowed=False, given_up=[BOB.kh])
    put(r, commit(DESK))
    r.sign_authority(ROOT.id, T0, legacy_allowed=False, given_up=[BOB.kh])
    assert not r.legacy_allowed
    r.sign_authority(ROOT.id, T0, network_name="autre")        # stays closed
    assert not r.legacy_allowed
    r.sign_authority(ROOT.id, T0, legacy_allowed=True)
    assert r.legacy_allowed


# -- renewal and one's own credential -----------------------------------------

def test_renewal():
    old = member(ANN, by=DESK, days=100, invite=INVITE)
    r = node(None, OTHER, old)
    assert r.renew(ROOT.id, ANN.kh, T0 + 50 * DAY - 1) == old
    new = r.renew(ROOT.id, ANN.kh, T0 + 50 * DAY)
    assert new.issuer == ROOT.kh and new.expires_at == T0 + 415 * DAY
    assert new.invite_id == INVITE
    assert not r.may_renew(ANN.kh, new.expires_at) and not r.may_renew(BOB.kh, T0)
    put(r, ban(ANN))
    assert not r.may_renew(ANN.kh, T0)
    for who in (ANN, BOB):
        with pytest.raises(NotAllowed):
            r.renew(ROOT.id, who.kh, T0 + 60 * DAY)


def test_what_a_node_presents():
    a = authority(listed=((DESK, 1, 0),))
    assert node(a, ROOT).own_credential(T0).kind == docs.OFFICE
    assert not node(a, DESK, member(DESK, days=2)).wants_renewal(T0 + DAY)
    r = node(a, ANN)
    assert r.own_credential(T0) is None
    pair = admission(ANN)
    put(r, pair)
    assert r.own_credential(T0) == Credential(docs.PROVISIONAL, a, grant=pair[0],
                                              admit=pair[1])
    assert not r.wants_renewal(T0)
    short, long = member(ANN, days=2), member(ANN, by=DESK, days=10)
    put(r, short), put(r, long)
    assert r.own_credential(T0).member == long
    assert why(node(a), ANN, r.own_credential(T0).encode()) is Reason.OK
    assert not r.wants_renewal(T0 + 5 * DAY - 1) and r.wants_renewal(T0 + 5 * DAY)
    assert not r.wants_renewal(T0 + 10 * DAY)
    assert r.own_credential(T0 + 10 * DAY).kind == docs.PROVISIONAL


def test_the_members_shown():
    r = node(None, OTHER, member(ANN), member(ANN, by=DESK, days=9), member(BOB),
             member(CAT, days=1), ban(BOB))
    assert [m.subject for m in r.members(T0)] == [ANN.kh, CAT.kh]
    assert [m.issuer for m in r.members(T0 + DAY)] == [ROOT.kh]


# -- completing an admission --------------------------------------------------

def complete(r, pair, now=T0, by=DESK, secret=SECRET, short=False):
    return r.complete_admission(*pair, secret, by.id, now, short=short)


def test_one_subject_per_invitation_for_ever():
    r = node(None, DESK, admission(BOB), admission(CAT))    # crowded by a bad host
    pair = admission(ANN)
    got = complete(r, pair)
    assert (got.subject, got.invite_id, got.issuer) == (ANN.kh, INVITE, DESK.kh)
    assert complete(r, admission(ANN, host=DESK), T0 + 50) == got
    again = Registry.load(r.dump(), DESK.pub)
    for one in (r, again):
        with pytest.raises(NotAllowed) as caught:
            complete(one, admission(BOB))
        assert caught.value.alert is Alert.SECOND_SUBJECT
    # Not even once its MEMBER is out of sight.
    again._members.clear()
    with pytest.raises(NotAllowed):
        complete(again, admission(BOB))
    # A backup from before, told of the MEMBER by its peers, refuses as well.
    restored = node(None, DESK, got)
    with pytest.raises(NotAllowed) as caught:
        complete(restored, admission(BOB))
    assert caught.value.alert is Alert.SECOND_SUBJECT


def test_what_an_admission_needs_to_become_durable():
    def fails(pair, r=None, **kw):
        r = r or node(None, DESK)
        with pytest.raises(NotAllowed) as caught:
            complete(r, pair, **kw)
        assert caught.value.alert is None and not r.have(MEMBER)

    fails(admission(ANN), secret=b"x" * 32)             # the host invented it
    fails(admission(ANN), by=ROOT)                      # not the issuer
    fails(admission(ANN), by=BOB)
    fails(admission(ANN, host=BOB))
    fails(admission(ANN), now=T0 + 31 * DAY)
    fails(admission(ANN), r=node(None, DESK, ban(ANN)))
    fails(admission(ANN), r=node(None, DESK, ban(HOST)))
    grant, admit = admission(ANN)
    fails((grant, Admit.parse(admit.raw[:-1] + b"\0")))
    fails((Grant.parse(grant.raw[:-1] + b"\0"), admit))
    # A short code: its host must still be in office.
    fails(admission(ANN), short=True)
    assert complete(node(None, DESK), admission(ANN, host=DESK), short=True)
    gone = node(authority(listed=((DESK, 1, 0), (DESK2, 2, T0))), DESK)
    fails(admission(ANN, host=DESK2, hosts=(DESK2,)), r=gone, short=True)


def test_an_expired_membership_does_not_come_back_by_its_old_invitation():
    r = node(authority(days=1), DESK)
    complete(r, admission(ANN))
    with pytest.raises(NotAllowed, match="expired"):
        complete(r, admission(ANN), now=T0 + 2 * DAY)


# -- on disk ------------------------------------------------------------------

def test_everything_comes_back_from_disk():
    r = node(None, DESK, member(ANN), ban(BOB), ban(CAT), lift(CAT, [(DESK, 1)]),
             admission(HOST), commit(ANN))
    complete(r, admission(DESK2, invite=b"\x08" * 16))
    r.forget_commit(ANN.kh)
    data = r.dump()
    for trusted in (False, True):
        back = Registry.load(data, DESK.pub, trusted=trusted)
        assert back.dump() == data and back.authority == r.authority
        assert back.is_banned(BOB.kh) and not back.is_banned(CAT.kh)
        assert back.members(T0) == r.members(T0)
    empty = Registry(ANN.pub)
    assert Registry.load(empty.dump(), ANN.pub).authority is None


def sealed(data):
    return data + H(data)


def test_a_damaged_file_is_refused():
    r = node(None, DESK, member(ANN), ban(BOB), admission(CAT))
    data = r.dump()
    for i in (0, 5, 2000, len(data) // 2, len(data) - 40, len(data) - 1):
        spoiled = bytearray(data)
        spoiled[i] ^= 1
        with pytest.raises(Refused):
            Registry.load(bytes(spoiled), DESK.pub, trusted=True)
    for bad in (b"", data[:-1], data + b"\0", sealed(data[:-32] + b"\0"),
                sealed(b"\x02" + data[1:-32])):
        with pytest.raises(Refused):
            Registry.load(bad, DESK.pub)


def test_a_file_cannot_hold_what_a_peer_could_not_send(monkeypatch):
    good = member(ANN)
    data = node(None, DESK, good).dump()[:-32]
    false = sealed(data.replace(good.signature, bytes(3309)))
    with pytest.raises(Refused, match="signature"):
        Registry.load(false, DESK.pub)
    Registry.load(false, DESK.pub, trusted=True)
    stranger = member(ANN, by=BOB)
    with pytest.raises(Refused, match="issuer"):
        Registry.load(sealed(data.replace(good.raw, stranger.raw)), DESK.pub,
                      trusted=True)
    good, bad = admission(ANN), admission(ANN, host=BOB)
    data = node(None, DESK, good).dump()[:-32].replace(
        docs.pack_admission(*good), docs.pack_admission(*bad))
    with pytest.raises(Refused, match="without its invitation"):
        Registry.load(sealed(data), DESK.pub, trusted=True)
    bans = node(None, DESK, ban(ANN), ban(BOB)).dump()
    monkeypatch.setattr(reg, "V2_BANS_PER_DESIGNATED", 1)
    with pytest.raises(Refused, match="bounds"):
        Registry.load(bans, DESK.pub)


@pytest.mark.parametrize("why, act", [
    ("no_network", lambda r: Registry(ROOT.pub).sign_member(ROOT.id, BOB.kh, T0)),
    ("not_allowed", lambda r: r.sign_member(ANN.id, BOB.kh, T0)),
    ("not_allowed", lambda r: r.sign_ban(ANN.id, BOB.kh, T0)),
    ("root", lambda r: r.sign_ban(DESK.id, ROOT.kh, T0)),
    ("root_only", lambda r: r.sign_authority(DESK.id, T0)),
    ("banned", lambda r: (r.sign_ban(DESK.id, BOB.kh, T0),
                          r.sign_member(ROOT.id, BOB.kh, T0))),
    ("not_banned", lambda r: r.sign_ban(DESK.id, BOB.kh, T0, lift=True)),
    ("alone", lambda r: r.sign_authority(ROOT.id, T0, legacy_allowed=False,
                                         retire=[DESK.kh]))])
def test_a_refusal_carries_the_key_of_its_reason(why, act):
    r = node(authority(listed=((DESK, 1, 0), (DESK2, 2, T0))), OTHER, member(ANN))
    with pytest.raises(NotAllowed) as refused:
        act(r)
    assert refused.value.why == why and str(refused.value)


@pytest.mark.parametrize("name", [
    "Ho\nme", "Ho\x1b[2Jme", "\u202eemoH", "Ho\u200bme", "Ho\u2028me", "\ufeffHome", "",
    "n" * 65])
def test_a_name_that_hides_something_is_not_signed(name):
    r = Registry(ROOT.pub)
    with pytest.raises(NotAllowed) as refused:
        r.sign_authority(ROOT.id, T0, network_name=name)
    assert refused.value.why == "name" and r.authority is None
    r.sign_authority(ROOT.id, T0, network_name="Chez Éloïse 家")
    with pytest.raises(NotAllowed):
        r.sign_authority(ROOT.id, T0, network_name=name or "\x00")
    assert r.authority.network_name == "Chez Éloïse 家"


def test_a_date_ahead_is_taken_as_far_as_a_clock_may_be_late():
    late = T0 - V2_AHEAD_MAX
    good, far = member(ANN), member(ANN, at=T0 + 1, days=1)
    assert put(node(), good, late).new
    assert put(node(), far, late).refused == "dated too far ahead"
    fine, out = (admission(ANN, at=T0 + n, start=T0 + n) for n in (0, 1))
    assert put(node(), fine, late).new
    assert put(node(), out, late).refused == "dated too far ahead"
    # Nothing is remembered of it: with the clock put right it is taken.
    r = node()
    assert not put(r, far, late).new and put(r, far, T0).new
