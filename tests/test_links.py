"""
One book for every node a link is wanted with (`src/mesh/links.py`), and the
one loop that dials from it (`src/mesh/keeping.py`).

Five loops used to dial the same nodes, each with its own list and its own
back-off. What is proved here is what having one owner per node is for: one dial
at a time whatever the reasons, the most urgent reason first, no node holding up
another, and one test that decides who is never dialled. What each reason costs
is proved beside the feature it belongs to (`test_reconnect.py`,
`test_link_rescue.py`, `test_mlo.py`, `test_address_retry.py`).
"""
import asyncio
import time

import pytest

from src.mesh.constants import (_LINK_LASTED, _RECONNECT_PATIENT_MAX,
                                _RECONNECT_WINDOW)
from src.mesh.links import (LOST, MEDIUM, NEAR, RESCUE, RULES, SECOND, LinkBook,
                            Reason)
from src.node import MeshNode, _Peer
from src.node_id import NodeID
from src.reputation import MAX_WEIGHT
from tests.conftest import FakeTransport, dial_due, make_manager, owe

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

    def test_a_node_that_answers_and_hangs_up_costs_more_each_time(self):
        book, now, waits = LinkBook(), 0.0, []
        for _ in range(8):
            book.want(A, LOST, now)
            book.want(A, NEAR, now)     # being near does not bring it forward
            waits.append(book.next_due(now) - now)
            now += waits[-1]
            assert book.due(now - 0.01, ROOM) == []
            assert book.due(now, ROOM) == [(A, LOST)]
            book.started(A, LOST)
            book.ended(A, True, now)
            assert not book.wants(A, LOST) and book.due(now + 9, ROOM) == []
            now += 1.0
        assert waits == sorted(waits) and waits[-1] == RULES[LOST].longest

    def test_a_link_that_lasted_clears_what_the_chase_cost(self):
        book = LinkBook()
        book.want(A, LOST, 0.0)
        for _ in range(5):
            _fail(book, A, LOST, 0.0)
        book.linked(A, 100.0)
        book.linked(A, 125.0)           # a second link does not start it over
        book.want(A, LOST, 100.0 + _LINK_LASTED)
        held = book.get(A, LOST)
        assert held.attempts == 0
        assert held.due == 100.0 + _LINK_LASTED + RULES[LOST].start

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

    @pytest.mark.parametrize("reason", list(Reason))
    def test_a_dial_that_worked_owes_nothing_more(self, reason):
        book = LinkBook()
        for each in Reason:
            book.want(A, each, 0.0)
            _fail(book, A, each, 0.0)
            book.want(A, each, 0.0)
        book.started(A, reason)
        book.ended(A, True, 0.0)
        route = (LOST, NEAR, MEDIUM)
        assert [r for r in Reason if not book.wants(A, r)] == [
            r for r in Reason if r is reason or (reason in route and r in route)]
        book.ended(A, True, 0.0)            # no dial is open: nothing to say

    def test_only_a_chase_turns_patient_and_only_after_its_window(self):
        book = LinkBook()
        for reason in (LOST, RESCUE):
            book.want(A, reason, 0.0)
        late = _RECONNECT_WINDOW
        for reason, at, wait in ((LOST, late - 1.0, RULES[LOST].first),
                                 (LOST, late, _RECONNECT_PATIENT_MAX),
                                 (RESCUE, late, RULES[RESCUE].first)):
            _fail(book, A, reason, at)
            assert book.get(A, reason).due == at + wait
        assert book.backing_off(A, RESCUE, late)
        assert not book.backing_off(A, RESCUE, late + RULES[RESCUE].first)
        assert not book.backing_off(B, RESCUE, late)

    def test_whoever_names_it_may_say_when_it_is_due(self):
        book = LinkBook()
        book.want(A, MEDIUM, 0.0, due=30.0)
        assert book.next_due(0.0) == 30.0
        book.want(A, MEDIUM, 0.0, due=10.0)
        assert book.next_due(0.0) == 10.0

    def test_a_link_answers_only_what_a_link_answers(self):
        book = LinkBook()
        for reason in Reason:
            book.want(A, reason, 0.0)
        book.linked(A, 0.0)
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


def _node() -> MeshNode:
    node = MeshNode(transport_manager=make_manager())
    node._running = True
    return node


