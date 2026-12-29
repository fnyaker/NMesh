"""
The control plane: what it refuses, and what it holds together.

The plane is the management surface of a node, reached from a page on this
machine *and* from a peer driving us through the fleet relay — which the threat
model says is an adversary. So these tests are mostly about refusals: an
operation nobody declared, an argument nobody declared, a frame that is not one,
a local-only operation asked for from a remote console, a ceiling that does not
fit the pipe it would have to cross.

The rest hold two files together — the frame's bounds against the relay's, every
remotely-reachable operation's ceiling against the budget — because a bound at
one layer is not a bound (`Docs/Architecture/gotchas.md`).
"""
import asyncio
import base64
import json
import os
import tempfile
import threading
import time
from pathlib import Path

import pytest

from src import app_api
from src import control
from src.apps import fleet as fleet_app
from src.apps import fleet_console
from src.control import frame as frame_mod
from src.control import jobs as jobs_mod
from src.control import listing as listing_mod
from src.control import params as params_mod
from src import faults as faults_mod
from src.control import transfer as transfer_mod
from src.control.modules.jobs import JobsModule
from src.control.modules.transfer import TransferModule
from src.control.errors import ControlError
from src.control.plane import ControlPlane, Origin, REMOTE_BUDGET, operation
from src.mesh.invites import CannotInvite
from src.node import MeshNode
from src.proto2.registry import NotAllowed
from src.transports.manager import TransportManager
from src.transports.registry import register_all
from src.webconsole import CONTROL_PATH, WebConsole, _STATUS_BY_CODE
from tests.conftest import make_manager

PW = "correct-horse-battery-staple"


# --------------------------------------------------------------------------
# A module small enough to reason about, used by the dispatch tests.
# --------------------------------------------------------------------------

class _Sample:
    NAME = "sample"
    OPERATIONS = (
        operation("read", "Give something back", remote=True),
        operation("here", "Local only, deliberately"),
        operation("named", "Takes arguments",
                  [control.param("node", "node"),
                   control.param("label", "text", required=False, default="")],
                  remote=True),
        operation("boom", "Throws", remote=True),
        operation("plain", "Answers with something that is not a mapping",
                  remote=True),
        operation("mine", "Depends on who is asking", remote=True,
                  wants_origin=True),
    )

    def op_read(self):
        return {"value": 7}

    def op_here(self):
        return {"value": "local"}

    def op_named(self, node, label):
        return {"node": node, "label": label}

    def op_boom(self):
        raise RuntimeError("a secret about this machine")

    def op_plain(self):
        return 42

    def op_mine(self, origin):
        return {"origin": origin}


def _plane():
    plane = ControlPlane()
    plane.register(_Sample())
    return plane


class TestDeclaration:
    """A declaration that does not make sense fails at import, not on a press."""

    def test_a_bad_operation_name_is_refused(self):
        for name in ("", "Read", "read-it", "_read", "x" * 40):
            with pytest.raises(ControlError):
                operation(name, "no")

    def test_one_parameter_cannot_be_declared_twice(self):
        with pytest.raises(ControlError):
            operation("read", "no", [control.param("node", "node"),
                                     control.param("node", "text")])

    def test_a_remote_operation_must_fit_the_relay(self):
        # The whole point of the budget: an operator asking a distant machine
        # for something that takes longer than the pipe carries would wait for
        # the pipe to give up and be told nothing about why.
        with pytest.raises(ControlError):
            operation("slow", "no", remote=True, timeout=REMOTE_BUDGET + 1)
        # The same ceiling is fine when the operation stays local.
        assert operation("slow", "ok", timeout=REMOTE_BUDGET + 1)["timeout"]

    def test_the_injected_origin_cannot_also_be_declared(self):
        with pytest.raises(ControlError):
            operation("mine", "no", [control.param("origin", "text")],
                      wants_origin=True)

    def test_a_module_must_implement_what_it_declares(self):
        class Missing:
            NAME = "missing"
            OPERATIONS = (operation("gone", "declared and not written"),)

        with pytest.raises(ControlError):
            ControlPlane().register(Missing())

    def test_a_module_is_registered_once(self):
        plane = _plane()
        with pytest.raises(ControlError):
            plane.register(_Sample())

    def test_a_module_with_nothing_to_offer_is_not_a_module(self):
        class Empty:
            NAME = "empty"
            OPERATIONS = ()

        with pytest.raises(ControlError):
            ControlPlane().register(Empty())


class TestDispatch:
    def test_an_operation_nobody_declared_does_not_exist(self):
        plane = _plane()
        for op in ("sample.nope", "nope.read", "read", "sample.read.more",
                   "", None, 7, "op_read", "sample.op_read"):
            reply = plane.dispatch(control.Request(op))
            assert reply.ok is False
            assert reply.code == "not_found"

    def test_an_argument_nobody_declared_is_refused(self):
        reply = _plane().dispatch(control.Request("sample.read", {"extra": 1}))
        assert reply.ok is False and reply.code == "bad_request"

    def test_a_required_argument_missing_is_refused(self):
        reply = _plane().dispatch(control.Request("sample.named", {}))
        assert reply.ok is False and "node is required" in reply.error

    def test_arguments_are_coerced_before_the_module_sees_them(self):
        plane = _plane()
        good = plane.dispatch(control.Request(
            "sample.named", {"node": "AB" * 20, "label": " hi "}))
        assert good.result == {"node": "ab" * 20, "label": "hi"}
        bad = plane.dispatch(control.Request("sample.named", {"node": "nope"}))
        assert bad.ok is False and bad.code == "bad_request"

    def test_a_module_that_throws_says_nothing_about_this_machine(self):
        reply = _plane().dispatch(control.Request("sample.boom"))
        assert reply.ok is False and reply.code == "failed"
        assert "secret" not in reply.error
        # A class name is nothing an operator can act on: the cause, and where
        # the rest of it is.
        assert "RuntimeError" not in reply.error and "log" in reply.error
        assert reply.detail == {"cause": "unexpected"}

    def test_an_answer_that_is_not_a_mapping_still_is_one(self):
        assert _plane().dispatch(control.Request("sample.plain")).result == {"result": 42}

    def test_the_request_id_comes_back_untouched(self):
        reply = _plane().dispatch(control.Request("sample.read", {}, "abc"))
        assert reply.document()["id"] == "abc"


class TestRemoteIsRefusedByDefault:
    def test_a_local_only_operation_is_refused_from_a_remote_console(self):
        plane = _plane()
        assert plane.dispatch(control.Request("sample.here"), Origin.LOCAL).ok
        refused = plane.dispatch(control.Request("sample.here"), Origin.REMOTE)
        assert refused.ok is False and refused.code == "refused"

    def test_full_is_answered_as_this_machine_would_be(self):
        plane = _plane()
        assert plane.dispatch(control.Request("sample.here"), Origin.FULL).ok
        local = {e["name"] for e in plane.catalogue(Origin.LOCAL)[0]["operations"]}
        full = {e["name"] for e in plane.catalogue(Origin.FULL)[0]["operations"]}
        assert full == local

    def test_the_apps_grant_adds_no_reach_over_the_nodes_own_operations(self):
        plane = _plane()
        for origin, base in ((Origin.REMOTE_APPS, Origin.REMOTE),
                             (Origin.GOVERN_APPS, Origin.GOVERN)):
            names = lambda o: {e["name"] for e in plane.catalogue(o)[0]["operations"]}
            assert names(origin) == names(base), origin
            assert plane.dispatch(control.Request("sample.here"), origin).ok is False

    def test_full_is_still_a_console_at_a_distance(self):
        """Answered as if here, held to the relay's bounds: a job's ceiling and
        a reply's size are about the wire, not about trust."""
        assert control.at_a_distance(Origin.FULL)
        assert not control.at_a_distance(Origin.LOCAL)
        assert not control.at_a_distance(Origin.app("ab" * 8))

    def test_an_unknown_origin_is_refused(self):
        assert _plane().dispatch(control.Request("sample.read"), "whoever").ok is False

    def test_the_catalogue_says_what_this_origin_can_reach(self):
        plane = _plane()
        local = plane.catalogue(Origin.LOCAL)[0]["operations"]
        remote = plane.catalogue(Origin.REMOTE)[0]["operations"]
        assert {entry["name"] for entry in local} > {entry["name"] for entry in remote}
        assert "here" not in {entry["name"] for entry in remote}
        # Machinery does not travel: a page reads this to draw buttons.
        assert all("wants_origin" not in entry for entry in local)

    def test_who_is_asking_is_injected_not_accepted(self):
        plane = _plane()
        assert plane.dispatch(control.Request("sample.mine"),
                              Origin.REMOTE).result == {"origin": "remote"}
        # A caller cannot claim to be somebody else: the name is not declared,
        # so supplying it is an unknown argument.
        assert plane.dispatch(control.Request("sample.mine", {"origin": "local"}),
                              Origin.REMOTE).ok is False


class TestFrames:
    def test_a_frame_is_answered_however_hostile_and_says_nothing_extra(self):
        """A sweep with the shapes an attacker actually sends.

        The generated half is the point: a frame this suite never thought of
        must still come back as a frame, with a code from the closed set and
        nothing of this machine in it."""
        import random
        import string

        chan = control.LocalChannel(_plane())
        random.seed(11)
        shapes = [
            json.dumps({"v": 1, "op": "sample.named",
                        "params": {"node": "../../etc/passwd"}}).encode(),
            json.dumps({"v": 1, "op": "sample.named",
                        "params": {"node": "ab" * 20, "label": "\x00"}}).encode(),
            json.dumps({"v": 1, "op": "sample.read", "id": "i" * 200}).encode(),
            json.dumps({"v": 1, "op": "sample.boom"}).encode(),
        ]
        for _ in range(60):
            shapes.append(json.dumps({
                "v": random.choice([1, 1, 1, 2, "1", None, []]),
                "op": random.choice([
                    "".join(random.choice(string.printable) for _ in range(10)),
                    "sample.read", "sample." * 3, None, 7, ["sample.read"]]),
                "params": random.choice([
                    {}, {"node": "z" * 60}, {"extra": 1}, [], "s", None,
                    {"node": {"deep": {"deeper": 1}}}]),
            }).encode())

        for raw in shapes:
            answer = json.loads(chan.send(raw))
            assert isinstance(answer, dict) and "ok" in answer, raw[:60]
            if not answer["ok"]:
                assert answer["code"] in control.CODES, raw[:60]
            text = json.dumps(answer)
            for internal in ("Traceback", "/home/", "site-packages",
                             "a secret about this machine"):
                assert internal not in text, (internal, raw[:60])

    def test_hostile_bytes_never_raise_and_never_pass(self):
        chan = control.LocalChannel(_plane())
        hostile = [
            b"", b" ", b"{", b"}", b"[]", b"null", b"3", b'"op"',
            b'{"op": null}', b'{"op": 3}', b'{"op": ["sample.read"]}',
            b'{"v": 2, "op": "sample.read"}', b'{"v": "1", "op": "sample.read"}',
            b'{"op": "sample.read", "params": []}',
            b'{"op": "sample.read", "params": "x"}',
            b'{"op": "sample.read", "id": 4}',
            b'{"op": "sample.read", "id": "' + b"i" * 200 + b'"}',
            b'{"op": "' + b"o" * 200 + b'"}',
            b"\x00\x01\x02", b"\xff\xfe", "é".encode("latin-1"),
            b'{"op": "sample.read", "params": {"' + b"k" * 200 + b'": 1}}',
            b'{"op": "sample.read", "params": {' + b",".join(
                b'"k%d": 1' % i for i in range(frame_mod.MAX_PARAMS + 5)) + b"}}",
            b"x" * (frame_mod.MAX_FRAME + 1),
            json.dumps({"op": "sample.read", "params": {"a": [[[[1]]]]}}).encode(),
        ]
        for raw in hostile:
            answer = json.loads(chan.send(raw))
            assert answer["ok"] is False, raw[:40]
            assert answer["code"] in control.CODES

    def test_a_frame_that_is_too_large_is_refused_on_its_bytes(self):
        # Refused before parsing: parsing a huge document to then decide it was
        # too big is the work an attacker was hoping for.
        with pytest.raises(control.FrameError):
            frame_mod.decode_request(b'{"op":"a.b","params":{"x":"' +
                                     b"y" * frame_mod.MAX_FRAME + b'"}}')

    def test_an_answer_that_cannot_be_encoded_is_still_an_answer(self):
        raw = frame_mod.encode({"v": 1, "result": {"socket": object()}})
        assert json.loads(raw)["ok"] is False

    def test_a_reply_from_somewhere_else_is_read_with_suspicion(self):
        for raw in [b"", b"{", b"[]", b'{"ok": "yes"}', b'{"ok": true, "result": 3}',
                    b'{"ok": false, "code": 7, "error": 9}']:
            try:
                reply = frame_mod.decode_reply(raw)
            except control.FrameError:
                continue
            assert isinstance(reply.result, dict)
            assert isinstance(reply.code, str) and isinstance(reply.error, str)

    def test_a_refusals_detail_is_bounded_on_the_way_in(self):
        crowded = {"code": "bad_request", "ok": False,
                   "detail": {str(i): i for i in range(50)}}
        assert frame_mod.decode_reply(json.dumps(crowded).encode()).detail == {}


