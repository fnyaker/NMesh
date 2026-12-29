"""
Which app a connector client may say it is, and with which token.

The shared token says "a local process". It used to open *any* section: a
program holding it could name chat's id and be handed chat's history, receive
its messages and have assertions signed in its name. So the rule under test:

* an id that has a proved owner — a built-in, an installed package, an app that
  ever connected with its own token or that a person granted something — is
  opened by that app's own token and by nothing else;
* every other id keeps working with the shared token, because that is every
  third-party app written against the documented setup;
* a program the node launches is not handed the shared token at all.
"""
import asyncio
import importlib.util
import os
import stat
import sys

import pytest

from src.app_channel import CHAT_APP_ID, GENERIC_APP_ID
from src.app_perms import PermissionBook
from src.app_registry import BUILTIN_APPS, AppRegistry
from src.data_connector import (
    DataConnector, ConnectorClient, _read_frame, _write_frame,
    _AUTH, _AUTH_FAIL, _AUTH_OK, _STORE_GET,
)
from src.process_launcher import ProcessLauncher
from tests.conftest import make_node

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "shared-token"
APP = bytes.fromhex("a1b2c3d4e5f60718")
OTHER = bytes.fromhex("0011223344556677")
BUILT_IN = tuple(app["app_id"] for app in BUILTIN_APPS)


async def _make(book=None, **options):
    """A connector wired the way `scripts/nmesh_node.py` wires it."""
    node, _fake = await make_node()
    conn = DataConnector(
        node, host="127.0.0.1", port=0, token=TOKEN, app_secret=b"\x01" * 32,
        perms=PermissionBook() if book is None else book,
        reserved_names=tuple(app["name"] for app in BUILTIN_APPS), **options)
    await conn.start()
    return node, conn


async def _close(node, conn, *clients):
    for client in clients:
        await client.close()
    await conn.stop()
    await node.stop()


async def _client(conn, app_id, token=None):
    client = ConnectorClient(conn.host, conn.port,
                             token or conn.token_for(app_id), app_id)
    await client.connect()
    return client


async def _refused(conn, app_id, token=TOKEN):
    with pytest.raises(ConnectionError):
        await _client(conn, app_id, token)


async def _is_cut(client):
    """The node ended this client's connection."""
    async with asyncio.timeout(3):
        while client._dead is None:
            await asyncio.sleep(0.01)
    return True