class TestTheNode:
    @pytest.mark.parametrize("why", ["banned", "disowned", "judged", "ourselves"])
    async def test_nobody_goes_after_a_node_we_refuse(self, why, monkeypatch):
        node = _node()
        dialled = []

        async def _spy(node_id, *_args, **_kwargs):
            dialled.append(node_id)

        node._ensure_route_to = node._dial_uri = _spy
        monkeypatch.setattr(node, "_no_longer_wanted", lambda *_: False)
        target = node.id if why == "ourselves" else A
        for reason in Reason:
            owe(node, target, reason)           # named before we refused it
        if why == "banned":
            monkeypatch.setattr(node._registry, "banned_ids",
                                lambda: frozenset([A.raw]))
        elif why == "disowned":
            monkeypatch.setattr(node._cert_store, "is_disowned", lambda i: i == A)
        elif why == "judged":
            for _ in range(3):
                node._reputation.note(A, MAX_WEIGHT, "seen ourselves")
        assert await dial_due(node) == 0
        now = time.monotonic()
        assert not any(node._link_book.want(target, r, now) for r in Reason)
        await node._dial_near([target])
        assert dialled == []

    async def test_a_near_node_we_refuse_does_not_keep_it_searching(self, monkeypatch):
        node = _node()
        node._routing.add(A, ["fake://a:1"], b"k")
        monkeypatch.setattr(node, "_never_dialled", lambda i: i == A)
        monkeypatch.setattr("src.node._NEIGHBOR_FLOOR", 0)
        node._leaf_last = [A]
        node._neighbor_promotions = lambda: []
        named = []
        node._dial_near = lambda nodes: named.append(nodes) or asyncio.sleep(0)
        await node._maintain_neighbors()
        assert named == [] and node._finger_candidates() == []

    async def test_maintenance_waits_on_the_dial_already_under_way(self):
        node = _node()
        starts, gate = [], asyncio.Event()

        async def _slow(node_id, timeout=None):
            starts.append(node_id)
            await gate.wait()

        node._ensure_route_to = _slow
        owe(node, A, LOST)
        node._start_dials()
        cycle = asyncio.create_task(node._dial_near([A]))
        await asyncio.sleep(0.05)
        assert starts == [A] and not cycle.done()
        gate.set()
        await asyncio.wait_for(cycle, 1.0)
        assert starts == [A]

    async def test_maintenance_gets_all_it_asked_for_through_the_bound(self):
        node = _node()
        open_now = most = 0
        seen = []

        async def _route(node_id, timeout=None):
            nonlocal open_now, most
            seen.append(node_id)
            open_now += 1
            most = max(most, open_now)
            await asyncio.sleep(0.01)
            open_now -= 1

        node._ensure_route_to = _route
        asked = [_id(n + 1) for n in range(40)]
        await asyncio.wait_for(node._dial_near(asked), 5.0)
        assert sorted(i.raw for i in seen) == [i.raw for i in asked]
        assert most == RULES[NEAR].at_once

    async def test_a_dial_cut_short_by_a_move_is_still_waited_for(self):
        node = _node()
        starts = []

        async def _route(node_id, timeout=None):
            starts.append(node_id)
            if len(starts) == 1:
                await asyncio.Event().wait()

        node._ensure_route_to = _route
        cycle = asyncio.create_task(node._dial_near([A]))
        await asyncio.sleep(0.05)
        node._links_moved()
        await asyncio.wait_for(cycle, 1.0)
        assert starts == [A, A]

    async def test_a_link_gone_again_before_the_dial_ended_is_a_failure(self):
        node = _node()

        async def _route(node_id, timeout=None):
            peer = _Peer(FakeTransport(), is_client_side=True)
            peer.session = object()
            return peer                         # …which nobody lists any more

        node._ensure_route_to = _route
        await asyncio.wait_for(node._dial_near([A]), 1.0)
        assert node._link_book.failures(A, NEAR) == 1

    async def test_stopping_ends_the_loop_and_every_dial(self):
        node = _node()

        async def _hangs(node_id, timeout=None):
            await asyncio.Event().wait()

        node._ensure_route_to = _hangs
        owe(node, A, LOST)
        node._ensure_links()
        await asyncio.sleep(0.05)
        [dial] = node._link_dials.values()
        await node.stop()
        assert dial.cancelled() and not node._link_dials and node._links_task is None

    async def test_a_loss_wakes_a_loop_that_sleeps(self):
        node = _node()
        dialled = asyncio.Event()

        async def _route(node_id, timeout=None):
            dialled.set()

        node._ensure_route_to = _route
        node._ensure_links()
        try:
            await asyncio.sleep(0.05)
            node._look_at_media_again = lambda: None    # it wakes the loop too
            peer = _Peer(FakeTransport(), is_client_side=True)
            peer.authenticated_id, peer.session = A, object()
            node._note_node_lost(peer)
            await asyncio.wait_for(dialled.wait(), 3.0)
        finally:
            await node.stop()

    async def test_a_medium_gets_its_due_addresses_one_after_another(self):
        node = _node()
        node._routing.add(A, ["fake://a:1", "fake://b:2", "fake://c:3"])
        node._retry_interval = lambda uri: 300.0
        node._note_dial(A.raw.hex(), "fake://b:2", "timeout")
        dialled = []

        async def _dial(node_id, uri, timeout):
            dialled.append(uri)
            node._note_dial(node_id.raw.hex(), uri, "timeout")

        node._dial_uri = _dial
        node._ensure_links()
        await asyncio.sleep(0.8)
        await node.stop()
        assert dialled == ["fake://a:1", "fake://c:3"]