class TestAValueCannotSmuggleASecondSetting:
    """The one finding from this feature's security review that mattered.

    A configuration file is one ``name = value`` per line, so a newline inside
    a value does not make a longer value — it makes a **second setting**, and
    the loader reads it. `spool` is editable from the console and `launch`
    deliberately is not ("turning an authenticated web form into a way to
    choose what the node executes is a bigger step than editing settings"), so
    a newline in the first wrote the second, and the launcher ran it on the
    next start. Reachable from `config.save`, which a peer holding the fleet's
    `manage` right may call.

    Both layers refuse it now, and both are tested: the field that declared the
    value, and the file format that owns the constraint.
    """

    SMUGGLED = '/tmp/spool\nlaunch = /bin/sh -c "id > /tmp/pwned"'

    def test_the_declared_field_refuses_a_value_that_spans_two_lines(self):
        field = control.param("settings", "document")
        with pytest.raises(ControlError):
            control.coerce(field, {"spool": self.SMUGGLED})
        # Including one level down, where a transport's fields live.
        with pytest.raises(ControlError):
            control.coerce(field, {"tcp": {"bind": self.SMUGGLED}})
        # And in a list, which is how a setting spelled as several values
        # arrives.
        with pytest.raises(ControlError):
            control.coerce(field, {"bootstrap": ["tcp://a:1", self.SMUGGLED]})

    def test_the_file_refuses_it_too(self):
        from src import config as node_config

        merged, rejected = node_config.apply_edits(node_config.defaults(),
                                                   {"spool": self.SMUGGLED})
        assert rejected and "two lines" in rejected[0]
        assert merged["spool"] is None

    async def test_nothing_reaches_the_file_through_the_operation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nmesh.conf")
            context = control.Context(node=None, config_path=path)
            channel = control.LocalChannel(control.build(context))
            reply = channel.call("config.save",
                                 {"settings": {"spool": self.SMUGGLED}})
            assert reply.ok is False and reply.code == "bad_request"
            assert not os.path.exists(path) or "launch" not in open(path).read()

    async def test_a_setting_the_console_may_not_write_is_still_refused(self):
        """The direct attempt, which always was refused — here so the pair of
        them is visible: not by name, and not by smuggling either."""
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nmesh.conf")
            channel = control.LocalChannel(control.build(
                control.Context(node=None, config_path=path)))
            reply = channel.call("config.save",
                                 {"settings": {"launch": "/bin/sh"}})
            assert reply.ok is False and reply.code == "bad_request"


class TestNothingEscapesTheChannel:
    """The other review finding: the parser recurses, and the frame's own
    docstring promised no recursion. Five thousand brackets fit inside a frame,
    so `json` reached the interpreter's limit before any check ran, and the
    `RecursionError` escaped a `send` that says it never raises.

    That fix relied on the interpreter's own recursion limit, and Python 3.13
    quietly raised how many bracket levels it tolerates within one frame — the
    same 5 000-bracket document below started parsing clean, unrefused
    (`Docs/Architecture/gotchas.md`). The guard is now an explicit,
    non-recursive bracket-depth scan (`frame._shallow_enough`) that owes
    nothing to what any interpreter happens to tolerate."""

    def test_a_frame_of_brackets_is_refused_rather_than_raised(self):
        deep = (b'{"v":1,"op":"sample.read","params":{"x":'
                + b"[" * 5000 + b"]" * 5000 + b"}}")
        assert len(deep) < frame_mod.MAX_FRAME
        with pytest.raises(control.FrameError):
            frame_mod.decode_request(deep)
        answer = json.loads(control.LocalChannel(_plane()).send(deep))
        assert answer["ok"] is False and answer["code"] == "bad_request"
        # The reply side reads documents a machine we do not run composed.
        with pytest.raises(control.FrameError):
            frame_mod.decode_reply(deep)

    def test_the_depth_scan_draws_its_own_line(self):
        """Not incidental to the interpreter's limit any more: the scan has a
        boundary of its own, one bracket either side of it."""
        just_over = b"[" * (frame_mod.MAX_NESTING + 1) + b"]" * (frame_mod.MAX_NESTING + 1)
        assert frame_mod._shallow_enough(just_over) is False
        at_the_limit = b"[" * frame_mod.MAX_NESTING + b"1" + b"]" * frame_mod.MAX_NESTING
        assert frame_mod._shallow_enough(at_the_limit) is True

    def test_brackets_inside_a_string_do_not_count_as_nesting(self):
        """The scan tracks quotes, not only brackets — a value is free to
        contain the characters that would otherwise look like structure."""
        frame = json.dumps({"v": 1, "op": "sample.read",
                            "params": {"x": "{[" * (frame_mod.MAX_NESTING + 5)}}
                            ).encode()
        assert frame_mod.decode_request(frame).params == {
            "x": "{[" * (frame_mod.MAX_NESTING + 5)}

    def test_a_channel_answers_even_when_the_target_is_wrong(self):
        """A node id that is not one is known to be wrong before the frame is
        read at all — and something still answers a frame."""
        channel = control.RefusedChannel("bad_request", "bad node id")
        reply = channel.call("node.state")
        assert reply.ok is False and reply.code == "bad_request"
        assert reply.error == "bad node id"
        assert channel.target == ""


class TestParams:
    def test_text_is_text_and_not_repaired(self):
        field = control.param("label", "text")
        assert control.coerce(field, " hi ") == "hi"
        for bad in (42, True, ["a"], {"a": 1}):
            with pytest.raises(ControlError):
                control.coerce(field, bad)

    def test_a_line_may_be_long_but_stays_one_line(self):
        field = control.param("uri", "line")
        assert control.coerce(field, "tcp://host:9000") == "tcp://host:9000"
        for bad in ("a\nb", "a\rb", "a\x00b", "x" * (params_mod.MAX_LINE + 1)):
            with pytest.raises(ControlError):
                control.coerce(field, bad)

    def test_a_document_is_two_levels_and_bounded(self):
        field = control.param("settings", "document")
        assert control.coerce(field, {"a": 1, "b": {"c": "d"}}) == {"a": 1, "b": {"c": "d"}}
        deep = {"a": {"b": {"c": 1}}}
        many = {f"k{i}": 1 for i in range(params_mod.MAX_KEYS + 1)}
        for bad in (deep, many, [1], "x", {"a": "x" * (params_mod.MAX_VALUE + 1)},
                    {"bad name": 1}, {"a": object()}, {"a": "x\x00y"}):
            with pytest.raises(ControlError):
                control.coerce(field, bad)

    def test_a_choice_is_one_of_the_names_the_operation_wrote_down(self):
        field = control.param("action", "choice", choices=("start", "stop"))
        assert control.coerce(field, "stop") == "stop"
        for bad in ("START", "clear", "", None):
            with pytest.raises(ControlError):
                control.coerce(field, bad)
        with pytest.raises(ControlError):
            control.param("action", "choice")

    def test_a_count_with_a_limit_is_clamped_because_something_owns_it(self):
        field = control.param("seconds", "count", limit=60)
        assert control.coerce(field, 10 ** 9) == 60
        assert control.coerce(field, -5) == 0
        with pytest.raises(ControlError):
            control.coerce(field, "soon")
        # Only a count has something downstream to defer to.
        with pytest.raises(ControlError):
            control.param("label", "text", limit=10)

    def test_a_count_with_no_limit_is_refused_rather_than_guessed_at(self):
        with pytest.raises(ControlError):
            control.coerce(control.param("n", "count"), 10 ** 9)


class TestBoundsFitTheRelay:
    """Two files that have to agree, and a test instead of a comment."""

    def test_a_frame_fits_what_the_relay_carries(self):
        assert frame_mod.MAX_FRAME <= fleet_app.CONSOLE_REQ_MAX
        assert frame_mod.MAX_REPLY <= fleet_app.CONSOLE_RESP_MAX
        assert frame_mod.MAX_REPLY <= fleet_console.READ_MAX

    def test_the_remote_budget_is_inside_the_relays_own_ceiling(self):
        assert REMOTE_BUDGET < fleet_console.CALL_TIMEOUT
        assert REMOTE_BUDGET < fleet_app.CONSOLE_TIMEOUT

    def test_every_remotely_reachable_operation_fits_the_budget(self):
        """Or is a job, which is the *only* other way across the relay.

        The two are exclusive on purpose: a caller never has to work out which
        of two mechanisms an operation uses, because its ceiling already says.
        """
        plane = control.build(control.Context(node=None))
        for origin in (Origin.REMOTE, Origin.GOVERN):
            for module in plane.catalogue(origin):
                for entry in module["operations"]:
                    fits = entry["timeout"] <= REMOTE_BUDGET
                    assert fits is not entry["background"], entry["name"]

    # The two that stay on this machine, and why — each a property of what it
    # *is*, not of what it costs. Adding a third is a decision to write down
    # here and in `Docs/Architecture/control-plane.md`, never a default.
    LOCAL_BY_DESIGN = {
        # An app's connector credential: the connector listens on this machine
        # only, so the token is this machine's to hand out.
        "apps.token",
        # The routes chat's and fleet's pages call. A managed node is not a
        # jump host, and this would make it one.
        "web.request",
    }

    def test_everything_this_node_can_do_can_be_done_at_a_distance(self):
        """The headline, as an assertion rather than a promise.

        Not one operation is local-only beyond the two named above. Whatever a
        new one costs and whatever it decides, it declares a reach — and a
        module that quietly leaves both off fails here rather than being
        discovered by the operator who could not press the button from where
        they were."""
        plane = control.build(control.Context(node=None))
        stranded = {module["module"] + "." + entry["name"]
                    for module in plane.catalogue(Origin.LOCAL)
                    for entry in module["operations"]
                    if entry["reach"] == "local"}
        assert stranded == self.LOCAL_BY_DESIGN

    def test_every_code_a_refusal_can_carry_has_a_status(self):
        assert set(control.CODES) <= set(_STATUS_BY_CODE)


class TestTheLedgerIsTrue:
    """`Docs/Architecture/control-plane.md` carries a table of every module,
    every operation, and a star on the ones that stay local. The charter's
    rule is that documentation which lies is worse than none — so the table is
    read back and compared against the plane itself, rather than trusted to
    have been updated."""

    LEDGER = Path(__file__).resolve().parent.parent / "Docs" / "Architecture" \
        / "control-plane.md"

    def _table(self) -> dict:
        r"""``{module: {operation: (reach, background)}}`` as the document claims.

        Three marks, outside the backticks and escaped for markdown: ``\*`` for
        an operation that needs the ``govern`` capability, ``~`` for one that
        travels as a job, ``°`` for one that never leaves this machine. Two
        may be on one operation — installing a release is a decision *and*
        four hundred seconds."""
        rows, inside = {}, False
        for line in self.LEDGER.read_text().splitlines():
            if line.startswith("| Module | Operations |"):
                inside = True
                continue
            if inside and not line.startswith("|"):
                break
            if not inside or line.startswith("|---"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) < 2:
                continue
            module = cells[0].split("`")[1]
            operations = {}
            for word in cells[1].split():
                if not word.startswith("`"):
                    continue
                marks = word.replace("\\*", "*").split("`")[-1]
                name = word.split("`")[1]
                reach = ("govern" if "*" in marks
                         else "local" if "°" in marks else "remote")
                operations[name] = (reach, "~" in marks)
            rows.setdefault(module, {}).update(operations)
        return rows

    def test_every_operation_is_in_the_table_with_the_right_reach(self):
        plane = control.build(control.Context(node=None))
        claimed = self._table()
        assert claimed, "the ledger's table could not be read"
        real = {}
        for module in plane.catalogue():
            real.setdefault(module["module"], {}).update(
                {row["name"]: (row["reach"], row["background"])
                 for row in module["operations"]})
        for name, operations in real.items():
            assert name in claimed, f"{name} is not in the ledger"
            for operation_name, reach in operations.items():
                assert operation_name in claimed[name], \
                    f"{name}.{operation_name} is not in the ledger"
                assert claimed[name][operation_name] == reach, (
                    f"{name}.{operation_name} is {reach}, the ledger says "
                    f"{claimed[name][operation_name]}")
        for name in claimed:
            assert name in real, f"the ledger names {name}, which does not exist"

    def test_the_bounds_the_ledger_quotes_are_the_bounds(self):
        quoted = self.LEDGER.read_text()
        # The table quotes kilobytes, so the figures are read back in the same
        # units the reader sees. This caught the first drift the moment it was
        # written: the ledger still said 16 kB after a certificate made the
        # frame 24.
        assert f"| `frame.MAX_FRAME` | {frame_mod.MAX_FRAME // 1024} kB |" in quoted
        assert f"| `frame.MAX_REPLY` | {frame_mod.MAX_REPLY // 1024} kB |" in quoted
        assert f"| `plane.REMOTE_BUDGET` | {REMOTE_BUDGET:g} s |" in quoted
        assert (f"| `params.MAX_HEX` | {params_mod.MAX_HEX} |") in quoted
        assert (f"| `params.MAX_PASTED` | {params_mod.MAX_PASTED // 1024} kB |") in quoted
        assert (f"| `params.MAX_NODES` | {params_mod.MAX_NODES} |") in quoted
        assert (f"| `params.MAX_SECRET` | {params_mod.MAX_SECRET} |") in quoted


class TestChannels:
    def test_the_local_channel_goes_through_the_frame(self):
        chan = control.LocalChannel(_plane())
        assert json.loads(chan.send(control.encode(
            {"v": 1, "id": "z", "op": "sample.read"})))["result"] == {"value": 7}

    def test_a_relay_that_fails_is_unavailable_not_a_refusal(self):
        def broken(node_hex, raw):
            raise OSError("the mesh ate it")

        reply = control.RemoteChannel("ab" * 20, broken).call("sample.read")
        assert reply.ok is False and reply.code == "unavailable"

    def test_a_relay_that_answers_nonsense_never_crashes_the_caller(self):
        for answer in (None, "", b"not json", b'{"ok": true}', 7):
            chan = control.RemoteChannel("ab" * 20, lambda n, r, a=answer: a)
            reply = chan.call("sample.read")
            assert isinstance(reply.ok, bool)

    def test_the_relay_carries_the_frame_it_was_given(self):
        seen = {}

        def relay(node_hex, raw):
            seen["node"], seen["frame"] = node_hex, json.loads(raw)
            return control.encode({"v": 1, "id": seen["frame"]["id"], "ok": True,
                                   "result": {"from": "over there"}})

        reply = control.RemoteChannel("CD" * 20, relay).call(
            "sample.read", {"a": 1}, "7")
        assert seen["node"] == "cd" * 20
        assert seen["frame"]["op"] == "sample.read"
        assert reply.result == {"from": "over there"}


# --------------------------------------------------------------------------
# The built-in modules, over a node.
# --------------------------------------------------------------------------

