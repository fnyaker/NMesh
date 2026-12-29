"""What two nodes tell each other to meet, and what a datagram must be to count."""
import ipaddress

import pytest

from src.mesh.constants import (V2_MEET_ANSWERS, V2_MEET_CANDIDATES,
                                V2_MEET_LEARNED, V2_MEET_ROUNDS)
from src.proto2 import meeting as meet
from src.proto2.meeting import Candidate, Kind, Meet, MeetReply, Probing, Role
from src.proto2.wire import Refused, u8, u16

NAME, SECRET = b"m" * 8, b"s" * 32
OUT, V6, LAN = (Candidate(Kind.OUTSIDE, "203.0.113.1", 9001),
                Candidate(Kind.GLOBAL6, "2001:db8::1", 9001),
                Candidate(Kind.LOCAL, "192.168.1.10", 9001))
A, B, X = ("203.0.113.1", 1), ("203.0.113.2", 2), ("192.0.2.9", 9)


def _raw(kind=1, version=4, ip=b"\xcb\x00\x71\x01", port=9001) -> bytes:
    return u8(kind) + u8(version) + ip + u16(port)


def _message(*rows: bytes, count=None) -> bytes:
    return b"\x02" + NAME + u8(len(rows) if count is None else count) + b"".join(rows)


def _ip(text: str) -> dict:
    ip = ipaddress.ip_address(text)
    return {"version": ip.version, "ip": ip.packed}


@pytest.mark.parametrize("message", [
    Meet(NAME, SECRET, (OUT, V6, LAN)), Meet(NAME, SECRET, ()),
    MeetReply(NAME, (LAN,)), MeetReply(NAME, ())])
def test_a_message_reads_as_it_was_written(message):
    assert meet.read_message(message.pack()) == message
    for data in (message.pack()[:-1], message.pack() + b"\0", b"", b"\x03" + NAME):
        with pytest.raises(Refused):
            meet.read_message(data)


def test_the_secret_is_not_printed():
    assert "ssss" not in repr(Meet(NAME, SECRET, ()))


@pytest.mark.parametrize("row", [
    dict(kind=0), dict(kind=4), dict(version=5), dict(port=0), dict(kind=2),
    *(_ip(t) for t in ("127.0.0.1", "0.0.0.0", str(ipaddress.ip_address(0xe0000001)), "169.254.1.1",
                       "255.255.255.255", "240.0.0.1", "192.168.1.255", "::1", "::",
                       "ff02::1", "fe80::1", "::ffff:203.0.113.1", "::ffff:127.0.0.1"))])
def test_an_address_that_is_not_one_machine_is_refused(row):
    assert meet.read_message(_message(_raw()))
    with pytest.raises(Refused):
        meet.read_message(_message(_raw(), _raw(**row)))


def test_too_many_or_the_same_twice_is_refused():
    rows = [_raw(port=n + 1) for n in range(V2_MEET_CANDIDATES + 1)]
    assert len(meet.read_message(_message(*rows[:-1])).candidates) == V2_MEET_CANDIDATES
    for data in (_message(*rows), _message(rows[0], rows[0]), _message(count=255)):
        with pytest.raises(Refused):
            meet.read_message(data)
    with pytest.raises(Refused):
        MeetReply(NAME, (OUT,) * (V2_MEET_CANDIDATES + 1)).pack()


# -- choosing addresses --------------------------------------------------------

def test_what_we_offer():
    seen = [("203.0.113.1", 9001)] * 2
    offered = meet.ours(seen, ["2001:db8::1"], ["192.168.1.10", "169.254.0.3"], 9001)
    assert offered == (OUT, V6, LAN)
    assert not meet.allocates_per_destination(seen)
    many = meet.ours(seen, ["2001:db8::1"], [f"10.0.0.{n}" for n in range(1, 40)], 1)
    assert len(many) == V2_MEET_CANDIDATES and OUT in many


@pytest.mark.parametrize("ports, guessed", [
    ((50, 51), [52, 53, 54, 55]), ((60, 58), [56, 54, 52, 50]), ((50, 50), []),
    ((50, 5000), []), ((65533, 65534), [65535]), ((50,), []), ((), []),
    ((40, 50, 52), [54, 56, 58, 60])])
def test_a_box_that_counts_is_followed_and_no_other(ports, guessed):
    seen = [("203.0.113.1", p) for p in ports]
    assert [p for _, p in meet.predicted(seen)] == guessed
    assert meet.allocates_per_destination(seen) == (len(set(ports)) > 1)
    offered = [c.port for c in meet.ours(seen, [], [], 9001)]
    assert offered == list(dict.fromkeys(ports))[-2:] + guessed


def test_two_outside_addresses_are_not_a_changing_port():
    seen = [("203.0.113.1", 1), ("203.0.113.2", 2)]
    assert not meet.allocates_per_destination(seen) and not meet.predicted(seen)


def _tried(theirs, mine, near=()):
    return meet.worth_trying(theirs, mine, is_near=lambda ip: ip in near,
                             is_global=lambda ip: ip.startswith(("203.", "2001:")))


def test_a_private_address_is_tried_only_from_behind_the_same_box():
    elsewhere = Candidate(Kind.OUTSIDE, "203.0.113.9", 9001)
    mine = Candidate(Kind.LOCAL, "192.168.1.11", 9001)
    assert _tried((OUT, V6, LAN), (elsewhere, mine)) == [OUT.address, V6.address]
    assert LAN.address in _tried((OUT, V6, LAN), (OUT, mine))
    assert LAN.address in _tried((LAN,), (elsewhere,), near=("192.168.1.10",))
    # The same private address as ours is ours, whoever else has it too.
    assert _tried((LAN,), (LAN,), near=("192.168.1.10",)) == []
    # Calling a private address an outside one does not open it.
    assert _tried((Candidate(Kind.OUTSIDE, "10.0.0.1", 53),), (OUT,)) == []


