"""Repaired nodes beside the version the live network runs.

The live nodes are updated one at a time, so for a while both versions share a
network, and any of them may have to go back.
"""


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
