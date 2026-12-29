"""
Getting a node back the moment its link dies.

The gap this closes: neighbourhood maintenance dials to *hold three links* and
to promote an XOR-nearer identity. The node a person is actually talking to is
usually neither, so when its link went away nothing dialled it back — the
retry of quiet addresses only runs on media that declared a `retry_interval`, which
is off by default, and on-demand routing only wakes when an app sends again.
A conversation therefore stayed dead until somebody typed into it.

What is proved here: an established link lost *under us* puts its identity in
a book that is chased hard and then patiently — never abandoned, because the
"ordinary machinery" it used to be handed to does not dial on a stock node; a
link we cut ourselves never enters it; losing one of two media to a node is not
losing the node; losing several nodes at once is evidence about *our own*
addressing and re-verifies it; and every bound holds — the book, the dials in
flight, the backoff, the wait between passes, and the cooldown on that
re-verification.
"""
import asyncio
import time

import pytest

from src import revocation
from src.crypto import CryptoIdentity
from src.mesh.links import LOST, MEDIUM, NEAR, RULES
from src.node import (MeshNode, _Peer, _MAX_MALFORMED, _DEAD_LINK_PROBES,
                      _DEAD_LINK_SILENCE, _LOSS_BURST_COOLDOWN,
                      _LOSS_BURST_NODES, _LOSS_BURST_TRACKED,
                      _LOSS_BURST_WINDOW,
                      _RECONNECT_BACKOFF_MAX, _RECONNECT_FIRST_DELAY,
                      _RECONNECT_MAX_IN_FLIGHT, _RECONNECT_MIN_TICK,
                      _RECONNECT_NODES_TRACKED, _RECONNECT_PATIENT_MAX,
                      _RECONNECT_WINDOW, _LINKS_IDLE_MAX, _SLEEP_ENDS_LINKS)
from src import node as node_module
from src.node_id import NodeID
from src.reputation import MAX_WEIGHT, OK
from tests.conftest import FakeTransport, dial_due, make_manager, owe


TARGET = NodeID(b"\x11" * 20)
OTHER = NodeID(b"\x22" * 20)


def _lost(node: MeshNode) -> list[NodeID]:
    """The nodes it is chasing."""
    return node._link_book.wanted(LOST)


def _node() -> MeshNode:
    node = MeshNode(transport_manager=make_manager())
    node._running = True
    return node


def _link(node: MeshNode, target: NodeID, *, uri: str = "fake://a:1") -> _Peer:
    """An established link, as the node holds one after a handshake."""
    peer = _Peer(FakeTransport(), is_client_side=True)
    peer.authenticated_id = target
    peer.session = object()
    peer.remote_addr = uri
    node._peers.append(peer)
    return peer


def _go_silent(peer: _Peer) -> _Peer:
    """A link that has answered nothing for long enough to be cut.

    Both halves: the run of unanswered probes *and* the silence it stands for.
    A run alone stopped being a duration once a link could negotiate its own
    cadence — see `_reap_silent_links`."""
    for _ in range(_DEAD_LINK_PROBES):
        peer.quality.on_ping()
    peer.quality.answered_at = time.monotonic() - _DEAD_LINK_SILENCE - 1.0
    return peer


def _lose(node: MeshNode, peer: _Peer) -> None:
    """The link is gone: what every teardown path does before it enrols."""
    if peer in node._peers:
        node._peers.remove(peer)
    node._note_node_lost(peer)


def _dials(node: MeshNode, *, answer=None) -> list[NodeID]:
    """Record what the pass dials, and hand back what `answer` decides."""
    seen: list[NodeID] = []

    async def _fake_route(node_id, timeout=None):
        seen.append(node_id)
        return None if answer is None else answer(node_id)

    node._ensure_route_to = _fake_route
    return seen


