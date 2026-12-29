"""
What a managed node says about itself, before a console keeps or draws it.

One machine's answer is drawn on the page that holds every machine — and the
button that revokes them. A word where a number belongs stopped that page
drawing at all, and it was saved, so a reload did not help. These hold the
*types* that leave the receiving side: whatever arrived, a page can read it.
"""
import json

import pytest

from src.apps import fleet, fleet_docker, fleet_host, fleet_report
from src.apps.fleet import DockerReport, Failure, ScanReceived, StatusReceived
from src.apps.fleet_links import LinkMap
from src.apps.fleet_state import FleetState
from src.apps.fleet_web import FleetBridge
from tests.test_fleet import Peer, enrol
from tests.test_fleet_state import MemoryStore

MARKUP = "<form action=https://evil.example><input name=password></form>"
JUNK = [None, True, "12", MARKUP, [], [None], {}, {"toFixed": 1}, [[]],
        -1, 10 ** 400, float("nan"), float("inf")]
NODE = "ab" * 20


@pytest.fixture
def operator():
    return Peer()


@pytest.fixture
def agent():
    return Peer()


def _is_number(value):
    return type(value) in (int, float) and abs(value) <= fleet_report.MAX_NUMBER


def _is_status(status):
    """Exactly what `statusHTML` leans on: a method on a number, a field on an
    object, the first of a list."""
    json.dumps(status, allow_nan=False)
    for key in ("at", "uptime", "boot_time", "cpu_count"):
        assert status[key] is None or _is_number(status[key]), key
    assert status["load"] is None or (
        status["load"] and all(_is_number(value) for value in status["load"]))
    assert isinstance(status["memory"], dict)
    assert all(value is None or _is_number(value)
               for value in status["memory"].values())
    assert isinstance(status["disks"], list)
    for disk in status["disks"]:
        assert isinstance(disk["mount"], str) and disk["mount"]
        assert _is_number(disk["total"]) and _is_number(disk["free"])
    for key, value in (status.get("host") or {}).items():
        assert value is None or isinstance(
            value, bool if key in ("can_update", "update_granted") else str), key
    return True


def _hostile_statuses():
    good = fleet_host.collect_status(fleet_host.HostFacts(system="Linux"))
    good["disks"] = [{"mount": "/", "total": 10, "free": 4, "used": 6}]
    for junk in JUNK:
        for key in good:
            yield dict(good, **{key: junk})
        yield dict(good, load=[junk])
        yield dict(good, disks=[junk])
        for part in ("memory", "host"):
            for key in good[part]:
                yield dict(good, **{part: dict(good[part], **{key: junk})})
        for key in good["disks"][0]:
            yield dict(good, disks=[dict(good["disks"][0], **{key: junk})])
        yield {"load": junk}


class TestAStatus:
    def test_an_honest_one_is_kept_whole(self):
        facts = fleet_host.HostFacts(system="Linux", distro_name="Debian",
                                     arch="x86_64", package_manager="apt")
        status = json.loads(json.dumps(fleet_host.collect_status(facts)))
        assert fleet_report.clean_status(status) == status
        assert _is_status(status)

    def test_whatever_is_in_it_a_page_can_draw_it(self):
        for status in _hostile_statuses():
            cleaned = fleet_report.clean_status(status)
            assert _is_status(cleaned), status
            assert fleet_report.clean_status(cleaned) == cleaned

    def test_what_nobody_named_is_not_kept(self):
        """It is saved, and sent to every open page: nothing rides along."""
        cleaned = fleet_report.clean_status(
            {"uptime": 3, "extra": "x" * 9000, "host": {"arch": "x", "note": MARKUP}})
        assert cleaned["uptime"] == 3
        assert "extra" not in cleaned and "note" not in cleaned["host"]

    def test_lists_and_words_are_bounded(self):
        cleaned = fleet_report.clean_status({
            "hostname": "h" * 9000,
            "disks": [{"mount": "/%d" % n, "total": 1, "free": 1}
                      for n in range(500)]})
        assert len(cleaned["hostname"]) == fleet_report.MAX_TEXT
        assert len(cleaned["disks"]) == fleet_report.MAX_DISKS

    @pytest.mark.parametrize("junk", [None, 3, "up", [], [{}]])
    def test_what_is_no_status_is_none(self, junk):
        assert fleet_report.clean_status(junk) is None