class _FakeNode:
    """Enough of a node for the modules that only read it."""

    pseudo = ""

    class _Id:
        raw = bytes(range(20))

    id = _Id()

    def __init__(self) -> None:
        self.trace = _FakeTrace()

    def set_pseudo(self, wanted):
        from src.pseudo import canonical
        self.pseudo = canonical(wanted)
        return self.pseudo

    def find_pseudo(self, query, limit=20):
        return [{"pseudo": self.pseudo, "id": self.id.raw.hex()}] if self.pseudo else []


class _FakeTrace:
    def __init__(self) -> None:
        self.started = None

    def start(self, *, seconds, events, names=None):
        self.started = (seconds, events)
        return {"running": True, "seconds": seconds, "capacity": events}

    def stop(self):
        return {"running": False}

    def clear(self):
        self.started = None

    def status(self):
        return {"running": False}

    def summary(self):
        return {"rows": []}

    def events(self, limit=0):
        return []

    def export(self):
        return {"format": "nmesh-trace-1"}


def _built(node, config_path="", changes=None):
    context = control.Context(node=node, loop=asyncio.get_event_loop(),
                              config_path=config_path, changes=changes)
    return control.build(context)


class TestBuiltInModules:
    async def test_the_name_is_read_and_written_through_the_plane(self):
        node = _FakeNode()
        chan = control.LocalChannel(_built(node))
        assert chan.call("pseudo.get").result["max"]
        # From a thread, like the console's server: an operation that touches
        # the node marshals onto its loop and waits, so calling it *from* that
        # loop is refused outright rather than hanging (`Context.call`).
        saved = await asyncio.to_thread(chan.call, "pseudo.save",
                                        {"pseudo": "  Ada  "})
        assert saved.result["pseudo"] == "Ada"
        assert node.pseudo == "Ada"
        # A number is not a name: the plane does not repair a value into one.
        assert chan.call("pseudo.save", {"pseudo": 42}).ok is False
        on_the_loop = chan.call("pseudo.save", {"pseudo": "Grace"})
        assert on_the_loop.ok is False and node.pseudo == "Ada"

    async def test_a_name_the_mesh_refuses_is_refused_here(self):
        chan = control.LocalChannel(_built(_FakeNode()))
        for bad in ("x" * 60, "ali‮ce", "bo​b"):
            reply = await asyncio.to_thread(chan.call, "pseudo.save",
                                            {"pseudo": bad})
            assert reply.ok is False and reply.code == "bad_request"

    async def test_the_trace_clamps_what_it_owns(self):
        from src import trace as trace_mod
        node = _FakeNode()
        chan = control.LocalChannel(_built(node))
        chan.call("trace.set", {"action": "start", "seconds": 10 ** 9,
                                "events": 10 ** 9})   # the trace is in-process
        seconds, events = node.trace.started
        assert seconds <= trace_mod.MAX_SECONDS and events <= trace_mod.MAX_EVENTS
        assert chan.call("trace.set", {"action": "sideways"}).ok is False

    async def test_the_configuration_is_read_and_written_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "nmesh.conf")
            chan = control.LocalChannel(_built(_FakeNode(), config_path=path))
            assert chan.call("config.get").result["available"] is True
            assert chan.call("config.save", {"settings": {"fleet": True}}).result["saved"]
            refused = chan.call("config.save", {"settings": {"console_port": 99999}})
            assert refused.ok is False and refused.detail["rejected"]
            # A refused value writes nothing: the file still says what it said.
            assert "99999" not in open(path).read()

    async def test_a_node_with_no_configuration_file_says_so(self):
        chan = control.LocalChannel(_built(_FakeNode()))
        assert chan.call("config.get").result["available"] is False
        conflict = chan.call("config.save", {"settings": {"fleet": True}})
        assert conflict.ok is False and conflict.code == "conflict"

    async def test_what_has_moved_is_a_pull_as_well_as_a_stream(self):
        from src.webconsole import _Changes
        book = _Changes()
        chan = control.LocalChannel(_built(_FakeNode(), changes=book))
        first = chan.call("control.changes", {"since": 0}).result
        assert first["available"] is True and first["topics"] == []
        book.note("links")
        book.note("nodes")
        second = chan.call("control.changes", {"since": first["seq"]}).result
        assert sorted(second["topics"]) == ["links", "nodes"]
        # Asking again from the new sequence says nothing moved since.
        assert chan.call("control.changes",
                         {"since": second["seq"]}).result["topics"] == []

    async def test_a_node_that_is_not_running_is_unavailable_not_a_crash(self):
        # No loop bound: every operation that needs the node must answer, and
        # answer honestly. This is the shape a console gets during shutdown.
        plane = control.build(control.Context(node=_FakeNode()))
        reply = await asyncio.to_thread(
            control.LocalChannel(plane).call, "pseudo.search", {"query": "a"})
        assert reply.ok is False and reply.code == "unavailable"


class TestAppsOnTheChannel:
    """An app is reached through the plane, and its reach is its own to declare."""

    class _Bridge:
        API = (
            app_api.operation("look", "A read anybody may ask for",
                              [app_api.param("node", "node")], remote=True),
            app_api.operation("touch", "An action that stays at home",
                              [app_api.param("node", "node")], changes=True),
        )

        def api_look(self, node):
            return {"saw": node}

        def api_touch(self, node):
            return {"touched": node}

    class _Host:
        def __init__(self, bridges):
            self._bridges = bridges

        def running(self):
            return list(self._bridges)

        def bridge(self, name):
            return self._bridges.get(name)

    def _plane_over(self, bridges):
        host = self._Host(bridges)
        context = control.Context(node=_FakeNode(),
                                  api=lambda: app_api.AppAPI(host))
        return control.build(context)

    def test_an_app_operation_is_reached_through_the_plane(self):
        chan = control.LocalChannel(self._plane_over({"demo": self._Bridge()}))
        reply = chan.call("apps.call", {"app": "demo", "op": "look",
                                        "args": {"node": "ab" * 20}})
        assert reply.result["result"] == {"saw": "ab" * 20}

    def test_what_an_app_did_not_declare_remote_stays_at_home(self):
        plane = self._plane_over({"demo": self._Bridge()})
        here = control.LocalChannel(plane)
        there = control.LocalChannel(plane, Origin.REMOTE)
        assert here.call("apps.call", {"app": "demo", "op": "touch",
                                       "args": {"node": "ab" * 20}}).ok
        refused = there.call("apps.call", {"app": "demo", "op": "touch",
                                           "args": {"node": "ab" * 20}})
        assert refused.ok is False and refused.code == "refused"
        # And the one that says so travels.
        assert there.call("apps.call", {"app": "demo", "op": "look",
                                        "args": {"node": "ab" * 20}}).ok

    def test_govern_says_nothing_about_an_apps_operations(self):
        """`govern` is a grant about trust. It reached every operation an app
        declared, the ones it kept at home included, because the gate asked "is
        this the plain remote console?" and answered yes to everybody else."""
        plane = self._plane_over({"demo": self._Bridge()})
        there = control.LocalChannel(plane, Origin.GOVERN)
        refused = there.call("apps.call", {"app": "demo", "op": "touch",
                                           "args": {"node": "ab" * 20}})
        assert refused.ok is False and refused.code == "refused"
        offered = there.call("apps.catalogue").result["apps"][0]["operations"]
        assert [row["name"] for row in offered] == ["look"]

    def test_the_apps_grant_reaches_what_an_app_kept_at_home(self):
        plane = self._plane_over({"demo": self._Bridge()})
        for origin in (Origin.REMOTE_APPS, Origin.GOVERN_APPS, Origin.FULL):
            there = control.LocalChannel(plane, origin)
            assert there.call("apps.call", {"app": "demo", "op": "touch",
                                            "args": {"node": "ab" * 20}}).ok, origin

    def test_the_catalogue_hides_what_that_console_cannot_call(self):
        plane = self._plane_over({"demo": self._Bridge()})
        here = control.LocalChannel(plane).call("apps.catalogue").result
        there = control.LocalChannel(plane, Origin.REMOTE).call(
            "apps.catalogue").result

        def names(answer):
            return {op["name"] for entry in answer["apps"]
                    for op in entry["operations"]}

        assert names(here) == {"look", "touch"}
        assert names(there) == {"look"}

    def test_an_app_that_is_not_running_does_not_exist(self):
        chan = control.LocalChannel(self._plane_over({}))
        gone = chan.call("apps.call", {"app": "demo", "op": "look",
                                       "args": {"node": "ab" * 20}})
        assert gone.ok is False and gone.code == "not_found"
        # Naming nothing is a malformed call, not a missing one.
        empty = chan.call("apps.call", {"app": "", "op": ""})
        assert empty.ok is False and empty.code == "bad_request"

    def test_an_undeclared_operation_is_not_reachable_by_its_method_name(self):
        chan = control.LocalChannel(self._plane_over({"demo": self._Bridge()}))
        for op in ("api_look", "__init__", "nope"):
            reply = chan.call("apps.call", {"app": "demo", "op": op,
                                            "args": {"node": "ab" * 20}})
            assert reply.ok is False, op

    def test_the_built_in_apps_declare_what_may_travel(self):
        # Pinned, because widening it is a security change: chat's operations
        # are somebody's conversations and fleet's actions would make a managed
        # node a way to reach the nodes it manages.
        from src.apps.chat_web import ChatBridge
        from src.apps.fleet_web import FleetBridge

        def remotes(bridge):
            return {entry["name"] for entry in bridge.API if entry.get("remote")}

        assert remotes(ChatBridge) == set()
        assert remotes(FleetBridge) == {"relation"}


class TestStore:
    """Apps somebody else wrote."""

    class _Node:
        pseudo = ""

        class _Id:
            raw = bytes(range(20))

        id = _Id()

        def __init__(self):
            self.did = []

        def store_overview(self):
            return {"catalog": [{"app_id": "aa", "name": "one", "ts": 2},
                                {"app_id": "bb", "name": "two", "ts": 1}],
                    "installed": []}

        def installed_list(self):
            return [{"app_id": "aa", "name": "one"}]

        async def install_app(self, app_id):
            self.did.append(("install", app_id))
            return {"app_id": app_id} if app_id == "aa" else None

        async def update_app(self, app_id):
            return None

        def uninstall_app(self, app_id):
            return app_id == "aa"

    def _channel(self, node, origin=Origin.LOCAL):
        return control.LocalChannel(control.build(control.Context(
            node=node, loop=asyncio.get_event_loop())), origin)

    async def test_an_app_is_managed_from_the_console_that_manages_the_node(self):
        node = self._Node()
        there = self._channel(node, Origin.REMOTE)
        assert (await asyncio.to_thread(there.call, "store.install",
                                        {"app": "aa"})).ok
        assert node.did[-1] == ("install", "aa")
        # An app is not the node's own program: installing one writes a
        # directory beside it, and that is what managing a machine means.
        assert (await asyncio.to_thread(there.call, "store.overview")).ok

    async def test_an_app_nobody_offers_is_not_found_and_no_name_is_a_mistake(self):
        channel = self._channel(self._Node())
        missing = await asyncio.to_thread(channel.call, "store.install",
                                          {"app": "zz"})
        assert missing.ok is False and missing.code == "not_found"
        empty = await asyncio.to_thread(channel.call, "store.install",
                                        {"app": ""})
        assert empty.ok is False and empty.code == "bad_request"

    async def test_the_catalogue_is_paged_and_sorted_where_the_list_is(self):
        page = (await asyncio.to_thread(self._channel(self._Node()).call,
                                        "store.list",
                                        {"scope": "catalog", "limit": 1})).result
        assert page["total"] == 2 and len(page["items"]) == 1
        # Newest first, by the node's own timestamp.
        assert page["items"][0]["app_id"] == "aa"
        bad = await asyncio.to_thread(self._channel(self._Node()).call,
                                      "store.list", {"scope": "everything"})
        assert bad.ok is False and bad.code == "bad_request"


class _Networked:
    """What the ``join``, ``invite`` and ``members`` modules ask of a node."""

    def __init__(self):
        self.did = []
        self._transport_manager = register_all(TransportManager())

    def _said(self, name):
        def call(*args, **kwargs):
            self.did.append((name, args, kwargs))
            return {"ok": True}
        return call

    def _awaited(self, name):
        said = self._said(name)

        async def call(*args, **kwargs):
            return said(*args, **kwargs)
        return call

    def __getattr__(self, name):
        if name in ("read_invitation", "join_network", "join_status",
                    "network_falls_with"):
            return self._said(name)
        if name in ("create_network", "ban_member", "accept_member",
                    "change_authority", "commit_v2"):
            return self._awaited(name)
        raise AttributeError(name)

    def network_status(self):
        return {"adopted": True, "may_invite": True}

    def invitations(self):
        return [{"id": "aa"}]

    def invitation_hosts(self):
        return [{"key": "ab" * 32}]

    def set_invitation_hosts(self, keys):
        self.did.append(("set_invitation_hosts", (keys,), {}))

    def withdraw_invitation(self, ident):
        return False

    def adopt_network(self, net):
        raise NotAllowed("no such network was offered")

    def forget_network(self):
        self.did.append(("forget_network", (), {}))

    def forget_commit(self, node):
        self.did.append(("forget_commit", (node,), {}))

    async def create_invitation(self, form, **how):
        self.did.append(("create_invitation", (form,), how))
        if form == "short":
            raise CannotInvite("no_witness", "no other node could check")
        return {"id": "aa", "form": form, "text": self.text}

    text = "nmesh2:abc;"


