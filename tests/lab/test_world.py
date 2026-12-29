"""The lab itself: a scenario proves nothing if its box lets everybody in."""
import pytest

pytestmark = pytest.mark.usefixtures("_namespaces")

_CONNECT = "import socket,sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 2)"


def _reaches(lab, machine, address, port=9000) -> bool:
    return lab.call("run", machine=machine.name, check=False,
                    command=["python3", "-c", _CONNECT, address, str(port)])["code"] == 0


def test_a_box_lets_out_and_not_in(lab):
    server, home = lab.public("server"), lab.box("home")
    laptop, other = lab.laptop("laptop", home), lab.laptop("other", home)
    server.occupy(), laptop.occupy()
    assert _reaches(lab, laptop, server.address)
    assert _reaches(lab, other, laptop.address), "the same local network"
    assert not _reaches(lab, server, home.address)
    assert not _reaches(lab, server, laptop.address)
    home.forward(laptop)
    assert _reaches(lab, server, home.address), "a port opened by hand"


def test_nothing_leaves_the_lab(lab):
    server = lab.public("server")
    routes = lab.run("ip route", "internet")["out"]
    assert "default" not in routes, routes
    assert not _reaches(lab, server, "1.1.1.1", 443)


def test_a_blocked_port_is_blocked_and_comes_back(lab):
    one, two = lab.public("one"), lab.public("two")
    two.occupy()
    assert _reaches(lab, one, two.address)
    two.block("-p tcp --dport 9000")
    assert not _reaches(lab, one, two.address)
    two.unblock()
    assert _reaches(lab, one, two.address)


def test_two_labs_do_not_meet(lab, tmp_path):
    from tests.lab.world import Lab
    aside = tmp_path / "aside"
    aside.mkdir()
    one = lab.public("one")
    with Lab(aside) as other:
        two = other.public("two")
        two.occupy()
        assert two.address == one.address
        assert not _reaches(lab, one, one.address)