class TestWhatEnrols:
    def test_an_established_link_lost_under_us_is_chased(self):
        node = _node()
        _lose(node, _link(node, TARGET))
        assert TARGET in _lost(node)

    def test_the_first_attempt_is_due_within_a_second(self):
        """The whole point: re-establish at once, not on the next 30 s cycle."""
        node = _node()
        _lose(node, _link(node, TARGET))
        held = node._link_book.get(TARGET, LOST)
        assert held.due - time.monotonic() <= _RECONNECT_FIRST_DELAY
        node._look_at_media(time.monotonic())
        assert node._links_wait() <= _RECONNECT_FIRST_DELAY

    def test_a_link_that_never_authenticated_is_nobody(self):
        """No identity, nothing to dial — and a half-open handshake is not a
        node we were talking to."""
        node = _node()
        peer = _link(node, TARGET)
        peer.session = None
        _lose(node, peer)
        assert not _lost(node)

        node = _node()
        peer = _link(node, TARGET)
        peer.authenticated_id = None
        _lose(node, peer)
        assert not _lost(node)

    def test_a_measured_link_is_not_this_node_s_link(self):
        node = _node()
        peer = _link(node, TARGET)
        peer.probation = True
        _lose(node, peer)
        assert not _lost(node)

    def test_losing_one_medium_of_two_is_not_losing_the_node(self):
        """tcp and udp to one node: the node is still reached, so there is
        nothing to recover — that is address steering's business, not this."""
        node = _node()
        dead = _link(node, TARGET, uri="udp://host:2")
        _link(node, TARGET, uri="fake://host:1")
        _lose(node, dead)
        assert not _lost(node)

    def test_a_stopped_node_enrols_nothing(self):
        """Teardown tears down: nothing may schedule work past `stop()`."""
        node = _node()
        peer = _link(node, TARGET)
        node._running = False
        _lose(node, peer)
        assert not _lost(node)


class TestWhatWeCutWeDoNotChase:
    """Dialling back a peer we just cut both undoes the cut and tells it what
    we noticed. The feedback is the thing worth taking away."""

    def test_a_tarpitted_link_is_never_dialled_back(self):
        node = _node()
        peer = _link(node, TARGET)
        node._tarpit(peer)
        _lose(node, peer)
        assert not _lost(node)

    def test_a_link_cut_for_noise_is_never_dialled_back(self):
        node = _node()
        peer = _link(node, TARGET)
        for _ in range(_MAX_MALFORMED + 1):
            peer.note_abuse()
        _lose(node, peer)
        assert not _lost(node)

    def test_our_own_evidence_decides_not_the_crowd_s(self):
        """A node *we* judged is not chased. What the crowd says is
        deliberately not asked: if strangers' accusations could stop us
        reconnecting, anybody able to speak could keep two nodes apart."""
        node = _node()
        for _ in range(3):
            node._reputation.note(TARGET, MAX_WEIGHT, "seen ourselves")
        assert node._reputation.standing(TARGET) != OK
        _lose(node, _link(node, TARGET))
        assert not _lost(node)

        node = _node()
        node._reputation.note(OTHER, MAX_WEIGHT, "seen ourselves")
        for index in range(4):
            node._reputation.note_accusation(
                OTHER, NodeID(bytes([200 + index]) * 20), MAX_WEIGHT, "hearsay")
        assert node._reputation.standing(OTHER) != OK          # the crowd's verdict
        assert node._reputation.direct_standing(OTHER) == OK   # not ours
        _lose(node, _link(node, OTHER))
        assert OTHER in _lost(node)


class TestTheBoundsHold:
    def test_a_second_loss_does_not_re_arm_the_backoff(self):
        """A peer that connects and drops would otherwise buy a dial per drop —
        a loop driven by what a peer does, running flat out."""
        node = _node()
        _lose(node, _link(node, TARGET))
        owe(node, TARGET, LOST, attempts=4, due_in=60.0)
        due = node._link_book.get(TARGET, LOST).due
        _lose(node, _link(node, TARGET))
        held = node._link_book.get(TARGET, LOST)
        assert (held.attempts, held.due) == (4, due)

    def test_a_second_loss_does_extend_the_window(self):
        """Losing it again says it is still worth having, so the chase gets its
        full length back — at the cadence it had already reached."""
        node = _node()
        _lose(node, _link(node, TARGET))
        owe(node, TARGET, LOST, attempts=4, due_in=1.0, urgent=False)
        _lose(node, _link(node, TARGET))
        assert (node._link_book.get(TARGET, LOST).urgent_until - time.monotonic()
                > _RECONNECT_WINDOW / 2)

    def test_the_book_is_bounded_and_keeps_the_newest(self):
        """A partition that costs every link must not cost memory too."""
        node = _node()
        for index in range(_RECONNECT_NODES_TRACKED + 8):
            node._peers.clear()
            _lose(node, _link(node, NodeID(bytes([index % 256]) * 20)))
        assert len(_lost(node)) == _RECONNECT_NODES_TRACKED
        newest = NodeID(bytes([_RECONNECT_NODES_TRACKED + 7]) * 20)
        assert newest in _lost(node)

    def test_the_wait_never_reaches_zero(self):
        """A pass leaves whatever the in-flight cap did not reach still due, so
        the next wait is computed from an overdue entry."""
        node = _node()
        for index in range(_RECONNECT_MAX_IN_FLIGHT + 3):
            owe(node, NodeID(bytes([index]) * 20), LOST, due_in=-100.0)
        assert node._links_wait() >= _RECONNECT_MIN_TICK

    def test_an_empty_book_waits_instead_of_ticking(self):
        """A long time, not for ever: `_note_node_lost`
        wakes the loop, and the ceiling only means a missed wake costs a delay
        rather than the feature."""
        node = _node()
        node._look_at_media(time.monotonic())
        assert node._links_wait() == pytest.approx(_LINKS_IDLE_MAX, abs=1.0)

    async def test_a_pass_dials_no_more_than_the_cap(self):
        node = _node()
        for index in range(_RECONNECT_MAX_IN_FLIGHT + 5):
            owe(node, NodeID(bytes([index + 1]) * 20), LOST)
        seen = _dials(node)
        await dial_due(node)
        assert len(seen) == _RECONNECT_MAX_IN_FLIGHT