def test_one_box_is_a_claim_and_buys_two_guesses():
    """A member can say it is behind our own box: that must not have us knock at
    every machine of a network it chose, nor at any port."""
    claims = tuple(Candidate(Kind.LOCAL, f"10.77.0.{n}", 9001) for n in range(1, 6))
    assert len(_tried((OUT, *claims), (OUT,))) == 1 + 2
    low = (Candidate(Kind.LOCAL, "10.77.0.1", 161), Candidate(Kind.OUTSIDE, OUT.ip, 53),
           Candidate(Kind.LOCAL, "10.77.0.2", 443))
    assert _tried((OUT, *low), (OUT,)) == [OUT.address, ("10.77.0.2", 443)]


# -- probing ---------------------------------------------------------------------

def _two(**aims):
    a, b = Probing(NAME, SECRET, Role.ASKER), Probing(NAME, SECRET, Role.ANSWERER)
    a.aim(aims.get("a", [B]), 0.0)
    b.aim(aims.get("b", [A]), 0.0)
    return a, b


def test_a_round_trip_shows_the_way_to_each_side():
    a, b = _two()
    (to, probe), = a.due(0.0)
    assert to == B and len(probe) == 38 and a.way is None
    answer = b.on_datagram(probe, A, 0.0)
    assert len(answer) == len(probe) and b.way is None      # one way is not two
    assert a.on_datagram(answer, B, 0.0) is None and a.way == B
    assert a.due(1.0) == [] and a.next_at() is None
    (_, probe), = b.due(0.0)
    b.on_datagram(a.on_datagram(probe, B, 0.0), A, 0.0)
    assert b.way == A


def test_an_unknown_port_is_learnt_and_probed():
    a, b = _two(b=[X])
    (_, probe), = a.due(0.0)
    moved = (A[0], 4242)
    b.on_datagram(probe, moved, 0.0)
    assert moved in [to for to, _ in b.due(0.0)]


def test_a_copy_from_elsewhere_makes_nobody_go_there():
    a, b = _two()
    (_, probe), = a.due(0.0)
    answer = b.on_datagram(probe, A, 0.0)
    b.on_datagram(probe, X, 0.0)                # copied, sent from another place
    a.on_datagram(answer, X, 0.0)
    assert a.way is None and b.way is None
    a.on_datagram(answer, B, 0.0)
    assert a.way == B


def test_a_datagram_not_made_for_us_is_refused():
    a, b = _two()
    (_, good), = a.due(0.0)
    bad = [good[:-1], good + b"\0", b"", b"NPAK" + good[4:]]
    bad += [good[:i] + bytes([good[i] ^ 1]) + good[i + 1:] for i in range(len(good))]
    bad.append(Probing(NAME, b"t" * 32, Role.ASKER)._seal(Role.ASKER, False, b"n" * 8))
    bad.append(Probing(b"n" * 8, SECRET, Role.ASKER)._seal(Role.ASKER, False, b"n" * 8))
    for data in bad:
        with pytest.raises(Refused):
            b.on_datagram(data, A, 0.0)
    with pytest.raises(Refused):
        a.on_datagram(good, B, 0.0)             # our own, sent back to us
    assert b.probes == 0 and b.on_datagram(good, A, 0.0)


def test_what_one_meeting_can_cost_is_bounded():
    a, b = _two(a=[], b=[(X[0], p) for p in range(1, 100)])
    count = answers = 0
    for step in range(20_000):
        now = step / 1000
        probe = a._seal(Role.ASKER, False, step.to_bytes(8, "big"))
        answers += b.on_datagram(probe, (A[0], 1 + step % 5000), now) is not None
        count += len(b.due(now))
    assert count == (V2_MEET_CANDIDATES + V2_MEET_LEARNED) * len(V2_MEET_ROUNDS)
    assert answers == V2_MEET_ANSWERS and b.next_at() is None


def test_a_late_look_sends_one_datagram_and_not_those_it_missed():
    a, _ = _two()
    assert len(a.due(3.0)) == 1 and a.due(3.0) == []
    assert a.next_at() == 3.4


# -- where do you see me ---------------------------------------------------------

@pytest.mark.parametrize("address", [("203.0.113.1", 9001), ("2001:db8::1", 1)])
def test_the_answer_is_no_longer_than_the_question(address):
    ask, tell = meet.ask_outside(b"n" * 12), meet.tell_outside(b"n" * 12, address)
    assert len(tell) <= len(ask) == 36
    assert meet.read_ask(ask) == b"n" * 12
    assert meet.read_outside(tell) == (b"n" * 12, address)
    # Some boxes rewrite an address they recognise.
    assert ipaddress.ip_address(address[0]).packed not in tell


def test_other_questions_and_answers_are_refused():
    ask = meet.ask_outside(b"n" * 12)
    tell = meet.tell_outside(b"n" * 12, ("203.0.113.1", 9001))
    for data in (b"", ask[:-1], ask + b"\0", ask[:-1] + b"\1", tell):
        with pytest.raises(Refused):
            meet.read_ask(data)
    for data in (b"", tell[:-1], tell + b"\0", ask,
                 meet.tell_outside(b"n" * 12, ("203.0.113.1", 0)),
                 meet.OUTSIDE_MAGIC + b"\x02" + b"n" * 12 + b"\x07" + bytes(6)):
        with pytest.raises(Refused):
            meet.read_outside(data)
