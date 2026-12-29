"""
A machine installed at a distance gets one invitation and nobody to give it
another. It used to delete that invitation after its first attempt, whatever
came of it: an unplugged cable left a machine that had to be installed again.
"""
import asyncio
import json
import time

import pytest

from scripts import nmesh_node
from scripts.nmesh_node import _adopt_operator, _join_mesh, _preauth_expired
from src.apps import fleet_provision
from src.crypto import CryptoIdentity
from src.node import MeshNode
from src.node_id import NodeID
from src.transports.manager import TransportManager
from src.transports.registry import register_all
from tests import network_kit
from tests.integration import free_port


class _Node:
    """Joins once ``works`` says so."""

    def __init__(self, works=lambda: True, adopted=False) -> None:
        self.works, self.adopted = works, adopted
        self.asked = []

    def network_status(self):
        return {"adopted": self.adopted}

    async def join_and_wait(self, text):
        self.asked.append(text)
        return {"ok": self.works(), "why": "unreachable"}

    async def wait_for_session(self, timeout):
        if not self.works():
            raise TimeoutError


class _Host:
    def __init__(self, claims=True) -> None:
        self.claims, self.passwords = claims, []

    def app(self, name):
        return self

    async def claim_preauth(self, document, console_password=None):
        self.passwords.append(console_password)
        return self.claims


def _preauth(**over):
    return {"invitation": "the invitation", "operator_id": b"\x01" * 20,
            "issued_at": int(time.time()), **over}


@pytest.fixture
def left(tmp_path):
    path = tmp_path / "preauth.json"
    path.write_text("{}")
    return path


class TestTheInvitationOutlivesAFailedAttempt:
    async def test_a_first_join_that_fails_keeps_it(self, left):
        node = _Node(works=lambda: False)
        assert not await _adopt_operator(node, _Host(), _preauth(), str(left))
        assert left.exists()
        assert node.asked == ["the invitation"]

    async def test_a_claim_that_fails_keeps_it(self, left):
        class _Broken(_Host):
            async def claim_preauth(self, document, console_password=None):
                raise ConnectionError

        assert not await _adopt_operator(_Node(), _Broken(), _preauth(), str(left))
        assert left.exists()

    async def test_it_tries_again_until_it_works_and_only_then_deletes(
            self, left, monkeypatch):
        monkeypatch.setattr(nmesh_node, "ADOPT_RETRY_FIRST", 0.001)
        node, host = _Node(), _Host()
        node.works = lambda: len(node.asked) >= 5
        await asyncio.wait_for(nmesh_node._keep_adopting(
            node, host, _preauth(), str(left), "a-password", time.monotonic()), 5)
        assert host.passwords == ["a-password"]
        assert not left.exists()

    async def test_the_waits_grow_and_stop_growing(self, left, monkeypatch):
        waits = []

        async def sleep(seconds):
            waits.append(seconds)

        monkeypatch.setattr(nmesh_node.asyncio, "sleep", sleep)
        monkeypatch.setattr(nmesh_node, "_preauth_expired",
                            lambda *_: len(waits) >= 10)
        await nmesh_node._keep_adopting(_Node(works=lambda: False), _Host(),
                                        _preauth(), str(left), None, 0.0)
        assert waits[:3] == [15.0, 30.0, 60.0]
        assert max(waits) == waits[-1] == nmesh_node.ADOPT_RETRY_MAX

    async def test_an_invitation_that_ran_out_is_deleted(self, left):
        old = _preauth(issued_at=int(time.time())
                       - fleet_provision.INVITE_SECONDS - 5)
        node = _Node(works=lambda: False)
        await nmesh_node._keep_adopting(node, _Host(), old, str(left), None,
                                        time.monotonic())
        assert not left.exists() and node.asked == []


class TestWhenItIsOver:
    def test_either_clock_ends_it(self, left):
        ttl, now = fleet_provision.INVITE_SECONDS, time.monotonic()
        assert not _preauth_expired(_preauth(), str(left), now)
        assert _preauth_expired(_preauth(), str(left), now - ttl - 1)
        # A file from before the stamp was read is dated by the file itself.
        assert not _preauth_expired(_preauth(issued_at=0), str(left), now)
        assert _preauth_expired(_preauth(issued_at=0), str(left) + ".gone", now)

    @pytest.mark.parametrize("bad", [None, "yesterday", -1, True, 2 ** 60, [], 1.5])
    def test_a_stamp_from_a_file_is_a_time_or_nothing(self, bad):
        operator = CryptoIdentity()
        document, _ = fleet_provision.make_preauth(
            NodeID.from_public_key(operator.dsa_public_key).raw,
            operator.dsa_public_key, capabilities=["status"])
        assert fleet_provision.parse_preauth(document)["issued_at"] > 0
        assert fleet_provision.parse_preauth(
            {**document, "issued_at": bad})["issued_at"] == 0


class TestASecondStart:
    async def test_a_member_waits_for_a_link_and_does_not_spend_the_code(self):
        node = _Node(adopted=True)
        assert await _join_mesh(node, _preauth())
        node.works = lambda: False
        assert not await _join_mesh(node, _preauth())
        assert node.asked == []


class TestTheWholeWay:
    async def test_the_invitation_left_behind_makes_a_member(self):
        """From the document the provisioner writes to a session, on two nodes."""
        operator, there, here = (CryptoIdentity(), *(
            MeshNode(register_all(TransportManager())) for _ in range(2)))
        uri = f"tcp://127.0.0.1:{free_port()}"
        try:
            await there.start([uri])
            document, _token = fleet_provision.make_preauth(
                NodeID.from_public_key(operator.dsa_public_key).raw,
                operator.dsa_public_key, capabilities=["status"],
                invitation=await network_kit.invitation(there, uri))
            preauth = fleet_provision.parse_preauth(json.loads(json.dumps(document)))
            assert await _join_mesh(here, preauth)
            assert here.network_status()["name"] == "test network"
            # The second start has nothing left to spend, and needs nothing.
            assert await _join_mesh(here, preauth)
        finally:
            await here.stop()
            await there.stop()