class TestJoiningAndTheNetwork:
    def _ask(self, node, op, params=None, origin=Origin.LOCAL):
        channel = control.LocalChannel(control.build(control.Context(
            node=node, loop=asyncio.get_event_loop())), origin)
        return asyncio.to_thread(channel.call, op, params or {})

    def test_joining_travels_and_letting_in_needs_the_second_grant(self):
        plane = control.build(control.Context(node=None))

        def reach(origin):
            return {module["module"]: {row["name"] for row in module["operations"]}
                    for module in plane.catalogue(origin)}
        remote, govern = reach(Origin.REMOTE), reach(Origin.GOVERN)
        assert remote["join"] == {"read", "start", "status"}
        assert "invite" not in remote
        assert remote["members"] == {"status", "list", "falls_with"}
        assert govern["invite"] == {"create", "list", "withdraw", "hosts",
                                    "set_hosts"}
        assert {"create", "ban", "authority"} <= govern["members"]

    async def test_a_pasted_text_reaches_the_node_as_it_was(self):
        node = _Networked()
        text = "> Hello,\n> nmesh2:AbC+-\n> dE;\n\nSee you\t!" + "é" * 40
        assert (await self._ask(node, "join.read", {"text": text})).ok
        assert (await self._ask(node, "join.start", {"text": text})).ok
        assert (await self._ask(node, "join.start",
                                {"text": text, "confirmed": True})).ok
        assert node.did == [("read_invitation", (text,), {}),
                            ("join_network", (text,), {"confirmed": False}),
                            ("join_network", (text,), {"confirmed": True})]

    @pytest.mark.parametrize("bad", [None, 7, ["a"], {"a": 1}, "a\x00b",
                                     "x" * (params_mod.MAX_PASTED + 1)])
    async def test_what_is_not_a_text_never_reaches_the_node(self, bad):
        node = _Networked()
        for op in ("join.read", "join.start"):
            reply = await self._ask(node, op, {"text": bad})
            assert reply.ok is False and reply.code == "bad_request"
        assert node.did == []

    async def test_an_unusable_text_is_an_answer_and_not_a_refusal(self):
        """Against the node's own reading, which needs no node."""
        class Reader:
            read_invitation = staticmethod(MeshNode.read_invitation)
        for text, why in (("", "empty"), ("nmesh3:zz;", "newer"),
                          ("nmesh2:zz", "cut"), ("nmesh-join:abc", "old")):
            reply = await self._ask(Reader(), "join.read", {"text": text})
            assert reply.ok is True
            assert (reply.result["ok"], reply.result["why"]) == (False, why)

    async def test_an_invitation_comes_with_its_picture_when_one_fits(self):
        node = _Networked()
        made = await self._ask(node, "invite.create", {
            "form": "long", "seconds": 600, "lan": True, "label": "Ana"})
        assert made.result["text"] == node.text
        assert made.result["qr_svg"].startswith("<svg")
        assert node.did == [("create_invitation", ("long",), {
            "label": "Ana", "seconds": 600, "lan": True, "addresses": ()})]
        node.text = "nmesh2:" + "a" * 8000 + ";"
        made = await self._ask(node, "invite.create", {"form": "long"})
        assert made.ok and made.result["qr_svg"] == ""
        assert node.did[-1][2]["seconds"] is None       # the node's own default

    async def test_a_node_that_cannot_invite_says_why(self):
        reply = await self._ask(_Networked(), "invite.create", {"form": "short"})
        assert (reply.ok, reply.code) == (False, "conflict")
        assert reply.detail == {"why": "no_witness"}
        for bad in ("medium", "", None):
            reply = await self._ask(_Networked(), "invite.create", {"form": bad})
            assert reply.code == "bad_request"

    async def test_the_invitations_and_who_answers_them(self):
        node = _Networked()
        assert (await self._ask(node, "invite.list")).result == {
            "invitations": [{"id": "aa"}], "may_invite": True}
        assert (await self._ask(node, "invite.withdraw",
                                {"id": "ab" * 16})).result == {"withdrawn": False}
        hosts = await self._ask(node, "invite.set_hosts", {"keys": ["AB" * 32]})
        assert hosts.result == {"hosts": [{"key": "ab" * 32}], "total": 1}
        assert node.did == [("set_invitation_hosts", (["ab" * 32],), {})]

    @pytest.mark.parametrize("bad", [
        "ab" * 32, ["ab"], ["zz" * 32], [7], [None], ["ab" * 20 + "\n"],
        [["ab" * 32]], {"a": 1}, None, ["%040x" % n for n in range(17)]])
    async def test_a_list_of_machines_is_one(self, bad):
        node = _Networked()
        reply = await self._ask(node, "invite.set_hosts", {"keys": bad})
        if bad == ["ab" * 20 + "\n"]:           # what surrounds an id is not it
            assert reply.ok and node.did[0][1] == (["ab" * 20],)
            return
        assert reply.ok is False and reply.code == "bad_request", reply
        assert node.did == []

    async def test_only_what_was_given_changes_the_authority(self):
        node, key = _Networked(), "ab" * 32
        await self._ask(node, "members.authority", {"designate": [key]})
        await self._ask(node, "members.authority",
                        {"name": "Home", "legacy_allowed": False})
        assert [kwargs for _name, _args, kwargs in node.did] == [
            {"designate": [key]}, {"name": "Home", "legacy_allowed": False}]
        reply = await self._ask(node, "members.authority", {"name": ""})
        assert reply.code == "bad_request" and len(node.did) == 2

    async def test_every_decision_reaches_the_node_method_it_names(self):
        node, one = _Networked(), "cd" * 20
        for op, params, expected in (
                ("create", {"name": "Home", "members": [one]},
                 ("create_network", ("Home", [one]), {})),
                ("ban", {"node": one, "reason": 2}, ("ban_member", (one, 2), {})),
                ("unban", {"node": one}, ("ban_member", (one,), {"lift": True})),
                ("accept", {"node": one}, ("accept_member", (one,), {})),
                ("falls_with", {"node": one}, ("network_falls_with", (one,), {})),
                ("commit", {"on": False}, ("commit_v2", (False,), {})),
                ("forget_commit", {"node": one}, ("forget_commit", (one,), {})),
                ("leave", {}, ("forget_network", (), {}))):
            assert (await self._ask(node, "members." + op, params)).ok, op
            assert node.did[-1] == expected

    async def test_a_whole_network_never_has_to_fit_in_one_answer(self):
        """Thousands of machines: counted, shown by the page, and found."""
        def row(n, name=""):
            return {"key": "%064x" % n, "node": ("%064x" % n)[:40], "name": name,
                    "role": "root" if n == 1 else "member", "self": n == 3999,
                    "retired": False, "committed": False, "expires_at": 1_900_000_000}
        node, rows = _Networked(), [row(n, f"machine {n}") for n in range(1, 4001)]
        node.network_status = lambda: {
            "adopted": True, "may_invite": True, "members": list(rows), "bans": rows[:700],
            "known": rows[:300], "not_ready": [r["key"] for r in rows],
            "unrecognised": []}
        assert len(json.dumps(rows)) > frame_mod.MAX_REPLY
        status = (await self._ask(node, "members.status")).result
        assert len(json.dumps(status)) < frame_mod.MAX_REPLY / 10
        assert status["counts"] == {"members": 4000, "bans": 700, "known": 300,
                                    "not_ready": 4000, "unrecognised": 0}
        assert [r["node"] for r in status["officers"]] == [rows[0]["node"]]
        assert status["own"] == rows[3998]
        assert status["not_ready"][0]["name"] == "machine 1"
        seen = []
        while len(seen) < 4000:
            page = (await self._ask(node, "members.list", {
                "offset": len(seen), "limit": listing_mod.MAX_LIMIT})).result
            assert page["total"] == 4000 and len(page["rows"]) == listing_mod.MAX_LIMIT
            seen += page["rows"]
        assert seen == rows
        for of, query, total in (("members", "MACHINE 4000", 1), ("bans", "", 700),
                                 ("members", rows[41]["key"], 1), ("known", "zz", 0),
                                 ("not_ready", "machine 399", 11)):
            page = (await self._ask(node, "members.list", {"of": of, "query": query})).result
            assert page["total"] == total, (of, query)
        assert (await self._ask(node, "members.list", {"of": "offers"})).code == "bad_request"

    async def test_the_address_of_an_invitation_may_be_given_by_hand(self):
        node = _Networked()
        for given, reaches in (("", ()), ("203.0.113.5", ("tcp://203.0.113.5:9000",)),
                               ("203.0.113.5:9443, tcp://198.51.100.7:9000",
                                ("tcp://203.0.113.5:9443", "tcp://198.51.100.7:9000")),
                               ("home.example:9001", ("tcp://home.example:9001",)),
                               ("[2001:db8::1]:9000", ("tcp://[2001:db8::1]:9000",))):
            reply = await self._ask(node, "invite.create",
                                    {"form": "long", "addresses": given})
            assert reply.ok, (given, reply)
            assert node.did[-1][2]["addresses"] == reaches
        did = len(node.did)
        for bad in ("127.0.0.1:9000", "0.0.0.0", "[ff02::1]:9000", "203.0.113.5:0",
                    "203.0.113.5:99999", "not an address", "http://203.0.113.5/", "[::1]:9000",
                    "203.0.113", "home.example..", "tcp://home:9000", "home.example:x",
                    " ".join(f"203.0.113.{n}" for n in range(1, 6))):
            reply = await self._ask(node, "invite.create", {"form": "long", "addresses": bad})
            assert (reply.code, (reply.detail or {}).get("why")) == ("conflict", "address"), (
                bad, reply)
        assert len(node.did) == did

    async def test_what_the_rules_forbid_is_a_conflict_in_their_own_words(self):
        reply = await self._ask(_Networked(), "members.adopt", {"net": "ab" * 32})
        assert reply.detail == {"why": "failed"}        # it gave no closer reason
        assert (reply.code, reply.error) == ("conflict",
                                             "no such network was offered")

    async def test_on_a_real_node(self):
        node = MeshNode(transport_manager=make_manager())
        try:
            before = await self._ask(node, "invite.create", {"form": "long"})
            assert before.detail == {"why": "no_network"}
            long_name = await self._ask(node, "members.create", {"name": "n" * 200})
            assert (long_name.code, long_name.detail) == ("conflict", {"why": "name"})
            assert (await self._ask(node, "members.create", {"name": "Home"})).ok
            status = (await self._ask(node, "members.status")).result
            assert status["name"] == "Home" and status["is_root"]
            again = await self._ask(node, "members.create", {"name": "Other"})
            assert again.code == "conflict"
            assert (await self._ask(node, "members.leave")).ok
            assert not (await self._ask(node, "members.status")).result["adopted"]
        finally:
            await node.stop()


class TestPackagesAndKeys:
    """The directory, and the keys this node can sign with."""

    class _Node:
        pseudo = ""

        class _Id:
            raw = bytes(range(20))

        id = _Id()

        def __init__(self):
            self.asked = []
            self.records = {"ab" * 20: {"id": "ab" * 20, "name": "thing"}}

        def find_packages(self, query, limit=20):
            self.asked.append(("local", query))
            return [{"name": "thing"}] if query in "thing" else []

        async def search_packages(self, query):
            self.asked.append(("wide", query))
            return [{"name": "thing", "from": "the network"}]

        async def packages_of(self, node, wide=False):
            self.asked.append(("of", node, wide))
            return []

        def package_entry(self, record):
            return self.records.get(record)

        def key_share_overview(self):
            return {"keys": [], "incoming": [], "outgoing": []}

        def create_publisher_key(self, passphrase, label=""):
            self.asked.append(("create", passphrase, label))
            return {"id": "cc" * 20, "label": label}

        def forget_publisher_key(self, key):
            return False

        def refuse_publisher_key(self, offer):
            return False

    def _channel(self, node, origin=Origin.LOCAL):
        return control.LocalChannel(control.build(control.Context(
            node=node, loop=asyncio.get_event_loop())), origin)

    async def test_asking_this_node_and_asking_the_network_are_two_operations(self):
        node = self._Node()
        channel = self._channel(node)
        assert (await asyncio.to_thread(channel.call, "packages.search",
                                        {"query": "thing"})).result["wide"] is False
        assert (await asyncio.to_thread(channel.call, "packages.lookup",
                                        {"query": "thing"})).result["wide"] is True
        assert node.asked == [("local", "thing"), ("wide", "thing")]
        # And a console managing this node gets the cheap one only: a Kademlia
        # round does not fit what the relay carries.
        there = self._channel(node, Origin.REMOTE)
        assert (await asyncio.to_thread(there.call, "packages.search",
                                        {"query": "thing"})).ok
        refused = await asyncio.to_thread(there.call, "packages.lookup",
                                          {"query": "thing"})
        assert refused.ok is False and refused.code == "refused"

    async def test_a_lookup_asks_one_question(self):
        channel = self._channel(self._Node())
        for params in ({}, {"query": "thing", "node": "ab" * 20}):
            reply = await asyncio.to_thread(channel.call, "packages.lookup",
                                            params)
            assert reply.ok is False and reply.code == "bad_request", params

    async def test_a_record_this_node_does_not_hold_is_not_found(self):
        channel = self._channel(self._Node())
        assert (await asyncio.to_thread(channel.call, "packages.entry",
                                        {"record": "ab" * 20})).ok
        missing = await asyncio.to_thread(channel.call, "packages.entry",
                                          {"record": "cd" * 20})
        assert missing.ok is False and missing.code == "not_found"

    async def test_installing_and_pinning_are_confirmed_and_local(self):
        node = self._Node()
        here, there = self._channel(node), self._channel(node, Origin.REMOTE)
        for op in ("install", "trust"):
            unconfirmed = await asyncio.to_thread(
                here.call, "packages." + op,
                {"record": "ab" * 20, "confirm": False})
            assert unconfirmed.ok is False and unconfirmed.code == "bad_request"
            refused = await asyncio.to_thread(
                there.call, "packages." + op,
                {"record": "ab" * 20, "confirm": True})
            assert refused.ok is False and refused.code == "refused", op

    async def test_only_the_key_overview_travels(self):
        node = self._Node()
        plane = control.build(control.Context(node=node,
                                              loop=asyncio.get_event_loop()))
        remote = {row["name"] for module in plane.catalogue(Origin.REMOTE)
                  for row in module["operations"] if module["module"] == "keys"}
        # A passphrase is typed at the machine that will hold the key.
        assert remote == {"overview"}
        there = control.LocalChannel(plane, Origin.REMOTE)
        for op, params in (("create", {"passphrase": "x"}),
                           ("adopt", {"path": "/tmp/k", "passphrase": "x"}),
                           ("forget", {"key": "ab" * 20, "confirm": True})):
            reply = await asyncio.to_thread(there.call, "keys." + op, params)
            assert reply.ok is False and reply.code == "refused", op

    async def test_a_key_passphrase_reaches_the_node_as_typed(self):
        node = self._Node()
        channel = self._channel(node)
        reply = await asyncio.to_thread(channel.call, "keys.create",
                                        {"passphrase": " kept as typed ",
                                         "label": "  a label  "})
        assert reply.ok is True
        assert node.asked[-1] == ("create", " kept as typed ", "a label")

    async def test_what_this_node_does_not_hold_cannot_be_forgotten(self):
        channel = self._channel(self._Node())
        for op, params in (("forget", {"key": "ab" * 20, "confirm": True}),
                           ("refuse", {"offer": "ab" * 20})):
            reply = await asyncio.to_thread(channel.call, "keys." + op, params)
            assert reply.ok is False and reply.code == "not_found", op


