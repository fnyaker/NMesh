"""
Data connector tests — the app-facing DATA plane.

Focus on the auth boundary (token required before anything), the send/receive
round-trip against a live node, and framing hardening.
"""
import asyncio
import time

import pytest

from src import data_connector
from src.data_connector import (
    DataConnector, ConnectorClient, _read_frame, _write_frame, _LEN,
    _AUTH, _SEND, _WHOAMI, _AUTH_OK, _AUTH_FAIL, _RECV, _WHOAMI_RESP,
    _ATTENDED, _MAX_FRAME, _STORE_OK, _STORE_PUT,
)
from src.app_storage import MAX_KEY_LEN, MAX_VALUE
from src.app_channel import APP_ID_LEN, GENERIC_APP_ID, builtin_id, frame
from src.node_id import NodeID
from src.node import MeshNode
from tests.conftest import make_manager, make_node
import os

TOKEN = "test-token-abc"
APP = GENERIC_APP_ID   # the section the test client speaks on


async def _make():
    node, fake = await make_node()
    conn = DataConnector(node, host="127.0.0.1", port=0, token=TOKEN)
    await conn.start()
    return node, fake, conn


async def _open(conn):
    return await asyncio.open_connection(conn._host, conn.port)


async def _auth(reader, writer, token=TOKEN, app_id=APP):
    # AUTH declares the client's app section, then the token.
    await _write_frame(writer, _AUTH, app_id + token.encode())
    ftype, _ = await _read_frame(reader)
    return ftype