class TestTheSchedule:
    async def test_each_failure_widens_the_gap_up_to_the_ceiling(self):
        node = _node()
        _lose(node, _link(node, TARGET))
        _dials(node)
        gaps = []
        for _ in range(9):
            owe(node, TARGET, LOST,
                attempts=node._link_book.failures(TARGET, LOST))
            await dial_due(node)
            gaps.append(node._link_book.get(TARGET, LOST).due - time.monotonic())
        assert gaps[0] == pytest.approx(_RECONNECT_FIRST_DELAY, abs=0.2)
        assert gaps[1] > gaps[0] and gaps[2] > gaps[1]
        assert max(gaps) <= _RECONNECT_BACKOFF_MAX + 0.01

    async def test_a_dial_that_works_ends_the_chase(self):
        node = _node()
        _lose(node, _link(node, TARGET))
        owe(node, TARGET, LOST)

        def _answer(node_id):
            return _link(node, node_id)

        _dials(node, answer=_answer)
        await dial_due(node)
        assert TARGET not in _lost(node)

    async def test_a_node_reached_by_any_other_path_leaves_the_book(self):
        """An app dialled it, or it dialled us: the pass must notice rather
        than dial a node we already hold a link to."""
        node = _node()
        _lose(node, _link(node, TARGET))
        _link(node, TARGET)
        seen = _dials(node)
        owe(node, TARGET, LOST)
        await dial_due(node)
        assert TARGET not in _lost(node) and seen == []

    async def test_the_chase_slows_down_rather_than_stopping(self):
        """It used to stop, and handed the identity to "the ordinary
        machinery" — the media's own retries, off on every stock node
        (`retry_interval` is 0 on every transport), and on-demand routing,
        which wakes when an app sends. So a peer that came back four minutes
        later stayed unreached until somebody pressed "retry every address"."""
        node = _node()
        _lose(node, _link(node, TARGET))
        owe(node, TARGET, LOST, attempts=3, urgent=False)
        seen = _dials(node)
        await dial_due(node)
        assert seen == [TARGET]
        assert TARGET in _lost(node)
        gap = node._link_book.get(TARGET, LOST).due - time.monotonic()
        assert gap == pytest.approx(_RECONNECT_PATIENT_MAX, abs=0.5)

    def test_the_patient_cadence_is_flat_and_not_the_ladder_continued(self):
        """An attempt count stands in for elapsed time only while attempts are
        cheap, and a dial on `_RECOVERY_TIMEOUT` is not: the count at the end
        of the window says how expensive the dials were, not how long we have
        been trying."""
        def _wait(attempts, urgent):
            node = _node()
            owe(node, TARGET, LOST, attempts=attempts - 1, urgent=urgent)
            node._link_book.started(TARGET, LOST)
            now = time.monotonic()
            node._link_book.ended(TARGET, False, now)
            return round(node._link_book.get(TARGET, LOST).due - now, 3)

        urgent = [_wait(n, True) for n in range(1, 20)]
        patient = [_wait(n, False) for n in range(1, 20)]
        assert urgent[0] == _RECONNECT_FIRST_DELAY
        assert max(urgent) == _RECONNECT_BACKOFF_MAX
        assert set(patient) == {_RECONNECT_PATIENT_MAX}

    async def test_a_node_still_out_after_an_hour_is_still_being_dialled(self):
        """The whole point of the patient phase, at the cost it is bounded
        to: one dial per identity per `_RECONNECT_PATIENT_MAX`."""
        node = _node()
        _lose(node, _link(node, TARGET))
        seen = _dials(node)
        for _ in range(20):
            owe(node, TARGET, LOST, urgent=False,
                attempts=node._link_book.failures(TARGET, LOST))
            await dial_due(node)
        assert len(seen) == 20 and TARGET in _lost(node)

    def test_a_handshake_completing_clears_the_chase(self):
        node = _node()
        _lose(node, _link(node, TARGET))
        owe(node, TARGET, NEAR, attempts=2)
        owe(node, TARGET, MEDIUM)
        node._link_came_up(TARGET)
        assert not any(node._link_book.wants(TARGET, reason) for reason in RULES)


