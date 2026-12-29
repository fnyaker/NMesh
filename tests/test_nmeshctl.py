"""
nmeshctl: the console from a terminal.

Against a real console where the property is about the wire — the pinned
certificate, the lasting session, the operations read from the catalogue — and
against a stand-in where it is about what the tool decides on its own: an
approval that may only narrow, a job waited out, a node named by its label.
"""
import asyncio
import importlib.util
import io
import json
import os
import stat
import sys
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
        rows = [{"id": name * 40, "label": name, "caps": ["manage"], "passwordless": True}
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
        assert "it crashed" in err and "not touched: c, this node" in err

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

    def test_the_keys_module_is_still_there(self, far, monkeypatch):
        far(Far())
        monkeypatch.setattr(ctl, "catalogue", lambda _console: [
            {"module": "keys", "operations": [{"name": "overview", "params": []}]}])
        assert run("keys", "overview")[0] == 0