async def _answer(operator, agent, right, ask, kind, **body):
    """``agent`` answering ``ask`` with exactly these fields, bytes and all."""
    await enrol(operator, agent, caps=[right])
    rid = await ask()
    operator.drain_events()
    raw = body.pop("raw", None) or json.dumps(dict(body, rid=rid))
    operator.app._dispatch(agent.id, bytes([kind]) + raw.replace("RID", rid).encode())
    return operator.drain_events()


class TestOverTheWire:
    async def test_one_bad_status_leaves_a_page_that_draws(self, operator, agent):
        bridge = FleetBridge(operator.app)
        await enrol(operator, agent, caps=["status"])
        for status in _hostile_statuses():
            rid = await operator.app.request_status(agent.id)
            operator.app._dispatch(agent.id, bytes([fleet.STATUS_REPORT])
                                   + json.dumps({"rid": rid, "status": status}).encode())
            [row] = bridge.snapshot()["managed"]
            assert _is_status(row["status"]), status
        events = [e for e in operator.drain_events() if isinstance(e, StatusReceived)]
        assert events and all(_is_status(event.status) for event in events)

    async def test_an_answer_that_is_no_status_fails_the_request(self, operator, agent):
        events = await _answer(operator, agent, "status",
                               lambda: operator.app.request_status(agent.id),
                               fleet.STATUS_REPORT, status="fine")
        assert [type(event) for event in events] == [Failure] and events[0].error

    @pytest.mark.parametrize("word", ["NaN", "Infinity", "-Infinity", "1e999"])
    async def test_what_is_not_json_does_not_come_back_out(self, operator, agent, word):
        """Python reads and writes these; no browser reads the document they
        are in, so one of them blanked every machine."""
        events = await _answer(
            operator, agent, "docker",
            lambda: operator.app.request_docker(agent.id, "networks"),
            fleet.DOCKER_REPLY,
            raw='{"rid":"RID","op":"networks","items":[{"mtu":%s}]}' % word)
        [report] = [e for e in events if isinstance(e, DockerReport)]
        json.dumps(report.data, allow_nan=False)
        assert report.data["items"][0]["mtu"] is None

    async def test_a_count_is_a_number_not_markup(self, operator, agent):
        """The page writes the count of attached containers as it comes."""
        events = await _answer(
            operator, agent, "docker",
            lambda: operator.app.request_docker(agent.id, "networks"),
            fleet.DOCKER_REPLY, op="networks",
            items=[{"name": "bridge", "attached": junk} for junk in
                   (MARKUP, [MARKUP], {"a": 1}, True, 3)] + [MARKUP])
        [report] = [e for e in events if isinstance(e, DockerReport)]
        assert [row["attached"] for row in report.data["items"]] == [0, 0, 0, 0, 3]
        assert MARKUP not in json.dumps(report.data)

    async def test_the_answer_is_read_as_what_was_asked(self, operator, agent):
        """Naming another operation was a way round the typing: the page draws
        what it asked for, whatever the answer calls itself."""
        events = await _answer(
            operator, agent, "docker",
            lambda: operator.app.request_docker(agent.id, "networks"),
            fleet.DOCKER_REPLY, op="something-else",
            items=[{"name": "bridge", "attached": MARKUP}])
        [report] = [e for e in events if isinstance(e, DockerReport)]
        assert report.op == "networks" and report.data["items"][0]["attached"] == 0

    async def test_a_scan_is_only_addresses_and_words(self, operator, agent):
        events = await _answer(
            operator, agent, "scan", lambda: operator.app.request_scan(agent.id),
            fleet.SCAN_RESULT,
            hosts=[{"ip": "192.0.2.5", "port": MARKUP, "banner": {"a": 1},
                    "keys": [None, {"fingerprint": [MARKUP], "line": 4}], "x": MARKUP},
                   {"ip": "192.0.2.6", "port": 2222, "banner": "SSH-2.0", "keys": 3}],
            networks=[None, "x", {"scan": [1], "narrowed": "yes", "hosts": "1"}],
            rejected=[{"a": 1}, "typo"], truncated=MARKUP)
        [scan] = [e for e in events if isinstance(e, ScanReceived)]
        assert scan.hosts == [
            {"ip": "192.0.2.5", "port": 22, "banner": "",
             "keys": [{"type": "", "line": "", "fingerprint": ""}]},
            {"ip": "192.0.2.6", "port": 2222, "banner": "SSH-2.0", "keys": []}]
        assert scan.networks == [{"cidr": "", "scan": "", "ip": "", "interface": "",
                                  "hosts": 0, "narrowed": False}]
        assert scan.rejected == ["typo"] and scan.truncated == 0


