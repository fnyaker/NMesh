"""Contracts and proofs: a breach is proved by its author's own signature, nothing
else proves anything, and an honest node cannot be made to write one."""
import dataclasses

import pytest

from src.crypto import CryptoIdentity
from src.mesh.constants import (
    V2_CLOCK_TOLERANCE, V2_CONTRACT_RULES, V2_CONTRACT_SECONDS,
    V2_PROOF_FRESH_SECONDS, V2_PROOF_SECONDS)
from src.proto2 import contract, proofs
from src.proto2.contract import (
    CALLED, CALLER, TOO_LONG, UNLISTED, OutsideContract, Rule, Speaker, Terms, hear)
from src.proto2.wire import H, Later, Refused, key_hash, u8
from tests.fuzz.engine import Fuzzer
from tests.fuzz.v2_proofs import TARGETS

T0 = 1_800_000_000
DAY = 86400
NET = b"\x01" * 32
DATA, GOV, UNKNOWN = 0x00, 0x36, 0x300
RULES = (Rule(DATA, 1000, labelled=False), Rule(GOV, 100))

BAD, GOOD = CryptoIdentity(), CryptoIdentity()
BAD_PUB, GOOD_PUB = BAD.dsa_public_key, GOOD.dsa_public_key
BAD_KH, GOOD_KH = key_hash(BAD_PUB), key_hash(GOOD_PUB)


def everybody(_kh):
    return True


class Pair:
    """A contract between BAD, who called, and GOOD."""

    def __init__(self, starts=T0, rules=RULES, net=NET):
        self.key, light = contract.light_key()
        self.other, other = contract.light_key()
        self.terms = Terms(net, (BAD_KH, GOOD_KH), (light, other), starts,
                           starts + V2_CONTRACT_SECONDS, (1000, 2000), rules)

    def forced_label(self, kind, message, side=CALLER, key=None, size=None):
        """What a node that ignores `Speaker`'s refusal would send."""
        return (key or self.key).sign(contract._labelled(
            self.terms.name, side, kind, len(message) if size is None else size,
            H(message)))

    def breach(self, kind=UNKNOWN, message=b"x"):
        return hear(self.terms, CALLER, kind, message, self.forced_label(kind, message))

    def proof(self, **over):
        values = dict(terms=self.terms, side=CALLER, pub=BAD_PUB,
                      signature=self.terms.sign(BAD), breach=self.breach())
        return proofs.prove_breach(**{**values, **over})


# -- the contract -------------------------------------------------------------

def test_a_contract_encodes_back_and_each_end_signs_for_itself():
    terms = Pair().terms
    assert Terms.parse(terms.raw) == terms
    signature = terms.sign(BAD)
    assert terms.signed_by(CALLER, BAD_PUB, signature)
    assert not terms.signed_by(CALLED, BAD_PUB, signature)
    assert not terms.signed_by(CALLED, GOOD_PUB, signature)
    assert not terms.signed_by(CALLER, BAD_PUB, BAD.sign(terms.name))    # no context
    with pytest.raises(Refused):
        terms.sign(CryptoIdentity())


@pytest.mark.parametrize("change", [
    dict(until=T0), dict(until=T0 + V2_CONTRACT_SECONDS + 1), dict(starts=-1),
    dict(ends=(BAD_KH, BAD_KH)), dict(net=b"short"), dict(rules=()),
    dict(accepts=(0, 1)), dict(accepts=(1, 1 << 64)), dict(accepts=(1,)),
    dict(rules=(Rule(2, 1), Rule(1, 1))), dict(rules=(Rule(1, 1), Rule(1, 2))),
    dict(rules=(Rule(1 << 16, 1),)), dict(rules=(Rule(1, 1 << 32),)),
    dict(rules=tuple(Rule(i, 1) for i in range(V2_CONTRACT_RULES + 1))),
])
def test_a_contract_that_could_be_read_two_ways_or_lasts_too_long_is_refused(change):
    with pytest.raises(Refused):
        dataclasses.replace(Pair().terms, **change)


def test_every_length_but_the_right_one_is_refused():
    pair = Pair()
    for parse, raw in ((Terms.parse, pair.terms.raw), (proofs.parse, pair.proof())):
        for data in (raw + b"\0", raw[:-1], raw[:40], b"", b"\0" + raw[1:]):
            with pytest.raises(Refused):
                parse(data)


def test_a_contract_is_current_between_its_dates_and_a_little_before():
    terms = Pair().terms
    assert terms.current(T0 - V2_CLOCK_TOLERANCE) and terms.current(terms.until - 1)
    assert not terms.current(T0 - V2_CLOCK_TOLERANCE - 1)
    assert not terms.current(terms.until)


# -- labels -------------------------------------------------------------------

def test_what_the_contract_allows_is_heard_and_proves_nothing():
    pair = Pair()
    speaker = Speaker(pair.terms, CALLER, pair.key)
    assert hear(pair.terms, CALLER, GOV, b"m" * 100, speaker.label(GOV, b"m" * 100)) is None
    assert speaker.label(DATA, b"private") == b""
    assert hear(pair.terms, CALLER, DATA, b"private", b"") is None


