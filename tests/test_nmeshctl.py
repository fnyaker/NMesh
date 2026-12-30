"""
nmeshctl: the console from a terminal.

Against a real console where the property is about the wire — the pinned
certificate, the lasting session, the operations read from the catalogue — and
against a stand-in where it is about what the tool decides on its own: an
approval that may only narrow, a job waited out, a node named by its label.
"""
import asyncio
import base64
import importlib.util
import io
import sys
import json
import os
import stat
import subprocess
import tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from src.node import MeshNode
from src.webconsole import WebConsole
from tests.conftest import make_manager
from tests.test_webconsole import PW

_SPEC = importlib.util.spec_from_file_location(
    "nmeshctl", Path(__file__).resolve().parent.parent / "scripts" / "nmeshctl.py")
ctl = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ctl)


def run(*argv):
    """``(exit code, stdout, stderr)`` of one invocation."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ctl.main(list(argv))
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("NMESH_CTL_CONFIG", str(tmp_path / "ctl" / "ctl.json"))
    monkeypatch.setenv("NMESH_PASSWORD", PW)
    monkeypatch.delenv("NMESH_CONSOLE_URL", raising=False)
    return tmp_path


async def _console(state):
    node = MeshNode(transport_manager=make_manager())
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=True,
                         password=PW, state_dir=state)
    console.start(loop=asyncio.get_running_loop())
    return node, console


class TestAgainstARealConsole:
    async def test_sign_in_drive_and_sign_out(self, home, monkeypatch):
        with tempfile.TemporaryDirectory() as state:
            monkeypatch.setenv("NMESH_DATA", state)    # the cert is readable here
            node, console = await _console(state)
            url = f"https://127.0.0.1:{console.port}"
            try:
                code, out, err = await asyncio.to_thread(
                    run, "login", "--url", url, "--for", "1h")
                assert code == 0, err
                config = json.loads(Path(ctl.config_path()).read_text())
                assert config["fingerprint"] == console.cert_fingerprint
                assert stat.S_IMODE(os.stat(ctl.config_path()).st_mode) == 0o600

                code, out, err = await asyncio.to_thread(run, "node", "state",
                                                         "--json")
                assert code == 0, err
                assert json.loads(out)["id"] == node.id.raw.hex()

                code, out, _ = await asyncio.to_thread(run, "ops", "node")
                assert code == 0 and "node state" in out

                code, out, _ = await asyncio.to_thread(run, "status")
                assert code == 0 and "until" in out

                token = config["token"]
                code, _, _ = await asyncio.to_thread(run, "logout")
                assert code == 0
                assert not console._valid_token(token)
                code, _, err = await asyncio.to_thread(run, "node", "state")
                assert code == ctl.EXIT_SIGNED_OUT
            finally:
                console.stop()
                await node.stop()

    async def test_a_certificate_that_changed_is_never_spoken_to(self, home,
                                                                 monkeypatch):
        with tempfile.TemporaryDirectory() as state:
            monkeypatch.setenv("NMESH_DATA", state)
            node, console = await _console(state)
            url = f"https://127.0.0.1:{console.port}"
            try:
                assert (await asyncio.to_thread(run, "login", "--url", url))[0] == 0
                config = json.loads(Path(ctl.config_path()).read_text())
                config["fingerprint"] = "00" * 32
                ctl.save_config(config)
                code, _, err = await asyncio.to_thread(run, "node", "state")
                assert code == ctl.EXIT_FAILED
                assert "not the one pinned" in err
            finally:
                console.stop()
                await node.stop()

    async def test_an_unverifiable_certificate_is_asked_about(self, home,
                                                              monkeypatch):
        with tempfile.TemporaryDirectory() as state:
            monkeypatch.delenv("NMESH_DATA", raising=False)
            monkeypatch.setattr(ctl, "STATE_DIRS", ())
            monkeypatch.setattr("builtins.input", lambda _prompt: "n")
            node, console = await _console(state)
            try:
                code, _, err = await asyncio.to_thread(
                    run, "login", "--url", f"https://127.0.0.1:{console.port}")
                assert code == ctl.EXIT_FAILED and "not signed in" in err
                assert not Path(ctl.config_path()).exists()
                code, _, _ = await asyncio.to_thread(
                    run, "login", "--url", f"https://127.0.0.1:{console.port}",
                    "--fingerprint", console.cert_fingerprint)
                assert code == 0
            finally:
                console.stop()
                await node.stop()

    async def test_the_wrong_password_signs_nobody_in(self, home, monkeypatch):
        with tempfile.TemporaryDirectory() as state:
            monkeypatch.setenv("NMESH_DATA", state)
            monkeypatch.setenv("NMESH_PASSWORD", "not-the-password")
            node, console = await _console(state)
            try:
                code, _, err = await asyncio.to_thread(
                    run, "login", "--url", f"https://127.0.0.1:{console.port}")
                assert code == ctl.EXIT_FAILED and "invalid password" in err
            finally:
                console.stop()
                await node.stop()


class TestArguments:
    ROW = {"name": "save", "params": [
        {"name": "settings", "kind": "document"},
        {"name": "seconds", "kind": "count"},
        {"name": "events", "kind": "flag"},
        {"name": "node", "kind": "node"}]}

    def test_every_spelling_lands_on_the_declared_name(self):
        params = ctl.bind_arguments(self.ROW, [
            "--settings", '{"pseudo": "box"}', "--seconds=30", "--events",
            "node=" + "ab" * 20])
        assert params == {"settings": {"pseudo": "box"}, "seconds": 30,
                          "events": True, "node": "ab" * 20}

    def test_a_name_the_operation_does_not_take_is_refused_here(self):
        with pytest.raises(ctl.CtlError) as refused:
            ctl.bind_arguments(self.ROW, ["--setings", "{}"])
        assert refused.value.code == ctl.EXIT_USAGE

    def test_a_value_of_the_wrong_kind_is_refused_here(self):
        for words in (["--seconds", "ten"], ["--settings", "{nope"],
                      ["--events=maybe"]):
            with pytest.raises(ctl.CtlError):
                ctl.bind_arguments(self.ROW, words)

    def test_durations(self):
        assert ctl.parse_duration("8h") == 8 * 3600
        assert ctl.parse_duration("30m") == 1800
        assert ctl.parse_duration("1d") == 86400
        assert ctl.parse_duration("90") == 90
        with pytest.raises(ctl.CtlError):
            ctl.parse_duration("forever")

    def test_plain_http_only_on_this_machine(self):
        ctl.Console("http://127.0.0.1:8787")
        with pytest.raises(ctl.CtlError):
            ctl.Console("http://192.168.1.5:8787")

    def test_json_anywhere_and_node_only_before_the_command(self, monkeypatch):
        seen = {}

        def operation(args, console):
            seen.update(words=args.words, json=args.json, node=args.node)
            return 0

        monkeypatch.setattr(ctl, "cmd_operation", operation)
        monkeypatch.setattr(ctl, "signed_in", lambda: object())
        assert run("node", "ping", "--node", "ab" * 20, "--json")[0] == 0
        # After the command, --node is the operation's own argument.
        assert seen == {"words": ["node", "ping", "--node", "ab" * 20],
                        "json": True, "node": None}


class _Fake:
    """A console that answers from a dict and remembers what it was sent."""

    def __init__(self, state=None, frames=None):
        self.state = state or {}
        self.frames = list(frames or [])
        self.posts = []
        self.node = None
        self.then = None

    def request(self, method, path, body=None, **_kw):
        if path == "/api/fleet/state":
            return 200, self.state
        if path == "/api/remote/targets":
            return 200, {"available": True, "targets": self.state.get("targets", [])}
        self.posts.append((path, body))
        return 200, {"ok": True}

    def frame(self, op, params=None, **_kw):
        self.posts.append((op, params))
        return self.frames.pop(0)


CAPS = [{"name": n, "description": n} for n in
        ("status", "manage", "apps", "full", "shell")]


def _fleet(console, *words):
    args = ctl.build_parser().parse_args(["fleet", *words])
    args.caps = list(args.caps or []) + ctl._caps([args.caps_opt])
    return ctl.cmd_fleet(args, console)


class TestFleetRights:
    def _asking(self):
        return {"capabilities": CAPS, "operators": [], "managed": [],
                "pending_in": [{"id": "ab" * 20, "label": "laptop",
                                "caps": ["status", "manage"], "have": []}]}

    def test_an_approval_can_only_narrow(self, capsys):
        console = _Fake(self._asking())
        with pytest.raises(ctl.CtlError) as refused:
            _fleet(console, "approve", "laptop", "--caps", "status,shell")
        assert "only narrow" in str(refused.value)
        assert console.posts == []
        assert _fleet(console, "approve", "laptop", "status") == 0
        assert console.posts == [("/api/fleet/approve",
                                  {"node": "ab" * 20, "caps": ["status"]})]

    def test_approving_with_no_list_grants_what_was_asked(self):
        console = _Fake(self._asking())
        _fleet(console, "approve", "abab")
        assert console.posts[0][1]["caps"] == ["status", "manage"]

    @pytest.mark.parametrize("words", [("--caps", ""), ("--caps", ","), (",",)])
    def test_an_empty_list_is_not_no_list(self, words):
        console = _Fake(self._asking())
        with pytest.raises(ctl.CtlError):
            _fleet(console, "approve", "laptop", *words)
        assert console.posts == []

    def test_no_list_is_never_sent_as_an_empty_one(self):
        """An empty list is a refusal on the node; "what was asked" is None."""
        asking = self._asking()
        asking["pending_in"][0]["caps"] = []
        console = _Fake(asking)
        _fleet(console, "approve", "laptop")
        assert console.posts[0][1]["caps"] is None

    def test_an_unknown_capability_is_refused_not_dropped(self):
        console = _Fake(self._asking())
        with pytest.raises(ctl.CtlError) as refused:
            _fleet(console, "approve", "laptop", "statsu")
        assert "unknown capability" in str(refused.value)

    def test_grant_sets_adds_and_removes(self):
        state = {"capabilities": CAPS, "pending_in": [], "managed": [],
                 "operators": [{"id": "cd" * 20, "label": "ops",
                                "caps": ["status", "manage"]}]}
        console = _Fake(state)
        _fleet(console, "grant", "ops", "full")
        _fleet(console, "grant", "ops", "apps", "--add")
        _fleet(console, "grant", "ops", "manage", "--remove")
        assert [body["caps"] for _, body in console.posts] == [
            ["full"], ["status", "manage", "apps"], ["status"]]

    def test_grant_never_creates_an_operator_nobody_asked_for(self):
        console = _Fake({"capabilities": CAPS, "pending_in": [], "managed": [],
                         "operators": []})
        with pytest.raises(ctl.CtlError):
            _fleet(console, "grant", "ef" * 20, "full")
        assert console.posts == []


class TestJobsAreWaitedOut:
    def test_a_long_operation_becomes_a_job_and_its_answer_comes_back(
            self, monkeypatch):
        monkeypatch.setattr(ctl, "JOB_POLL", 0)
        console = _Fake(frames=[
            {"ok": False, "code": "refused", "error": "start it as a job",
             "detail": {"background": True, "job": "releases.install"}},
            {"ok": True, "result": {"job": "j1"}},
            {"ok": True, "result": {"state": "running"}},
            {"ok": True, "result": {"state": "done", "result": {"installed": 1}}},
        ])
        out = ctl.run_operation(console, "releases.install", {"x": 1}, None,
                                quiet=True)
        assert out == {"installed": 1}
        assert console.posts[1] == ("jobs.start", {"op": "releases.install",
                                                   "params": {"x": 1}})

    def test_a_job_that_failed_reads_like_a_refusal(self, monkeypatch):
        monkeypatch.setattr(ctl, "JOB_POLL", 0)
        console = _Fake(frames=[
            {"ok": False, "detail": {"background": True}},
            {"ok": True, "result": {"job": "j1"}},
            {"ok": True, "result": {"state": "failed", "code": "conflict",
                                    "error": "nothing to install"}},
        ])
        with pytest.raises(ctl.CtlError) as failed:
            ctl.run_operation(console, "releases.install", {}, None, quiet=True)
        assert "conflict: nothing to install" in str(failed.value)


def _run(console, monkeypatch, *argv, stdin="", tty="y"):
    """One command line against a stand-in console."""
    monkeypatch.setattr(ctl, "signed_in", lambda: console)
    monkeypatch.setattr(ctl, "JOB_POLL", 0)
    monkeypatch.setattr(ctl.sys, "stdin", io.StringIO(stdin))
    monkeypatch.setattr("builtins.input", lambda _question: tty)
    return run(*argv)


def _ok(result=None):
    return {"ok": True, "result": result if result is not None else {}}


MADE = {"id": "ab" * 16, "form": "short", "text": "0123-4567", "lan": False,
        "expires_at": 2_000_000_000, "network": "Home", "mark": "ABCD1234",
        "hosts": [{"checked": True}], "file": "nmesh2:abc;\n", "qr_svg": "<svg/>"}
IN = {"running": False, "ok": True, "network": "Home", "mark": "ABCD1234",
      "tried": [], "why": ""}
STATE = {"adopted": True, "name": "Home", "mark": "ABCD1234", "is_root": True,
         "may_invite": True, "banned": False, "legacy_allowed": False,
         "offers": [], "unrecognised": [{"key": "ee" * 32, "address": "", "at": 1}],
         "members": [{"key": "ab" * 32, "node": "ab" * 20, "name": "laptop",
                      "role": "member", "expires_at": 1, "self": False}],
         "bans": [{"key": "cd" * 32, "node": "cd" * 20, "name": "", "role": "banned",
                   "expires_at": None, "self": False}]}


class TestInviting:
    def test_a_code_alone_on_stdout(self, monkeypatch):
        console = _Fake(frames=[_ok(dict(MADE))])
        code, out, err = _run(console, monkeypatch, "invite", "--hours", "0.5",
                              "--label", "Ana")
        assert (code, out) == (0, "0123-4567\n")
        assert "Home" in err and "warning" not in err
        assert console.posts == [("invite.create", {
            "form": "short", "seconds": 1800, "lan": False, "label": "Ana"})]

    def test_an_address_given_by_hand_goes_with_it(self, monkeypatch):
        made = dict(MADE, form="long", hosts=[{"checked": False}])
        console = _Fake(frames=[_ok(made)])
        code, _out, err = _run(console, monkeypatch, "invite", "--long", "--address",
                               "203.0.113.5:9000", "--address", "198.51.100.7")
        assert code == 0 and "warning" in err
        assert console.posts[0][1]["addresses"] == "203.0.113.5:9000 198.51.100.7"

    def test_a_long_one_goes_to_a_private_file(self, monkeypatch, tmp_path):
        path = tmp_path / "ana.nmesh"
        made = dict(MADE, form="long", hosts=[{"checked": False}])
        console = _Fake(frames=[_ok(made)])
        code, out, err = _run(console, monkeypatch, "invite", "--file", str(path))
        assert code == 0 and "nmesh2" not in out + err
        assert "warning" in err                 # nobody could check the address
        assert path.read_text() == MADE["file"]
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert console.posts[0][1]["form"] == "long"
        # Never over a file that is there, and no invitation left live for it.
        console = _Fake(frames=[_ok(dict(MADE)), _ok()])
        code, _out, err = _run(console, monkeypatch, "invite", "--file", str(path))
        assert code == 1 and "withdrawn" in err
        assert console.posts[1] == ("invite.withdraw", {"id": MADE["id"]})

    def test_why_it_could_not_is_a_sentence_with_what_to_do(self, monkeypatch):
        console = _Fake(frames=[{"ok": False, "code": "conflict", "error": "x",
                                 "detail": {"why": "no_network"}}])
        code, _out, err = _run(console, monkeypatch, "invite")
        assert code == 1 and "network create" in err

    def test_the_operations_keep_their_own_spelling(self):
        for words, short in (
                (["invite"], True), (["invite", "--long"], True),
                (["invite", "create", "--form", "long"], False),
                (["join", "0123"], True), (["join", "status"], False),
                (["network"], True), (["network", "create", "x"], True),
                (["network", "probe"], False),
                (["network", "mlo", "--always"], False),
                (["members"], True), (["members", "ban", "laptop"], True),
                (["members", "ban", "--node", "ab" * 32], False),
                (["members", "status"], False), (["node", "state"], False)):
            assert ctl.is_shortcut(words) is short, words


class TestJoining:
    def _joined(self, *frames):
        return _Fake(frames=[_ok({"ok": True, "running": True}), *frames])

    def test_it_waits_and_says_how_it_went(self, monkeypatch):
        tried = [{"uri": "tcp://192.0.2.1:9000", "why": "no_answer", "detail": ""}]
        console = self._joined(_ok(dict(IN, running=True, ok=False)),
                               _ok(dict(IN, running=True, ok=False, tried=tried)),
                               _ok(dict(IN, tried=tried)))
        code, out, err = _run(console, monkeypatch, "join", "0123", "4567")
        assert code == 0 and "Home" in out and "ABCD1234" in out
        assert err.count("tcp://192.0.2.1:9000  no answer") == 1
        assert console.posts[0] == ("join.start", {"text": "0123 4567",
                                                   "confirmed": False})

    def test_a_failure_is_a_failure(self, monkeypatch):
        console = self._joined(_ok(dict(IN, ok=False, why="used", detail="gone")))
        code, out, err = _run(console, monkeypatch, "join", "0123")
        assert code == 1 and out == ""
        assert "ask for a new one" in err and "gone" in err
        console = self._joined(_ok(dict(IN, ok=False, why="used")))
        assert _run(console, monkeypatch, "join", "0123", "--json")[0] == 1

    @pytest.mark.parametrize("answer,code", [("y", 0), ("", 1), ("n", 1)])
    def test_a_corrected_code_is_shown_before_it_is_used(self, monkeypatch, answer,
                                                         code):
        console = _Fake(frames=[
            _ok({"ok": False, "why": "confirm", "text": "0123-4567"}),
            _ok({"ok": True, "running": True}), _ok(IN)])
        assert _run(console, monkeypatch, "join", "0l23", tty=answer)[0] == code
        assert len(console.posts) == (3 if code == 0 else 1)
        if code == 0:
            assert console.posts[1][1] == {"text": "0l23", "confirmed": True}

    def test_nobody_there_to_ask_is_not_a_yes(self, monkeypatch):
        console = _Fake(frames=[_ok({"ok": False, "why": "confirm", "text": "x"})])
        code, _out, err = _run(console, monkeypatch, "join", "-", stdin="0l23")
        assert code == 1 and "--yes" in err and len(console.posts) == 1

    def test_from_a_file_or_from_standard_input(self, monkeypatch, tmp_path):
        path = tmp_path / "a.nmesh"
        path.write_text("Hello\n\nnmesh2:abc;\n")
        for words, stdin, text in (
                ([str(path)], "", path.read_text()),
                (["-"], "x" * 40_000 + "NMESH2:abc;", "NMESH2:abc;")):
            console = self._joined(_ok(IN))
            assert _run(console, monkeypatch, "join", *words, stdin=stdin)[0] == 0
            assert console.posts[0][1]["text"] == text
        code, _out, err = _run(_Fake(), monkeypatch, "join", "gone.nmesh")
        assert code == ctl.EXIT_USAGE and "cannot be read" in err

    @pytest.mark.parametrize("answer,says", [
        ({"why": "length", "count": -2}, "2 character(s) too few"),
        ({"why": "length", "count": 1}, "1 character(s) too many"),
        ({"why": "character", "character": "U"}, "'U'"),
        ({"why": "something new"}, "refused")])
    def test_the_mistake_is_named(self, monkeypatch, answer, says):
        console = _Fake(frames=[_ok({"ok": False, **answer})])
        code, _out, err = _run(console, monkeypatch, "join", "0123")
        assert code == 1 and says in err

    def test_every_reason_has_its_sentence(self):
        """Read out of the code that gives them, so one added there and not here
        fails here rather than as a bare word on somebody's screen."""
        import re
        from src.mesh import invites
        from src.control.modules import invite
        from src.mesh import network
        from src.proto2 import codes, registry
        source = Path(invites.__file__).read_text()
        reasons = {why.value for why in codes.Why} | set(invites._JOIN_WHY.values())
        reasons |= set(re.findall(r'CannotInvite\("(\w+)"', source))
        reasons |= set(re.findall(r'why"?\]?\s*=\s*"(\w+)"', source))
        reasons |= set(re.findall(r'"why": "(\w+)"', source))
        reasons |= {"unreachable", "no_answer", "host_silent", "clock", "host_full",
                    "host_refused", "no_ipv4", "failed"}
        for module in (registry, network, invite):
            reasons |= set(re.findall(r'why="(\w+)"', Path(module.__file__).read_text()))
        assert reasons == set(ctl.WHY)


