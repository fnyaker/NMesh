"""
A join that succeeded is a join a power cut cannot take back.

The code is used up the moment the new member speaks on its link. From then on
its certificate exists in one place, so it has to be on disk before that.
"""
import asyncio
import threading

import pytest

from src.cert_store import CertStore
from src.node import MeshNode
from src.session_store import SessionStore
from src.transports.manager import TransportManager
from src.transports.tcp import TCPServer, TCPTransport
from tests.conftest import make_node
from tests.integration import free_port


def _node(tmp_path, name):
    manager = TransportManager()
    manager.register("tcp", TCPTransport, TCPServer)
    return MeshNode(manager, identity_path=str(tmp_path / f"{name}.id"),
                    cert_store_path=str(tmp_path / f"{name}.certs"),
                    session_store_path=str(tmp_path / f"{name}.state"),
                    pseudo_store_path=str(tmp_path / f"{name}.names"))


async def test_the_membership_is_on_disk_when_the_join_succeeds(tmp_path, monkeypatch):
    # The debounce never ends here: only what the join itself wrote counts.
    monkeypatch.setattr("src.node._STATE_WRITE_INTERVAL", 3600)
    host, guest = _node(tmp_path, "host"), _node(tmp_path, "guest")
    where = f"tcp://127.0.0.1:{free_port()}"
    try:
        await host.start([where])
        await guest.join(where, host.generate_invite())
        await guest.wait_for_session(timeout=20)
        certs = CertStore.load(str(tmp_path / "guest.certs"), guest.id)
        chain = certs.get_chain_to_root(guest.id)
        assert chain and chain[0].issuer_id == host.id
        assert certs.verify_chain_of(guest.id, chain) is not None
        rows = SessionStore(str(tmp_path / "guest.state"), guest._identity).load().routing
        assert [(row["id"], row["verified"]) for row in rows] \
            == [(host.id.raw.hex(), [where])]
    finally:
        await guest.stop()
        await host.stop()


_MARK = {"_cert_store": MeshNode._note_cert_change,
         "_session_store": MeshNode._persist_state,
         "_pseudo_store": lambda node: (setattr(node, "_pseudo_dirty", True),
                                        node._wake_state_writer())}


@pytest.mark.parametrize("what", _MARK)
async def test_a_write_that_failed_is_tried_again(tmp_path, monkeypatch, what):
    monkeypatch.setattr("src.node._STATE_WRITE_INTERVAL", 0.01)
    monkeypatch.setattr("src.node._STATE_RETRY_INTERVAL", 0.01)
    noted = []
    monkeypatch.setattr("src.faults.note", lambda where, exc: noted.append(where))
    node = _node(tmp_path, "node")
    store = getattr(node, what)
    real, done, tries = store.save, threading.Event(), []

    def save(*args):
        tries.append(1)
        if len(tries) == 1:
            raise OSError(28, "No space left on device")
        real(*args)
        done.set()
    monkeypatch.setattr(store, "save", save)
    node._running = True
    try:
        _MARK[what](node)
        assert await asyncio.to_thread(done.wait, 5)
        assert len(noted) == 1, "said once, to whoever reads the log"
    finally:
        node._running = False
        await node._stop_state_writer()


async def test_a_disk_that_refuses_is_not_asked_every_two_seconds(
        tmp_path, monkeypatch):
    monkeypatch.setattr("src.node._STATE_WRITE_INTERVAL", 0.01)
    node = _node(tmp_path, "node")
    tries = []

    def save(*args):
        tries.append(1)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(node._session_store, "save", save)
    node._running = True
    try:
        node._persist_state()
        await asyncio.sleep(0.3)
        assert len(tries) == 1
        assert node._state_dirty
    finally:
        node._running = False
        await node._stop_state_writer()


async def test_a_change_during_the_write_is_written_after_it(tmp_path, monkeypatch):
    """The tables are copied on the loop: what a thread writes is one moment,
    and a node learnt meanwhile is neither lost nor half in it."""
    monkeypatch.setattr("src.node._STATE_WRITE_INTERVAL", 0.01)
    node = _node(tmp_path, "node")
    started, go_on, saved = threading.Event(), threading.Event(), []

    def save(sessions, *rest):
        started.set()
        assert go_on.wait(5)
        saved.append(len(sessions))
    monkeypatch.setattr(node._session_store, "save", save)
    node._running = True
    try:
        node._persist_state()
        await asyncio.to_thread(started.wait, 5)
        node._e2e_sessions["learnt meanwhile"] = None
        node._persist_state()
        go_on.set()
        for _ in range(200):
            if len(saved) == 2:
                break
            await asyncio.sleep(0.01)
        assert saved == [0, 1]
    finally:
        node._running = False
        node._e2e_sessions.clear()
        await node._stop_state_writer()


async def test_a_discovery_port_that_will_not_open_is_said(monkeypatch):
    async def refuse(self, host=""):
        raise OSError(98, "Address already in use")
    monkeypatch.setattr("src.lan_discovery.LanDiscovery.start", refuse)
    node, _ = await make_node()
    with pytest.raises(OSError):
        await node.start_lan_discovery()
    assert node._lan_discovery is None
    await node.stop()
