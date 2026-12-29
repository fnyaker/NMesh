"""
What the settings page is told, and what a stale page may not undo.

* ``restart_needed`` names the settings the file holds and the running node does
  not follow. It is asked of the node, so reloading the page cannot lose it; a
  restart, and nothing else but putting the value back, empties it.
* ``fixed_by_launch`` names what the command line gives. Saving one of those
  used to be accepted, change nothing now and nothing after a restart.
* ``revision`` goes out with the settings and comes back with an edit, so a tab
  open since yesterday is refused the one setting that moved, and only that one.
  A page from before it existed sends its whole form: it may not put back what
  this node has since replaced, and one setting named on purpose still goes.
"""
import asyncio

import pytest

from src import config as node_config
from src import control
from src.control import revision
from src.control.in_force import InForce
from src.control.modules.node import reachable
from src.node import MeshNode
from tests.conftest import make_manager


def _channel(node, path, started=None, fixed=()):
    return control.LocalChannel(control.build(control.Context(
        node=node, loop=asyncio.get_running_loop(), config_path=path,
        in_force=InForce(path, started, fixed))))


@pytest.fixture
async def node():
    node = MeshNode(transport_manager=make_manager())
    yield node
    await node.stop()


@pytest.fixture
def path(tmp_path):
    return str(tmp_path / "nmesh.conf")


async def _do(channel, op, **params):
    return (await asyncio.to_thread(channel.call, op, params)).document()


async def _save(channel, settings, **params):
    return await _do(channel, "config.save", settings=settings, **params)


async def _get(channel):
    return (await _do(channel, "config.get"))["result"]


def _whole_form(shown: dict, **typed) -> dict:
    """What a page up to 0.4.123 sent: every field it could edit."""
    return {**{row["name"]: row["value"] for row in shown["settings"]
               if row["editable"]}, **typed}


class TestWhatWaitsForARestart:
    async def test_it_is_said_again_to_a_page_that_reloads(self, node, path):
        channel = _channel(node, path)
        saved = await _save(channel, {"connector_port": 7077, "mlo_always": True})
        assert saved["result"]["restart_needed"] == ["connector_port"]
        assert saved["result"]["pending"] == ["connector_port"]
        for _ in range(2):
            state = await _do(channel, "node.state")
            assert state["result"]["restart_needed"] == ["connector_port"]
            assert (await _get(channel))["restart_needed"] == ["connector_port"]

    async def test_a_second_save_does_not_hide_the_first(self, node, path):
        channel = _channel(node, path)
        await _save(channel, {"connector_port": 7077})
        saved = await _save(channel, {"mlo_always": True})
        assert saved["result"]["pending"] == []
        assert saved["result"]["restart_needed"] == ["connector_port"]
        assert saved["result"]["restart_required"] is True

    async def test_a_restart_empties_it(self, node, path):
        await _save(_channel(node, path), {"connector_port": 7077})
        again = _channel(node, path)            # the next process reads the file
        assert (await _do(again, "node.state"))["result"]["restart_needed"] == []

    async def test_putting_the_value_back_empties_it(self, node, path):
        channel = _channel(node, path)
        await _save(channel, {"connector_port": 7077})
        saved = await _save(channel, {
            "connector_port": node_config.defaults()["connector_port"]})
        assert saved["result"]["restart_needed"] == []

    async def test_a_file_edited_by_hand_is_noticed(self, node, path):
        channel = _channel(node, path)
        node_config.update(path, {"connector_port": 9100})
        state = await _do(channel, "node.state")
        assert state["result"]["restart_needed"] == ["connector_port"]

    async def test_a_node_without_a_file_waits_for_nothing(self, node):
        state = await _do(_channel(node, None), "node.state")
        assert state["result"]["restart_needed"] == []

    async def test_what_the_node_took_live_does_not_wait(self, node, path):
        channel = _channel(node, path)
        taken = await _do(channel, "network.udp", action="stop")
        assert taken["ok"] and taken["result"]["persisted"] is True
        assert node_config.load(path)[0]["no_udp"] is True
        assert (await _get(channel))["restart_needed"] == []


