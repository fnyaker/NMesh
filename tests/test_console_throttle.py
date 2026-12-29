"""
Guessing the console password: who waits, and who never does.

The counter used to be one for everybody, so five wrong passwords from any
machine refused the owner the right one for a minute, as often as somebody
cared to repeat it. The policy is tested on its own clock; the console's two
doors (`/api/login`, `/api/password`) on a real server.
"""
import asyncio
import http.client
import sys
import threading
import time

import pytest

from src import console_throttle as ct
from src.apps.fleet_console import REPLAY_HEADER
from tests.test_webconsole import PW, _login, _make_console, _request


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _throttle():
    clock = Clock()
    return ct.LoginThrottle(clock), clock


def _fail(throttle, source, times=1):
    for _ in range(times):
        throttle.begin(source, wait=0)
        throttle.end(source, False)


def _wait_of(throttle, source):
    """Seconds ``source`` is told to wait, or 0 when it may try now."""
    try:
        throttle.begin(source, wait=0)
    except ct.Refused as exc:
        assert exc.error == "locked"
        return exc.retry_after
    throttle.end(source, True)
    return 0


class TestWhoWaits:
    def test_an_address_pays_and_no_other_does(self):
        throttle, _clock = _throttle()
        _fail(throttle, "192.0.2.1", ct.FREE_FAILURES)
        assert _wait_of(throttle, "192.0.2.1") == ct.FIRST_DELAY
        assert _wait_of(throttle, "192.0.2.2") == 0

    def test_the_wait_doubles_up_to_a_ceiling(self):
        throttle, clock = _throttle()
        _fail(throttle, "a", ct.FREE_FAILURES)
        waits = []
        for _ in range(9):
            wait = _wait_of(throttle, "a")
            waits.append(wait)
            clock.now += wait
            _fail(throttle, "a")
        assert waits[:4] == [15, 30, 60, 120]
        assert waits[-1] == ct.MAX_DELAY

    def test_the_right_password_after_the_wait_wipes_the_count(self):
        throttle, clock = _throttle()
        _fail(throttle, "a", ct.FREE_FAILURES)
        clock.now += ct.FIRST_DELAY
        assert _wait_of(throttle, "a") == 0          # one attempt, and it is right
        _fail(throttle, "a", ct.FREE_FAILURES - 1)
        assert _wait_of(throttle, "a") == 0

    def test_old_failures_are_forgotten(self):
        throttle, clock = _throttle()
        _fail(throttle, "a", ct.FREE_FAILURES - 1)
        clock.now += ct.FORGET_AFTER
        _fail(throttle, "a")
        assert _wait_of(throttle, "a") == 0


class TestTheBrake:
    def _braked(self):
        throttle, clock = _throttle()
        for index in range(ct.BRAKE_FAILURES):
            _fail(throttle, f"198.51.100.{index}")
        return throttle, clock

    def test_a_new_address_may_get_one_wrong_and_no_more(self):
        throttle, _clock = self._braked()
        _fail(throttle, "fresh", ct.BRAKED_FAILURES)
        assert _wait_of(throttle, "fresh") > 0

    def test_it_never_refuses_an_address_that_has_not_failed(self):
        """The owner, from an address of their own, while the whole network
        guesses."""
        throttle, _clock = self._braked()
        assert _wait_of(throttle, "owner") == 0

    def test_it_lets_go(self):
        throttle, clock = self._braked()
        clock.now += ct.BRAKE_WINDOW
        _fail(throttle, "fresh", ct.FREE_FAILURES - 1)
        assert _wait_of(throttle, "fresh") == 0


