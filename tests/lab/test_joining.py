"""Getting a machine into the network: the journey of a new laptop."""
import pytest

from tests.lab.world import PORT, until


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
    laptop.join(nodes[0].code())
    laptop.linked(len(nodes))


def test_a_node_announces_only_its_own_address(lab):
    assert _own_addresses_only(lab.network()) == {}


def test_after_a_restart_every_code_leads_to_the_node_that_made_it(lab):
    nodes = lab.network(3)
    for node in nodes[1:]:
        nodes[0].control("members.authority", designate=[node.id])
    for node in nodes:
        until(lambda: node.control("members.status")["may_invite"], 30, "the right to invite")
        node.stop()
    for node in nodes:
        node.start()
    for node in nodes:
        node.linked(len(nodes) - 1)
    home = lab.box("home")
    for node in nodes:
        laptop = lab.laptop(f"l{node.name}", home).start()
        assert laptop.join(node.code())["node"] == node.id
        laptop.stop()


def test_the_first_node_of_a_network_can_invite(lab):
    server = lab.public("server").start()
    ticket = server.ticket()
    laptop = lab.laptop("laptop", lab.box("home")).start()
    assert laptop.join(ticket)["node"] == server.id


def test_somebody_else_s_wrong_codes_do_not_lock_out_a_good_one(lab):
    """The wrong ones are well formed and lead here: only the network they name
    was never this one's."""
    server, other = lab.public("server").start(), lab.public("other").start()
    good = server.code()
    stranger = lab.laptop("stranger", lab.box("elsewhere")).start()
    for _ in range(4):
        wrong = other.invite("short", addresses=f"tcp://{server.address}:{PORT}")["text"]
        assert not stranger.try_to_join(wrong)["ok"]
    lab.laptop("laptop", lab.box("home")).start().join(good)


def test_an_invitation_nobody_answers_says_so(lab):
    nodes = lab.network(3)
    ticket = nodes[0].ticket()
    laptop = lab.laptop("laptop", lab.box("home")).start()
    laptop.block(f"-p tcp --dport {PORT}")
    laptop.block(f"-p udp --dport {PORT + 1}")
    answer = laptop.try_to_join(ticket)
    assert (answer["ok"], answer["why"]) == (False, "unreachable"), answer
    assert answer["tried"], "each address is named"


def _invitation_of_a_node_behind_a_box(lab):
    """It lets somebody in through a machine that can be reached."""
    nodes = lab.network(2)
    host = lab.laptop("host", lab.box("office")).start()
    host.join(nodes[0].code())
    host.linked(2)
    nodes[0].control("members.authority", designate=[host.id])
    until(lambda: host.control("members.status")["may_invite"], 30, "the right to invite")
    return host, nodes, host.invite("long")


def test_a_node_behind_a_box_invites_through_another(lab):
    host, nodes, made = _invitation_of_a_node_behind_a_box(lab)
    assert nodes[0].id in {row["node"] for row in made["hosts"]}
    laptop = lab.laptop("laptop", lab.box("home")).start()
    assert laptop.join(made["text"])["node"] in {n.id for n in nodes}
    until(lambda: laptop.reaches(host), 30, "the one that invited is reached")


def test_a_second_try_works_after_a_first_one_that_failed(lab):
    host, nodes, made = _invitation_of_a_node_behind_a_box(lab)
    laptop = lab.laptop("laptop", lab.box("home")).start()
    for node in nodes:
        node.block(f"-p tcp --dport {PORT}"), node.block(f"-p udp --dport {PORT + 1}")
    assert not laptop.try_to_join(made["text"])["ok"], "nobody could answer"
    for node in nodes:
        node.unblock()
    # The same invitation: a try that reached nobody has not used it.
    laptop.join(made["text"])


def test_a_port_already_taken_is_not_announced_as_listening(lab):
    server = lab.public("server")
    server.occupy()
    server.start()
    assert "listening tcp://" not in server.log.read_text()


def test_from_one_browser_to_another(lab):
    pytest.importorskip("playwright")
    server = lab.network(2)[0]
    laptop = lab.laptop("laptop", lab.box("home")).start()
    said = laptop.browse("join", server.browse("invite"))
    laptop.linked(1, timeout=15)
    assert "Lab" in said, said
