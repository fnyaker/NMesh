"""A network that is lived in: restarts, crashes, and a laptop that travels."""
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.lab.world import until


def _joined(lab, count=3):
    nodes = lab.network(count)
    home = lab.box("home")
    laptop = lab.laptop("laptop", home).start()
    laptop.join(nodes[0].code())
    laptop.linked(count)
    return nodes, home, laptop


def test_everything_restarted_finds_itself_again(lab):
    nodes, _home, laptop = _joined(lab)
    everybody = [*nodes, laptop]
    for machine in everybody:
        machine.stop()
    for machine in everybody:
        machine.start()
    for machine in everybody:
        machine.linked(len(nodes), timeout=60)


def test_a_node_killed_outright_comes_back_as_itself(lab):
    nodes, _home, _laptop = _joined(lab)
    before = nodes[1].id
    nodes[1].stop("SIGKILL")
    nodes[1].start()
    assert nodes[1].id == before
    nodes[1].linked(len(nodes) - 1, timeout=60)


@pytest.mark.parametrize("away, absent", [(3, False), (40, True)],
                         ids=["next-door", "a-walk-and-one-node-off"])
@pytest.mark.xfail(strict=True, reason="K13/K14/I22: a new network does not wake reconnection")
def test_a_laptop_that_changes_wifi_is_back_within_ten_seconds(lab, away, absent):
    nodes, _home, laptop = _joined(lab)
    for node in nodes:
        assert laptop.reaches(node)
    if absent:
        nodes[2].stop()
    cafe = lab.box("cafe")
    laptop.unplug()
    time.sleep(away)
    laptop.move(cafe)
    until(lambda: laptop.reaches(nodes[0], timeout=3), 10, "the laptop is back")


@pytest.mark.xfail(strict=True, reason="K17/S40: a slow name server freezes the node")
def test_a_slow_name_server_does_not_freeze_the_node(lab):
    lab.slow_names()
    server = lab.public("server").start()
    with ThreadPoolExecutor(1) as aside:
        joining = aside.submit(server.ask, "POST", "/api/join",
                               {"uri": "udp://nowhere.example.com:9001", "code": "AAAAAAAAAA"})
        slowest = 0.0
        while not joining.done():
            asked = time.monotonic()
            server.ask("GET", "/api/state")
            slowest = max(slowest, time.monotonic() - asked)
            time.sleep(0.2)
    assert slowest < 2, f"the console took {slowest:.1f} s to answer"


@pytest.mark.parametrize("how", ["SIGTERM", pytest.param("SIGKILL", marks=pytest.mark.xfail(
    strict=True, reason="I25/E11: a membership is not on disk when the join succeeds"))])
def test_a_machine_stopped_just_after_joining_is_still_a_member(lab, how):
    server, laptop = lab.public("server").start(), lab.laptop("laptop", lab.box("home")).start()
    laptop.join(server.code())
    laptop.linked()
    laptop.stop(how)
    laptop.start()
    laptop.linked(1, timeout=40)