class TestTheNetwork:
    def test_what_it_is_called_and_who_is_in(self, monkeypatch):
        code, out, _err = _run(_Fake(frames=[_ok(STATE)]), monkeypatch, "network")
        assert code == 0 and "Home" in out and "1 machine(s)" in out
        code, out, _err = _run(_Fake(frames=[_ok(STATE)]), monkeypatch, "members")
        assert code == 0
        for word in ("laptop", "banned", "not recognised"):
            assert word in out

    @pytest.mark.parametrize("words,op,params", [
        (["members", "ban", "laptop", "--yes"], "ban", {"node": "ab" * 32}),
        (["members", "unban", "cdcd"], "unban", {"node": "cd" * 32}),
        (["members", "accept", "eeee"], "accept", {"node": "ee" * 32}),
        (["members", "designate", "laptop"], "authority",
         {"designate": ["ab" * 32]}),
        (["members", "retire", "laptop"], "authority", {"retire": ["ab" * 32]}),
        (["link", "forget-v2", "laptop"], "forget_commit", {"node": "ab" * 32})])
    def test_a_machine_is_named_as_a_person_would(self, monkeypatch, words, op,
                                                  params):
        console = _Fake(frames=[_ok(STATE), _ok()])
        assert _run(console, monkeypatch, *words)[0] == 0
        assert console.posts[-1] == ("members." + op, params)

    @pytest.mark.parametrize("words", [
        ["members", "ban", "nobody"], ["members", "ban", "ab"], ["members", "ban"],
        ["network", "create"], ["network", "adopt", "nowhere"]])
    def test_what_names_nothing_changes_nothing(self, monkeypatch, words):
        console = _Fake(frames=[_ok(STATE)])
        assert _run(console, monkeypatch, *words)[0] != 0
        assert [op for op, _params in console.posts if op != "members.status"] == []

    def test_a_network_longer_than_an_answer_is_walked(self, monkeypatch):
        """The first page comes with the status; the others are asked for."""
        rows = [{"key": "%064x" % n, "node": ("%064x" % n)[:40], "name": f"pc {n}",
                 "role": "member", "expires_at": 1, "self": False} for n in range(1, 231)]

        class Long(_Fake):
            def frame(self, op, params=None, **_kw):
                self.posts.append((op, params))
                if op == "members.status":
                    return _ok({**STATE, "members": rows[:20], "bans": [], "unrecognised": [],
                                "counts": {"members": len(rows)}})
                if op != "members.list":
                    return _ok()
                found = [r for r in rows if params["query"] in r["name"]
                         or r["key"].startswith(params["query"])]
                at = params["offset"]
                return _ok({"of": "members", "rows": found[at:at + params["limit"]],
                            "total": len(found)})
        code, out, _err = _run(Long(), monkeypatch, "members")
        assert code == 0 and out.count("pc ") == 230 and "pc 230" in out
        code, out, _err = _run(Long(), monkeypatch, "members", "list", "pc 23")
        assert code == 0 and out.count("pc ") == 2
        console = Long()
        assert _run(console, monkeypatch, "members", "ban", "pc 229", "--yes")[0] == 0
        assert console.posts[-1] == ("members.ban", {"node": rows[228]["key"]})
        assert "members   230" in _run(Long(), monkeypatch, "network")[1]

    def test_taking_one_off_the_list_says_what_goes_with_it(self, monkeypatch):
        falls = {"members": [{"node": "12" * 20, "name": "ta\x1b[2Jblet"}], "bans": [],
                 "counts": {"members": 1, "bans": 0}}
        console = _Fake(frames=[_ok(STATE), _ok(falls), _ok()])
        code, _out, err = _run(console, monkeypatch, "members", "drop", "laptop", tty="")
        assert code == 1 and "ta\ufffd[2Jblet" in err
        assert [op for op, _ in console.posts] == ["members.status", "members.falls_with"]
        console = _Fake(frames=[_ok(STATE), _ok(falls), _ok()])
        assert _run(console, monkeypatch, "members", "drop", "laptop", "--yes")[0] == 0
        assert console.posts[-1] == ("members.authority", {"drop": ["ab" * 32]})

    def test_a_name_never_drives_the_terminal(self, monkeypatch):
        bad = "Ho\x1b[2J\u202eme\n"
        state = {**STATE, "name": bad, "members": [{**STATE["members"][0], "name": bad}]}
        for words in (["network"], ["members"], ["invite"], ["invite", "--long"]):
            console = _Fake(frames=[_ok({**MADE, "network": bad} if words[0] == "invite"
                                        else state)])
            code, out, err = _run(console, monkeypatch, *words)
            assert code == 0 and "Ho\ufffd[2J\ufffdme\ufffd" in out + err, words
            assert not {"\x1b", "\u202e"} & set(out + err), words

    def test_leaving_and_banning_are_asked_about(self, monkeypatch):
        for words in (["network", "leave"], ["members", "ban", "laptop"]):
            console = _Fake(frames=[_ok(STATE), _ok()])
            assert _run(console, monkeypatch, *words, tty="")[0] == 1
            assert len(console.posts) == 1, words
        console = _Fake(frames=[_ok(STATE), _ok()])
        assert _run(console, monkeypatch, "network", "leave", "--yes")[0] == 0
        assert console.posts[-1] == ("members.leave", {})

    def test_creating_one_with_a_name_of_several_words(self, monkeypatch):
        console = _Fake(frames=[_ok()])
        assert _run(console, monkeypatch, "network", "create", "My", "home")[0] == 0
        assert console.posts == [("members.create", {"name": "My home",
                                                     "members": []})]

    async def test_against_a_real_node(self, home, monkeypatch):
        with tempfile.TemporaryDirectory() as state:
            monkeypatch.setenv("NMESH_DATA", state)
            node, console = await _console(state)
            try:
                for words, code, says in (
                        (["login", "--url", f"https://127.0.0.1:{console.port}"], 0, ""),
                        (["invite"], 1, "belongs to no network yet"),
                        (["network", "create", "Home"], 0, "Home"),
                        (["network"], 0, "started the network"),
                        (["join", "nmesh2:abc"], 1, "part of the invitation"),
                        (["invite", "--lan"], 1, "no address of a local network"),
                        (["members"], 0, "(this one)")):
                    got, out, err = await asyncio.to_thread(run, *words)
                    assert got == code and says in out + err, (words, out, err)
            finally:
                console.stop()
                await node.stop()