class TestReleases:
    """The node's own code: what travels, what does not, and what a refusal
    says. The most sensitive surface on the plane, and the one where almost
    nothing is reachable from another operator's console."""

    class _Node:
        pseudo = ""

        class _Id:
            raw = bytes(range(20))

        id = _Id()

        def __init__(self):
            self.pinned = {}
            self.published = None

        def release_overview(self):
            return {"releases": [], "publishers": list(self.pinned)}

        def trust_publisher(self, key_hex, name="", auto=False, endorsed=False):
            self.pinned[key_hex] = {"name": name, "auto": auto,
                                     "endorsed": endorsed}
            return {"id": key_hex[:40], "name": name}

        def untrust_publisher(self, publisher):
            return self.pinned.pop(publisher, None) is not None

        def set_publisher_auto(self, publisher, auto):
            return False

        def set_publisher_endorsed(self, publisher, endorsed):
            return False

        def publisher_key_path(self, key_id):
            return None

        async def publish_release(self, *, notes, key_path, passphrase):
            self.published = {"notes": notes, "passphrase": passphrase}
            return {"version": "9.9.9", "files": 3, "package_bytes": 10}

    def _plane(self, node):
        return control.build(control.Context(
            node=node, loop=asyncio.get_event_loop(), restart=lambda: False))

    async def test_deciding_what_this_node_runs_needs_the_second_grant(self):
        """`manage` is "drive this console"; it was never "choose what program
        this machine is allowed to become". So a console holding only that sees
        the reads, and a console a human also granted `govern` sees the rest."""
        plane = self._plane(self._Node())

        def offered(origin):
            return {row["name"] for module in plane.catalogue(origin)
                    for row in module["operations"]
                    if module["module"] == "releases"}

        assert offered(Origin.REMOTE) == {"overview", "check"}
        assert offered(Origin.GOVERN) == offered(Origin.LOCAL)
        channel = control.LocalChannel(plane, Origin.REMOTE)
        for op in ("trust", "untrust", "auto", "endorse", "publish", "install",
                   "apply"):
            reply = await asyncio.to_thread(channel.call, "releases." + op, {})
            assert reply.ok is False and reply.code == "refused", op
        assert (await asyncio.to_thread(channel.call, "releases.overview")).ok

    async def test_what_does_not_fit_the_relay_is_offered_as_a_job(self):
        """And says so, rather than timing out in the middle and telling the
        operator nothing — which is what these used to do."""
        plane = self._plane(self._Node())
        channel = control.LocalChannel(plane, Origin.GOVERN)
        reply = await asyncio.to_thread(
            channel.call, "releases.install", {"release": "x", "confirm": True})
        assert reply.ok is False and reply.code == "refused"
        assert reply.detail.get("background") is True
        assert reply.detail.get("job") == "releases.install"

    async def test_a_passphrase_is_not_trimmed(self):
        node = self._Node()
        channel = control.LocalChannel(self._plane(node))
        reply = await asyncio.to_thread(
            channel.call, "releases.publish",
            {"notes": "  a note  ", "passphrase": "  spaces matter  "})
        assert reply.ok is True
        # The note is a label and is trimmed; the passphrase is the passphrase.
        assert node.published == {"notes": "a note",
                                  "passphrase": "  spaces matter  "}

    async def test_a_key_is_hex_before_the_node_sees_it(self):
        node = self._Node()
        channel = control.LocalChannel(self._plane(node))
        for bad in ("zz", "abc", 7, None, ""):
            reply = await asyncio.to_thread(channel.call, "releases.trust",
                                            {"key": bad})
            assert reply.ok is False and reply.code == "bad_request", bad
        assert node.pinned == {}
        good = await asyncio.to_thread(channel.call, "releases.trust",
                                       {"key": "ab" * 32, "name": "me"})
        assert good.ok and node.pinned["ab" * 32]["name"] == "me"

    async def test_what_is_not_pinned_cannot_be_unpinned_or_armed(self):
        channel = control.LocalChannel(self._plane(self._Node()))
        for op, params in (("untrust", {"publisher": "ab" * 20}),
                           ("auto", {"publisher": "ab" * 20, "auto": True}),
                           ("endorse", {"publisher": "ab" * 20,
                                        "endorsed": True})):
            reply = await asyncio.to_thread(channel.call, "releases." + op,
                                            params)
            assert reply.ok is False and reply.code == "not_found", op

    async def test_installing_needs_the_confirmation_and_the_name(self):
        channel = control.LocalChannel(self._plane(self._Node()))
        for params in ({"release": "", "confirm": True},
                       {"release": "abc", "confirm": False}):
            reply = await asyncio.to_thread(channel.call, "releases.install",
                                            params)
            assert reply.ok is False and reply.code == "bad_request", params

    async def test_a_version_nobody_offers_any_more_is_refused(self, monkeypatch):
        from src import updater
        channel = control.LocalChannel(self._plane(self._Node()))
        monkeypatch.setattr(updater, "updatable", lambda: (True, ""))

        async def moved_on(branch=None):
            return {"latest": "2.0.0", "available": True}

        monkeypatch.setattr(updater, "check", moved_on)
        reply = await asyncio.to_thread(channel.call, "releases.apply",
                                        {"version": "1.0.0", "confirm": True})
        # A tab left open for an hour must not install something nobody looked
        # at, so the mismatch is a conflict rather than a silent upgrade.
        assert reply.ok is False and reply.code == "conflict"
        assert "2.0.0" in reply.error

    async def test_github_not_answering_is_an_answer(self, monkeypatch):
        from src import updater
        channel = control.LocalChannel(self._plane(self._Node()))

        async def unreachable(branch=None):
            raise updater.UpdateError("github is not answering")

        monkeypatch.setattr(updater, "check", unreachable)
        reply = await asyncio.to_thread(channel.call, "releases.check")
        # The page has to show it next to the version that is running, so it
        # comes back as a result rather than as a refusal.
        assert reply.ok is True
        assert "not answering" in reply.result["error"]
        assert reply.result["current"] == updater.__version__


class TestTheNodeTable:
    """The list every page reads, and the two things it has to get right."""

    class _Node:
        pseudo = ""

        class _Id:
            raw = bytes(range(20))

        id = _Id()

        def console_nodes(self, scope):
            if scope == "known":
                return [{"id": "cc" * 20, "seen_ago": 3, "pseudo": "far"},
                        {"id": "aa" * 20, "seen_ago": 1, "pseudo": "near"}]
            # One row per *link*: two nodes, and one of them holds two links.
            return [{"id": "aa" * 20, "transport": "tcp", "addresses": []},
                    {"id": "aa" * 20, "transport": "udp", "addresses": []},
                    {"id": "bb" * 20, "transport": "tcp", "addresses": []}]

    def _channel(self):
        return control.LocalChannel(control.build(control.Context(
            node=self._Node(), loop=asyncio.get_event_loop())))

    async def test_the_active_table_is_paged_by_node_not_by_link(self):
        chan = self._channel()
        page = (await asyncio.to_thread(chan.call, "node.list",
                                        {"scope": "active", "limit": 1})).result
        # One node, both of its links, and a total that counts *nodes* — the
        # number under a heading that says nodes.
        assert page["total"] == 2
        assert [row["id"] for row in page["items"]] == ["aa" * 20] * 2

    async def test_the_known_table_is_paged_by_row(self):
        page = (await asyncio.to_thread(self._channel().call, "node.list",
                                        {"scope": "known", "limit": 1})).result
        assert page["total"] == 2 and len(page["items"]) == 1
        # Sorted by how long ago each was seen, so the first is the freshest.
        assert page["items"][0]["seen_ago"] == 1

    async def test_a_query_matches_anything_a_row_carries(self):
        found = (await asyncio.to_thread(self._channel().call, "node.list",
                                         {"scope": "known", "query": "FAR"})).result
        assert [row["pseudo"] for row in found["items"]] == ["far"]

    async def test_a_scope_nobody_declared_does_not_exist(self):
        chan = self._channel()
        for scope in ("everything", "", "installed", None):
            reply = await asyncio.to_thread(chan.call, "node.list",
                                            {"scope": scope})
            assert reply.ok is False and reply.code == "bad_request", scope

    async def test_the_page_size_is_the_consoles_to_bound(self):
        from src.control import listing
        page = (await asyncio.to_thread(self._channel().call, "node.list",
                                        {"scope": "known", "limit": 10 ** 6})).result
        assert page["limit"] == listing.MAX_LIMIT
        long_one = await asyncio.to_thread(
            self._channel().call, "node.list",
            {"scope": "known", "query": "x" * (listing.MAX_QUERY + 1)})
        assert long_one.ok is False and long_one.code == "bad_request"


class TestTrustAndNetwork:
    """The two modules an operator uses on a machine that is not in front of
    them: what this node vouches for, and how it is reachable."""

    class _Node:
        pseudo = ""

        class _Id:
            raw = bytes(range(20))

        id = _Id()

        def __init__(self):
            self.trusted = []
            self.punch = True
            self.balance = None
            self.mlo = {}

        def console_add_root(self, cert_hex):
            # What the real one does with anything that is not a certificate.
            if len(cert_hex) < 100:
                return False
            self.trusted.append(cert_hex)
            return True

        def console_remove_root(self, node):
            return False

        def console_set_punch_enabled(self, enabled):
            self.punch = enabled
            return enabled

        def set_transport_balance(self, value):
            if not 0 <= int(value) <= 100:
                raise ValueError("balance must be between 0 and 100")
            self.balance = int(value)
            return self.balance

        def transport_preference(self):
            return [{"scheme": "tcp"}]

        def set_mlo_always(self, enabled):
            self.mlo["always"] = enabled
            return enabled

        def set_mlo_settings(self, **fields):
            self.mlo.update(fields)
            return dict(fields)

        def mlo_status(self):
            return dict(self.mlo)

        async def console_remove_listen(self, uri):
            return False

    def _channel(self, node, origin=Origin.LOCAL):
        context = control.Context(node=node, loop=asyncio.get_event_loop())
        return control.LocalChannel(control.build(context), origin)

    async def test_a_certificate_is_hex_before_the_node_is_asked(self):
        node = self._Node()
        chan = self._channel(node)
        for bad in ("deadbeefz", "abc", 42, None, "de ad be ef"):
            reply = await asyncio.to_thread(chan.call, "trust.add", {"cert": bad})
            assert reply.ok is False and reply.code == "bad_request", bad
        assert node.trusted == []
        # And one the node itself refuses is the caller's mistake, not ours.
        short = await asyncio.to_thread(chan.call, "trust.add", {"cert": "dead" * 4})
        assert short.ok is False and short.code == "bad_request"
        good = await asyncio.to_thread(chan.call, "trust.add", {"cert": "ab" * 200})
        assert good.ok is True and node.trusted

    async def test_an_anchor_this_node_does_not_hold_is_said_so(self):
        reply = await asyncio.to_thread(
            self._channel(self._Node()).call, "trust.untrust", {"node": "ab" * 20})
        assert reply.ok is False and reply.code == "bad_request"

    async def test_a_toggle_takes_a_boolean_and_nothing_else(self):
        node = self._Node()
        chan = self._channel(node)
        for bad in ("yes", 1, "true", None, ""):
            reply = await asyncio.to_thread(chan.call, "network.punch",
                                            {"enabled": bad})
            assert reply.ok is False and reply.code == "bad_request", bad
        assert node.punch is True
        assert (await asyncio.to_thread(chan.call, "network.punch",
                                        {"enabled": False})).ok
        assert node.punch is False

    async def test_the_node_decides_what_a_value_may_be(self):
        node = self._Node()
        chan = self._channel(node)
        refused = await asyncio.to_thread(chan.call, "network.balance",
                                          {"value": 500})
        assert refused.ok is False and "between 0 and 100" in refused.error
        assert node.balance is None
        ok = await asyncio.to_thread(chan.call, "network.balance", {"value": 40})
        assert ok.result["value"] == 40 and ok.result["preference"]

    async def test_a_partial_update_applies_what_it_was_given(self):
        node = self._Node()
        chan = self._channel(node)
        reply = await asyncio.to_thread(chan.call, "network.mlo",
                                        {"skew_ms": 250})
        assert reply.ok is True
        # One field typed must not rewrite the six that were not.
        assert node.mlo == {"skew_ms": 250}
        assert "always" not in node.mlo

    async def test_starting_a_listener_with_no_port_is_refused_not_guessed(self):
        chan = self._channel(self._Node())
        reply = await asyncio.to_thread(chan.call, "network.udp",
                                        {"action": "start"})
        assert reply.ok is False and reply.code == "bad_request"

    async def test_what_this_node_does_not_listen_on_is_not_found(self):
        reply = await asyncio.to_thread(
            self._channel(self._Node()).call, "network.unlisten",
            {"uri": "tcp://127.0.0.1:9"})
        assert reply.ok is False and reply.code == "not_found"

    async def test_managing_a_node_reaches_all_of_this(self):
        """The point of the two modules: an operator manages a machine they are
        not in front of. Everything here is reachable from there — what is not
        is named in the plane, and it is never one of these."""
        plane = control.build(control.Context(node=self._Node()))
        remote = {module["module"]: {row["name"] for row in module["operations"]}
                  for module in plane.catalogue(Origin.REMOTE)}
        govern = {module["module"]: {row["name"] for row in module["operations"]}
                  for module in plane.catalogue(Origin.GOVERN)}
        # What it trusts is a second grant, not part of driving it.
        assert "trust" not in remote
        assert govern["trust"] == {"add", "untrust", "revoke", "forgive",
                                   "accept_change", "witness"}
        assert "punch" in remote["network"] and "mlo" in remote["network"]
        assert "restart" in remote["node"]


