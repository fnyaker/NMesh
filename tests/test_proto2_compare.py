"""Two lists compared by digest (§4.5): both ends repaired, little said."""
import hashlib
import random

import pytest

from src.proto2 import compare
from src.proto2.compare import NAMES_MAX, Names
from src.proto2.documents import BAN, Have, Sum, parse_gov


def names(n, seed=0):
    return [hashlib.sha256(b"%d %d" % (seed, i)).digest()[:8] for i in range(n)]


def talk(left: set, right: set):
    """``left`` opens. Every message crosses as bytes; what a HAVE shows lacking
    is handed over, as the node does. Returns the bytes of comparison sent."""
    held = [left, right]
    said, who, size = Names(BAN, left).opening(), 0, 0
    for _ in range(8):
        raw = said.encode()
        assert len(raw) < 60_000
        size += len(raw)
        said, who = parse_gov(raw), 1 - who
        ours = Names(BAN, held[who])
        if isinstance(said, Sum):
            said = ours.answer_sum(said)
        else:
            asked = ours.answer_have(said)
            held[1 - who] |= {n for n in held[who]
                              if said.covers(n) and n not in said.names}
            said = asked
        if said is None:
            return size
    pytest.fail("it does not end")


@pytest.mark.parametrize("n", [0, 1, 2, 3, 32, 33, 1000, 4096])
def test_equal_lists_cost_one_small_message(n):
    both = set(names(n))
    assert talk(set(both), set(both)) <= 23


@pytest.mark.parametrize("common,here,there", [
    (0, 1, 0), (0, 0, 1), (0, 50, 0), (0, 0, 50), (0, 300, 400), (1000, 1, 1),
    (3000, 0, 1), (3000, 1, 0), (3000, 20, 30), (31, 2, 0), (0, 0, 3000)])
def test_one_exchange_repairs_both_ends(common, here, there):
    left = set(names(common) + names(here, 1))
    right = set(names(common) + names(there, 2))
    union = left | right
    talk(left, right)
    assert left == right == union


def test_one_difference_among_thousands_is_found_cheaply():
    both = names(4000)
    left, right = set(both), set(both + names(1, 1))
    assert talk(left, right) < 4000         # against 32 000 for the whole list
    assert left == right


def test_a_list_too_long_for_one_message_is_repaired_in_several(monkeypatch):
    monkeypatch.setattr(compare, "NAMES_MAX", 200)
    left, right = set(names(1000, 1)), set(names(1000, 2))
    union = left | right
    for turn in range(40):
        for one, other in ((left, right), (right, left)):
            talk(one, other)
        if left == right:
            break
    assert left == right == union and turn < 40


def test_a_message_never_claims_a_part_it_did_not_list():
    """Named short, a part would be taken for lacking what was left out."""
    ours = Names(BAN, names(4096))
    have = ours.have(4, range(16))
    assert len(have.names) <= NAMES_MAX
    assert set(have.names) == {n for n in ours.names if have.covers(n)}


def test_an_answer_is_never_answered():
    """Two lists that never agree, a document one side refuses, would otherwise
    be sent back and forth for ever."""
    ours, theirs = Names(BAN, names(5)), Names(BAN, names(5, 1))
    asked = theirs.answer_have(ours.have(0, [0]))
    assert asked.answer and ours.answer_have(asked) is None


def test_the_cut_gets_finer_until_names_are_sent():
    ours, theirs = Names(BAN, names(4000)), Names(BAN, names(40, 1))
    finer = ours.answer_sum(theirs.sum())
    assert isinstance(finer, Sum) and finer.bits == ours.bits > 0
    assert isinstance(theirs.answer_sum(finer), Have)


def test_grinding_every_name_into_one_part_still_ends():
    r = random.Random(1)
    left = {b"\0\0" + r.randbytes(6) for _ in range(2000)}
    right = {b"\0\0" + r.randbytes(6) for _ in range(5)}
    union = left | right
    talk(left, right)
    assert left == right == union