class TestTheSharedTokenIsNobodyInParticular:
    @pytest.mark.parametrize("app_id", BUILT_IN,
                             ids=[app["name"] for app in BUILTIN_APPS])
    async def test_it_does_not_open_a_built_in_app(self, app_id):
        node, conn = await _make()
        own = await _client(conn, app_id)
        try:
            await own.store_put("messages", b"private")
            await _refused(conn, app_id)
            assert await own.store_get("messages") == b"private"
        finally:
            await _close(node, conn, own)

    async def test_a_built_in_is_reserved_by_the_book_alone(self):
        """A connector built with the node's book and no list of names."""
        node, _fake = await make_node()
        conn = DataConnector(node, token=TOKEN, perms=AppRegistry().perms)
        await conn.start()
        try:
            await _refused(conn, CHAT_APP_ID)
        finally:
            await _close(node, conn)

    async def test_an_unknown_app_still_connects_with_it(self):
        """The documented third-party setup: any id nobody owns, and the
        generic section — manifest, drawer and reconnection included."""
        node, conn = await _make()
        try:
            for app_id in (APP, GENERIC_APP_ID):
                for _again in range(2):
                    client = await _client(conn, app_id, TOKEN)
                    held = await client.declare(
                        {"name": "demo", "permissions": ["network", "storage"]})
                    assert held["identified"] is False
                    assert await client.store_put("k", b"v")
                    await client.close()
        finally:
            await _close(node, conn)

    async def test_an_app_that_proved_itself_once_is_its_own_for_good(self, tmp_path):
        book = PermissionBook(str(tmp_path))
        node, conn = await _make(book)
        try:
            await (await _client(conn, APP, TOKEN)).close()
            await (await _client(conn, APP)).close()
            await _refused(conn, APP)
        finally:
            await _close(node, conn)
        # Kept across a restart, and no app without a manifest is invented on
        # the Apps page for it.
        again = PermissionBook(str(tmp_path))
        assert again.overview() == []
        node, conn = await _make(again)
        try:
            await _refused(conn, APP)
            await (await _client(conn, OTHER, TOKEN)).close()
            # A person who forgets the app gives the id back.
            assert again.forget(APP.hex())
            await (await _client(conn, APP, TOKEN)).close()
        finally:
            await _close(node, conn)
        assert not PermissionBook(str(tmp_path)).owned(APP.hex())

    async def test_an_app_a_person_granted_something_is_owned(self):
        book = PermissionBook()
        node, conn = await _make(book)
        try:
            book.declare(APP.hex(), {"name": "demo", "permissions": ["readstate"]})
            await (await _client(conn, APP, TOKEN)).close()     # asked is not granted
            assert book.set_grant(APP.hex(), "readstate", True)
            await _refused(conn, APP)
            # A permission taken back is not a grant.
            assert book.set_grant(APP.hex(), "readstate", False)
            await (await _client(conn, APP, TOKEN)).close()
        finally:
            await _close(node, conn)

    async def test_an_installed_package_is_owned(self):
        node, conn = await _make()
        node.installed_list = lambda: [{"app_id": APP.hex(), "name": "pkg"}]
        try:
            await _refused(conn, APP)
            await (await _client(conn, OTHER, TOKEN)).close()
            await (await _client(conn, APP)).close()
        finally:
            await _close(node, conn)

    async def test_the_generic_section_is_never_anybodys(self):
        """An operator granting the generic section something must not close it
        to every program that names no section."""
        book = PermissionBook()
        node, conn = await _make(book)
        own = await _client(conn, GENERIC_APP_ID)
        shared = await _client(conn, GENERIC_APP_ID, TOKEN)
        try:
            await own.declare({"name": "demo", "permissions": ["readstate"]})
            assert book.set_grant(GENERIC_APP_ID.hex(), "readstate", True)
            assert await shared.whoami() == node.id
            await (await _client(conn, GENERIC_APP_ID, TOKEN)).close()
        finally:
            await _close(node, conn, own, shared)

    async def test_a_squatter_goes_when_the_app_itself_arrives(self):
        node, conn = await _make()
        squatter = await _client(conn, APP, TOKEN)
        bystander = await _client(conn, OTHER, TOKEN)
        own = await _client(conn, APP)
        try:
            assert await _is_cut(squatter)
            assert conn.attached()[APP.hex()]["clients"] == 1
            assert await bystander.whoami() == node.id
            assert await own.whoami() == node.id
        finally:
            await _close(node, conn, squatter, bystander, own)

    async def test_a_live_claim_is_judged_at_every_frame(self):
        """Granted while a shared-token client sits on the id: it may not
        rewrite the manifest — which would drop the grant — nor ask anything."""
        book = PermissionBook()
        node, conn = await _make(book)
        squatter = await _client(conn, APP, TOKEN)
        try:
            await squatter.declare({"name": "demo", "permissions": ["readstate"]})
            assert book.set_grant(APP.hex(), "readstate", True)
            with pytest.raises((ConnectionError, OSError, EOFError)):
                await squatter.declare({"name": "demo", "permissions": []})
            assert book.allows(APP.hex(), "readstate")
            assert await _is_cut(squatter)
        finally:
            await _close(node, conn, squatter)

    async def test_a_message_is_not_delivered_to_a_claim_that_lapsed(self):
        book = PermissionBook()
        node, conn = await _make(book)
        squatter = await _client(conn, APP, TOKEN)
        try:
            [writer] = conn._clients
            assert conn._permitted(writer, "network")
            book.prove(APP.hex())
            assert not conn._permitted(writer, "network")
        finally:
            await _close(node, conn, squatter)

    async def test_the_refusal_says_what_to_do_to_whoever_can_act(self):
        """The app reads a reason, the operator one line on the board. A wrong
        token is told nothing."""
        node, conn = await _make()
        try:
            with pytest.raises(ConnectionError, match="own token"):
                await _client(conn, CHAT_APP_ID, TOKEN)
            await _refused(conn, CHAT_APP_ID)
            [row] = [row for row in node.alerts.alerts()
                     if row["source"] == "connector"]
            assert row["count"] == 2 and CHAT_APP_ID.hex() in row["detail"]
            reader, writer = await asyncio.open_connection(conn.host, conn.port)
            await _write_frame(writer, _AUTH, CHAT_APP_ID + b"wrong")
            assert await _read_frame(reader) == (_AUTH_FAIL, b"")
            writer.close()
        finally:
            await _close(node, conn)


