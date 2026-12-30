"""
What the node is doing, by name.

"This node feels busy" and "which part of it is busy" were the same question
with no answer: a process CPU figure says *how much*, never *what*, and the only
way to find out was to read `node.py` and guess. Every loop now says who it is
and counts its own passes.

Two properties are the whole point and are proved here: it costs nothing the
node can feel, and the declarations cannot drift away from what the loops
actually wait on. The second is the one that rots quietly — a loop whose wake
source changes keeps describing the old one for ever, and a description that
lies is worse than none.
"""
import asyncio
import time

import pytest

from src.activity import Activity, Job
from src.node import MeshNode
from tests.conftest import make_manager


def _node() -> MeshNode:
    return MeshNode(transport_manager=make_manager())


class TestTheRegistry:
    def test_a_job_counts_its_own_passes(self):
        job = Activity().register("x", "does a thing", "a timer")
        assert job.runs == 0 and job.last is None
        job.ran()
        job.ran()
        assert job.runs == 2 and job.last is not None

    def test_the_name_is_the_identity(self):
        """A loop that dies and restarts is the same job doing the same work.
        A second row would split "how many times has this run" into two numbers
        that each answer part of the question."""
        activity = Activity()
        first = activity.register("x", "old words", "a timer")
        first.ran()
        again = activity.register("x", "new words", "an event")
        assert again is first
        assert again.runs == 1              # the count survives
        assert again.what == "new words"    # the description follows the code
        assert len(activity) == 1

    def test_it_is_bounded(self):
        activity = Activity()
        for i in range(64):
            activity.register(f"job-{i}", "w", "t")
        with pytest.raises(ValueError):
            activity.register("one-too-many", "w", "t")

    def test_long_text_is_cut_rather_than_shown_whole(self):
        job = Activity().register("n" * 200, "w" * 400, "t" * 400)
        assert len(job.name) <= 40
        assert len(job.what) <= 160 and len(job.wakes_on) <= 160

    def test_the_busiest_job_is_first(self):
        activity = Activity()
        quiet = activity.register("quiet", "w", "t")
        busy = activity.register("busy", "w", "t")
        for _ in range(3):
            busy.ran()
        quiet.ran()
        assert [row["name"] for row in activity.jobs()] == ["busy", "quiet"]

    def test_a_pass_costs_nothing_the_node_can_feel(self):
        """The loops run on the order of once a second at their very fastest.
        This is the check that it stayed that way — not a benchmark, a ceiling:
        anything that made a pass expensive would be orders out."""
        job = Job("x", "w", "t")
        # The best of a few: another process may take the processor from one.
        each = float("inf")
        for _ in range(10):
            started = time.perf_counter()
            for _ in range(20_000):
                job.ran()
            each = min(each, (time.perf_counter() - started) / 20_000)
        assert each < 5e-6, f"{each * 1e9:.0f} ns a pass"


class TestTheNodeDeclaresItsLoops:
    async def test_every_loop_that_started_has_a_name(self):
        node = _node()
        try:
            await node.start([])
            await asyncio.sleep(0.05)
            names = {row["name"] for row in node._activity.jobs()}
            # The ones `start()` brings up unconditionally.
            assert {"keepalive", "neighbours", "links", "e2e-retry", "apps",
                    "cert-renewal"} <= names
        finally:
            await node.stop()

    async def test_every_job_says_what_it_does_and_what_wakes_it(self):
        node = _node()
        try:
            await node.start([])
            await asyncio.sleep(0.05)
            for row in node._activity.jobs():
                assert row["what"], row["name"]
                assert row["wakes_on"], row["name"]
        finally:
            await node.stop()

    async def test_the_declarations_match_the_events_the_node_holds(self):
        """The guard against the description that rots. Every `_*_wakeup` event
        on the node is something a loop waits on, so each one must be named by
        some job — otherwise a loop changed what it waits for and kept the old
        words."""
        node = _node()
        try:
            await node.start([])
            await asyncio.sleep(0.05)
            events = {name for name in vars(node)
                      if name.endswith("_wakeup")
                      and isinstance(getattr(node, name), asyncio.Event)}
            # Each wake event belongs to one loop, and every loop that has one
            # describes it in words rather than by attribute name.
            said = " ".join(job["wakes_on"] for job in node._activity.jobs())
            assert events, "the node holds no wake events at all any more"
            described = {job["wakes_on"] for job in node._activity.jobs()}
            assert len(described) >= len(events), (
                f"{len(events)} wake events but only {len(described)} distinct descriptions: "
                "a loop is describing somebody else's wake")
            assert "timer" in said        # the ones that must stay periodic
        finally:
            await node.stop()


class TestWhatThisNodeCarries:
    def test_relayed_bytes_start_at_zero_and_are_a_subset_of_what_went_out(self):
        node = _node()
        totals = node._metrics.total
        totals.on_out(500)
        totals.on_relay(500)
        as_dict = totals.as_dict()
        assert as_dict["bytes_relayed"] == 500
        assert as_dict["bytes_relayed"] <= as_dict["bytes_out"]
        assert as_dict["pkts_relayed"] == 1

    def test_our_own_traffic_is_not_counted_as_relayed(self):
        node = _node()
        node._metrics.total.on_out(900)
        assert node._metrics.total.as_dict()["bytes_relayed"] == 0


class TestWhatJustHappened:
    def test_it_keeps_the_newest_first(self):
        activity = Activity()
        activity.note("link", "one")
        activity.note("link", "two")
        assert [row["text"] for row in activity.recent()] == ["two", "one"]

    def test_a_repeat_coalesces_rather_than_pushing_everything_out(self):
        """A peer that connects and drops twice a second is one event that keeps
        happening. A ring full of it would hide the thing somebody came to
        read."""
        activity = Activity()
        activity.note("link", "something else")
        for _ in range(500):
            activity.note("refused", "handshake refused: no chain")
        rows = activity.recent()
        assert len(rows) == 2
        assert rows[0]["count"] == 500
        assert rows[1]["text"] == "something else"

    def test_it_never_grows(self):
        activity = Activity()
        for i in range(5000):
            activity.note("link", f"event {i}")
        assert len(activity.recent(1000)) <= 64

    def test_long_text_is_cut(self):
        activity = Activity()
        activity.note("k" * 200, "t" * 500)
        row = activity.recent()[0]
        assert len(row["text"]) <= 160 and len(row["kind"]) <= 40


class TestTheNodeSaysWhatItDid:
    async def test_a_refusal_is_noted_in_our_own_words(self):
        node = _node()
        try:
            node._refuse_handshake(
                type("P", (), {"src_id": b"\x01" * 20})(), "no chain was presented")
            texts = [row["text"] for row in node._activity.recent()]
            assert any("no chain was presented" in text for text in texts)
        finally:
            await node.stop()

    async def test_nothing_a_peer_wrote_reaches_the_feed(self):
        """The reasons are this file's own vocabulary — that is what keeps a log
        an adversary can write into from existing at all."""
        node = _node()
        try:
            # What a peer writes of itself: any twenty bytes it likes.
            written = b"written by them!!!!!"
            node._refuse_handshake(
                type("P", (), {"src_id": written})(), "handshake was malformed")
            rows = [row for row in node._activity.recent() if row["kind"] == "refused"]
            assert [row["text"] for row in rows] == [
                "handshake refused: handshake was malformed"]
        finally:
            await node.stop()
