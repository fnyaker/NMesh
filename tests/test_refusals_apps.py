"""What the apps and the update path must refuse, each beside what they accept.

Every test here starts from a request that is valid in full and is accepted,
then changes one thing and reads the refusal in what the node did, not in the
absence of an exception. A refusal with no accepted twin can pass for any
reason at all: a typo in the fixture refuses as well as the rule does.
"""
import asyncio
import hashlib
import json
import ssl

import pytest

from src import pkg_dir, updater
from src.app_auth import AppAuth
from src.apps import fleet
from src.apps import fleet_portainer as portainer
from src.apps.fleet import FleetApp
from src.crypto import CryptoIdentity
from src.node_id import NodeID
from src.webconsole import _generate_self_signed
from tests.test_console_fleet import _make as _fleet_console
from tests.test_console_fleet import _post
from tests.test_release_mesh import _node, _tree
from tests.test_webconsole import _login


# ---------------------------------------------------------------------------
# A pinned Portainer
# ---------------------------------------------------------------------------

class _TlsPortainer:
    """A Portainer behind TLS that remembers every byte a client sent it."""

    def __init__(self, cert_pem: bytes, key_pem: bytes, folder) -> None:
        cert, key = folder / "cert.pem", folder / "key.pem"
        cert.write_bytes(cert_pem)
        key.write_bytes(key_pem)
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(cert, key)
        self.fingerprint = hashlib.sha256(
            ssl.PEM_cert_to_DER_cert(cert_pem.decode())).hexdigest()
        self.heard: asyncio.Queue[bytes] = asyncio.Queue()

    async def __aenter__(self):
        self._server = await asyncio.start_server(
            self._serve, "127.0.0.1", 0, ssl=self._context)
        self.url = f"https://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self

    async def __aexit__(self, *_exc):
        self._server.close()
        await self._server.wait_closed()

    async def _serve(self, reader, writer):
        heard = b""
        try:
            while b"\r\n\r\n" not in heard:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                heard += chunk
            if heard:
                body = json.dumps([{"Id": 3, "Name": "site"}]).encode()
                writer.write(b"HTTP/1.1 200 x\r\nContent-Length: %d\r\n\r\n%s"
                             % (len(body), body))
                await writer.drain()
        except OSError:
            pass
        finally:
            self.heard.put_nowait(heard)
            writer.close()


class TestAPinnedPortainer:
    """With a pin set the chain is not checked, so the pin is the only thing
    between the token and whoever answers on that address."""

    async def test_the_pinned_certificate_is_the_only_one_that_gets_the_token(
            self, tmp_path):
        async with _TlsPortainer(*_generate_self_signed("127.0.0.1"),
                                 tmp_path) as server:
            client = portainer.Portainer(server.url, "ptr_tok",
                                         fingerprint=server.fingerprint)
            assert [stack["name"] for stack in await client.stacks()] == ["site"]
            assert b"ptr_tok" in await asyncio.wait_for(server.heard.get(), 10)

            other = portainer.Portainer(server.url, "ptr_tok",
                                        fingerprint="ab" * 32)
            with pytest.raises(portainer.PortainerError) as refused:
                await other.stacks()
            assert "different certificate" in str(refused.value)
            assert await asyncio.wait_for(server.heard.get(), 10) == b""

    async def test_without_a_pin_an_unknown_issuer_is_refused(self, tmp_path):
        """No pin means the ordinary chain check, not no check."""
        async with _TlsPortainer(*_generate_self_signed("127.0.0.1"),
                                 tmp_path) as server:
            with pytest.raises(portainer.PortainerError):
                await portainer.Portainer(server.url, "ptr_tok").stacks()
            # Refused during the handshake: no connection was ever handed over.
            assert server.heard.empty()


# ---------------------------------------------------------------------------
# A subscription that installs on its own
# ---------------------------------------------------------------------------

class TestAWatchedAppInstallsItself:
    """The refusals of this pass mean nothing until it is seen installing."""

    async def _watched(self, *, auto=True, quorum=1, pinned=True):
        node = _node()
        await node.publish_store_app("Sketchpad", "1.0.0",
                                     {"main.py": b"print(1)\n"})
        record_id = node.find_packages("sketch")[0]["id"]
        if pinned:
            node.trust_package_signer(record_id)
        node.subscribe_package(record_id, auto=auto, quorum=quorum)
        return node

    async def test_it_installs_once_everybody_asked_for_agrees(self):
        node = await self._watched()
        try:
            await node._subscribed_install_pass()
            assert [(app["name"], app["version"]) for app in node.installed_list()] \
                == [("Sketchpad", "1.0.0")]
        finally:
            await node.stop()

    @pytest.mark.parametrize("changed", [
        {"pinned": False}, {"quorum": 2}, {"auto": False},
    ], ids=["a key nobody chose", "one party short", "not asked to"])
    async def test_it_does_not_with_one_condition_missing(self, changed):
        node = await self._watched(**changed)
        try:
            await node._subscribed_install_pass()
            assert node.installed_list() == []
        finally:
            await node.stop()