class TestSeveralNodesLostAtOnce:
    """Losing one node says that node went away. Losing three inside twenty
    seconds says what none of the three says alone: they cannot all have gone
    down together, so the thing that moved is *us* — and every address we
    advertise, and every address we dial out of, is suspect."""

    def _pokes(self, node: MeshNode) -> list[tuple]:
        seen: list[tuple] = []
        node._poke_net = lambda reason, urgent=False: seen.append((reason, urgent))
        return seen

    def _lose_many(self, node: MeshNode, count: int) -> None:
        for index in range(count):
            node._peers.clear()
            _lose(node, _link(node, NodeID(bytes([index + 1]) * 20)))

    def test_one_node_is_not_a_burst(self):
        node = _node()
        seen = self._pokes(node)
        self._lose_many(node, _LOSS_BURST_NODES - 1)
        assert seen == []

    def test_enough_of_them_re_verifies_our_own_addresses(self, fresh_boot):
        # `fresh_boot`: this asserts on the *first* burst the node ever sees,
        # which is the one the 0.0 cooldown sentinel used to swallow on a
        # just-booted machine — the exact failure CI reported and a long-running
        # machine could not reproduce.
        node = _node()
        seen = self._pokes(node)
        self._lose_many(node, _LOSS_BURST_NODES)
        assert seen and seen[-1][1] is True

    def test_the_same_node_flapping_is_one_node(self):
        """Otherwise a single peer reconnecting and dropping would be enough
        to claim our whole addressing moved."""
        node = _node()
        seen = self._pokes(node)
        for _ in range(_LOSS_BURST_NODES + 3):
            node._peers.clear()
            _lose(node, _link(node, TARGET))
        assert seen == []

    def test_losses_spread_out_are_not_simultaneous(self):
        node = _node()
        seen = self._pokes(node)
        self._lose_many(node, _LOSS_BURST_NODES - 1)
        for lost in list(node._recent_losses):
            node._recent_losses[lost] = time.monotonic() - _LOSS_BURST_WINDOW - 1
        node._peers.clear()
        _lose(node, _link(node, OTHER))
        assert seen == []

    def test_a_peer_flapping_cannot_buy_a_probe_per_flap(self, fresh_boot):
        """The poke is urgent, which is a shorter bound and not the absence of
        one; this is the second of the two.

        `fresh_boot` for the same reason as its sibling above: the first burst
        here must happen, and on a just-booted machine it did not.
        """
        node = _node()
        seen = self._pokes(node)
        for round_ in range(6):
            node._recent_losses.clear()
            self._lose_many(node, _LOSS_BURST_NODES)
        assert len(seen) == 1
        node._last_loss_burst = time.monotonic() - _LOSS_BURST_COOLDOWN - 1
        node._recent_losses.clear()
        self._lose_many(node, _LOSS_BURST_NODES)
        assert len(seen) == 2

    def test_a_first_burst_is_not_suppressed_by_the_machine_uptime(self,
                                                                   fresh_boot):
        """The cooldown records a *burst*, and none has happened yet.

        `_last_loss_burst` used to start at ``0.0`` and be compared against
        ``time.monotonic()``, whose zero is the machine's boot. On a machine up
        for less than `_LOSS_BURST_COOLDOWN` seconds, ``now - 0.0`` is inside
        the cooldown, so the very first burst a node ever sees was discarded by
        a cooldown that had never been started. CI runs in fresh containers and
        failed here while a machine up for days did not — see ``tests/conftest``
        for the `fresh_boot` fixture that makes the difference visible.
        """
        node = _node()
        seen = self._pokes(node)
        self._lose_many(node, _LOSS_BURST_NODES)
        assert seen, ("a first burst on a just-booted machine produced no "
                      "re-verification: the cooldown read the 0.0 sentinel as "
                      "a burst that never happened")

    def test_the_count_is_bounded(self):
        node = _node()
        self._pokes(node)
        self._lose_many(node, _LOSS_BURST_TRACKED + 10)
        assert len(node._recent_losses) <= _LOSS_BURST_TRACKED

    def test_a_link_we_cut_is_not_evidence_about_us(self):
        """`_note_node_lost` filters to genuine involuntary losses before
        counting: a node re-probing STUN every time it cuts an abuser is a
        lever, not a diagnosis."""
        node = _node()
        seen = self._pokes(node)
        for index in range(_LOSS_BURST_NODES + 2):
            node._peers.clear()
            peer = _link(node, NodeID(bytes([index + 1]) * 20))
            peer.tarpit_until = time.monotonic() + 60.0
            _lose(node, peer)
        assert seen == [] and not node._recent_losses