def test_an_honest_node_cannot_label_a_breach():
    """Whatever a peer got it to try: the refusal is ours, before the signature."""
    pair = Pair()
    speaker = Speaker(pair.terms, CALLER, pair.key)
    for kind, message in ((UNKNOWN, b""), (GOV, b"m" * 101), (DATA, b"m" * 1001)):
        with pytest.raises(OutsideContract):
            speaker.label(kind, message)
    with pytest.raises(Refused):
        Speaker(pair.terms, CALLED, pair.key)


def test_a_message_without_a_good_label_is_never_read_and_proves_nothing():
    pair, other = Pair(), Pair()
    good = pair.forced_label(GOV, b"m")
    for kind, message, label in (
            (GOV, b"m", b""), (GOV, b"m", bytes(64)), (GOV, b"n", good),
            (UNKNOWN, b"m", b""), (UNKNOWN, b"m", good),
            (GOV, b"m", other.forced_label(GOV, b"m")),                   # another contract
            (GOV, b"m", pair.forced_label(GOV, b"m", CALLED, pair.other)),  # our own words
            (DATA, b"m", pair.forced_label(DATA, b"m")),
            (DATA, b"m" * 1001, b"")):
        with pytest.raises(Refused):
            hear(pair.terms, CALLER, kind, message, label)


def test_a_label_is_over_these_bytes():
    """Written out, because a proof has to mean the same to every version."""
    pair = Pair()
    label = Speaker(pair.terms, CALLER, pair.key).label(GOV, b"m")
    pair.key.public_key().verify(label, b"nmesh2 label" + H(pair.terms.raw)
                                 + b"\x00" + b"\x00\x36" + b"\x00\x00\x00\x01" + H(b"m"))


def test_a_light_key_that_is_no_key_accepts_nothing():
    pair = Pair()
    terms = dataclasses.replace(pair.terms, keys=(b"\xff" * 32, pair.terms.keys[1]))
    assert not contract.label_holds(terms, CALLER, GOV, 1, H(b"m"), bytes(64))


# -- proofs -------------------------------------------------------------------

@pytest.mark.parametrize("kind, message, why", [
    (UNKNOWN, b"exploit", UNLISTED), (GOV, b"e" * 101, TOO_LONG)])
def test_a_breach_proves_itself_without_showing_the_message(kind, message, why):
    pair = Pair()
    raw = pair.proof(breach=pair.breach(kind, message))
    fault = proofs.parse(raw)
    assert (fault.subject, fault.net, fault.at) == (BAD_KH, NET, T0)
    assert fault.what == (proofs.CONTRACT, why, kind)
    assert message not in raw
    assert len(raw) <= proofs.PROOF_MOST


def test_the_other_end_cannot_invent_a_breach():
    """GOOD turned liar: it holds everything BAD sent, and its own keys."""
    pair = Pair()
    kept = pair.forced_label(GOV, b"m")
    allowed = contract.Breach(UNLISTED, GOV, 1, H(b"m"), kept)
    renamed = dataclasses.replace(allowed, kind=UNKNOWN)
    longer = dataclasses.replace(allowed, size=101)
    own = dataclasses.replace(renamed, label=pair.forced_label(
        UNKNOWN, b"m", CALLER, pair.other))
    # Signed for good, but what a person writes proves nothing, however long.
    private = contract.Breach(TOO_LONG, DATA, 1001, H(b"m" * 1001),
                              pair.forced_label(DATA, b"m" * 1001))
    for breach in (allowed, renamed, longer, own, private):
        with pytest.raises(Refused):
            proofs.parse(pair.proof(breach=breach))


def test_a_contract_changed_after_the_fact_is_not_the_one_it_signed():
    pair = Pair()
    signature = pair.terms.sign(BAD)
    # The same labels, under a contract that no longer allows GOV.
    narrower = Pair()
    narrower.terms = dataclasses.replace(pair.terms, rules=RULES[:1])
    label = pair.forced_label(GOV, b"m")
    with pytest.raises(Refused):
        proofs.parse(proofs.prove_breach(
            narrower.terms, CALLER, BAD_PUB, signature,
            contract.Breach(UNLISTED, GOV, 1, H(b"m"), label)))
    # A light key of the liar's own, put where BAD's was.
    key, light = contract.light_key()
    forged = Pair()
    forged.key = key
    forged.terms = dataclasses.replace(pair.terms, keys=(light, pair.terms.keys[1]))
    for signed in (signature, forged.terms.sign(GOOD)):
        with pytest.raises(Refused):
            proofs.parse(forged.proof(signature=signed))


def test_a_proof_names_the_end_that_signed_and_no_other():
    pair = Pair()
    for change in (dict(side=CALLED), dict(pub=GOOD_PUB),
                   dict(side=CALLED, pub=GOOD_PUB, signature=pair.terms.sign(GOOD))):
        with pytest.raises(Refused):
            proofs.parse(pair.proof(**change))