class TestWhatTheCommandLineFixes:
    async def _fixed(self, node, path):
        node_config.update(path, {"connector_port": 5000})
        return _channel(node, path, {"connector_port": 20000}, ("connector_port",))

    async def test_it_is_shown_as_it_is_and_not_offered(self, node, path):
        shown = await _get(await self._fixed(node, path))
        assert shown["fixed_by_launch"] == ["connector_port"]
        row = next(r for r in shown["settings"] if r["name"] == "connector_port")
        assert (row["value"], row["editable"], row["fixed_by_launch"]) \
            == (20000, False, True)
        # The file differs, and no restart would bring that value in.
        assert shown["restart_needed"] == []

    async def test_a_change_is_refused_with_the_reason(self, node, path):
        channel = await self._fixed(node, path)
        reply = await _save(channel, {"connector_port": 6000, "mlo_always": True})
        assert reply["code"] == "conflict"
        assert "command line" in reply["error"]
        assert reply["detail"]["fixed_by_launch"] == ["connector_port"]
        stored = node_config.load(path)[0]
        assert stored["connector_port"] == 5000 and not stored.get("mlo_always")

    async def test_sent_back_as_shown_it_is_not_a_change(self, node, path):
        channel = await self._fixed(node, path)
        reply = await _save(channel, {"connector_port": 20000, "mlo_always": True})
        assert reply["ok"], reply
        stored = node_config.load(path)[0]
        assert stored["connector_port"] == 5000 and stored["mlo_always"] is True

    async def test_the_power_bar_says_which_step_it_could_not_take(self, node, path):
        channel = _channel(node, path, {"leaf_size": 3},
                           ("leaf_size",))
        reply = await _do(channel, "config.profile", step=9)
        assert reply["ok"]
        assert any(p.startswith("leaf_size:")
                   for p in reply["result"]["problems"])
        assert node_config.load(path)[0]["leaf_size"] \
            == node_config.defaults()["leaf_size"]


    async def test_moved_from_another_page_it_holds_until_the_next_start(
            self, node, path):
        channel = _channel(node, path, {"transport_balance": 50},
                           ("transport_balance",))
        reply = await _do(channel, "network.balance", value=80)
        assert reply["ok"] and reply["result"]["persisted"] is False
        assert "transport_balance" in reply["result"]["note"]
        assert "transport_balance" not in node_config.load(path)[0]
        shown = await _get(channel)
        assert next(row["value"] for row in shown["settings"]
                    if row["name"] == "transport_balance") == 80


class TestWhatTheNodeWillNotTake:
    async def test_it_is_not_remembered_as_if_it_ran(self, node, path, monkeypatch):
        def refuse(*_args, **_kwargs):
            raise ValueError("not on this machine")
        monkeypatch.setattr(node, "set_transport_balance", refuse)
        channel = _channel(node, path)
        reply = await _save(channel, {"transport_balance": 80, "mlo_always": True})
        assert reply["ok"], reply
        assert reply["result"]["applied"] == ["mlo_always"]
        assert reply["result"]["problems"] \
            == ["transport_balance: not on this machine"]
        stored = node_config.load(path)[0]
        assert stored["mlo_always"] is True
        assert stored["transport_balance"] \
            == node_config.defaults()["transport_balance"]


class TestTwoTabs:
    async def test_the_setting_that_moved_is_refused(self, node, path):
        channel = _channel(node, path)
        seen = (await _get(channel))["revision"]
        assert (await _save(channel, {"connector_port": 7077}, revision=seen))["ok"]
        reply = await _save(channel, {"connector_port": 3300, "mlo_always": True},
                            revision=seen)
        assert reply["code"] == "conflict"
        assert reply["detail"]["conflicts"] == [{"name": "connector_port", "value": 7077}]
        stored = node_config.load(path)[0]
        assert stored["connector_port"] == 7077 and not stored.get("mlo_always")
        # What the refusal hands back is what the next attempt needs.
        assert (await _save(channel, {"connector_port": 3300},
                            revision=reply["detail"]["revision"]))["ok"]

    async def test_another_setting_goes_through(self, node, path):
        channel = _channel(node, path)
        seen = (await _get(channel))["revision"]
        await _save(channel, {"connector_port": 7077}, revision=seen)
        reply = await _save(channel, {"mlo_always": True}, revision=seen)
        assert reply["ok"], reply
        assert node_config.load(path)[0]["connector_port"] == 7077

    async def test_the_revision_outlives_a_restart(self, node, path):
        seen = (await _get(_channel(node, path)))["revision"]
        await _save(_channel(node, path), {"connector_port": 7077}, revision=seen)
        reply = await _save(_channel(node, path), {"connector_port": 3300}, revision=seen)
        assert reply["code"] == "conflict"

    async def test_two_saves_at_once_cannot_both_be_current(self, node, path):
        channel = _channel(node, path)
        seen = (await _get(channel))["revision"]
        replies = await asyncio.gather(*(
            _save(channel, {"connector_port": 6000 + n}, revision=seen)
            for n in range(6)))
        assert sum(reply["ok"] for reply in replies) == 1

    @pytest.mark.parametrize("bad", ["x", "2.AAAA", "1.%%%", "1.AAAA", "1.é"])
    async def test_a_revision_nobody_gave_out_is_refused(self, node, path, bad):
        reply = await _save(_channel(node, path), {"connector_port": 7077}, revision=bad)
        assert reply["code"] == "bad_request"
        assert reply["error"]
        assert "connector_port" not in node_config.load(path)[0]

    def test_it_fits_the_parameter_that_carries_it(self):
        assert len(revision.of(node_config.defaults())) < revision.MAX_LENGTH