class TestNamingANode:
    TARGETS = [{"id": "ab" * 20, "label": "web", "pseudo": "WebBox"},
               {"id": "abcd" + "00" * 18, "label": "", "pseudo": "Db"}]

    def test_by_label_name_or_prefix(self):
        console = _Fake({"targets": self.TARGETS})
        assert ctl.resolve_node(console, "web")["id"] == "ab" * 20
        assert ctl.resolve_node(console, "db")["id"] == "abcd" + "00" * 18
        assert ctl.resolve_node(console, "abcd00")["id"] == "abcd" + "00" * 18

    def test_a_name_for_two_nodes_is_not_a_guess(self):
        twins = [{"id": "ab" * 20, "label": "web"}, {"id": "cd" * 20, "label": "web"}]
        with pytest.raises(ctl.CtlError) as ambiguous:
            ctl.resolve_node(_Fake({"targets": twins}), "web")
        assert ambiguous.value.code == ctl.EXIT_USAGE
        console = _Fake({"targets": self.TARGETS})
        with pytest.raises(ctl.CtlError) as unknown:
            ctl.resolve_node(console, "nobody")
        assert "no node" in str(unknown.value)


class TestDrivingAnotherNode:
    def _main(self, monkeypatch, targets, *argv):
        console = _Fake({"targets": targets})
        seen = {}

        def operation(args, given):
            seen.update(node=given.node, then=given.then)
            return 0

        monkeypatch.setattr(ctl, "signed_in", lambda: console)
        monkeypatch.setattr(ctl, "cmd_operation", operation)
        return run(*argv), seen, console

    def test_the_node_is_named_and_its_session_opened_without_a_password(
            self, monkeypatch):
        targets = [{"id": "ab" * 20, "label": "web", "passwordless": True,
                    "connected": False, "caps": ["manage", "passwordless"]}]
        (code, _, err), seen, console = self._main(
            monkeypatch, targets, "--node", "web", "node", "state")
        assert code == 0, err
        assert seen == {"node": "ab" * 20, "then": None}
        assert ("/api/remote/connect", {"node": "ab" * 20, "password": None}) \
            in console.posts

    def test_reaching_on_needs_that_nodes_full_grant(self, monkeypatch):
        targets = [{"id": "ab" * 20, "label": "web", "connected": True,
                    "caps": ["manage"]}]
        (code, _, err), seen, _ = self._main(
            monkeypatch, targets, "--node", "web", "--then", "cd" * 20,
            "node", "state")
        assert code == ctl.EXIT_FAILED and "full" in err
        targets[0]["caps"] = ["manage", "full"]
        (code, _, err), seen, _ = self._main(
            monkeypatch, targets, "--node", "web", "--then", "cd" * 20,
            "node", "state")
        assert code == 0, err
        assert seen == {"node": "ab" * 20, "then": "cd" * 20}