def test_a_proof_of_a_later_kind_is_not_a_lie_of_who_passed_it_on():
    raw = Pair().proof()
    for data in (u8(2) + raw[1:], raw[:1] + u8(9) + raw[2:]):
        with pytest.raises(Later):
            proofs.parse(data)


# -- the book -----------------------------------------------------------------

def book():
    return proofs.Book(NET, GOOD_KH)


def test_a_proved_node_is_refused_thirty_days_from_its_own_date():
    held = book()
    assert held.absorb(Pair().proof(), T0 + DAY, everybody).subject == BAD_KH
    end = T0 + V2_PROOF_SECONDS
    assert held.cuts(BAD_KH, end - 1, ()) and not held.cuts(BAD_KH, end, ())
    assert not held.cuts(GOOD_KH, T0, ())


def test_old_foreign_stranger_and_own_proofs_change_nothing():
    raw = Pair().proof()
    held = book()
    assert held.absorb(raw, T0 + V2_PROOF_FRESH_SECONDS, everybody) is None
    assert held.absorb(raw, T0, lambda _kh: False) is None
    assert proofs.Book(NET, BAD_KH).absorb(raw, T0, everybody) is None
    for data, now in ((Pair(net=b"\x02" * 32).proof(), T0),
                      (raw, T0 - V2_CLOCK_TOLERANCE - 1)):
        with pytest.raises(Later):
            held.absorb(data, now, everybody)
    assert held.fault(BAD_KH, T0) is None


def test_one_node_s_many_breaches_go_round_the_network_once_a_day():
    held = book()
    news = [bool(held.absorb(Pair(starts=T0 + hours * 3600).proof(),
                             T0 + hours * 3600, everybody)) for hours in range(0, 49, 6)]
    assert news == [True, False, False, False, True, False, False, False, True]
    assert held.fault(BAD_KH, T0 + 3 * DAY).at == T0 + 2 * DAY


def test_a_lift_forgives_up_to_its_date_and_never_ahead():
    held = book()
    first, later = Pair().proof(), Pair(starts=T0 + 2 * DAY).proof()
    held.absorb(first, T0, everybody)
    assert not held.lift(BAD_KH, T0 + V2_CLOCK_TOLERANCE + 1, T0)
    assert held.cuts(BAD_KH, T0, ())
    assert held.lift(BAD_KH, T0, T0) and not held.cuts(BAD_KH, T0, ())
    assert held.absorb(first, T0, everybody) is None
    assert held.absorb(later, T0 + 2 * DAY, everybody) is not None


def filled(count, at=T0, what=(1, 1, UNKNOWN), start=0):
    """A book holding that many faults, checked already."""
    held = book()
    for i in range(start, start + count):
        kh = H(b"node%d" % i)
        held._faults[kh] = proofs.Fault(kh, NET, at + i, what, b"raw%d" % i)
    return held, [H(b"node%d" % i) for i in range(start, start + count)]


def test_a_fault_that_strikes_a_quarter_of_the_neighbours_cuts_nobody():
    held, bad = filled(2)
    many, few = [H(b"fine%d" % i) for i in range(7)], [H(b"fine%d" % i) for i in range(6)]
    assert held.cuts(bad[0], T0 + 9, bad + many)            # 2 of 9
    assert not held.cuts(bad[0], T0 + 9, bad + few)         # 2 of 8
    assert held.fault(bad[0], T0 + 9)                       # still ignored
    assert held.cuts(bad[0], T0 + 9, bad[:1])               # one alone is never a bug


def test_the_breaker_does_not_let_go_a_day_later():
    held, bad = filled(2)
    for now in (T0 + 9, T0 + DAY + 9, T0 + 29 * DAY):
        assert not held.cuts(bad[0], now, bad)


def test_different_or_distant_faults_do_not_add_up_to_a_bug():
    held, bad = filled(1)
    for other, _ in (filled(1, what=(1, 2, UNKNOWN), start=1),
                     filled(1, at=T0 + 2 * DAY, start=1)):
        both = book()
        both._faults = {**held._faults, **other._faults}
        assert both.cuts(bad[0], T0 + 2 * DAY + 9, list(both._faults))


def test_the_book_is_bounded_and_drops_what_ends_first(monkeypatch):
    monkeypatch.setattr(proofs, "V2_PROOFS", 3)
    monkeypatch.setattr(proofs, "V2_PROOFS_WHOLE", 2)
    held, bad = filled(3, at=T0 - 100)
    held.absorb(Pair().proof(), T0, everybody)
    assert len(held._faults) == 3
    assert held.fault(bad[0], T0) is None and held.fault(BAD_KH, T0)
    assert len(held.whole(T0)) == 2
    assert held.whole(T0 + V2_PROOF_FRESH_SECONDS + 9) == []


@pytest.mark.parametrize("target", TARGETS, ids=lambda t: t.name)
def test_hostile_bytes(target):
    report = Fuzzer(target, seed=1).run(iterations=300)
    assert not report.findings, report.findings[0].detail