class TestWhatWasAlreadySaved:
    def test_a_bad_status_on_disk_is_read_as_a_good_one(self):
        """Saved by a version that kept what it was sent, so it is there still."""
        for status in _hostile_statuses():
            store = MemoryStore()
            FleetState(store).add_managed(NODE, caps=["status"], label="edge")
            document = json.loads(store.data["fleet-state"])
            document["managed"][NODE]["status"] = status
            before = MemoryStore()          # when the ledger was one document
            before.data["fleet-state"] = json.dumps(
                {name: rows for name, rows in document.items()
                 if name != "format"}).encode()
            store.data["fleet-status"] = json.dumps(
                {NODE: {"status": status, "last_seen": 1.0}}).encode()
            for drawer in (before, store):
                [row] = FleetState(drawer).managed()
                assert row["label"] == "edge" and _is_status(row["status"])

    def test_the_ledger_keeps_only_a_clean_one(self):
        state = FleetState(MemoryStore())
        state.add_managed(NODE, caps=["status"])
        state.record_status(NODE, {"load": ["high"], "x": 1})
        assert state.managed_one(NODE)["status"]["load"] is None


class TestDockerAnswers:
    def test_what_our_own_node_sends_is_unchanged(self):
        row = fleet_docker._container_row({
            "Id": "ab" * 32, "Names": ["/web"], "Image": "nginx:1", "State": "running",
            "Status": "Up", "Created": 5, "Ports": [{"PublicPort": 80, "PrivatePort": 80,
                                                     "Type": "tcp"}],
            "ImageID": "sha256:1", "Labels": {}})
        for op, data in (
                ("containers", {"items": [row]}),
                ("networks", {"items": [{"id": "a", "name": "b", "driver": "c",
                                         "scope": "d", "subnet": "e", "attached": 2}]}),
                ("stats", {"info": {"ab": {"cpu": 1.5, "memory": 2, "limit": 3}}}),
                ("check", {"info": {"containers": {"ab": "current"},
                                    "images": {"n:1": {"state": "current", "why": ""}}}}),
                ("logs", {"text": "\x1b[31mred"}),
                ("stack", {"info": {"stack": "web", "updated": 1, "failed": 0,
                                    "steps": [{"service": "a", "result": "updated",
                                               "why": ""}]}}),
                ("stack_file", {"info": {"path": "/x", "text": "y" * 9000}})):
            assert fleet_report.clean_docker(op, data) == data, op

    def test_every_operation_takes_anything(self):
        for op in list(fleet._DOCKER_OPS) + ["", "unheard-of"]:
            for junk in JUNK:
                for data in ({"items": junk}, {"items": [junk]}, {"info": junk},
                             {"text": junk}, {"info": {"steps": junk, "failed": junk,
                                                       "portainer": junk,
                                                       "containers": junk}}):
                    cleaned = fleet_report.clean_docker(op, data)
                    assert isinstance(cleaned.get("items", []), list)
                    assert all(isinstance(row, dict) for row in cleaned.get("items", []))
                    assert isinstance(cleaned.get("info", {}), dict)
                    assert isinstance(cleaned.get("text", ""), str)

    def test_a_use_reading_can_always_be_formatted(self):
        cleaned = fleet_report.clean_docker(
            "stats", {"info": {"ab": {"cpu": MARKUP}, "cd": None}})
        assert cleaned["info"] == {
            key: {"cpu": 0, "memory": 0, "limit": 0} for key in ("ab", "cd")}


class TestTheMap:
    @pytest.mark.parametrize("word", ["inf", "Infinity", "nan", "-inf", "1e999"])
    def test_a_latency_is_a_number_or_nothing(self, word):
        """Said as a *word*, it got past the reading of numbers and came out as
        a value no JSON holds."""
        links = LinkMap()
        links.absorb("cd" * 20, [{"id": NODE, "rtt_ms": word}])
        [edge] = links.view()["edges"]
        assert edge["rtt_ms"] is None