class Far:
    """A node as `nmeshctl update` sees it: its answers, one per question."""

    def __init__(self, version="1.0.0", offers="2.0.0", ends="proven", modules=("updates",),
                 **offer):
        self.version, self.ends, self.modules, self.asked = version, ends, modules, []
        self.offer = {"version": offers, "can_install": True, "why": "", "signers": [],
                      "notes": "", "source": "github", **offer} if offers else None
        self.state, self.run, self.after, self.extra = "proven", "a", [], {}

    def answer(self, op, params):
        self.asked.append((op, params))
        if op.startswith("updates.") and "updates" not in self.modules:
            raise ctl.CtlError("no such operation", kind="not_found")
        if op == "updates.install":
            self.restart(params["version"])
        elif op == "updates.rollback":
            self.after = [None, {"version": "0.9.0", "run": "b", "state": "rolled_back"}]
            return {"version": "0.9.0"}
        elif op in ("updates.status", "updates.check"):
            if self.after:
                found = self.after.pop(0)
                if found is None:
                    raise ctl.CtlError("gone", kind="unreachable")
                self.extra = found
            return {"version": self.version, "state": self.state, "run": self.run,
                    "available": self.offer, "can_rollback": True, "previous": "0.9.0",
                    **self.extra}
        elif op == "node.state":
            return {"version": self.version}
        elif op == "releases.check":
            return {"current": self.version, "latest": "v2.0.0", "available": True,
                    "can_apply": True}
        elif op == "releases.apply":
            self.version, self.modules = "2.0.0", self.ends
            raise ctl.CtlError("its answer went with it", kind="unreachable")
        return {}

    def restart(self, version):
        self.after = [{"busy": "download", "progress": {"done": 5, "total": 10}}, None]
        if self.ends == "proven":
            self.after += [{"version": version, "run": "b", "state": "trial"},
                           {"version": version, "run": "b", "state": "proven"}]
        elif self.ends == "error":
            self.after += [{"error": {"code": "download", "reason": "no such file"}}]
        else:
            self.after += [{"version": version, "run": "b", "state": "trial"}, None,
                           {"version": self.version, "run": "c", "state": "rolled_back",
                            "reason": self.ends}]