# --------------------------------------------------------------------------
# The console's door onto it.
# --------------------------------------------------------------------------

async def _make_console(**kwargs):
    node = MeshNode(transport_manager=make_manager())
    console = WebConsole(node, host="127.0.0.1", port=0, use_tls=False,
                         password=PW, **kwargs)
    console.start(loop=asyncio.get_running_loop())
    return node, console


def _post(console, body, token=None, headers=None):
    """One POST to the control route, from a worker thread."""
    import http.client

    connection = http.client.HTTPConnection(console.host, console.port, timeout=8)
    sent = dict(headers or {})
    sent["Content-Type"] = "application/json"
    if token:
        sent["Authorization"] = "Bearer " + token
    connection.request("POST", CONTROL_PATH,
                       body=body if isinstance(body, bytes) else json.dumps(body).encode(),
                       headers=sent)
    response = connection.getresponse()
    payload = response.read()
    connection.close()
    try:
        return response.status, json.loads(payload)
    except Exception:
        return response.status, None


def _with_fleet(monkeypatch, bridge):
    """Stand a fleet bridge in front of every console in this process.

    Through ``monkeypatch`` rather than by assignment: ``_fleet`` is a property
    on the class, so a test that replaced it by hand would have to put it back
    — and a test that gets that wrong takes every other console test in the
    worker down with it, which is exactly what happened once.
    """
    monkeypatch.setattr(WebConsole, "_fleet", property(lambda self: bridge))


async def _login(console):
    import http.client

    def call():
        connection = http.client.HTTPConnection(console.host, console.port, timeout=8)
        connection.request("POST", "/api/login",
                           body=json.dumps({"password": PW}).encode(),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        token = json.loads(response.read())["token"]
        connection.close()
        return token

    return await asyncio.to_thread(call)


class TestConsoleControlRoute:
    async def test_a_stranger_gets_nothing(self):
        node, console = await _make_console()
        try:
            status, body = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "node.state"})
            assert status == 401
        finally:
            console.stop()
            await node.stop()

    async def test_one_frame_in_one_frame_out(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            status, body = await asyncio.to_thread(
                _post, console, {"v": 1, "id": "9", "op": "pseudo.get"}, token)
            assert status == 200 and body["ok"] is True and body["id"] == "9"
            assert body["result"]["id"] == node.id.raw.hex()
        finally:
            console.stop()
            await node.stop()

    async def test_a_refusals_code_becomes_this_channels_status(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            for op, expected in (("nope.nope", 404),
                                 ("config.save", 400)):
                status, body = await asyncio.to_thread(
                    _post, console, {"v": 1, "op": op}, token)
                assert status == expected, op
                assert body["ok"] is False and body["code"] in control.CODES
        finally:
            console.stop()
            await node.stop()

    async def test_a_body_that_is_not_a_frame_is_answered_anyway(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            for raw in (b"", b"{", b"[]", b"\x00\x01", b'{"op": 3}'):
                status, body = await asyncio.to_thread(_post, console, raw, token)
                assert status == 400 and body["ok"] is False
        finally:
            console.stop()
            await node.stop()

    async def test_a_peers_replayed_frame_reaches_the_plane_as_remote(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            # The marker the fleet relay sets on a call it is replaying against
            # our own console: the same frame, and a local-only operation is
            # refused rather than answered.
            headers = {fleet_console.REPLAY_HEADER: "1"}
            status, body = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "pseudo.lookup",
                                 "params": {"query": "ada"}}, token, headers)
            assert status == 403
            assert body["code"] == "refused"
            # And what it *may* ask for still works.
            status, body = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "pseudo.get"}, token, headers)
            assert status == 200 and body["ok"] is True
        finally:
            console.stop()
            await node.stop()

    async def test_a_node_id_that_is_not_one_runs_nowhere(self):
        """The worst outcome this channel could have: a frame aimed at another
        machine, executed on **this** one because the address was malformed.

        The older routes answer `400 bad node id` for that; `/api/control` is
        routed before them, so it has to answer it itself."""
        node, console = await _make_console()
        try:
            token = await _login(console)
            before = node.pseudo
            # An *empty* header names nothing and means this node, which is
            # what a page that never heard of contexts sends; these are the
            # ones that name something and get it wrong.
            for bad in ("not-hex", "ab", "ab" * 21, "AB" * 20 + "zz",
                        "ab" * 19 + "zz"):
                status, body = await asyncio.to_thread(
                    _post, console,
                    {"v": 1, "op": "pseudo.save",
                     "params": {"pseudo": "ran on the wrong node"}},
                    token, {"X-NMesh-Node": bad})
                assert status == 400, bad
                assert body["ok"] is False and body["code"] == "bad_request"
                assert body["error"] == "bad node id"
            # Nothing happened here, which is the point.
            assert node.pseudo == before
        finally:
            console.stop()
            await node.stop()

    async def test_every_operation_answers_and_the_gate_holds_for_all_of_them(self):
        """One sweep over the whole plane, through the real door.

        Per-module tests check the operations somebody thought to write a test
        for. This asks the node what it exposes and then asks for **every one
        of them** with the marker a peer's relayed call carries: each must
        answer with a frame, and each one that is not declared remote must come
        back refused. A module added later is covered by construction, which is
        the only way a gate like this stays true."""
        node, console = await _make_console()
        try:
            token = await _login(console)
            replay = {fleet_console.REPLAY_HEADER: "1"}

            def names(answer):
                return {f"{module['module']}.{row['name']}"
                        for module in answer[1]["result"]["modules"]
                        for row in module["operations"]}

            offered = names(await asyncio.to_thread(
                _post, console, {"v": 1, "op": "control.catalogue"}, token))
            travels = names(await asyncio.to_thread(
                _post, console, {"v": 1, "op": "control.catalogue"}, token,
                replay))
            assert len(offered) > 60 and travels < offered

            for op in sorted(offered):
                status, body = await asyncio.to_thread(
                    _post, console, {"v": 1, "op": op, "params": {}}, token,
                    replay)
                # Every operation answers a frame — including the ones whose
                # arguments are missing, which is a refusal and not a silence.
                assert isinstance(body, dict) and "ok" in body, op
                if op not in travels:
                    assert body["code"] == "refused", (op, body)
                    assert status == 403, op
        finally:
            console.stop()
            await node.stop()

    async def test_the_catalogue_a_remote_console_reads_is_the_narrow_one(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            here = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "control.catalogue"}, token)
            there = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "control.catalogue"}, token,
                {fleet_console.REPLAY_HEADER: "1"})

            def names(answer):
                return {module["module"] + "." + entry["name"]
                        for module in answer[1]["result"]["modules"]
                        for entry in module["operations"]}

            everywhere = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "control.catalogue"}, token,
                {fleet_console.REPLAY_HEADER: "1",
                 fleet_console.GOVERN_HEADER: "1"})

            # A long operation is offered to a remote console — as a job, which
            # is how it now travels — and a *decision* is not, until a human at
            # this node grants the capability that covers decisions.
            assert "node.retry" in names(here) and "node.retry" in names(there)
            assert "releases.trust" not in names(there)
            assert "releases.trust" in names(everywhere)
            assert names(there) < names(everywhere) <= names(here)
        finally:
            console.stop()
            await node.stop()

    async def test_the_govern_marker_is_only_read_beside_the_replay_one(self):
        """Both markers can only ever ask for *less* than a page here already
        has, which is why nothing that can set them gains anything by lying.
        On its own the govern marker is a header anybody holding a console
        session could set — so on its own it means nothing at all."""
        node, console = await _make_console()
        try:
            token = await _login(console)

            async def trust(headers):
                return await asyncio.to_thread(
                    _post, console,
                    {"v": 1, "op": "releases.trust", "params": {}}, token,
                    headers)

            # A decision, refused to a console holding only `manage`…
            _status, body = await trust({fleet_console.REPLAY_HEADER: "1"})
            assert body["code"] == "refused" and "govern" in body["error"]
            # …reached by one a human also granted `govern`. It is refused
            # again, but for the argument it is missing rather than for where
            # it came from, which is the whole difference.
            _status, body = await trust({fleet_console.REPLAY_HEADER: "1",
                                         fleet_console.GOVERN_HEADER: "1"})
            assert body["code"] == "bad_request"
            # And the marker alone is not a way in, because it is not a way to
            # anything: this is a page on the machine, which has more already.
            _status, body = await trust({fleet_console.GOVERN_HEADER: "1"})
            assert body["code"] == "bad_request"
        finally:
            console.stop()
            await node.stop()

    async def test_a_long_operation_is_startable_from_a_remote_console(self):
        """End to end on the real route: refused as a call, with the shape that
        says how, and then answered as a job."""
        node, console = await _make_console()
        try:
            token = await _login(console)
            remote = {fleet_console.REPLAY_HEADER: "1"}
            _status, body = await asyncio.to_thread(
                _post, console,
                {"v": 1, "op": "pseudo.lookup", "params": {"query": "who"}},
                token, remote)
            assert body["code"] == "refused"
            assert body["detail"]["job"] == "pseudo.lookup"
            _status, body = await asyncio.to_thread(
                _post, console,
                {"v": 1, "op": "jobs.start",
                 "params": {"op": "pseudo.lookup", "params": {"query": "who"}}},
                token, remote)
            assert body["ok"] is True and body["result"]["job"]
            _status, body = await asyncio.to_thread(
                _post, console,
                {"v": 1, "op": "jobs.list"}, token, remote)
            assert len(body["result"]["jobs"]) == 1
        finally:
            console.stop()
            await node.stop()

    async def test_driving_a_node_with_no_fleet_app_says_which_it_is(self):
        node, console = await _make_console()
        try:
            token = await _login(console)
            status, body = await asyncio.to_thread(
                _post, console, {"v": 1, "op": "node.state"}, token,
                {"X-NMesh-Node": "ab" * 20})
            # The status describes the console we asked — it answered — and the
            # frame describes the node we asked about, which we could not reach.
            assert status == 200
            assert body["ok"] is False and body["code"] == "conflict"
        finally:
            console.stop()
            await node.stop()

    async def test_a_frame_travels_to_the_node_it_names(self, monkeypatch):
        node, console = await _make_console()
        seen = {}

        class _FakeFleetBridge:
            def remote_call(self, session, node_hex, method, path, body,
                            then=None):
                seen.update(session=session, node=node_hex, method=method,
                            path=path, frame=json.loads(body))
                return 200, "application/json", control.encode(
                    {"v": 1, "id": seen["frame"]["id"], "ok": True,
                     "result": {"pseudo": "over there"}})

        try:
            token = await _login(console)
            _with_fleet(monkeypatch, _FakeFleetBridge())
            # The console's own channel, pointed elsewhere: what the page's
            # `X-NMesh-Node` header does, without a mesh to stand up.
            channel = control.RemoteChannel(
                "ab" * 20, console._control_relay(token))
            reply = await asyncio.to_thread(channel.call, "pseudo.get")
            assert reply.result == {"pseudo": "over there"}
            assert seen["path"] == CONTROL_PATH and seen["method"] == "POST"
            assert seen["node"] == "ab" * 20 and seen["frame"]["op"] == "pseudo.get"
            assert seen["session"] == token
        finally:
            console.stop()
            await node.stop()

    async def test_a_node_that_never_answered_is_unavailable(self, monkeypatch):
        """The status the relay gives up with, read back as a code.

        It comes back as a 502, and calling that `failed` told the page
        "something went wrong over there" — when what happened is that there is
        no over there. The console driving a machine that had gone stayed
        pointed at it, looking alive and showing nothing."""
        node, console = await _make_console()

        class _Silent:
            def remote_call(self, session, node_hex, method, path, body,
                            then=None):
                return 502, "application/json", json.dumps(
                    {"error": "could not reach that node (TimeoutError)"}).encode()

        try:
            token = await _login(console)
            _with_fleet(monkeypatch, _Silent())
            channel = control.RemoteChannel(
                "ab" * 20, console._control_relay(token))
            reply = await asyncio.to_thread(channel.call, "node.state")
            assert reply.ok is False and reply.code == "unavailable"
        finally:
            console.stop()
            await node.stop()

    async def test_the_far_nodes_session_expiring_is_not_ours(self, monkeypatch):
        node, console = await _make_console()

        class _NoSession:
            def remote_call(self, session, node_hex, method, path, body,
                            then=None):
                return 401, "application/json", json.dumps(
                    {"error": "no session on that node"}).encode()

        try:
            token = await _login(console)
            _with_fleet(monkeypatch, _NoSession())
            channel = control.RemoteChannel(
                "ab" * 20, console._control_relay(token))
            reply = await asyncio.to_thread(channel.call, "pseudo.get")
            # Phrased as a refusal *of that node*, so nothing here reads it as
            # this console signing the operator out.
            assert reply.ok is False and reply.code == "unauthorized"
            assert "that node" in reply.error
        finally:
            console.stop()
            await node.stop()


# --------------------------------------------------------------------------
# Everything travels: the two mechanisms that made it true.
# --------------------------------------------------------------------------

