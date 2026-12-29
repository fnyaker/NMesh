"""Repaired nodes beside the version the live network runs.

The live nodes are updated one at a time, so for a while both versions share a
network, and any of them may have to go back.
"""
from tests.lab.world import until


def _all_reach_each_other(machines):
    for one in machines:
        for other in machines:
            if one is not other:
                assert one.reaches(other, timeout=15), f"{one.name} -> {other.name}"


def test_a_live_network_is_updated_one_node_at_a_time(lab, live_tree):
    nodes = lab.network(3, tree=live_tree)
    names = [node.id for node in nodes]
    for node in nodes:
        node.restart(tree=None)
        for each in nodes:
            each.linked(len(nodes) - 1, timeout=60)
        _all_reach_each_other(nodes)
    assert [node.id for node in nodes] == names, "an update keeps every identity"


def test_a_node_can_go_back_to_the_live_version(lab, live_tree):
    nodes = lab.network(2, tree=live_tree)
    before = nodes[1].id
    nodes[1].restart(tree=None)
    nodes[1].linked(1, timeout=60)
    nodes[1].restart(tree=live_tree)
    nodes[1].linked(1, timeout=60)
    assert nodes[1].id == before
    _all_reach_each_other(nodes)


def test_an_invitation_of_the_live_version_is_refused_by_name(lab, live_tree):
    """The two versions share a network; an invitation is for one of them."""
    old = lab.public("old").start(tree=live_tree)
    new = lab.laptop("new", lab.box("home")).start()
    answer = new.try_to_join(old.code()["code"])
    assert not answer["ok"] and answer["why"], answer


def test_a_live_network_goes_straight_to_this_version_and_lets_a_laptop_in(lab, live_tree):
    """The live version was never followed by the repaired one: root first, then
    a public node, and the laptop enters while two nodes are still old."""
    root, public, *late = nodes = lab.network(4, tree=live_tree)
    root.restart(tree=None)
    root.linked(3, timeout=60)
    root.control("members.create", name="home", members=[n.id for n in nodes[1:]])
    public.restart(tree=None)
    public.linked(3, timeout=60)
    until(lambda: public.control("members.status")["adopted"], 60, "the network of version 2")
    root.control("members.authority", designate=[public.id])
    until(lambda: public.control("members.status")["may_invite"], 60, "the right to invite")

    home = lab.box("home")
    by_code = lab.laptop("typed", home).start()
    by_code.join(public.code())
    by_file = lab.laptop("sent", home).start()
    by_file.join(root.ticket())
    for laptop in (by_code, by_file):
        for node in nodes:
            assert laptop.reaches(node, timeout=30), f"{laptop.name} -> {node.name}"

    for node in late:
        node.restart(tree=None)
        node.linked(3, timeout=60)
        until(lambda: node.control("members.status")["adopted"], 60, "adoption")
    _all_reach_each_other([*nodes, by_code, by_file])
