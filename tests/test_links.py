"""
One book for every node a link is wanted with (`src/mesh/links.py`).

Five loops used to dial the same nodes, each with its own list and its own
back-off. What is proved here is what having one owner per node is for: one dial
at a time whatever the reasons, the most urgent reason first, no node holding up
another, and one test that decides who is never dialled. What each reason costs
is proved beside the feature it belongs to (`test_reconnect.py`,
`test_link_rescue.py`, `test_mlo.py`, `test_address_retry.py`).
"""
import pytest

from src.mesh.constants import _RECONNECT_WINDOW
from src.mesh.links import (LOST, MEDIUM, NEAR, RESCUE, RULES, SECOND, LinkBook,
                            Reason)
from src.node_id import NodeID

ROOM = 100
LATER = 10_000.0


def _id(n: int) -> NodeID:
    return NodeID(n.to_bytes(20, "big"))


A, B, C = _id(1), _id(2), _id(3)


def _fail(book: LinkBook, node: NodeID, reason: Reason, now: float) -> None:
    book.started(node, reason)
    book.ended(node, False, now)


class TestTheBook:
    @pytest.mark.parametrize("reason", list(Reason))
    def test_it_is_bounded_and_keeps_the_newest(self, reason):
        book = LinkBook()
        for n in range(RULES[reason].tracked + 20):
            book.want(_id(n), reason, 0.0)
        assert len(book.wanted(reason)) == RULES[reason].tracked
        assert book.wants(_id(RULES[reason].tracked + 19), reason)

    def test_what_is_only_remembered_makes_room_first(self):
        book = LinkBook()
        for n in range(RULES[RESCUE].tracked):
            book.want(_id(n), RESCUE, 0.0)
        _fail(book, _id(5), RESCUE, 0.0)
        book.drop(_id(5), RESCUE)
        book.want(_id(900), RESCUE, 0.0)
        assert book.get(_id(5), RESCUE) is None and book.wants(_id(0), RESCUE)

    def test_one_dial_for_a_node_wanted_for_everything(self):
        book = LinkBook()
        for reason in reversed(Reason):
            book.want(A, reason, 0.0)
        assert book.due(LATER, ROOM) == [(A, LOST)]
        book.started(A, LOST)
        assert book.due(LATER, ROOM) == []
        assert book.next_due(LATER) is None         # only its end changes that
        book.ended(A, None, LATER)
        assert book.due(LATER, ROOM) == [(A, LOST)]

    def test_the_most_urgent_reason_goes_first(self):
        book = LinkBook()
        for n, reason in enumerate(reversed(Reason)):
            book.want(_id(n), reason, 0.0)
        assert [reason for _, reason in book.due(LATER, ROOM)] == list(Reason)
        assert [reason for _, reason in book.due(LATER, 2)] == [LOST, NEAR]

    def test_a_reason_not_due_leaves_its_place_to_one_that_is(self):
        book = LinkBook()
        book.want(A, LOST, 0.0)
        book.want(A, MEDIUM, 0.0, due=0.0)
        assert book.due(0.0, ROOM) == [(A, MEDIUM)]

    def test_a_node_that_never_answers_does_not_starve_one_that_would(self):
        book = LinkBook()
        dead = [_id(100 + n) for n in range(RULES[LOST].at_once)]
        for node in dead:
            book.want(node, LOST, 0.0)
            _fail(book, node, LOST, 0.0)
        book.want(A, LOST, 0.0)
        assert book.due(LATER, 1) == [(A, LOST)]
        # Every place for a lost node is taken: the other reasons have theirs.
        for node in dead:
            book.started(node, LOST)
        book.want(B, NEAR, 0.0)
        assert book.due(LATER, ROOM) == [(B, NEAR)]

    @pytest.mark.parametrize("reason", [RESCUE, SECOND, MEDIUM])
    def test_a_place_rests_after_a_dial(self, reason):
        """What asks for these is how a peer behaves, or a setting."""
        rule = RULES[reason]
        book = LinkBook()
        for n in range(rule.at_once + 1):
            book.want(_id(n), reason, 0.0)
        first = book.due(0.0, ROOM)
        assert len(first) == rule.at_once
        for node, _ in first:
            book.started(node, reason)
        assert book.next_due(1.0) is None
        for node, _ in first:
            book.ended(node, False, 1.0)
        assert book.due(1.0, ROOM) == []
        assert book.next_due(1.0) == 1.0 + rule.gap
        assert len(book.due(1.0 + rule.gap, ROOM)) == 1

    def test_one_attempt_answers_both_ways_of_wanting_a_route(self):
        book = LinkBook()
        book.want(A, LOST, 0.0)
        book.want(A, NEAR, 0.0)
        _fail(book, A, LOST, 5.0)
        assert book.failures(A, LOST) == book.failures(A, NEAR) == 1
        assert not book.wants(A, NEAR) and book.wants(A, LOST)
        assert book.backing_off(A, NEAR, 5.0)

    def test_a_near_node_is_dialled_once_per_naming(self):
        """Maintenance names it again if it still wants it. Chased on its own
        schedule, a stale table would be dialled round the clock."""
        book = LinkBook()
        book.want(A, NEAR, 0.0)
        _fail(book, A, NEAR, 0.0)
        assert book.due(LATER, ROOM) == [] and book.next_due(0.0) is None
        book.want(A, NEAR, LATER)
        assert book.due(LATER, ROOM) == [(A, NEAR)]

    @pytest.mark.parametrize("reason, kept", [(RESCUE, True), (SECOND, True),
                                              (LOST, False), (MEDIUM, False)])
    def test_which_back_off_outlives_the_want(self, reason, kept):
        book = LinkBook()
        book.want(A, reason, 0.0)
        _fail(book, A, reason, 0.0)
        book.drop(A, reason)
        assert not book.wants(A, reason)
        assert (book.failures(A, reason) == 1) is kept

    def test_a_link_answers_only_what_a_link_answers(self):
        book = LinkBook()
        for reason in Reason:
            book.want(A, reason, 0.0)
        book.linked(A)
        assert [r for r in Reason if book.wants(A, r)] == [RESCUE, SECOND]
        book.forget(A)
        assert not any(book.get(A, reason) for reason in Reason)

    def test_addresses_that_failed_are_remembered_and_bounded(self):
        book = LinkBook()
        book.want(A, SECOND, 0.0)
        for n in range(50):
            book.note_failed(A, SECOND, f"fake://{n}")
            book.note_failed(A, SECOND, f"fake://{n}")
        failed = book.get(A, SECOND).failed
        assert failed[-1] == "fake://49" and len(set(failed)) == len(failed) <= 8

    def test_another_network_starts_the_routes_again_and_nothing_else(self):
        book = LinkBook()
        for node, reason in ((A, LOST), (B, NEAR), (C, RESCUE)):
            book.want(node, reason, 0.0)
            for _ in range(6):
                _fail(book, node, reason, 0.0)
        book.want(B, NEAR, 0.0)
        gone = _id(9)
        book.want(gone, NEAR, 0.0)
        _fail(book, gone, NEAR, 0.0)
        rescue = book.get(C, RESCUE).due
        book.want(_id(8), RESCUE, 0.0)
        book.started(A, LOST)
        book.started(_id(8), RESCUE)
        assert book.moved(1.0) == [A]
        for node, reason in ((A, LOST), (B, NEAR)):
            held = book.get(node, reason)
            assert held.attempts == 0 and held.due == 1.0
        assert book.get(A, LOST).urgent_until == 1.0 + _RECONNECT_WINDOW
        assert book.get(gone, NEAR) is None
        assert book.get(C, RESCUE).due == rescue

    def test_who_may_not_be_dialled_is_asked_both_times(self):
        refused = {B}
        book = LinkBook(refused=lambda node: node in refused)
        assert book.want(A, LOST, 0.0) and not book.want(B, LOST, 0.0)
        book.want(A, RESCUE, 0.0)
        refused.add(A)
        assert book.due(LATER, ROOM) == []
        assert not any(book.get(A, reason) for reason in Reason)

    def test_a_want_that_was_met_is_dropped_when_it_falls_due(self):
        book = LinkBook(settled=lambda node, reason: reason is RESCUE)
        book.want(A, RESCUE, 0.0)
        book.want(A, SECOND, 0.0)
        assert book.due(0.0, ROOM) == [(A, SECOND)]
        assert not book.wants(A, RESCUE)