class _Slow:
    """A module whose operations are the two shapes that could not travel:
    one that takes far longer than the relay holds, and one that is a decision
    rather than an operation."""

    NAME = "slow"
    OPERATIONS = (
        operation("work", "Takes longer than the relay can hold",
                  [control.param("label", "text", required=False, default="")],
                  remote=True, background=True, timeout=60.0),
        operation("decide", "A decision, not an operation",
                  govern=True, timeout=5.0),
        operation("judge", "A long decision",
                  govern=True, background=True, timeout=60.0),
        operation("fail", "A job that refuses",
                  remote=True, background=True, timeout=60.0),
        operation("hang", "A job that never comes back",
                  remote=True, background=True, timeout=60.0),
    )

    def __init__(self):
        self.done = threading.Event()
        self.started = threading.Event()
        self.calls = []

    def op_work(self, label):
        self.calls.append(label)
        self.started.set()
        self.done.wait(5.0)
        return {"label": label, "worked": True}

    def op_decide(self):
        return {"decided": True}

    def op_judge(self):
        return {"judged": True}

    def op_fail(self):
        raise ControlError("conflict", "not in that state")

    def op_hang(self):
        self.started.set()
        self.done.wait(30.0)
        return {"never": True}


def _slow_plane():
    module = _Slow()
    plane = ControlPlane()
    plane.register(module)
    plane.register(JobsModule(plane, None))
    return plane, module


def _await_job(plane, ticket, origin, tries=200):
    """Poll one ticket until it stops running. Bounded — a test that waits for
    ever on a thread that wedged is a test that reports nothing."""
    for _ in range(tries):
        state = plane.call("jobs.poll", {"job": ticket}, origin=origin)
        if state["state"] != jobs_mod.RUNNING:
            return state
        time.sleep(0.02)
    raise AssertionError("that job never finished")


class TestJobsCarryWhatTheRelayCannot:
    def test_a_long_operation_answers_through_a_ticket(self):
        plane, module = _slow_plane()
        started = plane.call("jobs.start",
                             {"op": "slow.work", "params": {"label": "x"}},
                             origin=Origin.REMOTE)
        assert started["state"] == jobs_mod.RUNNING and started["job"]
        assert module.started.wait(2.0)
        module.done.set()
        finished = _await_job(plane, started["job"], Origin.REMOTE)
        assert finished["state"] == jobs_mod.DONE
        assert finished["result"] == {"label": "x", "worked": True}

    def test_a_direct_call_is_refused_with_the_shape_that_says_how(self):
        """Not "you may not": "ask me the other way". The browser reads this
        and re-asks, so no page had to learn there is such a thing as a job."""
        plane, _module = _slow_plane()
        with pytest.raises(ControlError) as raised:
            plane.call("slow.work", {}, origin=Origin.REMOTE)
        assert raised.value.code == "refused"
        assert raised.value.detail == {"background": True, "job": "slow.work"}

    def test_locally_a_long_operation_is_just_a_call(self):
        """Nothing here has to hand back a ticket: there is no relay in the way,
        and a second mechanism for a machine that does not need one is the sort
        of thing that ends up with two answers to one question."""
        plane, module = _slow_plane()
        module.done.set()
        assert plane.call("slow.work", {"label": "here"})["worked"] is True

    def test_a_job_may_not_reach_further_than_a_call(self):
        plane, _module = _slow_plane()
        for origin, op in ((Origin.REMOTE, "slow.decide"),
                           (Origin.REMOTE, "slow.judge")):
            with pytest.raises(ControlError) as raised:
                plane.call("jobs.start", {"op": op}, origin=origin)
            assert raised.value.code == "refused", op
        # And with the grant, the same ask goes through.
        started = plane.call("jobs.start", {"op": "slow.judge"},
                             origin=Origin.GOVERN)
        assert _await_job(plane, started["job"],
                          Origin.GOVERN)["result"] == {"judged": True}

    def test_a_bad_argument_is_refused_before_a_thread_exists(self):
        plane, module = _slow_plane()
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.start",
                       {"op": "slow.work", "params": {"nonsense": 1}},
                       origin=Origin.REMOTE)
        assert raised.value.code == "bad_request"
        assert module.calls == []

    def test_an_operation_nobody_declared_is_not_startable(self):
        plane, _module = _slow_plane()
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.start", {"op": "slow.op_work"},
                       origin=Origin.REMOTE)
        assert raised.value.code == "not_found"

    def test_a_job_cannot_start_a_job(self):
        plane, _module = _slow_plane()
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.start", {"op": "jobs.list"}, origin=Origin.REMOTE)
        assert raised.value.code == "refused"

    def test_a_refusal_inside_a_job_keeps_its_own_code(self):
        plane, _module = _slow_plane()
        started = plane.call("jobs.start", {"op": "slow.fail"},
                             origin=Origin.REMOTE)
        finished = _await_job(plane, started["job"], Origin.REMOTE)
        assert finished["state"] == jobs_mod.FAILED
        assert finished["code"] == "conflict"
        assert "not in that state" in finished["error"]

    def test_a_ticket_is_readable_only_by_the_console_that_could_have_made_it(self):
        """The answer to "adopt this key" must not be collectable by whoever
        can poll — and a job started at the machine is nobody's business from
        the mesh."""
        plane, module = _slow_plane()
        module.done.set()
        here = plane.call("jobs.start", {"op": "slow.work"})["job"]
        there = plane.call("jobs.start", {"op": "slow.work"},
                           origin=Origin.REMOTE)["job"]
        for ticket, origin in ((here, Origin.REMOTE), (here, Origin.GOVERN),
                               (there, Origin.GOVERN), (there, Origin.LOCAL)):
            with pytest.raises(ControlError) as raised:
                plane.call("jobs.poll", {"job": ticket}, origin=origin)
            # "No such job", not "not yours": which of the two it was is a way
            # of counting the tickets somebody else holds.
            assert raised.value.code == "not_found"
        assert plane.call("jobs.poll", {"job": there}, origin=Origin.REMOTE)
        assert plane.call("jobs.list", origin=Origin.REMOTE)["jobs"]
        assert len(plane.call("jobs.list")["jobs"]) == 1

    def test_a_console_at_a_distance_cannot_fill_the_book(self):
        plane, module = _slow_plane()
        for _ in range(jobs_mod.MAX_RUNNING_REMOTE):
            plane.call("jobs.start", {"op": "slow.hang"}, origin=Origin.REMOTE)
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.start", {"op": "slow.hang"}, origin=Origin.REMOTE)
        assert raised.value.code == "conflict"
        # And what the network filled does not lock this machine out of its own
        # node: the wider ceiling is still above what a peer may hold.
        assert plane.call("jobs.start", {"op": "slow.hang"})["job"]
        module.done.set()

    def test_the_refusal_says_what_is_holding_the_slots(self):
        """"As many jobs as a console at a distance may run" read as a message
        left over from something else — it was about work started earlier,
        often by a page already closed — and it stood between an operator and
        the update check with nothing saying what to wait for."""
        plane, module = _slow_plane()
        for _ in range(jobs_mod.MAX_RUNNING_REMOTE):
            plane.call("jobs.start", {"op": "slow.hang"}, origin=Origin.REMOTE)
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.start", {"op": "slow.hang"}, origin=Origin.REMOTE)
        message = raised.value.message
        assert message.count("slow.hang") == jobs_mod.MAX_RUNNING_REMOTE
        assert "s more" in message and "Try again" in message
        module.done.set()

    def test_a_job_that_outlives_its_ceiling_is_given_up_on(self):
        """Abandoned, never joined — the thread is let go exactly as a wedged
        console call is (`Docs/Architecture/gotchas.md`), and its slot with it,
        so one stuck operation cannot be a way to fill the book for good."""
        clock = [0.0]
        book = jobs_mod.JobBook(_slow_plane()[0], clock=lambda: clock[0])
        ticket = book.start("slow.hang", {}, Origin.REMOTE)["job"]
        assert book.poll(ticket, Origin.REMOTE)["state"] == jobs_mod.RUNNING
        clock[0] = 60.0 + jobs_mod.GRACE + 1.0
        gone = book.poll(ticket, Origin.REMOTE)
        assert gone["state"] == jobs_mod.FAILED
        assert gone["code"] == "unavailable"
        assert book.listing(Origin.REMOTE)["running"] == 0

    def test_a_finished_job_is_forgotten_and_a_running_one_is_not(self):
        plane, module = _slow_plane()
        running = plane.call("jobs.start", {"op": "slow.hang"},
                             origin=Origin.REMOTE)["job"]
        with pytest.raises(ControlError) as raised:
            plane.call("jobs.forget", {"job": running}, origin=Origin.REMOTE)
        assert raised.value.code == "conflict"
        module.done.set()
        _await_job(plane, running, Origin.REMOTE)
        assert plane.call("jobs.forget", {"job": running},
                          origin=Origin.REMOTE)["forgotten"] is True
        assert plane.call("jobs.list", origin=Origin.REMOTE)["jobs"] == []

    def test_a_signing_key_fits_through_a_ticket(self):
        """`jobs.start` carries another operation's arguments, and a document
        would have capped a value at 512 characters — which is how an 8 kB
        signing key would have been refused on its way to `releases.publish`
        and nowhere else."""
        field = control.param("params", "payload", required=False, default=None)
        assert control.coerce(field, {"key": "ab" * 4000})["key"] == "ab" * 4000
        for bad in ("text", 7, {"not a name!": 1}):
            with pytest.raises(ControlError):
                control.coerce(field, bad)


class TestTheSecondGrant:
    """`govern` — deciding what a node trusts, as opposed to operating it."""

    def test_reach_is_a_table_and_not_an_ordering(self):
        plane, _module = _slow_plane()
        assert plane.call("slow.decide", origin=Origin.GOVERN)["decided"]
        assert plane.call("slow.decide")["decided"]
        with pytest.raises(ControlError) as raised:
            plane.call("slow.decide", origin=Origin.REMOTE)
        assert raised.value.code == "refused"
        assert "govern" in raised.value.message

    def test_declaring_both_reaches_is_a_contradiction(self):
        with pytest.raises(ControlError):
            operation("both", "…", remote=True, govern=True)

    def test_the_catalogue_a_govern_console_reads_sits_between_the_two(self):
        plane, _module = _slow_plane()

        def names(origin):
            return {module["module"] + "." + entry["name"]
                    for module in plane.catalogue(origin)
                    for entry in module["operations"]}

        assert names(Origin.REMOTE) < names(Origin.GOVERN) <= names(Origin.LOCAL)
        assert "slow.decide" in names(Origin.GOVERN)
        assert "slow.decide" not in names(Origin.REMOTE)

    def test_a_book_full_of_answers_does_not_stop_the_node_working(self):
        """Finished records are worth keeping and are not worth an outage: the
        oldest answer makes way for new work rather than refusing it."""
        plane, module = _slow_plane()
        module.done.set()
        first = None
        for _ in range(jobs_mod.MAX_JOBS + 4):
            ticket = plane.call("jobs.start", {"op": "slow.work"})["job"]
            first = first or ticket
            _await_job(plane, ticket, Origin.LOCAL)
        book = plane.call("jobs.list")["jobs"]
        assert len(book) <= jobs_mod.MAX_JOBS
        assert first not in {entry["job"] for entry in book}


# --------------------------------------------------------------------------
# Files, on the same channel as everything else.
# --------------------------------------------------------------------------