class TestEveryWayALinkDies:
    async def test_a_receive_loop_that_exits_enrols_the_node(self):
        node = _node()
        peer = _link(node, TARGET)
        await node._reap_peer(peer)
        assert TARGET in _lost(node)

    async def test_a_send_that_fails_enrols_the_node(self):
        node = _node()
        peer = _link(node, TARGET)
        node._drop_failed_peer(peer)
        assert TARGET in _lost(node)

    async def test_a_link_that_answers_no_probe_enrols_the_node(self):
        node = _node()
        peer = _link(node, TARGET)
        _go_silent(peer)
        node._reap_silent_links()
        assert TARGET in _lost(node)

    async def test_two_dead_links_to_one_node_still_enrol_it(self):
        """Judged after both are out of the list: each would otherwise see the
        other still listed and call the node reached."""
        node = _node()
        for uri in ("fake://a:1", "udp://a:2"):
            _go_silent(_link(node, TARGET, uri=uri))
        node._reap_silent_links()
        assert TARGET in _lost(node)

    async def test_a_tarpitted_link_reaped_on_its_timer_enrols_nothing(self):
        node = _node()
        peer = _link(node, TARGET)
        node._tarpit(peer)
        peer.tarpit_until = time.monotonic() - 1.0
        node._reap_expired_tarpits()
        for _ in range(50):
            if peer not in node._peers:
                break
            await asyncio.sleep(0)
        assert peer not in node._peers
        assert not _lost(node)


class TestTheLoop:
    async def test_it_dials_a_lost_node_on_its_own(self):
        node = _node()
        seen = _dials(node)
        _lose(node, _link(node, TARGET))
        node._ensure_links()
        try:
            deadline = time.monotonic() + 5.0
            while not seen and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        finally:
            await node._stop_links()
        assert seen == [TARGET]

    async def test_a_dial_that_raises_does_not_kill_the_loop(self):
        """Recovery dying quietly is worse than a link dying loudly."""
        node = _node()
        calls = []

        async def _boom(node_id, timeout=None):
            calls.append(node_id)
            raise OSError("no route")

        node._ensure_route_to = _boom
        _lose(node, _link(node, TARGET))
        node._ensure_links()
        try:
            deadline = time.monotonic() + 5.0
            while len(calls) < 2 and time.monotonic() < deadline:
                await asyncio.sleep(0.05)
        finally:
            task = node._links_task
            assert task is not None and not task.done()
            await node._stop_links()
        assert len(calls) >= 2


