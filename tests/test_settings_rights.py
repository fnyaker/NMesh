"""
What a setting may contain, and who may change it.

Three ways a value did more than it said: a Unicode line separator in one
setting wrote a second (`launch`, which runs a command); the form sent back
exactly as shown was refused whole; and a console holding only `manage` could
decide, through a setting, what `govern` exists to decide.
"""
import asyncio

import pytest

from src import config as node_config
from src import control, power
from src.control import Origin
from src.control.errors import ControlError
from src.control.modules import settings as settings_module
from src.node import MeshNode
from tests.conftest import make_manager

BREAKS = ["\n", "\r", "\r\n", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85",
          "\u2028", "\u2029"]
CONTROLS = ["\x00", "\x07", "\t", "\x1b", "\x7f", "\x9f"]
MANAGE_ORIGINS = (Origin.REMOTE, Origin.REMOTE_APPS)
GOVERN_ORIGINS = (Origin.LOCAL, Origin.GOVERN, Origin.GOVERN_APPS, Origin.FULL)


class TestOneValueIsOneSetting:
    @pytest.mark.parametrize("char", BREAKS + CONTROLS)
    def test_it_is_refused_where_every_edit_passes(self, char):
        merged, rejected = node_config.apply_edits(
            node_config.defaults(), {"spool": f"/tmp/a{char}launch = /bin/sh"})
        assert rejected and merged["spool"] is None

    @pytest.mark.parametrize("char", BREAKS)
    def test_the_declared_field_refuses_it_first(self, char):
        value = f"/tmp/a{char}launch = /bin/sh"
        for field in (control.param("settings", "document"),
                      control.param("uri", "line")):
            with pytest.raises(ControlError):
                control.coerce(field, value if field["kind"] == "line"
                               else {"spool": value})

    @pytest.mark.parametrize("char", [c for c in BREAKS if "\n" not in c])
    def test_a_file_that_already_holds_one_runs_nothing(self, char, tmp_path):
        path = tmp_path / "nmesh.conf"
        path.write_bytes(f"spool = /tmp/a{char}launch = /bin/sh\n"
                         f"# a note{char}launch = /bin/sh\n"
                         "fleet = true\n".encode())
        values, problems = node_config.load(str(path))
        assert values == {"fleet": True}
        assert len(problems) == 1 and "spool" in problems[0]

    @pytest.mark.parametrize("values", [
        {"spool": "/a\u2028b"}, {"launch": ["x\x85y"]},
        {"transports": {"veil": {"key": "k\u2029launch = /bin/sh"}}}])
    def test_the_file_is_not_written_with_one(self, values, tmp_path):
        path = tmp_path / "nmesh.conf"
        with pytest.raises(node_config.ConfigError):
            node_config.save(str(path), {**node_config.defaults(), **values})
        saved, note = settings_module.write_settings(str(path), values)
        assert saved is False and note
        assert not path.exists()

    def test_a_file_edited_on_windows_still_reads(self, tmp_path):
        path = tmp_path / "nmesh.conf"
        path.write_bytes(b"fleet = true\r\n\r\nconsole_port\t=\t9443\r\n")
        assert node_config.load(str(path)) == (
            {"fleet": True, "console_port": 9443}, [])

    def test_the_line_bound_is_the_same_one(self):
        text = "fleet = true\n" * node_config.MAX_LINES
        assert node_config.parse(text) == ({"fleet": True}, [])
        assert node_config.parse(text + "x\n")[1]


class TestTheFormSentBackAsShown:
    def test_nothing_is_refused_and_nothing_changes(self):
        defaults = node_config.defaults()
        for blank in (None, ""):
            shown = {row["name"]: blank if row["value"] is None else row["value"]
                     for row in node_config.public(defaults) if row["editable"]}
            assert node_config.apply_edits(defaults, shown) == (defaults, [])

    def test_veil_is_still_checked(self):
        assert node_config.validate("veil", "") is None
        assert node_config.validate("veil", "veil://0.0.0.0:9443") == "0.0.0.0:9443"
        with pytest.raises(node_config.ConfigError):
            node_config.validate("veil", "nowhere")


@pytest.fixture
async def plane(tmp_path):
    node = MeshNode(transport_manager=make_manager())
    path = tmp_path / "nmesh.conf"
    context = control.Context(node=node, loop=asyncio.get_running_loop(),
                              config_path=str(path))
    built = control.build(context)

    async def call(op, params=None, origin=Origin.LOCAL):
        return await asyncio.to_thread(
            control.LocalChannel(built, origin).call, op, params or {})

    call.node, call.path, call.plane, call.context = node, str(path), built, context
    yield call
    await node.stop()


# One value for each that is not its default, and what it decides.
DECISIONS = {
    "release_auto_publish": True,       # signs code in this node's name
    "release_quorum": 1,                # whose code installs itself
    "update_branch": "somebody/else",   # where the program comes from
    "no_abuse_gossip": True,            # whose word counts
    "console_host": "0.0.0.0", "console_port": 9443, "no_tls": True,
    "connector_port": 9500,
}