async def _until(predicate, timeout=2.0):
    """AUTH_OK is written before the client is booked in, and a declaration
    sent after it is read a turn later. Wait for the server to have caught up
    rather than sleeping a guessed amount."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


class TestAuth:
    async def test_wrong_token_rejected(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer, "wrong") == _AUTH_FAIL
            assert await reader.read(1) == b""   # server closed us
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_correct_token_accepted(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_send_before_auth_ignored(self):
        # First frame isn't AUTH → treated as failed auth, connection closed.
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            await _write_frame(writer, _SEND, os.urandom(20) + b"hi")
            ftype, _ = await _read_frame(reader)
            assert ftype == _AUTH_FAIL
            writer.close()
        finally:
            await conn.stop(); await node.stop()


async def _closed(reader) -> bool:
    """Did the connector close it, without a word?"""
    try:
        return await asyncio.wait_for(reader.read(1), 5.0) == b""
    except ConnectionResetError:
        return True


class TestConnectionsThatSayNothing:
    """What opens the door and never speaks holds a place, on a port every
    program of the machine can reach. Places are counted, and lent for a time."""

    async def test_one_that_never_authenticates_is_hung_up_on(self, monkeypatch):
        monkeypatch.setattr(data_connector, "_AUTH_DEADLINE", 0.1)
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _closed(reader)
            assert await _until(lambda: conn._pending == 0)
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_only_so_many_may_be_waiting(self, monkeypatch):
        monkeypatch.setattr(data_connector, "_MAX_PENDING_CLIENTS", 2)
        node, _, conn = await _make()
        try:
            silent = [await _open(conn) for _ in range(2)]
            assert await _until(lambda: conn._pending == 2)
            reader, writer = await _open(conn)
            assert await _closed(reader)            # the token is not even read
            writer.close()
            # One leaves, and its place is somebody's again.
            silent[0][1].close()
            assert await _until(lambda: conn._pending == 1)
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            for _reader, other in (*silent, (reader, writer)):
                other.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_only_so_many_may_be_connected(self, monkeypatch):
        monkeypatch.setattr(data_connector, "_MAX_CLIENTS", 2)
        node, _, conn = await _make()
        try:
            held = [await _open(conn) for _ in range(2)]
            for pair in held:
                assert await _auth(*pair) == _AUTH_OK
            reader, writer = await _open(conn)
            assert await _closed(reader)
            writer.close()
            held[0][1].close()
            assert await _until(lambda: len(conn._clients) == 1)
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            for _reader, other in (*held, (reader, writer)):
                other.close()
        finally:
            await conn.stop(); await node.stop()


class TestSendReceive:
    async def test_send_reaches_node(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            target = NodeID(os.urandom(20))
            await _write_frame(writer, _SEND, target.raw + b"payload-out")
            # No route → node buffers it as pending E2E data, framed with the
            # client's app id so the far end can demultiplex it.
            for _ in range(50):
                if target in node._e2e_pending_data:
                    break
                await asyncio.sleep(0.02)
            assert node._e2e_pending_data.get(target) == [frame(APP, b"payload-out")]
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_whoami(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            await _auth(reader, writer)
            await _write_frame(writer, _WHOAMI, b"")
            ftype, body = await _read_frame(reader)
            assert ftype == _WHOAMI_RESP
            assert body == node.id.raw
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_inbound_message_pushed(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            await _auth(reader, writer)
            src = NodeID(os.urandom(20))
            # Inbound DATA is framed with the app id; the connector demultiplexes
            # it and delivers only the payload (section header stripped).
            node._data_queue.put_nowait((src, frame(APP, b"incoming")))
            ftype, body = await asyncio.wait_for(_read_frame(reader), timeout=2.0)
            assert ftype == _RECV
            assert body[:20] == src.raw
            assert body[20:] == b"incoming"
            writer.close()
        finally:
            await conn.stop(); await node.stop()


class TestHardening:
    async def test_oversized_frame_closes(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            writer.write(_LEN.pack(10 ** 7))   # absurd length prefix
            await writer.drain()
            # At once: nothing more of it is waited for.
            assert await asyncio.wait_for(reader.read(1), 2) == b""
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_token_is_generated_when_absent(self):
        node, _ = await make_node()
        conn = DataConnector(node)
        assert conn.token and len(conn.token) >= 16
        await node.stop()


class TestConnectorClient:
    async def test_client_whoami_and_recv(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN)
        try:
            await client.connect()
            assert (await client.whoami()) == node.id
            # A message the node delivers on this client's section is surfaced.
            src = NodeID(os.urandom(20))
            node._data_queue.put_nowait((src, frame(GENERIC_APP_ID, b"hello app")))
            got_src, got = await asyncio.wait_for(client.recv(), timeout=2.0)
            assert got_src == src and got == b"hello app"
        finally:
            await client.close()
            await conn.stop()
            await node.stop()

    async def test_from_env(self):
        env = {"NMESH_CONNECTOR_HOST": "127.0.0.1",
               "NMESH_CONNECTOR_PORT": "1234",
               "NMESH_CONNECTOR_TOKEN": "tok"}
        client = ConnectorClient.from_env(env)
        assert client._host == "127.0.0.1" and client._port == 1234 and client._token == "tok"
        assert client._app_id == GENERIC_APP_ID   # no NMESH_APP_ID → generic section

    async def test_from_env_reads_app_id(self):
        app = builtin_id("widget")
        env = {"NMESH_CONNECTOR_HOST": "127.0.0.1", "NMESH_CONNECTOR_PORT": "1",
               "NMESH_CONNECTOR_TOKEN": "t", "NMESH_APP_ID": app.hex()}
        assert ConnectorClient.from_env(env)._app_id == app


class TestSections:
    """App-id demultiplexing: a client only receives its own section, and
    unsectioned traffic is dropped (reject by default)."""

    async def test_sections_are_isolated(self):
        node, _, conn = await _make()
        a_app = builtin_id("alpha")
        b_app = builtin_id("beta")
        r1, w1 = await _open(conn)
        r2, w2 = await _open(conn)
        try:
            assert await _auth(r1, w1, app_id=a_app) == _AUTH_OK
            assert await _auth(r2, w2, app_id=b_app) == _AUTH_OK
            src = NodeID(os.urandom(20))
            node._data_queue.put_nowait((src, frame(a_app, b"for-alpha")))
            # The alpha client gets it…
            ftype, body = await asyncio.wait_for(_read_frame(r1), timeout=2.0)
            assert ftype == _RECV and body[20:] == b"for-alpha"
            # …and the beta client does not (nothing queued for its section).
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_read_frame(r2), timeout=0.4)
            w1.close(); w2.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_unsectioned_message_dropped(self):
        node, _, conn = await _make()
        reader, writer = await _open(conn)
        try:
            await _auth(reader, writer)
            src = NodeID(os.urandom(20))
            node._data_queue.put_nowait((src, b"x"))  # shorter than a section header
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(_read_frame(reader), timeout=0.5)
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_auth_without_app_id_rejected(self):
        node, _, conn = await _make()
        reader, writer = await _open(conn)
        try:
            # Token alone, no room for a section header → rejected.
            await _write_frame(writer, _AUTH, TOKEN.encode()[:APP_ID_LEN - 1])
            ftype, _ = await _read_frame(reader)
            assert ftype == _AUTH_FAIL
            writer.close()
        finally:
            await conn.stop(); await node.stop()


class TestLocalStore:
    """The per-app drawer, driven over the connector. The app never names its
    drawer — the node uses the app id bound at AUTH."""

    async def test_put_get_delete_list(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            assert await client.store_get("k") is None
            assert await client.store_put("k", b"value") is True
            assert await client.store_get("k") == b"value"
            assert await client.store_put("k2", b"v2") is True
            assert await client.store_list() == ["k", "k2"]
            assert await client.store_delete("k") is True
            assert await client.store_get("k") is None
            assert await client.store_list() == ["k2"]
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_drawers_isolated_by_app_section(self):
        node, _, conn = await _make()
        alpha = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("alpha"))
        beta = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("beta"))
        try:
            await alpha.connect(); await beta.connect()
            await alpha.store_put("shared-key", b"alpha-data")
            await beta.store_put("shared-key", b"beta-data")
            # Same key string, different sections → different values, no bleed.
            assert await alpha.store_get("shared-key") == b"alpha-data"
            assert await beta.store_get("shared-key") == b"beta-data"
        finally:
            await alpha.close(); await beta.close()
            await conn.stop(); await node.stop()

    async def test_store_survives_interleaved_recv(self):
        # A store round-trip must tolerate inbound DATA arriving mid-request: the
        # client buffers RECV frames and still returns the store reply.
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            src = NodeID(os.urandom(20))
            node._data_queue.put_nowait((src, frame(GENERIC_APP_ID, b"inbound")))
            assert await client.store_put("k", b"v") is True
            # The buffered inbound message is still delivered afterwards.
            got_src, got = await asyncio.wait_for(client.recv(), timeout=2.0)
            assert got_src == src and got == b"inbound"
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_large_value_within_frame_roundtrips(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            big = os.urandom(48 * 1024)
            assert await client.store_put("blob", big) is True
            assert await client.store_get("blob") == big
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_the_largest_value_the_drawer_takes_goes_through(self):
        """Past 70 KB the node hung up on the frame, and the app that had only
        kept a picture lost its connection and everything it was doing."""
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            assert client.max_value == MAX_VALUE
            big, key = os.urandom(MAX_VALUE), "\U0001F600" * MAX_KEY_LEN
            assert await client.store_put(key, big) is True
            assert await client.store_get(key) == big
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_past_that_the_app_is_told_and_stays_connected(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            with pytest.raises(ValueError, match="split it"):
                await client.store_put("blob", bytes(MAX_VALUE + 1))
            with pytest.raises(ValueError, match="key"):
                await client.store_put("k" * (MAX_KEY_LEN + 1), b"v")
            with pytest.raises(ValueError, match="one message"):
                await client.send(NodeID(os.urandom(20)), bytes(_MAX_FRAME))
            assert await client.store_put("k", b"v") is True
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_a_node_from_before_is_not_sent_what_it_hangs_up_on(self):
        """It answers AUTH with an empty body, and takes 70 000 bytes a frame."""
        frames = []

        async def old_node(reader, writer):
            await _read_frame(reader)
            await _write_frame(writer, _AUTH_OK, b"")
            while True:
                ftype, body = await _read_frame(reader)
                if ftype == _STORE_PUT:
                    frames.append(len(body))
                    await _write_frame(writer, _STORE_OK, b"\x01")

        server = await asyncio.start_server(old_node, "127.0.0.1", 0)
        client = ConnectorClient("127.0.0.1", server.sockets[0].getsockname()[1],
                                 TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            with pytest.raises(ValueError, match="split it"):
                await client.store_put("blob", bytes(80_000))
            key = "\U0001F600" * MAX_KEY_LEN
            assert await client.store_put(key, bytes(client.max_value)) is True
            assert frames and frames[0] < _MAX_FRAME
        finally:
            await client.close(); server.close()

    async def test_only_a_drawer_value_may_be_that_long(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _SEND, bytes(_MAX_FRAME + 1))
            try:
                assert await asyncio.wait_for(reader.read(1), 5) == b""
            except ConnectionResetError:
                pass                # closed on the bytes it did not read
            writer.close()
        finally:
            await conn.stop(); await node.stop()


class TestAppDHT:
    """The per-app DHT, driven over the connector. The app supplies content and
    (for private) a key; the node namespaces by the session's app id."""

    async def test_public_put_get(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            key = await client.dht_put(b"public-entry")
            assert key is not None and len(key) == 20
            assert await client.dht_get(key) == b"public-entry"
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_private_put_get(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            enc = b"k" * 32
            key = await client.dht_put(b"private-entry", enc)
            assert key is not None
            assert await client.dht_get(key, enc) == b"private-entry"
            assert await client.dht_get(key) is None            # no key
            assert await client.dht_get(key, b"z" * 32) is None  # wrong key
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_namespace_isolation_across_sections(self):
        node, _, conn = await _make()
        alpha = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("alpha"))
        beta = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("beta"))
        try:
            await alpha.connect(); await beta.connect()
            key = await alpha.dht_put(b"alpha-only")
            # Beta holds the exact content key but reads nothing (other namespace).
            assert await beta.dht_get(key) is None
            assert await alpha.dht_get(key) == b"alpha-only"
        finally:
            await alpha.close(); await beta.close()
            await conn.stop(); await node.stop()

    async def test_oversized_content_signals_failure(self):
        from src.app_dht import MAX_CONTENT
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            # Within the connector frame budget but past the DHT value ceiling:
            # the node refuses it and the client sees None (empty key reply).
            assert await client.dht_put(b"x" * (MAX_CONTENT + 1)) is None
        finally:
            await client.close(); await conn.stop(); await node.stop()