class TestAMembershipTakenBackEndsIt:
    """A revocation tears down every link to the node it names, and that
    teardown runs through the same reaper a dead socket does. Without a guard,
    revoking a node would have put it straight into the book and dialled it
    back a dozen times over the next two minutes."""

    @staticmethod
    def _member(node: MeshNode) -> NodeID:
        """A node whose membership ``node`` itself issued, so that ``node`` is
        the one entitled to take it back."""
        member = CryptoIdentity()
        member_id = NodeID.from_public_key(member.dsa_public_key)
        assert node._cert_store.add(
            node._identity.issue_cert(member_id, member.dsa_public_key))
        return member_id

    @staticmethod
    def _revoke(node: MeshNode, subject: NodeID,
                issuer: CryptoIdentity) -> None:
        """A real signed record, absorbed through the store's own door."""
        record = revocation.build(subject, issuer.dsa_public_key, issuer.sign)
        node._cert_store.revoke(record, node._identity.verify)

    def test_a_revoked_node_is_never_enrolled(self):
        node = _node()
        member = self._member(node)
        self._revoke(node, member, node._identity)
        assert node._cert_store.revocation_for(member) is not None
        _lose(node, _link(node, member))
        assert not _lost(node)

    def test_a_stranger_s_revocation_does_not_stop_the_chase(self):
        """Anyone can sign "I no longer vouch for this node". From a key that
        never vouched for it, that is not a reason to abandon it."""
        node = _node()
        member = self._member(node)
        self._revoke(node, member, CryptoIdentity())
        _lose(node, _link(node, member))
        assert member in _lost(node)

    async def test_a_revocation_ends_a_chase_already_running(self):
        """The link may have died a minute before the revocation arrived."""
        node = _node()
        member = self._member(node)
        _lose(node, _link(node, member))
        assert member in _lost(node)
        self._revoke(node, member, node._identity)
        node._enforce_revocation(member)
        assert member not in _lost(node)

    async def test_forgetting_a_node_stops_chasing_it(self):
        """The operator said forget it. Dialling it back twice a second is not
        forgetting it."""
        node = _node()
        _lose(node, _link(node, TARGET))
        assert TARGET in _lost(node)
        await node.console_forget_node(TARGET.raw.hex())
        assert TARGET not in _lost(node)
        # Nor does it come back by another door, until it comes to us itself.
        dialled = _dials(node)
        await node._dial_near([TARGET])
        assert dialled == [] and not node._link_book.want(TARGET, LOST, 0.0)
        node._link_came_up(TARGET)
        await node._dial_near([TARGET])
        assert dialled == [TARGET]

    async def test_a_dial_under_way_ends_with_the_reason_for_it(self):
        node = _node()

        async def _hangs(node_id, timeout=None):
            await asyncio.Event().wait()

        node._ensure_route_to = _hangs
        owe(node, TARGET, LOST)
        [dial] = node._start_dials()
        await asyncio.sleep(0)
        await node.console_forget_node(TARGET.raw.hex())
        await asyncio.wait([dial], timeout=1.0)
        assert dial.cancelled() and not node._link_dials


class TestAMachineThatSlept:
    """The monotonic clock stops while the machine sleeps. A laptop woken after
    two hours held links that looked a second old, sent traffic down them for a
    minute and a half to nodes that had long forgotten them, and found out only
    when each link timed out again — measured from the wake."""

    @staticmethod
    def _asleep(monkeypatch, node: MeshNode, seconds) -> None:
        node._slept_mark = 1000.0
        monkeypatch.setattr(
            node_module, "_slept_total",
            lambda: None if seconds is None else 1000.0 + seconds)

    async def test_a_long_sleep_ends_every_link_and_dials_the_nodes_again(self, monkeypatch):
        node = _node()
        _link(node, TARGET)
        _link(node, TARGET, uri="udp://a:2")
        _link(node, OTHER, uri="fake://b:1")
        self._asleep(monkeypatch, node, _SLEEP_ENDS_LINKS + 1.0)
        node._check_slept()
        assert node._peers == []
        assert TARGET in _lost(node) and OTHER in _lost(node)

    async def test_a_short_sleep_ends_nothing(self, monkeypatch):
        """Under every far end's horizon the links may well be alive, and
        cutting them would cost a handshake each for nothing."""
        node = _node()
        peer = _link(node, TARGET)
        self._asleep(monkeypatch, node, _SLEEP_ENDS_LINKS - 1.0)
        node._check_slept()
        assert node._peers == [peer]

    async def test_a_sleep_is_acted_on_once(self, monkeypatch):
        node = _node()
        _link(node, TARGET)
        self._asleep(monkeypatch, node, _SLEEP_ENDS_LINKS + 1.0)
        node._check_slept()
        fresh = _link(node, OTHER)
        node._check_slept()
        assert node._peers == [fresh]

    async def test_without_a_boot_clock_nothing_is_ended(self, monkeypatch):
        node = _node()
        peer = _link(node, TARGET)
        self._asleep(monkeypatch, node, None)
        node._check_slept()
        assert node._peers == [peer]
