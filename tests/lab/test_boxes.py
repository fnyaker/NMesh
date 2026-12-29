"""Two laptops that nobody can dial, each behind a box of the kernel's own.

What `tests/test_v2_traversal.py` proves with simulated boxes, here with real
ones: connection tracking, address translation, a STUN server, real sockets.
"""
import time

import pytest

from tests.lab.world import until


def _two_laptops(lab, relays, home, office):
    """Each in the network of *relays* public nodes, and neither can be dialled."""
    nodes = lab.network(relays)
    laptops = []
    for name, kind in (("one", home), ("two", office)):
        laptop = lab.laptop(name, lab.box(f"box{name}", **kind)).start()
        laptop.join(nodes[0].code())
        laptop.linked(relays)
        laptops.append(laptop)
    one, two = laptops
    assert one.id and two.id
    return nodes, one, two


_ORDINARY, _SYMMETRIC = {}, {"symmetric": True}
_LENIENT = {"lenient": True}


@pytest.mark.parametrize("relays, home, office", [
    (2, _ORDINARY, _ORDINARY),          # two members say where they see us
    (1, _ORDINARY, _ORDINARY),          # one does, and a STUN server the rest
    (2, _SYMMETRIC, _LENIENT),
    (2, _LENIENT, _SYMMETRIC),
], ids=["ordinary", "ordinary-with-stun", "symmetric-first", "symmetric-second"])
def test_two_boxes_are_crossed_and_the_relay_is_no_longer_needed(lab, relays, home, office):
    nodes, one, two = _two_laptops(lab, relays, home, office)
    asked = time.monotonic()
    until(lambda: one.reaches(two), 30, "the other laptop, by whatever way")
    until(lambda: one.media(two) == two.media(one) == {"udp"}, 30, "a direct link")
    print(f"direct after {time.monotonic() - asked:.1f} s")
    for node in nodes:
        node.stop()
    until(lambda: not any(laptop.neighbours() & {n.known_id for n in nodes}
                          for laptop in (one, two)), 60, "the relays are gone")
    assert one.reaches(two) and two.reaches(one)


def test_two_symmetric_boxes_are_not_and_the_relay_still_serves(lab):
    nodes, one, two = _two_laptops(lab, 2, _SYMMETRIC, _SYMMETRIC)
    until(lambda: one.reaches(two), 30, "the other laptop, through a relay")

    def tried(laptop) -> dict:
        udp, = [t for t in laptop.state["transport_details"] if t["scheme"] == "udp"]
        return udp["hole_punch"]
    until(lambda: tried(one)["stats"]["failed"] and tried(two)["stats"]["failed"],
          40, "the meeting failed, and said so")
    assert tried(one)["per_destination"] is True
    assert one.media(two) == two.media(one) == set()
    assert one.reaches(two) and two.reaches(one)
