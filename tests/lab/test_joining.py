"""Getting a machine into the network: the journey of a new laptop."""
import time

import pytest

from tests.lab.world import PORT, until


def _ticket_address(ticket) -> str:
    return ticket["uri"].split("://")[1].rsplit(":", 1)[0]


def _own_addresses_only(machines) -> dict:
    """{machine: addresses it announces that are not its own}; empty is right."""
    wrong = {}
    for machine in machines:
        announced = {uri.split("://")[1].rsplit(":", 1)[0]
                     for uri in machine.state["advertised"]}
        if strangers := announced - {machine.address}:
            wrong[machine.name] = strangers
    return wrong


def test_a_laptop_behind_a_box_joins_with_a_typed_code(lab):
    nodes = lab.network()
    laptop = lab.laptop("laptop", lab.box("home")).start()
    laptop.join(nodes[2].code())
    laptop.linked(len(nodes))


@pytest.mark.xfail(strict=True, reason="K1/S30: a punch teaches a node its neighbours' addresses")
def test_a_node_announces_only_its_own_address(lab):
    assert _own_addresses_only(lab.network()) == {}


# Not strict, for now: since a node writes its links down when it stops, the
# tickets are right about nine times in ten. The tenth is K2, a node asked before
# anybody told it its public address; the fix takes the mark off.
@pytest.mark.xfail(strict=False, reason="K2: a ticket made too early has no public address")
def test_after_a_restart_every_ticket_leads_to_the_node_that_made_it(lab):
    nodes = lab.network()
    for node in nodes:
        node.stop()
    for node in nodes:
        node.start()
    for node in nodes:
        node.linked(len(nodes) - 1)
    tickets = {node: node.ticket() for node in nodes}
    assert {n.name: _ticket_address(t) for n, t in tickets.items()} \
        == {n.name: n.address for n in nodes}
    home = lab.box("home")
    for node, ticket in tickets.items():
        laptop = lab.laptop(f"l{node.name}", home).start()
        assert laptop.join(ticket)["node"] == node.id
        laptop.stop()


@pytest.mark.xfail(strict=True, reason="F2: a public address nothing has reached yet is not offered")
def test_the_first_node_of_a_network_can_invite(lab):
    server = lab.public("server").start()
    ticket = server.ticket()
    laptop = lab.laptop("laptop", lab.box("home")).start()
    assert laptop.join(ticket)["node"] == server.id


@pytest.mark.xfail(strict=True, reason="S3/I7/K5: the lock after wrong codes is for everybody")
def test_somebody_else_s_wrong_codes_do_not_lock_out_a_good_one(lab):
    server = lab.public("server").start()
    good = server.code()
    stranger = lab.laptop("stranger", lab.box("elsewhere")).start()
    wrong = {"uri": good["uri"], "code": "AAAA-AAAA-AAAA"[:len(good["code"])]}
    for _ in range(4):
        assert stranger.try_to_join(wrong)[0] != 200
    lab.laptop("laptop", lab.box("home")).start().join(good)


@pytest.mark.xfail(strict=True, reason="F3: a silent relay is reported as an internal error")
def test_an_invitation_nobody_answers_says_so(lab):
    nodes = lab.network(3)
    ticket = nodes[0].ticket()
    assert ticket["relay_uri"], "both routes, so that both can fail"
    laptop = lab.laptop("laptop", lab.box("home")).start()
    laptop.block(f"-p tcp --dport {PORT}")
    laptop.block(f"-p udp --dport {PORT + 1}")
    status, answer = laptop.try_to_join(ticket)
    assert status in (502, 504, 409), (status, answer)
    assert "Error" not in str(answer["error"]), answer


def _invitation_through_a_relay(lab):
    """A node behind a box of its own can only invite through somebody else."""
    nodes = lab.network(2)
    host = lab.laptop("host", lab.box("office")).start()
    host.join(nodes[0].code())
    host.linked(2)
    ticket = host.ticket()
    assert ticket["relay_uri"] and not ticket["uri"], ticket
    return host, nodes[0], ticket


def test_a_laptop_joins_a_node_behind_another_box_through_a_relay(lab):
    host, relay, ticket = _invitation_through_a_relay(lab)
    laptop = lab.laptop("laptop", lab.box("home")).start()
    assert laptop.join(ticket)["through"] == "relay"


@pytest.mark.xfail(strict=True, reason="K3/S28: a failed relayed join blocks the next ones")
def test_a_second_try_works_after_a_first_one_that_failed(lab):
    host, relay, ticket = _invitation_through_a_relay(lab)
    laptop = lab.laptop("laptop", lab.box("home")).start()
    host.block("-p tcp"), host.block("-p udp")
    assert laptop.try_to_join(ticket)[0] != 200, "the host was cut off"
    host.unblock()
    # What was sent while the cable was out arrives late, as it does in life.
    until(lambda: host.reaches(relay), 30, "the host is back")
    time.sleep(2)
    # A new invitation: what blocks the way is not the code.
    laptop.join(host.ticket())


@pytest.mark.xfail(strict=True, reason="K11/I20/C2: a taken port is swallowed")
def test_a_port_already_taken_is_not_announced_as_listening(lab):
    server = lab.public("server")
    server.occupy()
    server.start()
    assert "listening tcp://" not in server.log.read_text()


def test_from_one_browser_to_another(lab):
    pytest.importorskip("playwright")
    server = lab.network(2)[0]
    laptop = lab.laptop("laptop", lab.box("home")).start()
    invitation = server.browse("invite")
    assert invitation
    said = laptop.browse("join", invitation)
    laptop.linked(1, timeout=15)
    assert "joined" in said.lower(), said