class TestOneReader:
    """A request made while the app is waiting for messages must still answer.

    Two coroutines reading one socket is a lost frame: the one parked in
    ``recv`` swallows a reply meant for the other, which then waits for
    something already thrown away. That is a hang, not an error, so it gets its
    own tests."""

    async def test_a_request_answers_while_recv_is_waiting(self):
        node, _, conn = await _make()
        node.set_pseudo("alice")
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            waiting = asyncio.create_task(client.recv())
            await asyncio.sleep(0)          # let it park inside recv()
            assert await asyncio.wait_for(client.my_pseudo(), timeout=5.0) == "alice"
            assert await asyncio.wait_for(client.whoami(), timeout=5.0) == node.id
            waiting.cancel()
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_messages_are_not_lost_to_a_concurrent_request(self):
        node, _, conn = await _make()
        node.set_pseudo("alice")
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            for _ in range(5):
                assert await asyncio.wait_for(client.my_pseudo(), timeout=5.0) == "alice"
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_a_dead_link_wakes_everyone_instead_of_hanging(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            waiting = asyncio.create_task(client.recv())
            await asyncio.sleep(0)
            await conn.stop()
            with pytest.raises(Exception):
                await asyncio.wait_for(waiting, timeout=5.0)
        finally:
            await client.close(); await node.stop()


class TestShutdown:
    """Stopping the connector while apps are still attached.

    The trap is a version change, not a race. Python 3.12 made
    ``asyncio.Server.wait_closed()`` wait for every *accepted connection* to
    finish, not only for the listening socket to shut. Awaiting it before
    dropping the clients is then a deadlock — the wait needs the handlers to
    end, and the only thing that ends them is the close that comes after. On
    3.11 it returned at once, so the ordering read as correct for as long as
    the interpreter stayed still, and the symptom when it moved was a test run
    that hung until the timeout killed the worker."""

    async def test_stop_returns_with_a_client_still_attached(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            parked = asyncio.create_task(client.recv())
            await asyncio.sleep(0)          # let the handler park on the read
            await asyncio.wait_for(conn.stop(), timeout=5.0)
            parked.cancel()
        finally:
            await client.close(); await node.stop()

    async def test_stop_returns_with_several_clients_attached(self):
        """One straggler must not hold the shutdown for the others either."""
        node, _, conn = await _make()
        clients = [ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
                   for _ in range(4)]
        parked = []
        try:
            for client in clients:
                await client.connect()
                parked.append(asyncio.create_task(client.recv()))
            await asyncio.sleep(0)
            await asyncio.wait_for(conn.stop(), timeout=5.0)
            for task in parked:
                task.cancel()
        finally:
            for client in clients:
                await client.close()
            await node.stop()


class TestPseudos:
    """Reading pseudos over the connector. There is no frame that writes one."""

    async def test_read_own_pseudo_and_search(self):
        node, _, conn = await _make()
        node.set_pseudo("Alice Ada")
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            assert await client.my_pseudo() == "Alice Ada"
            res = await client.lookup_pseudo("ali")   # partial, case-insensitive
            assert [r["id"] for r in res] == [node.id.raw.hex()]
            assert res[0]["pseudo"] == "Alice Ada"
            assert await client.lookup_pseudo("nobody") == []
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_resolve_ids_to_names(self):
        node, _, conn = await _make()
        node.set_pseudo("Alice")
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            unknown = "ff" * 20
            names = await client.pseudos_of([node.id.raw.hex(), unknown])
            # An id with no known name is simply absent — the caller shows the id.
            assert names == {node.id.raw.hex(): "Alice"}
        finally:
            await client.close(); await conn.stop(); await node.stop()

    async def test_every_app_sees_the_same_name(self):
        # The pseudo is the node's, so two apps cannot disagree about it — which
        # is the whole reason it moved off the app.
        node, _, conn = await _make()
        node.set_pseudo("alice")
        alpha = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("alpha"))
        beta = ConnectorClient(conn.host, conn.port, TOKEN, builtin_id("beta"))
        try:
            await alpha.connect(); await beta.connect()
            assert await alpha.my_pseudo() == await beta.my_pseudo() == "alice"
            assert await beta.lookup_pseudo("alice") == await alpha.lookup_pseudo("alice")
        finally:
            await alpha.close(); await beta.close()
            await conn.stop(); await node.stop()

    async def test_an_app_cannot_rename_the_node(self):
        node, _, conn = await _make()
        node.set_pseudo("alice")
        client = ConnectorClient(conn.host, conn.port, TOKEN, GENERIC_APP_ID)
        try:
            await client.connect()
            assert not hasattr(client, "publish_pseudo")
            assert not hasattr(client, "set_pseudo")
            assert node.pseudo == "alice"
        finally:
            await client.close(); await conn.stop(); await node.stop()


# ---------------------------------------------------------------------------
# App identity over the connector (the SSO an external app gets)
# ---------------------------------------------------------------------------

class TestConnectorAppAuth:
    """The connector hands an app the node's identity as a login. The property
    that matters: the app id comes from the AUTH session, so one app can never
    speak for another's section, and the node never signs app-chosen bytes."""

    async def _pair(self):
        from src.app_auth import CTX_LEN, ctx_hash
        node = MeshNode(transport_manager=make_manager())
        conn = DataConnector(node, host="127.0.0.1", port=0)
        await conn.start()
        return node, conn

    async def test_mint_and_verify_roundtrip(self):
        from src.app_auth import ctx_hash
        node, conn = await self._pair()
        app_id = builtin_id("auth-demo")
        client = ConnectorClient(conn.host, conn.port, conn.token, app_id)
        await client.connect()
        try:
            ctx = ctx_hash(b"reboot now")
            blob = await client.assert_to(node.id, "demo.action", ctx)
            assert blob
            principal = await client.verify_assertion(blob, purpose="demo.action",
                                                      ctx=ctx)
            assert principal is not None
            assert principal["id"] == node.id.raw.hex()
            assert principal["purpose"] == "demo.action"
        finally:
            await client.close()
            await conn.stop()
            await node.stop()

    async def test_assertion_is_bound_to_its_section(self):
        """An assertion minted in one app's section must not verify in another's
        — that is the whole point of scoping."""
        node, conn = await self._pair()
        one = ConnectorClient(conn.host, conn.port, conn.token,
                              builtin_id("app-one"))
        two = ConnectorClient(conn.host, conn.port, conn.token,
                              builtin_id("app-two"))
        await one.connect()
        await two.connect()
        try:
            blob = await one.assert_to(node.id, "shared.purpose")
            assert await one.verify_assertion(blob, purpose="shared.purpose")
            assert await two.verify_assertion(blob, purpose="shared.purpose") is None
        finally:
            await one.close()
            await two.close()
            await conn.stop()
            await node.stop()

    async def test_replay_is_refused(self):
        node, conn = await self._pair()
        client = ConnectorClient(conn.host, conn.port, conn.token,
                                 builtin_id("replay-demo"))
        await client.connect()
        try:
            blob = await client.assert_to(node.id, "once")
            assert await client.verify_assertion(blob, purpose="once") is not None
            assert await client.verify_assertion(blob, purpose="once") is None
        finally:
            await client.close()
            await conn.stop()
            await node.stop()

    async def test_wrong_purpose_is_refused(self):
        node, conn = await self._pair()
        client = ConnectorClient(conn.host, conn.port, conn.token,
                                 builtin_id("purpose-demo"))
        await client.connect()
        try:
            blob = await client.assert_to(node.id, "read.status")
            assert await client.verify_assertion(blob, purpose="open.shell") is None
        finally:
            await client.close()
            await conn.stop()
            await node.stop()

    async def test_bad_minting_input_is_refused_not_raised(self):
        node, conn = await self._pair()
        client = ConnectorClient(conn.host, conn.port, conn.token,
                                 builtin_id("bounds-demo"))
        await client.connect()
        try:
            assert await client.assert_to(node.id, "") is None
            assert await client.assert_to(node.id, "x" * 500) is None
            assert await client.assert_to(node.id, "ok", ttl=0) is None
            assert await client.assert_to(node.id, "ok", ttl=10 ** 9) is None
        finally:
            await client.close()
            await conn.stop()
            await node.stop()

    async def test_garbage_never_verifies_and_never_crashes(self):
        node, conn = await self._pair()
        client = ConnectorClient(conn.host, conn.port, conn.token,
                                 builtin_id("fuzz-demo"))
        await client.connect()
        try:
            for _ in range(60):
                assert await client.verify_assertion(os.urandom(96)) is None
            # The section still works afterwards.
            blob = await client.assert_to(node.id, "still.alive")
            assert await client.verify_assertion(blob, purpose="still.alive")
        finally:
            await client.close()
            await conn.stop()
            await node.stop()


class TestWhoCountsAsSomebodyBeingHere:
    """What the node asks this connector (`hold_awake`) is whether anybody is
    using it — the answer drives MLO, which is a probe ten times a second per
    bundled link and is not worth paying for in an empty room.

    The answer is **not** "is a socket attached". The node attaches its own
    built-in apps at boot (chat is enabled by default), so that answer was yes
    on a machine nobody had touched in a week, and such a node never went back
    to sleep."""

    async def test_an_app_that_says_nothing_is_somebody(self):
        """Every client written before the declaration existed, and every app a
        person started: saying nothing has to keep meaning what it meant."""
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            assert await _until(lambda: conn.attended_clients() == 1)
            assert node.awake() and "app" in node.awake_sources()
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_an_app_the_node_started_for_itself_is_not(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _ATTENDED, b"\x00")
            assert await _until(lambda: conn.attended_clients() == 0)
            assert not node.awake()
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_one_person_among_services_is_enough(self):
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _ATTENDED, b"\x00")
            other_reader, other_writer = await _open(conn)
            assert await _auth(other_reader, other_writer) == _AUTH_OK
            assert await _until(lambda: conn.attended_clients() == 1)
            assert node.awake()
            writer.close(); other_writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_a_window_that_opens_says_so(self):
        """An app is not one or the other for ever: the declaration is a frame,
        so an app whose window opens takes it back."""
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _ATTENDED, b"\x00")
            assert await _until(lambda: not node.awake())
            await _write_frame(writer, _ATTENDED, b"\x01")
            assert await _until(lambda: node.awake())
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_an_empty_declaration_changes_nothing(self):
        """Reject by default: a malformed frame has no side effect, and the
        client that sent it is served exactly as before."""
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _ATTENDED, b"")
            await _write_frame(writer, _WHOAMI, b"")
            ftype, body = await _read_frame(reader)
            assert ftype == _WHOAMI_RESP and body == node.id.raw
            assert conn.attended_clients() == 1
            writer.close()
        finally:
            await conn.stop(); await node.stop()

    async def test_a_client_that_goes_is_forgotten(self):
        """The book of who is not a person is bounded by the clients there
        are: a socket that closed leaves nothing behind in it."""
        node, _, conn = await _make()
        try:
            reader, writer = await _open(conn)
            assert await _auth(reader, writer) == _AUTH_OK
            await _write_frame(writer, _ATTENDED, b"\x00")
            assert await _until(lambda: conn.attended_clients() == 0)
            writer.close()
            assert await _until(lambda: not conn._clients and not conn._unattended)
        finally:
            await conn.stop(); await node.stop()

    async def test_the_client_library_says_it_at_connect(self):
        """What the node's own built-in apps do: `attended=False`, declared
        once, before anything else can read the answer."""
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, conn.token, APP,
                                 attended=False)
        await client.connect()
        try:
            assert await _until(lambda: conn._clients and
                                conn.attended_clients() == 0)
            assert not node.awake()
            await client.set_attended(True)
            assert await _until(lambda: node.awake())
        finally:
            await client.close()
            await conn.stop(); await node.stop()

    async def test_an_app_launched_to_run_alone_can_say_so(self):
        """`NMESH_ATTENDED=0` — the same lever for an app the node launched as
        a child process, which reads its coordinates from the environment."""
        node, _, conn = await _make()
        client = ConnectorClient.from_env({
            "NMESH_CONNECTOR_HOST": conn.host,
            "NMESH_CONNECTOR_PORT": str(conn.port),
            "NMESH_CONNECTOR_TOKEN": conn.token,
            "NMESH_ATTENDED": "0",
        }, app_id=APP)
        await client.connect()
        try:
            assert await _until(lambda: conn._clients and
                                conn.attended_clients() == 0)
            assert not node.awake()
        finally:
            await client.close()
            await conn.stop(); await node.stop()


