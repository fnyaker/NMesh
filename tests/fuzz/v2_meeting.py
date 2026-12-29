"""What the fuzzer aims at in a meeting of two nodes: the messages of a session,
and the datagrams anybody can send.

``Refused`` and nothing else, and one spelling for one meaning. A datagram that
is not byte for byte one the other end made must be refused: its tag says so."""
from __future__ import annotations

from src.proto2 import meeting as meet
from src.proto2.meeting import Candidate, Kind, Role
from src.proto2.wire import Refused

from .engine import Target

_NAME, _SECRET, _NUMBER = b"m" * 8, b"s" * 32, b"n" * 12
_HERE = ("203.0.113.1", 9001)
_ROWS = (Candidate(Kind.OUTSIDE, *_HERE), Candidate(Kind.GLOBAL6, "2001:db8::1", 1),
         Candidate(Kind.LOCAL, "192.168.1.10", 9001))


def _same(ours: bytes, theirs: bytes) -> None:
    if ours != theirs:
        raise AssertionError("parsed, but written back differently")


def _probes() -> list[bytes]:
    maker = meet.Probing(_NAME, _SECRET, Role.ASKER)
    return [maker._seal(Role.ASKER, seen, b"n" * 8) for seen in (False, True)]


def _probe(data: bytes) -> None:
    side = meet.Probing(_NAME, _SECRET, Role.ANSWERER)
    side.on_datagram(data, _HERE, 0.0)
    if data not in _probes():
        raise AssertionError("a datagram nobody made was believed")


def _ask(data: bytes) -> None:
    _same(meet.ask_outside(meet.read_ask(data)), data)


def _outside(data: bytes) -> None:
    _same(meet.tell_outside(*meet.read_outside(data)), data)


TARGETS = [
    Target("v2_meet_message", lambda d: _same(meet.read_message(d).pack(), d),
           (Refused,), lambda: [meet.Meet(_NAME, _SECRET, _ROWS).pack(),
                                meet.MeetReply(_NAME, _ROWS[:1]).pack()], max_len=256),
    Target("v2_meet_probe", _probe, (Refused,), _probes, max_len=64),
    Target("v2_outside_ask", _ask, (Refused,),
           lambda: [meet.ask_outside(_NUMBER)], max_len=64),
    Target("v2_outside_answer", _outside, (Refused,),
           lambda: [meet.tell_outside(_NUMBER, _HERE),
                    meet.tell_outside(_NUMBER, ("2001:db8::1", 1))], max_len=64),
]