class TestTheBookRemembersWhoProvedItself:
    def test_a_damaged_list_proves_nothing(self, tmp_path):
        path = tmp_path / "app_perms.json"
        for own in ('"a1b2c3d4e5f60718"', '[1, null, {}, "zz", "A1B2C3D4E5F60718"]',
                    '{"a1b2c3d4e5f60718": true}', "7"):
            path.write_text('{"apps": {}, "own": %s}' % own)
            book = PermissionBook(str(tmp_path))
            assert not book.owned(APP.hex())
            assert book.prove(APP.hex()) is None and book.owned(APP.hex())

    def test_it_is_bounded(self):
        from src import app_perms
        book = PermissionBook()
        for number in range(app_perms.MAX_PROVED + 5):
            book.prove(f"{number:016x}")
        assert not book.owned(f"{0:016x}")
        assert book.owned(f"{app_perms.MAX_PROVED + 4:016x}")
        assert len(book._proved) == app_perms.MAX_PROVED


class TestALaunchedProgramHasATokenOfItsOwn:
    async def _child(self, launcher, tmp_path, **options):
        out = tmp_path / "token"
        child = ("import os,sys;open(sys.argv[1],'w')"
                 ".write(os.environ['NMESH_CONNECTOR_TOKEN'])")
        launched = await launcher.launch([sys.executable, "-c", child, str(out)],
                                         **options)
        await asyncio.wait_for(launched.process.wait(), 15)
        return out.read_text()

    async def test_it_is_not_the_shared_one_and_opens_one_section(self, tmp_path):
        node, conn = await _make()
        launcher = ProcessLauncher(conn, node_id=node.id)
        try:
            token = await self._child(launcher, tmp_path)
            assert token != conn.token
            await _refused(conn, CHAT_APP_ID, token)
            # Whatever id the program itself declares, as before — and then no
            # other: one launched program is one app.
            first = await _client(conn, APP, token)
            assert (await first.permissions())["identified"] is False
            await _refused(conn, OTHER, token)
            await first.close()
            await (await _client(conn, APP, token)).close()
            assert await self._child(launcher, tmp_path) != token
        finally:
            await launcher.stop_all()
            await _refused(conn, APP, token)        # gone with the program
            await _close(node, conn)

    async def test_one_launched_as_an_app_gets_that_apps(self, tmp_path):
        node, conn = await _make()
        launcher = ProcessLauncher(conn, node_id=node.id)
        try:
            token = await self._child(launcher, tmp_path, app_id=APP)
            assert token == conn.token_for(APP)
        finally:
            await launcher.stop_all()
            await _close(node, conn)

    async def test_a_command_that_does_not_start_leaves_no_token(self):
        node, conn = await _make()
        launcher = ProcessLauncher(conn, node_id=node.id)
        try:
            with pytest.raises(OSError):
                await launcher.launch(["/nonexistent/program"])
            assert conn._launch_tokens == {}
        finally:
            await _close(node, conn)


def _launcher_script():
    spec = importlib.util.spec_from_file_location(
        "nmesh_node_for_token", os.path.join(ROOT, "scripts", "nmesh_node.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTheSharedTokenIsReadNotPrinted:
    async def test_the_banner_names_a_private_file(self, tmp_path):
        node, conn = await _make()
        try:
            stale = tmp_path / "connector.token"
            stale.write_text("old")
            stale.chmod(0o644)
            # What a start killed half way left, under the same process id.
            (tmp_path / f"connector.token.tmp.{os.getpid()}").write_text("half")
            banner = _launcher_script()._connector_token_note(
                conn, str(tmp_path), terminal=True)
            assert TOKEN not in banner and str(stale) in banner
            assert stale.read_text().strip() == TOKEN
            assert stat.S_IMODE(stale.stat().st_mode) == 0o600
            assert os.listdir(tmp_path) == ["connector.token"]
        finally:
            await _close(node, conn)
        assert os.listdir(tmp_path) == []       # it opens nothing any more

    async def test_without_a_state_directory_only_a_terminal_sees_it(self):
        node, conn = await _make()
        try:
            note = _launcher_script()._connector_token_note
            assert TOKEN in note(conn, None, terminal=True)
            assert TOKEN not in note(conn, None, terminal=False)
        finally:
            await _close(node, conn)

    def test_nothing_else_in_the_launcher_prints_it(self):
        with open(os.path.join(ROOT, "scripts", "nmesh_node.py")) as handle:
            source = handle.read()
        body = source.split("def _connector_token_note")[1].split("\ndef ")[0]
        assert source.count("connector.token}") == body.count("connector.token}")