class TestBounds:
    def test_the_table_does_not_grow_past_its_ceiling(self, monkeypatch):
        monkeypatch.setattr(ct, "MAX_SOURCES", 16)
        throttle, clock = _throttle()
        for index in range(100):
            clock.now += 1
            _fail(throttle, f"s{index}")
        assert len(throttle._sources) == 16
        assert "s99" in throttle._sources and "s0" not in throttle._sources

    def test_an_attempt_in_flight_is_not_evicted(self, monkeypatch):
        monkeypatch.setattr(ct, "MAX_SOURCES", 2)
        throttle, _clock = _throttle()
        throttle.begin("running", wait=0)
        for index in range(5):
            _fail(throttle, f"s{index}")
        throttle.end("running", False)
        assert throttle._inflight == 0

    def test_out_of_room_is_not_a_lockout(self):
        throttle, _clock = _throttle()
        for index in range(ct.MAX_INFLIGHT):
            throttle.begin(f"s{index}", wait=0)
        with pytest.raises(ct.Busy) as raised:
            throttle.begin("owner", wait=0)
        assert raised.value.error == "busy" and raised.value.retry_after >= 1
        throttle.end("s0", True)
        throttle.begin("owner", wait=0)

    def test_one_address_does_not_hold_every_place(self):
        throttle, _clock = _throttle()
        for _ in range(ct.MAX_PER_SOURCE):
            throttle.begin("a", wait=0)
        with pytest.raises(ct.Busy):
            throttle.begin("a", wait=0)
        throttle.begin("owner", wait=0)

    def test_the_last_place_is_not_for_somebody_who_just_failed(self):
        throttle, _clock = _throttle()
        for name in ("a", "b", "c", "d"):
            _fail(throttle, name)
        for name in ("a", "b", "c"):
            throttle.begin(name, wait=0)
        with pytest.raises(ct.Busy):
            throttle.begin("d", wait=0)
        throttle.begin("owner", wait=0)

    def test_a_place_that_frees_goes_to_whoever_waits(self):
        throttle, _clock = _throttle()
        for index in range(ct.MAX_INFLIGHT):
            throttle.begin(f"s{index}", wait=0)
        threading.Timer(0.05, throttle.end, ("s0", True)).start()
        started = time.monotonic()
        throttle.begin("owner", wait=5.0)
        assert time.monotonic() - started < 4.0

    def test_parallel_guesses_cannot_outrun_the_count(self):
        """The race the first version of this had: every attempt passing the
        check before any of them had failed."""
        throttle, _clock = _throttle()
        tried = []

        def guess():
            try:
                throttle.begin("a", wait=5.0)
            except ct.Refused:
                return
            tried.append(1)
            time.sleep(0.005)
            throttle.end("a", False)

        threads = [threading.Thread(target=guess) for _ in range(40)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(tried) == ct.FREE_FAILURES


class TestWhatAnAddressIs:
    @pytest.mark.parametrize("one,other", [
        ("2001:db8::1", "2001:db8::ffff"),
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("fe80::1%eth0", "fe80::1%eth1"),
    ])
    def test_the_same_client(self, one, other):
        assert ct.source_of(one) == ct.source_of(other)

    @pytest.mark.parametrize("one,other", [
        ("2001:db8::1", "2001:db8:0:1::1"), ("192.0.2.7", "192.0.2.8"),
        ("", "127.0.0.1"), ("x" * 63, "x" * 64)])
    def test_two_clients(self, one, other):
        assert ct.source_of(one) != ct.source_of(other)

    def test_nothing_makes_it_raise_or_grow(self):
        for bad in (None, 3, "\x00", "z" * 9999, "::1%" + "e" * 9999):
            assert len(ct.source_of(bad, replayed=True)) < 90


class TestTheConsole:
    """Both doors, on a real server."""

    async def test_a_locked_address_is_told_for_how_long(self):
        node, console = await _make_console()
        try:
            for _ in range(ct.FREE_FAILURES):
                await _login(console, "wrong")
            status, headers, _, body = await asyncio.to_thread(
                _request, console, "POST", "/api/login", None, {"password": PW})
            assert status == 429
            assert body == {"ok": False, "error": "locked",
                            "retry_after": body["retry_after"]}
            assert isinstance(body["retry_after"], int)
            assert 1 <= body["retry_after"] <= ct.FIRST_DELAY
            assert headers["retry-after"] == str(body["retry_after"])
        finally:
            console.stop(); await node.stop()

    @pytest.mark.skipif(sys.platform != "linux",
                        reason="only Linux answers on all of 127.0.0.0/8")
    async def test_the_owner_gets_in_from_elsewhere(self):
        """Somebody at the loopback's second address keeps guessing; whoever is
        at its first is not made to wait for it."""
        node, console = await _make_console()

        def guess():
            conn = http.client.HTTPConnection("127.0.0.1", console.port, timeout=8,
                                              source_address=("127.0.0.2", 0))
            conn.request("POST", "/api/login", b'{"password": "wrong"}')
            status = conn.getresponse().status
            conn.close()
            return status

        try:
            answers = [await asyncio.to_thread(guess)
                       for _ in range(ct.FREE_FAILURES + 1)]
            assert answers == [401] * ct.FREE_FAILURES + [429]
            status, token = await _login(console)
            assert status == 200 and token
        finally:
            console.stop(); await node.stop()

    async def test_a_guess_through_the_relay_does_not_lock_this_machine(self):
        node, console = await _make_console()
        try:
            for _ in range(ct.FREE_FAILURES + 1):
                status, _, _, _ = await asyncio.to_thread(
                    _request, console, "POST", "/api/login", None,
                    {"password": "wrong"}, headers={REPLAY_HEADER: "1"})
            assert status == 429
            assert (await _login(console))[0] == 200
        finally:
            console.stop(); await node.stop()

    @pytest.mark.parametrize("path", ["/api/login", "/api/password"])
    async def test_no_room_says_so_at_both_doors(self, path, monkeypatch):
        monkeypatch.setattr(ct.LoginThrottle.begin, "__defaults__", (0.0,))
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for index in range(ct.MAX_INFLIGHT):
                console._throttle.begin(f"s{index}")
            status, _, _, body = await asyncio.to_thread(
                _request, console, "POST", path, token,
                {"password": PW, "current": PW, "new": "a-new-password-1"})
            assert status == 503 and body["error"] == "busy"
            assert body["retry_after"] >= 1
            assert console._check_password(PW)
        finally:
            console.stop(); await node.stop()

    async def test_every_way_out_gives_its_place_back(self):
        node, console = await _make_console()
        try:
            _, token = await _login(console)
            for body in ({"current": "no", "new": "a-new-password-1"},
                         {"current": PW, "new": "short"}, {"current": 3}, {}):
                await asyncio.to_thread(_request, console, "POST",
                                        "/api/password", token, body)
            await asyncio.to_thread(_request, console, "POST", "/api/login",
                                    None, None, b"not json")
            await asyncio.to_thread(_request, console, "POST", "/api/login",
                                    None, {"password": ["x"]})
            assert console._throttle._inflight == 0
        finally:
            console.stop(); await node.stop()
