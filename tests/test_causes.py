"""
A failure is answered with what it means and what to do, whichever door it
came through.

``OSError`` alone on a page, or nothing at all because the text of a timeout is
empty, are the two answers these tests exist to refuse — and the exception's own
text is the third: it names a path or an address of this machine to whoever
asked. That goes to the node's log instead.
"""
import asyncio
import concurrent.futures
import errno
import json
import os
import socket
import ssl

import pytest

from src import control, faults
from src.app_package import AppPackageError
from src.control import causes
from src.control.errors import CODES, ControlError
from src.control.plane import operation
from tests.test_webconsole import _login, _make_console, _request


@pytest.fixture
def noted(monkeypatch):
    seen = []
    monkeypatch.setattr(faults, "note", lambda where, exc: seen.append((where, exc)))
    return seen


def _os_error(number):
    return OSError(number, os.strerror(number), "/a/private/path")


RAISED = [
    (_os_error(errno.EADDRINUSE), "port_taken"),
    (_os_error(errno.EADDRNOTAVAIL), "address_not_here"),
    (_os_error(errno.EACCES), "not_permitted"),
    (_os_error(errno.ENOSPC), "disk_full"),
    (_os_error(errno.EDQUOT), "disk_full"),
    (_os_error(errno.EROFS), "disk_read_only"),
    (_os_error(errno.EIO), "disk_error"),
    (_os_error(errno.EMFILE), "too_many_files"),
    (_os_error(errno.ENOMEM), "no_memory"),
    (_os_error(errno.EBUSY), "busy"),
    (_os_error(errno.ENOENT), "missing"),
    (_os_error(errno.ECONNREFUSED), "nobody_answers"),
    (_os_error(errno.ENETUNREACH), "no_route"),
    (_os_error(errno.ECONNRESET), "cut"),
    (_os_error(errno.ETIMEDOUT), "too_slow"),
    (socket.gaierror(-2, "Name or service not known"), "name_unknown"),
    (ssl.SSLError(1, "wrong version number"), "insecure"),
    (TimeoutError(), "too_slow"),
    (asyncio.TimeoutError(), "too_slow"),
    (concurrent.futures.TimeoutError(), "too_slow"),
    (EOFError(), "cut"),
    (MemoryError(), "no_memory"),
    (KeyError("secret-name"), "unexpected"),
    (RuntimeError(""), "unexpected"),
]
_IDS = [f"{type(exc).__name__}-{cause}" for exc, cause in RAISED]


class TestTheTranslation:
    @pytest.mark.parametrize("exc, cause", RAISED, ids=_IDS)
    def test_every_failure_has_a_cause_and_a_gesture(self, noted, exc, cause):
        answer = causes.refusal(exc, "saving")
        assert answer.detail == {"cause": cause}
        assert answer.message == causes.SENTENCES[cause]
        assert " — " in answer.message                 # what it is, what to do
        assert answer.code == ("unavailable" if cause == "too_slow" else "failed")
        assert noted == [("saving", exc)]

    @pytest.mark.parametrize("exc, cause", RAISED, ids=_IDS)
    def test_nothing_of_the_exception_travels(self, noted, exc, cause):
        for said in (causes.refusal(exc, "x").message, causes.phrase(exc, "x")):
            assert said and type(exc).__name__ not in said
            assert "/a/private" not in said and "secret-name" not in said

    def test_the_cause_under_a_wrapper_is_found(self):
        try:
            try:
                raise _os_error(errno.ENOSPC)
            except OSError as exc:
                raise RuntimeError("could not store it") from exc
        except RuntimeError as outer:
            assert causes.cause_of(outer) == "disk_full"

    def test_a_chain_that_loops_ends(self):
        one, two = RuntimeError("a"), RuntimeError("b")
        one.__cause__, two.__cause__ = two, one
        assert causes.cause_of(one) == "unexpected"

    def test_the_projects_own_sentence_is_kept(self, noted):
        assert causes.phrase(AppPackageError("that name is taken"), "x") \
            == "that name is taken"
        assert causes.phrase(ValueError("a port is 1 to 65535"), "x") \
            == "a port is 1 to 65535"
        assert noted == []

    def test_the_interpreters_words_are_not_ours(self):
        try:
            json.loads("not json")
        except ValueError as exc:
            assert causes.verdict(exc) == causes.SENTENCES["unreadable"]

    @pytest.mark.parametrize("code", sorted(CODES))
    def test_a_refusal_is_never_silent(self, code):
        assert ControlError(code, "").message


class _Broken:
    NAME = "sample"
    OPERATIONS = (operation("disk", "Fails as a full disk does"),
                  operation("bug", "Fails as a bug does"))

    def op_disk(self):
        raise _os_error(errno.ENOSPC)

    def op_bug(self):
        raise KeyError("secret-name")


class TestTheControlPlane:
    def _channel(self):
        plane = control.ControlPlane()
        plane.register(_Broken())
        return control.LocalChannel(plane)

    def test_a_modules_failure_is_explained_and_noted(self, noted):
        reply = self._channel().call("sample.disk", {})
        assert (reply.code, reply.detail) == ("failed", {"cause": "disk_full"})
        assert "disk is full" in reply.error
        assert self._channel().call("sample.bug", {}).detail == {"cause": "unexpected"}
        assert [type(exc) for _where, exc in noted] == [OSError, KeyError]

    async def test_a_node_too_slow_to_answer_says_it_may_go_on(self):
        context = control.Context(node=None, loop=asyncio.get_running_loop())
        with pytest.raises(ControlError) as refused:
            await asyncio.to_thread(context.ask, asyncio.sleep(5), 0.05)
        assert refused.value.code == "unavailable"
        assert "may still be going on" in refused.value.message


class TestTheConsole:
    async def _ask(self, console, *args, **kwargs):
        return await asyncio.to_thread(_request, console, *args, **kwargs)

    async def test_a_500_says_why_and_is_written_down(self, noted, monkeypatch):
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            monkeypatch.setattr(node, "console_snapshot", _raise_full)
            status, _, _, body = await self._ask(console, "GET", "/api/state", token)
            assert status == 500
            assert body["cause"] == "disk_full" and "disk is full" in body["error"]
            # And where nothing under the route foresaw it, the floor does.
            monkeypatch.setattr(console, "local_channel", _raise_full)
            status, _, _, body = await self._ask(console, "GET", "/api/state", token)
            assert status == 500 and body["cause"] == "disk_full"
            assert [where for where, _exc in noted] \
                == ["control operation node.state", "console api/state"]
        finally:
            console.stop(); await node.stop()

    async def test_what_the_caller_typed_is_not_in_the_log_line(self, noted,
                                                                monkeypatch):
        node, console = await _make_console()
        try:
            _status, token = await _login(console)
            monkeypatch.setattr(console._node, "fetch_app", _raise_full)
            status, _, _, body = await self._ask(
                console, "POST", "/api/app/fetch", token, {"app_id": "ab" * 20})
            assert status == 500 and body["cause"] == "disk_full"
            assert noted and all("ab" * 20 not in where for where, _exc in noted)
        finally:
            console.stop(); await node.stop()


def _raise_full(*_args, **_kwargs):
    raise _os_error(errno.ENOSPC)