class TestAPageFromBeforeRevisions:
    async def test_its_whole_form_cannot_put_the_old_values_back(self, node, path):
        channel = _channel(node, path)
        old_tab = await _get(channel)
        await _save(channel, {"connector_port": 7077})
        reply = await _save(channel, _whole_form(old_tab, mlo_always=True))
        assert reply["code"] == "conflict"
        assert [c["name"] for c in reply["detail"]["conflicts"]] == ["connector_port"]
        assert node_config.load(path)[0]["connector_port"] == 7077

    async def test_nor_after_a_change_made_outside_the_console(self, node, path):
        channel = _channel(node, path)
        old_tab = await _get(channel)
        node_config.update(path, {"connector_port": 7077})
        reply = await _save(channel, _whole_form(old_tab))
        assert reply["code"] == "conflict"

    async def test_a_form_read_since_is_accepted(self, node, path):
        channel = _channel(node, path)
        await _get(channel)
        await _save(channel, {"connector_port": 7077})
        reply = await _save(channel, _whole_form(await _get(channel),
                                                 connector_port=7078))
        assert reply["ok"], reply
        assert node_config.load(path)[0]["connector_port"] == 7078

    async def test_a_value_somebody_put_back_is_not_a_change(self, node, path):
        channel = _channel(node, path)
        value = _whole_form(await _get(channel))["connector_port"]
        await _save(channel, {"connector_port": 7077})
        await _save(channel, {"connector_port": value})
        reply = await _save(channel, _whole_form(await _get(channel),
                                                 mlo_always=True))
        assert reply["ok"], reply

    async def test_one_setting_named_on_purpose_is_taken(self, node, path):
        """``nmeshctl config set`` putting a value back means it."""
        channel = _channel(node, path)
        before = (await _get(channel))["settings"]
        value = next(r["value"] for r in before if r["name"] == "connector_port")
        await _save(channel, {"connector_port": 7077})
        assert (await _save(channel, {"connector_port": value}))["ok"]


class TestCanAnybodyReachThisNode:
    OPEN = {"listening": ["tcp://0.0.0.0:7000"], "local_ips": ["192.0.2.4"]}

    @pytest.mark.parametrize("snapshot, ok, why", [
        ({}, False, "not_listening"),
        ({"listen_failures": [{"uri": "tcp://0.0.0.0:7000"}]}, False, "listen_failed"),
        ({**OPEN, "listening": ["tcp://127.0.0.1:7000", "udp://[::1]:7000"]},
         False, "this_machine_only"),
        ({**OPEN, "local_ips": []}, False, "no_network"),
        ({"listening": ["ble://node"]}, None, "untested"),
        (OPEN, None, "untested"),
        ({**OPEN, "node_count": 2, "link_count": 2}, None, "unproven"),
        ({**OPEN, "reachability": [{"confirmed": False, "scope": "world"}]},
         None, "untested"),
        ({**OPEN, "reachability": [{"confirmed": True, "scope": "lan"}]},
         True, "local"),
        ({**OPEN, "reachability": [{"confirmed": True, "scope": "lan"},
                                   {"confirmed": True, "scope": "world"}]},
         True, "internet"),
    ])
    def test_what_is_said(self, snapshot, ok, why):
        assert reachable(snapshot) == {"ok": ok, "why": why}

    async def test_the_node_says_it(self, node):
        state = await _do(_channel(node, None), "node.state")
        assert state["result"]["reachable"] == {"ok": False, "why": "not_listening"}