class TestWhoMayDecide:
    @pytest.mark.parametrize("name", DECISIONS)
    async def test_manage_does_not_and_govern_does(self, name, plane):
        for origin in MANAGE_ORIGINS:
            reply = await plane("config.save", {"settings": {
                name: DECISIONS[name], "language": "fr"}}, origin)
            assert reply.ok is False and reply.code == "refused"
            assert reply.detail["rejected"] == [f"{name}: needs the govern capability"]
            assert node_config.load(plane.path)[0] == {}
        for origin in GOVERN_ORIGINS:
            wanted = DECISIONS[name] if origin in (Origin.LOCAL, Origin.GOVERN_APPS) \
                else node_config.defaults()[name]
            reply = await plane("config.save", {"settings": {name: wanted}}, origin)
            assert reply.ok, (origin, reply.error)
            assert node_config.load(plane.path)[0].get(name, wanted) == wanted

    async def test_nothing_was_put_in_force_by_the_refusal(self, plane):
        await plane("config.save", {"settings": {
            "release_quorum": 1, "release_auto_publish": True,
            "mlo_always": True}}, Origin.REMOTE)
        assert plane.node._release_quorum == 0
        assert plane.node._release_auto_publish is False
        assert plane.node._mlo_always is False

    async def test_a_managed_form_is_offered_what_it_may_write(self, plane):
        """And sent back whole — decided settings and all — it is taken."""
        await plane("config.save", {"settings": DECISIONS})
        shown = (await plane("config.get", {}, Origin.REMOTE)).result["settings"]
        editable = {row["name"] for row in shown if row["editable"]}
        assert editable == settings_module.MANAGED
        everything = {row["name"]: row["value"] for row in shown
                      if row["name"] in editable | set(DECISIONS)}
        reply = await plane("config.save", {
            "settings": {**everything, "language": "fr"}}, Origin.REMOTE)
        assert reply.ok, reply.error
        here = (await plane("config.get")).result["settings"]
        assert {row["name"] for row in here if row["editable"]} == {
            name for name, spec in node_config.SETTINGS.items() if spec[2]}

    async def test_moving_the_update_cadence_settles_nothing_else(self, plane):
        """A quorum written in the file by hand is not in force until a
        restart, and somebody else moving a neighbour must not make it so."""
        node_config.save(plane.path, {**node_config.defaults(),
                                      "release_quorum": 1,
                                      "release_auto_publish": True})
        reply = await plane("config.save", {"settings": {
            "update_check_minutes": 60}}, Origin.REMOTE)
        assert reply.ok
        assert plane.node._update_check_seconds == 3600
        assert plane.node._release_quorum == 0
        assert plane.node._release_auto_publish is False

    def test_a_setting_nobody_classified_needs_the_second_grant(self, monkeypatch):
        assert settings_module.MANAGED <= {
            name for name, spec in node_config.SETTINGS.items() if spec[2]}
        assert not settings_module.MANAGED & set(DECISIONS)
        module = settings_module.ConfigModule(control.Context(node=None))
        assert module._may_write(Origin.REMOTE, "added_tomorrow") is False
        assert module._may_write(Origin.GOVERN, "added_tomorrow") is True

    def test_the_bar_moves_nothing_that_is_decided(self):
        assert set(power.FIELDS) <= settings_module.MANAGED

    async def test_launch_is_nobodys_from_here(self, plane):
        for origin in MANAGE_ORIGINS + GOVERN_ORIGINS:
            reply = await plane("config.save",
                                {"settings": {"launch": "/bin/sh"}}, origin)
            assert reply.ok is False
            assert "launch" not in node_config.load(plane.path)[0]

    @pytest.mark.parametrize("name,need", [
        ("release_quorum", "control.updates"),
        ("no_abuse_gossip", "control.trust"), ("console_port", None)])
    async def test_an_app_needs_the_permission_that_names_it(self, name, need, plane):
        class Perms:
            held = {"control.config"}

            def allows(self, _app, permission):
                return permission in self.held

        perms = Perms()
        plane.context.provide(perms=perms)
        plane.plane.set_app_gate(lambda *_: None)
        app = Origin.app("ab" * 8)
        reply = await plane("config.save", {"settings": {name: DECISIONS[name]}}, app)
        assert reply.ok is (need is None)
        if need:
            perms.held = {"control.config", need}
            assert (await plane("config.save", {
                "settings": {name: DECISIONS[name]}}, app)).ok


class TestTheOtherDoorsToTheSameDecision:
    @pytest.mark.parametrize("op", [
        "trust.add", "trust.untrust", "trust.revoke", "trust.forgive",
        "trust.accept_change", "trust.witness", "apps.grant", "apps.permit"])
    def test_they_are_one_grant(self, op):
        plane = control.build(control.Context(node=None))
        entry = plane.find(op)[1]
        assert all(plane.permits(origin, op, entry) for origin in GOVERN_ORIGINS)
        assert not any(plane.permits(origin, op, entry) for origin in MANAGE_ORIGINS)