@pytest.fixture
def far(monkeypatch):
    """``far(here, there={...})``: this node, and those it manages."""
    def build(here, **there):
        rows = [{"id": name * 40, "label": name, "passwordless": True,
                 "caps": getattr(there[name], "caps", ["manage", "govern"])}
                for name in there]
        monkeypatch.setattr(ctl, "signed_in", lambda: ctl.Console("https://127.0.0.1:1"))
        monkeypatch.setattr(ctl, "targets", lambda _console: rows)
        monkeypatch.setattr(ctl, "connect", lambda *_args: None)
        monkeypatch.setattr(ctl.time, "sleep", lambda _seconds: None)
        monkeypatch.setattr(ctl, "_root_owned_prefix", lambda: None)

        def node_of(console):
            return there[console.node[0]] if console.node else here
        monkeypatch.setattr(ctl, "catalogue", lambda console: [
            {"module": name} for name in node_of(console).modules])
        monkeypatch.setattr(ctl, "run_operation",
                            lambda console, op, params, _row, **_kwargs:
                            node_of(console).answer(op, params))
        return here
    return build


def asked(node, op):
    return [params for name, params in node.asked if name == op]


class TestUpdating:
    def test_it_waits_for_the_proof(self, far):
        node = far(Far())
        code, out, err = run("update", "--yes")
        assert code == 0, err
        assert asked(node, "updates.install") == [
            {"version": "2.0.0", "confirm": True, "unsigned": False}]
        assert "50 %" in out and "on trial" in out and "restarting" in out
        assert out.endswith("ok  this node runs 2.0.0, and it has proved itself\n")

    @pytest.mark.parametrize("ends", ["error", "it did not stay up"])
    def test_it_says_why_it_did_not_work(self, far, ends):
        far(Far(ends=ends))
        code, out, err = run("update", "--yes")
        assert code == ctl.EXIT_FAILED and "ok " not in out
        assert ("no such file" if ends == "error" else ends) in err

    def test_looking_changes_nothing(self, far):
        node = far(Far(why="no_key", reason="no key", can_install=False))
        code, out, _ = run("update", "--check")
        assert code == 0 and "1.0.0 -> 2.0.0" in out and "no key" in out
        assert not asked(node, "updates.install")
        assert "up to date" in run("update", "--yes")[1] if far(Far(offers="")) else None

    @pytest.fixture
    def readable(self):
        """A node that lays a version open: two files, a zip in three pieces."""
        class Readable(Far):
            zip = b"PK" + b"z" * 5

            def answer(self, op, params):
                if op == "updates.review":
                    self.after = [{"busy": "review"}, {"busy": "", "review": {
                        "files": 2, "plus": 3, "minus": 1, "flagged": 1}}]
                rows = [{"path": f"src/{name}", "kind": "added", "plus": 1, "minus": 0,
                         "flags": flags} for name, flags in (("a", []), ("b\x1b[2J", ["hidden"]))]
                super().answer(op, params)
                at = 3 * params.get("seq", 0)
                return {"updates.changes": {"changes": rows[params.get("at", 0):][:1]},
                        "transfer.fetch": {"transfer": "t", "chunk": 3,
                                           "files": [{"path": "review.zip"}]},
                        "transfer.take": {"last": at + 3 >= len(self.zip), "data":
                            base64.b64encode(self.zip[at:at + 3]).decode()},
                        }.get(op) or super().answer(op, params)
        return Readable

    def test_reading_it_installs_nothing(self, far, readable, tmp_path):
        node = far(readable(why="no_key", reason="no key", can_install=False))
        out = tmp_path / "next.zip"
        code, said, err = run("update", "--review", str(out))
        assert code == 0, err
        assert "src/a" in said and "[hidden]" in said and "\x1b" not in said
        assert "2 files, +3 -1, 1 to look at closely" in said
        assert out.read_bytes() == readable.zip
        assert not asked(node, "updates.install") and asked(node, "transfer.drop")
        # Never over a file that is there.
        assert "is there already" in run("update", "--review", str(out))[2]
        assert run("update", "--review")[0] == 0

    def test_a_version_that_could_not_be_read(self, far, readable):
        class Broken(readable):
            def answer(self, op, params):
                found = super().answer(op, params)
                if op == "updates.review":
                    self.after = [{"error": {"code": "review", "reason": "cut short"}}]
                return found
        far(Broken())
        code, _, err = run("update", "--review")
        assert code == ctl.EXIT_FAILED and "cut short" in err

    def test_nobody_signed_it_takes_the_word(self, far):
        node = far(Far(why="unsigned", unsigned=True, reason="nobody signed"))
        code, _, err = run("update", "--yes")
        assert code == ctl.EXIT_FAILED and "--unsigned" in err
        assert not asked(node, "updates.install")
        assert run("update", "--yes", "--unsigned")[0] == 0
        assert asked(node, "updates.install")[0]["unsigned"] is True

    def test_nobody_to_ask_is_not_a_yes(self, far, monkeypatch):
        node = far(Far())
        monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
        assert run("update")[0] == ctl.EXIT_USAGE and not asked(node, "updates.install")

    def test_all_one_at_a_time_and_this_one_last(self, far):
        order = []

        class Noted(Far):
            def __init__(self, name, **kwargs):
                super().__init__(**kwargs)
                self.name = name

            def restart(self, version):
                order.append(self.name)
                super().restart(version)
        here = Noted("here")
        far(here, a=Noted("a"), b=Noted("b", offers=""), c=Noted("c"))
        assert run("update", "--all", "--yes")[0] == 0
        assert order == ["a", "c", "here"]
        order.clear()
        here = Noted("here")
        far(here, a=Noted("a"), b=Noted("b", ends="it crashed"), c=Noted("c"))
        code, out, err = run("update", "--all", "--yes")
        assert code == ctl.EXIT_FAILED and order == ["a", "b"]
        assert "it crashed" in err and "not touched: c (cccccccc), this node" in err

    def test_a_file_no_newer_than_what_runs_stops_nothing(self, far, tmp_path):
        (tmp_path / "nmesh-2.0.0.json").write_bytes(b"envelope")

        class Newer(Far):
            def answer(self, op, params):
                if op == "updates.send":
                    raise ctl.refused({"code": "conflict", "error": "2.0.0 is not newer",
                                       "detail": {"why": "nothing"}})
                return super().answer(op, params)
        far(Newer(), a=Newer(), b=Newer())
        code, out, err = run("update", "--all", "--yes",
                             "--file", str(tmp_path / "nmesh-2.0.0.json"))
        assert code == 0, err
        assert out.count("is up to date") == 3

    def test_all_says_who_did_not_allow_it_and_updates_the_rest(self, far):
        here, a, b = Far(), Far(), Far()
        a.caps = ["manage"]
        far(here, a=a, b=b)
        code, out, err = run("update", "--all", "--yes")
        assert code == ctl.EXIT_FAILED and "a (aaaaaaaa)" in err and "govern" in err
        assert not a.asked and "b (bbbbbbbb) runs" in out and "this node runs" in out

    @pytest.mark.parametrize("modules, proven", [((), "without saying so"),
                                                 (("updates",), "proved itself")])
    def test_a_node_of_the_version_before(self, far, modules, proven):
        node = far(Far(modules=(), ends=modules))
        code, out, err = run("update", "--yes")
        assert code == 0, err
        assert asked(node, "releases.apply") == [{"version": "v2.0.0", "confirm": True}]
        assert "no signature" in out and proven in out
        far(Far(modules=()))
        assert "too old" in run("update", "--file", "x.json", "--yes")[2]
        assert "too old" in run("rollback", "--yes")[2]

    def test_a_file_goes_there_whole(self, far, tmp_path):
        data = bytes(range(256)) * 100
        (tmp_path / "nmesh-2.0.0.json").write_bytes(b"envelope")
        (tmp_path / "nmesh-2.0.0-any.nmpkg").write_bytes(data)

        class Taking(Far):
            digest = ctl.hashlib.sha256(data).hexdigest()

            def answer(self, op, params):
                super().answer(op, params)
                if op == "updates.send" and params["part"] == "envelope":
                    return {"version": "2.0.0", "platform": "any", "size": len(data),
                            "sha256": self.digest}
                return super().answer(op, params)
        node = far(Taking())
        for name in ("nmesh-2.0.0.json", "nmesh-2.0.0-any.nmpkg"):
            node.asked.clear()
            assert run("update", "--file", str(tmp_path / name), "--check")[0] == 0
            sent = [params for op, params in node.asked[::2] if op == "updates.send"]
            assert [(part["part"], part["at"], part["last"]) for part in sent] == [
                ("envelope", 0, True), ("artifact", 0, False), ("artifact", 12288, False),
                ("artifact", 24576, True)]
            assert b"".join(ctl.base64.b64decode(part["data"]) for part in sent[1:]) == data
        node.digest = "0" * 64
        code, _, err = run("update", "--file", str(tmp_path / "nmesh-2.0.0.json"), "--yes")
        assert code == ctl.EXIT_FAILED and "not the package that was signed" in err

    def test_going_back(self, far):
        far(Far())
        code, out, _ = run("rollback", "--yes")
        assert code == 0 and "back on 0.9.0" in out

    def test_the_layout_before_is_restarted_once(self, far):
        class Old(Far):
            def answer(self, op, params):
                if op == "node.restart":
                    self.extra, self.run = {"blocked": ""}, "b"
                return super().answer(op, params)
        node = far(Old())
        node.extra = {"blocked": "old_layout", "blocked_reason": "older layout"}
        code, out, err = run("update", "--yes")
        assert code == 0, err
        assert len(asked(node, "node.restart")) == 1 and "2.0.0" in out