class TestWatchedNodeSoftwareInstallsItself:
    """The same pass on the payload that replaces the node's own program: a
    subscription widens none of the gates an unattended release goes through."""

    async def _watched(self, tmp_path, monkeypatch, *, version="9.9.9",
                       pinned_auto=True, quorum=1):
        publisher, node = _node(), _node()
        info = await publisher.publish_release(_tree(str(tmp_path), version))
        node._packages = publisher._packages
        # What the DHT would have carried across: the signed descriptor.
        release = publisher._releases.get(info["release"])
        node._dht_store.put(release["key"], release["release"])
        for raw in publisher._package_records.values():
            node._package_book.offer(
                pkg_dir.parse_record(raw, node._identity.verify), raw)
        record_id = node.find_packages("nmesh")[0]["id"]
        node.trust_package_signer(record_id, auto=pinned_auto)
        node.subscribe_package(record_id, auto=True, quorum=quorum)
        installed = []

        async def apply_files(files, version, **kwargs):
            installed.append(version)
            return {"applied": version, "restart_required": True}

        monkeypatch.setattr(updater, "apply_files", apply_files)
        node.set_restart_hook(lambda: True)
        return publisher, node, installed

    async def test_it_installs_what_a_key_pinned_for_it_signed(self, tmp_path,
                                                               monkeypatch):
        publisher, node, installed = await self._watched(tmp_path, monkeypatch)
        try:
            await node._subscribed_install_pass()
            assert installed == ["9.9.9"]
        finally:
            await publisher.stop(); await node.stop()

    @pytest.mark.parametrize("changed", [
        {"pinned_auto": False}, {"quorum": 2}, {"version": "0.0.1"},
    ], ids=["pinned for a person to press", "one party short", "older than ours"])
    async def test_it_does_not_with_one_condition_missing(self, tmp_path,
                                                          monkeypatch, changed):
        publisher, node, installed = await self._watched(tmp_path, monkeypatch,
                                                         **changed)
        try:
            await node._subscribed_install_pass()
            assert installed == []
        finally:
            await publisher.stop(); await node.stop()


# ---------------------------------------------------------------------------
# Approving an enrolment from the console
# ---------------------------------------------------------------------------

class TestApprovingFromTheConsole:
    """What the fleet page sends is a list of ticked boxes, and it goes through
    the route, the bridge and the app before anything is granted."""

    @staticmethod
    async def _approve(caps) -> list | None:
        """An operator asks for ``status`` and ``shell``, a person answers with
        ``caps``: the rights the ledger holds afterwards, or None."""
        node, console, host, built = await _fleet_console(enabled=True)
        try:
            app: FleetApp = built["app"]
            identity = CryptoIdentity()
            operator = NodeID.from_public_key(identity.dsa_public_key)
            asking = FleetApp(None, AppAuth(identity, fleet.FLEET_APP_ID, operator),
                              auto_status=False)
            app._dispatch(operator, asking._signed_frame(
                fleet.ENROL_REQUEST, app.node_id, fleet.PURPOSE_ENROL,
                {"caps": ["status", "shell"], "label": "lab"}))
            assert [p["id"] for p in app.state.pending_in()] == [operator.raw.hex()]
            _status, token = await _login(console)
            await _post(console, "/api/fleet/approve", token,
                        {"node": operator.raw.hex(), "caps": caps})
            entry = app.state.operator(operator.raw.hex())
            return None if entry is None else sorted(entry["caps"])
        finally:
            console.stop()
            await host.stop_all()
            await node.stop()

    async def test_what_is_ticked_is_what_is_granted(self):
        assert await self._approve(["status"]) == ["status"]

    @pytest.mark.xfail(strict=True, reason="T10: nothing ticked reaches the app "
                       "as nothing said, and everything asked for is granted")
    async def test_nothing_ticked_grants_nothing(self):
        assert await self._approve([]) is None

    @pytest.mark.xfail(strict=True, reason="T10: a list with no known right in it "
                       "is emptied by the bridge, and everything is granted")
    async def test_a_right_that_does_not_exist_grants_nothing(self):
        assert await self._approve(["no-such-right"]) is None