class TestTransfer:
    """The last thing that did not follow the context.

    A download was an `<a href download>` — a browser navigation, which cannot
    carry the header saying which node is being driven — so it fetched from the
    machine serving the page whichever machine the operator was looking at. And
    an upload could not have gone the other way at all: the relay caps a request
    at 24 kB and an app is four megabytes. Both are operations now, so both go
    where the channel goes."""

    class _Node:
        def __init__(self):
            self.published = None
            self.blob = b"a signed package" * 20000     # ~320 kB: several chunks

        def package_entry(self, record):
            return None if record == "unknown" else {"id": record}

        async def fetch_package(self, record):
            if record == "missing":
                return None
            return {"id": record}, self.blob, "thing-1.0.0.pkg"

        async def publish_app(self, name, version, files):
            self.published = (name, version, files)
            return b"\xab" * 20

        async def publish_store_app(self, name, version, files, notes=""):
            self.published = (name, version, files, notes)
            return {"record": "ab" * 20}

    def _plane(self, node):
        plane = ControlPlane()
        plane.register(TransferModule(control.Context(
            node=node, loop=asyncio.get_event_loop())))
        plane.register(JobsModule(plane, None))
        return plane

    @staticmethod
    def _b64(raw):
        return base64.b64encode(raw).decode("ascii")

    async def _upload(self, plane, kind, meta, files, origin=Origin.LOCAL):
        started = plane.call("transfer.offer", {"kind": kind, "meta": meta},
                             origin=origin)
        chunk = started["chunk"]
        for path, blob in files.items():
            pieces = max(1, -(-len(blob) // chunk))
            for seq in range(pieces):
                plane.call("transfer.put", {
                    "transfer": started["transfer"], "path": path, "seq": seq,
                    "data": self._b64(blob[seq * chunk:(seq + 1) * chunk])},
                    origin=origin)
        return await asyncio.to_thread(
            plane.call, "transfer.commit", {"transfer": started["transfer"]},
            origin=origin)

    async def test_an_app_goes_up_a_chunk_at_a_time_and_arrives_whole(self):
        node = self._Node()
        plane = self._plane(node)
        files = {"main.py": b"x" * 40000, "lib/util.py": b"y" * 7,
                 "empty.txt": b""}
        answer = await self._upload(plane, "app", {"name": "thing",
                                                   "version": "2.0.0"}, files)
        assert answer["app_id"] == "ab" * 20
        name, version, arrived = node.published
        assert (name, version) == ("thing", "2.0.0")
        # Byte for byte, the empty one included — a file with no bytes still
        # has to exist on the far side rather than be skipped.
        assert arrived == files

    async def test_a_package_comes_down_a_chunk_at_a_time_and_arrives_whole(self):
        node = self._Node()
        plane = self._plane(node)
        opened = await asyncio.to_thread(
            plane.call, "transfer.fetch", {"kind": "package", "id": "ab" * 20})
        assert opened["meta"]["name"] == "thing-1.0.0.pkg"
        [entry] = opened["files"]
        assert entry["size"] == len(node.blob)
        got, seq = b"", 0
        while True:
            piece = plane.call("transfer.take", {
                "transfer": opened["transfer"], "path": entry["path"], "seq": seq})
            got += piece["data"]
            if piece["last"]:
                break
            seq += 1
        assert got == node.blob
        assert seq > 0, "the test blob is meant to need more than one chunk"
        plane.call("transfer.drop", {"transfer": opened["transfer"]})

    async def test_a_chunk_fits_a_frame_with_its_envelope_around_it(self):
        """The bound that makes the whole thing possible, held against the one
        the relay actually carries rather than against a number in a comment."""
        biggest = control.encode({
            "v": 1, "id": "0123", "op": "transfer.put",
            "params": {"transfer": "f" * 16, "path": "a" * 200, "seq": 999999,
                       "data": base64.b64encode(
                           b"\xff" * transfer_mod.UP_CHUNK).decode("ascii")}})
        assert len(biggest) <= frame_mod.MAX_FRAME
        assert len(biggest) <= fleet_app.CONSOLE_REQ_MAX
        # And one coming back down fits a reply, base64 and all.
        assert transfer_mod.DOWN_CHUNK * 4 // 3 < frame_mod.MAX_REPLY

    @pytest.mark.parametrize("path", [
        "../escape", "a/../../escape", "/etc/passwd", "..", ".", "",
        "C:/windows", "a/./../../b", "\\\\..\\\\escape",
    ])
    def test_a_name_that_climbs_out_of_the_transfer_is_refused(self, path):
        with pytest.raises(ControlError) as raised:
            transfer_mod.clean_path(path)
        assert raised.value.code == "bad_request"

    async def test_a_chunk_out_of_order_or_sent_twice_is_refused(self):
        plane = self._plane(self._Node())
        started = plane.call("transfer.offer", {"kind": "app", "meta": {
            "name": "thing", "version": "1.0.0"}})
        ident = started["transfer"]
        plane.call("transfer.put", {"transfer": ident, "path": "a", "seq": 0,
                                    "data": self._b64(b"one")})
        # `b"one"` is shorter than a chunk, so it ended that file. Every one
        # of these is refused — including sequence 0 again, which is the one a
        # count derived from the length so far would have kept accepting for
        # ever, appending to a file the sender had already finished.
        for seq in (0, 1, 2, 7):
            with pytest.raises(ControlError) as raised:
                plane.call("transfer.put", {"transfer": ident, "path": "a",
                                            "seq": seq, "data": self._b64(b"x")})
            assert raised.value.code == "conflict", seq
        # Off the loop: `Context.call` refuses to be waited on from the loop it
        # would marshal onto, which is the freeze that reads as "the console is
        # slow" (`Docs/Architecture/gotchas.md`).
        done = await asyncio.to_thread(
            plane.call, "transfer.commit", {"transfer": ident})
        assert done["files"] == 1

    def test_a_chunk_larger_than_a_frame_carries_is_refused_by_the_field(self):
        field = control.param("data", "blob", limit=transfer_mod.UP_CHUNK_B64)
        assert control.coerce(field, self._b64(b"y" * 64)) == b"y" * 64
        for bad in (self._b64(b"z" * (transfer_mod.UP_CHUNK + 4096)),
                    "not base64!!", 7, None):
            with pytest.raises(ControlError):
                control.coerce(field, bad)

    async def test_what_the_bytes_are_for_is_what_is_allowed(self):
        """"May this console send bytes" is not a question worth answering.
        Publishing an app is, and that is what a kind names."""
        plane = self._plane(self._Node())
        offered = {entry["name"] for entry in
                   plane.call("transfer.kinds", origin=Origin.REMOTE)["kinds"]}
        assert offered == {"package"}
        assert {entry["name"] for entry in
                plane.call("transfer.kinds", origin=Origin.GOVERN)["kinds"]} \
            == {"package", "app", "release"}
        with pytest.raises(ControlError) as raised:
            plane.call("transfer.offer", {"kind": "app"}, origin=Origin.REMOTE)
        assert raised.value.code == "refused" and "govern" in raised.value.message
        # And a kind only travels the way it was declared to.
        with pytest.raises(ControlError) as raised:
            plane.call("transfer.offer", {"kind": "package"},
                       origin=Origin.GOVERN)
        assert raised.value.code == "bad_request"

    async def test_the_grant_is_checked_again_where_the_bytes_are_acted_on(self):
        """It can be taken back while a transfer is filling, and the moment that
        matters is the one where something is done with what arrived."""
        plane = self._plane(self._Node())
        started = plane.call("transfer.offer", {"kind": "app", "meta": {
            "name": "x", "version": "1.0.0"}}, origin=Origin.GOVERN)
        plane.call("transfer.put", {"transfer": started["transfer"], "path": "a",
                                    "seq": 0, "data": self._b64(b"hi")},
                   origin=Origin.GOVERN)
        # Through `invoke`, which is the door a job comes in by: `commit` is a
        # job operation, so a *direct* remote call is refused for that first and
        # would never reach the check this test is about.
        with pytest.raises(ControlError) as raised:
            plane.invoke("transfer.commit", {"transfer": started["transfer"]},
                         origin=Origin.REMOTE)
        # Not "you may not commit this": a transfer another console holds is a
        # transfer that does not exist here, exactly as with a job.
        assert raised.value.code == "not_found"

    async def test_a_transfer_is_only_visible_to_the_console_that_opened_it(self):
        plane = self._plane(self._Node())
        mine = plane.call("transfer.offer", {"kind": "app"})["transfer"]
        for origin in (Origin.REMOTE, Origin.GOVERN):
            with pytest.raises(ControlError) as raised:
                plane.call("transfer.put", {"transfer": mine, "path": "a",
                                            "seq": 0, "data": self._b64(b"x")},
                           origin=origin)
            assert raised.value.code == "not_found"

    async def test_a_console_at_a_distance_cannot_fill_this_node_with_bytes(self):
        plane = self._plane(self._Node())
        for _ in range(transfer_mod.MAX_OPEN_REMOTE):
            plane.call("transfer.offer", {"kind": "app"}, origin=Origin.GOVERN)
        with pytest.raises(ControlError) as raised:
            plane.call("transfer.offer", {"kind": "app"}, origin=Origin.GOVERN)
        assert raised.value.code == "conflict"
        # What the network filled does not lock this machine out of its own node.
        assert plane.call("transfer.offer", {"kind": "app"})["transfer"]

    def test_the_bytes_every_transfer_holds_together_are_bounded(self):
        """The per-transfer limit multiplied by the number of open transfers is
        the figure an attacker reads, so there is a second one over all of them."""
        book = transfer_mod.TransferBook()
        kind = {"name": "app", "limit": transfer_mod.MAX_HELD * 4,
                "way": transfer_mod.UP, "reach": "remote"}
        ident = book.offer(kind, {}, Origin.LOCAL)["transfer"]
        block = b"\x00" * transfer_mod.UP_CHUNK
        with pytest.raises(ControlError) as raised:
            for seq in range(transfer_mod.MAX_HELD // len(block) + 2):
                book.put(ident, "big", seq, block, Origin.LOCAL)
        assert raised.value.code == "conflict"

    def test_a_transfer_nobody_touches_is_let_go(self):
        clock = [0.0]
        book = transfer_mod.TransferBook(clock=lambda: clock[0])
        kind = {"name": "app", "limit": 1 << 20, "way": transfer_mod.UP,
                "reach": "remote"}
        ident = book.offer(kind, {}, Origin.REMOTE)["transfer"]
        clock[0] = transfer_mod.IDLE + 1.0
        with pytest.raises(ControlError) as raised:
            book.put(ident, "a", 0, b"x", Origin.REMOTE)
        assert raised.value.code == "not_found"
        assert book.listing(Origin.REMOTE)["transfers"] == []

    async def test_a_package_that_is_not_there_is_not_a_transfer(self):
        plane = self._plane(self._Node())
        with pytest.raises(ControlError) as raised:
            await asyncio.to_thread(
                plane.call, "transfer.fetch",
                {"kind": "package", "id": "unknown"})
        assert raised.value.code == "not_found"
        assert "no such record" in raised.value.message

    async def test_a_record_whose_bytes_never_came_says_so(self):
        """"No such package" about a package listed on the page sent people
        looking for a typo. The record is here; nobody holding it sent it."""
        plane = self._plane(self._Node())
        with pytest.raises(ControlError) as raised:
            await asyncio.to_thread(
                plane.call, "transfer.fetch",
                {"kind": "package", "id": "missing"})
        assert raised.value.code == "unavailable"
        assert "holding this package" in raised.value.message

    def test_a_package_download_may_take_longer_than_a_minute(self):
        """The descriptor, then a slice per round trip, and a slice timeout for
        every holder that does not answer: sixty seconds was the descriptor
        alone on a bad day, and the download arrived as "the node did not
        answer" about a node busy fetching it."""
        from src.control.modules import transfer as transfer_mod
        fetch = next(entry for entry in TransferModule.OPERATIONS
                     if entry["name"] == "fetch")
        assert fetch["timeout"] >= transfer_mod._FETCH >= 180.0

    async def test_committing_nothing_is_refused_rather_than_published(self):
        plane = self._plane(self._Node())
        started = plane.call("transfer.offer", {"kind": "app", "meta": {
            "name": "x", "version": "1.0.0"}})
        with pytest.raises(ControlError) as raised:
            plane.call("transfer.commit", {"transfer": started["transfer"]})
        assert raised.value.code == "conflict"

    async def test_the_two_that_do_work_travel_as_jobs(self):
        """A directory fetch and a signing run both take longer than the relay
        holds, so they compose with the other mechanism rather than needing a
        third: nothing here had to learn what a job is."""
        plane = self._plane(self._Node())
        for op, params in (("transfer.fetch", {"kind": "package", "id": "ab"}),
                           ("transfer.commit", {"transfer": "nope"})):
            with pytest.raises(ControlError) as raised:
                plane.call(op, params, origin=Origin.REMOTE)
            assert raised.value.detail.get("background") is True, op


class TestAFailureIsWrittenDownWhereItHappened:
    """A module that throws used to be invisible everywhere at once.

    The reply carries nothing of the exception, deliberately — on some channels
    the reader is a peer, and its text is a description of this machine. But the
    node's own log said nothing either, so "node.state failed: AttributeError"
    was the whole of what anybody, anywhere, could know about a console that had
    stopped working. The machine that owns the node is now told."""

    def test_the_traceback_reaches_this_machine(self, capsys):
        control.LocalChannel(_plane()).call("sample.boom")
        written = capsys.readouterr().err
        assert "control operation sample.boom failed" in written
        assert "Traceback" in written
        assert "a secret about this machine" in written

    def test_and_still_never_reaches_the_caller(self, capsys):
        """Including a caller on this machine: a reply is relayed, pasted and
        read by scripts, so the rule is not about who asked."""
        for origin in Origin.ALL:
            reply = control.LocalChannel(_plane(), origin).call("sample.boom")
            capsys.readouterr()
            text = json.dumps({"error": reply.error, "detail": reply.detail})
            assert "a secret about this machine" not in text
            assert "Traceback" not in text and "/home/" not in text
            # And it says where the rest of it went, which is the difference
            # between an operator who can act and one who cannot.
            assert "log" in reply.error

    def test_a_report_that_fails_is_not_itself_a_failure(self, monkeypatch, capsys):
        monkeypatch.setattr(faults_mod.sys, "stderr", None)
        reply = control.LocalChannel(_plane()).call("sample.boom")
        assert reply.ok is False and reply.code == "failed"


class TestABrokenSectionIsNotTheWholeConsole:
    """`node.state` is what every page of the console reads first.

    One field out of forty raised — `mlo`, describing a routed bundle member as
    if it were a peer — and took the snapshot with it, so a working console went
    entirely dark and stayed dark for as long as that bundle existed. A
    diagnostic must not be able to end the management surface it is diagnosed
    through. Against the real snapshot, not a copy of its guard: a second
    expression for one rule is a second chance to be wrong about it."""

    async def test_the_rest_of_the_snapshot_still_answers(self, monkeypatch, capsys):
        node = MeshNode(transport_manager=make_manager())
        monkeypatch.setattr(type(node), "mlo_status", lambda self: 1 / 0)
        snapshot = await node.console_snapshot()
        capsys.readouterr()
        # The page still has a node on it, and knows one panel is missing.
        assert snapshot["id"] == node.id.raw.hex()
        assert snapshot["mlo"] == {}
        assert snapshot["broken"] == ["mlo"]

    async def test_a_healthy_node_names_nothing(self):
        node = MeshNode(transport_manager=make_manager())
        assert (await node.console_snapshot())["broken"] == []

    async def test_and_it_is_never_silent(self, monkeypatch, capsys):
        node = MeshNode(transport_manager=make_manager())
        monkeypatch.setattr(type(node), "trust_status",
                            lambda self: {}["nope"])
        await node.console_snapshot()
        written = capsys.readouterr().err
        assert "console snapshot section trust failed" in written
        assert "KeyError" in written


class TestABundleMemberIsNotAlwaysAPeer:
    """`_member_peer` says it plainly: a member is a way to reach an identity,
    and there are two kinds — a direct link, and a routed path naming a first
    hop. One name for two things is what killed the console."""

    async def test_a_snapshot_survives_a_routed_bundle_member(self):
        """The failure as it actually happened: a hybrid bundle, and every
        `node.state` on that node answering `AttributeError`."""
        from src import mlo, routed
        from src.node_id import NodeID

        node = MeshNode(transport_manager=make_manager())
        target, via = NodeID.generate(), NodeID.generate()
        bundle = mlo.Bundle()
        bundle._keys = (routed.Path(target, via),)
        node._bundles[target] = bundle

        snapshot = await node.console_snapshot()
        assert snapshot["broken"] == []
        [described] = snapshot["mlo"]["bundles"]
        [member] = described["members"]
        # Described as what it is: a first hop, named as a node rather than as
        # a socket, and measured off the path's own quality.
        assert member["scheme"] == "routed"
        assert member["via"] == via.raw.hex()
        assert member["remote"] == via.raw.hex()
        assert member["carrying"] is True
        # No link to that hop here, so there is no cadence to show rather than
        # one invented. And no accord: that is a property of a link, and a
        # bundle can be entirely routed.
        assert member["probe_ms"] is None
        assert described["agreed_fast_ms"] is None