class TestSigningKeys:
    KEY = "ab" * 1952

    def test_through_the_node(self, far, tmp_path):
        node = far(Far())
        (tmp_path / "key").write_text(json.dumps({"name": "Ada", "key": self.KEY}))
        assert run("keys", "add", str(tmp_path / "key"), "--yes")[0] == 0
        assert run("keys", "add", self.KEY, "--yes")[0] == ctl.EXIT_USAGE    # whose?
        assert run("keys", "remove", "ab" * 20, "--yes")[0] == 0
        assert asked(node, "updates.trust") == [
            {"key": self.KEY, "name": "Ada", "confirm": True}]
        assert asked(node, "updates.untrust") == [{"key_id": "ab" * 20, "confirm": True}]

    def test_by_root_where_the_program_is_roots(self, far, tmp_path, monkeypatch):
        node = far(Far())
        monkeypatch.setattr(ctl, "_root_owned_prefix", lambda: str(tmp_path))
        assert run("keys", "add", self.KEY, "--name", "Ada", "--yes")[0] == 0
        path = tmp_path / "keys.json"
        assert json.loads(path.read_text())["keys"][0]["name"] == "Ada"
        assert stat.S_IMODE(path.stat().st_mode) == 0o644
        _, out, _ = run("--json", "keys", "list")
        [row] = json.loads(out)
        assert run("keys", "remove", row["key_id"], "--yes")[0] == 0
        assert json.loads(path.read_text()) == {"keys": []} and not node.asked

    def test_an_offer_cannot_drive_the_terminal(self, capsys):
        class There:
            name = "far"
        ctl._show_offer(There, "0.5.0", {
            "version": "0.6.0\x1b[2J", "source": "mesh", "notes": "one\x1b]0;x\x07\ntwo",
            "signers": [{"name": "A\x1b[1A\u202e", "key_id": "", "accepted": False}]})
        out = capsys.readouterr().out
        assert "\x1b" not in out and "\u202e" not in out and "\x07" not in out
        assert "NOT ACCEPTED HERE" in out and out.count("  | ") == 2

    def test_help_on_keys_asks_no_console(self, capsys):
        with pytest.raises(SystemExit) as stop:
            ctl.main(["keys", "--help"])
        assert stop.value.code == 0 and "--name" in capsys.readouterr().out


def test_a_password_nobody_can_type_is_said_plainly(monkeypatch):
    def closed(_prompt):
        raise EOFError
    monkeypatch.setattr(ctl.getpass, "getpass", closed)
    with pytest.raises(ctl.CtlError, match="terminal"):
        ctl._password("Console password: ")


def test_a_reader_that_stops_early_is_no_crash():
    """`nmeshctl ... | head`: the other end closes the pipe before the end."""
    code = (f"import importlib.util, sys; s = importlib.util.spec_from_file_location('ctl', {ctl.__file__!r});"
            "ctl = importlib.util.module_from_spec(s); s.loader.exec_module(ctl);"
            "ctl.main = lambda: print('row ' * 50000) or 0; sys.exit(ctl._run())")
    read, write = os.pipe()
    os.close(read)
    try:
        ran = subprocess.run([sys.executable, "-c", code], stdout=write,
                             stderr=subprocess.PIPE, text=True, timeout=60)
    finally:
        os.close(write)
    assert (ran.returncode, ran.stderr) == (1, "")