class TestSayingWhatTrafficNeeds:
    """`PROFILE`: an app says its traffic to one node is realtime or bulk, for
    a while. The node decides what that changes; the app only says it."""

    async def test_a_declaration_reaches_the_node(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, APP)
        await client.connect()
        target = NodeID(b"\x42" * 20)
        try:
            assert await client.set_profile(target, "realtime", 30)
            assert node.traffic_profile(target) == {"realtime"}
            assert await client.set_profile(target, None)
            assert node.traffic_profile(target) == frozenset()
        finally:
            await client.close()
            await conn.stop(); await node.stop()

    async def test_it_goes_when_the_app_does(self):
        node, _, conn = await _make()
        client = ConnectorClient(conn.host, conn.port, TOKEN, APP)
        await client.connect()
        target = NodeID(b"\x42" * 20)
        try:
            assert await client.set_profile(target, "bulk", 600)
        finally:
            await client.close()
        try:
            assert await _until(lambda: not node.traffic_profile(target))
        finally:
            await conn.stop(); await node.stop()

    async def test_a_malformed_declaration_is_answered_no(self):
        from src.data_connector import _PROFILE, _PROFILE_OK
        node, _, conn = await _make()
        reader, writer = await _open(conn)
        try:
            assert await _auth(reader, writer) == _AUTH_OK
            for body in (b"", b"\x42" * 20, b"\x42" * 20 + b"\x09\x00\x10",
                         b"\x42" * 24):
                await _write_frame(writer, _PROFILE, body)
                assert await _read_frame(reader) == (_PROFILE_OK, b"\x00")
            assert not node._traffic
        finally:
            writer.close()
            await conn.stop(); await node.stop()

    def test_the_client_refuses_what_it_cannot_say(self):
        client = ConnectorClient("127.0.0.1", 1, TOKEN, APP)
        with pytest.raises(ValueError):
            asyncio.run(client.set_profile(b"short", "bulk"))
        with pytest.raises(ValueError):
            asyncio.run(client.set_profile(b"\x42" * 20, "turbo"))
