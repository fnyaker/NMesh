"""Sealed links: the vectors, the window, and keys that change under loss."""
import json
import pathlib

import pytest

from src.proto2 import exchange, sealed
from src.proto2.exchange import Dropped
from src.proto2.sealed import LinkBroken, SealedLink, Window
from src.proto2.wire import Refused

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json").read_text())
ROOT = b"r" * 32


def pair(ordered):
    return SealedLink(ROOT, True, ordered), SealedLink(ROOT, False, ordered)


class Kem:
    def __init__(self, **values):
        self.__dict__.update(values)
        self.kem_decapsulate = exchange.kem.kem_decapsulate

    def generate_kem_keypair(self):
        return self.ek, self.dk

    def kem_encapsulate(self, ek):
        assert ek == self.ek
        return self.ct, self.ss


@pytest.mark.parametrize("ordered", [True, False])
def test_the_vectors(ordered, monkeypatch):
    v = {k: bytes.fromhex(e) for k, e in VECTORS["frames"].items() if k != "note"}
    root = bytes.fromhex(VECTORS["link"]["RK0"])
    client, server = SealedLink(root, True, ordered), SealedLink(root, False, ordered)
    assert client.seal(v["packet"], 0) == v["c2s_epoch0_seq0"]
    assert server.open(v["c2s_epoch0_seq0"], 0) == v["packet"]
    client.open(server.seal(b"first", 0), 0)
    assert server.seal(v["packet"], 0) == v["s2c_epoch0_seq1"]
    assert client.open(v["s2c_epoch0_seq1"], 0) == v["packet"]
    monkeypatch.setattr(sealed, "kem", Kem(
        ek=v["REKEY"][2:], dk=v["kem_dk"], ct=v["REKEY_ACK"][2:], ss=v["ss"]))
    client.tick(0)
    assert client.tick(3600) == [v["REKEY"]]
    assert server.on_link2(v["REKEY"], 3600) == [v["REKEY_ACK"]]
    assert client.on_link2(v["REKEY_ACK"], 3600) == [b"\x09"]
    assert client._root == server._root == v["RK1"]
    assert client.seal(v["packet"], 3600) == v["c2s_epoch1_seq0"]
    assert server.open(v["c2s_epoch1_seq0"], 3600) == v["packet"]


def test_window():
    w = Window(8)
    assert w.fresh(0) and w.fresh(2 ** 64 - 1)
    w.mark(5)
    w.mark(3)
    assert [w.fresh(n) for n in range(7)] == [True] * 3 + [False, True, False, True]
    w.mark(11)
    assert [w.fresh(n) for n in (3, 4, 5, 6, 11)] == [False, True, False, True, False]
    w.mark(12)
    assert not w.fresh(4)                                   # too old now, seen or not
    w.mark(2 ** 63)                                         # shifts by nothing absurd
    assert w.fresh(2 ** 63 - 1) and not w.fresh(12) and w._seen.bit_length() <= 8


@pytest.mark.parametrize("ordered", [True, False])
def test_both_ways(ordered):
    a, b = pair(ordered)
    for n in range(5):
        packet = bytes([1]) * (60_079 if n == 4 else n)
        frame = a.seal(packet, 0)
        assert len(frame) == len(packet) + sealed.OVERHEAD
        assert b.open(frame, 0) == packet
        assert a.open(b.seal(packet, 0), 0) == packet


def test_a_frame_is_not_good_in_the_other_direction():
    a, b = pair(False)
    with pytest.raises(Dropped):
        a.open(a.seal(b"x", 0), 0)


@pytest.mark.parametrize("ordered,wrong", [(True, LinkBroken), (False, Dropped)])
def test_an_altered_frame(ordered, wrong):
    a, b = pair(ordered)
    frame = a.seal(b"packet", 0)
    for at in (0, 1, 2, 9, 10, len(frame) - 1):
        bad = bytearray(frame)
        bad[at] ^= 4
        with pytest.raises(wrong):
            b.open(bytes(bad), 0)
    for bad in (b"", frame[:25], frame[:-1], frame + b"\0"):
        with pytest.raises(wrong):
            b.open(bad, 0)
    assert b.dropped == 10
    assert b.open(frame, 0) == b"packet"                    # no forgery moved the window


@pytest.mark.parametrize("ordered", [True, False])
def test_an_unsealed_packet_is_dropped_and_the_link_lives(ordered):
    a, b = pair(ordered)
    with pytest.raises(Dropped):
        b.open(b"\x01" + bytes(100), 0)
    assert b.open(a.seal(b"x", 0), 0) == b"x"


def test_ordered_wants_the_next_one_exactly():
    a, b = pair(True)
    one, two, three = (a.seal(bytes([n]), 0) for n in range(3))
    b.open(one, 0)
    for wrong in (one, three):                              # replayed; a gap
        with pytest.raises(LinkBroken):
            b.open(wrong, 0)
    assert b.open(two, 0) == b"\x01"


def test_unordered_takes_each_once_in_any_order():
    a, b = pair(False)
    frames = [a.seal(b"%d" % n, 0) for n in range(1100)]
    for n in (5, 0, 1099, 1000, 76):
        assert b.open(frames[n], 0) == b"%d" % n
        with pytest.raises(Dropped):
            b.open(frames[n], 0)
    with pytest.raises(Dropped):
        b.open(frames[75], 0)                               # 1024 behind


# -- new keys ----------------------------------------------------------------

def deliver(link, frame, now):
    """What the node does with a frame: open it, act on a LINK2 step, seal answers."""
    payload = link.open(frame, now)
    return [link.seal(p, now) for p in link.on_link2(payload, now)]


def rekey(a, b, now):
    [asked] = a.tick(now)
    [answer] = deliver(b, a.seal(asked, now), now)
    [empty] = deliver(a, answer, now)
    assert deliver(b, empty, now) == []


@pytest.mark.parametrize("ordered", [True, False])
def test_new_keys_every_hour_and_past_255(ordered):
    a, b = pair(ordered)
    now = 1000.0
    a.tick(now), b.tick(now)
    for n in range(260):
        assert a.tick(now + 3599) == b.tick(now + 3599) == []
        now += 3600
        old = a._root
        rekey(a, b, now)
        assert a._root == b._root != old
        frame = b.seal(b"x", now)
        assert frame[1] == (n + 1) % 256 and a.open(frame, now) == b"x"


def test_the_limits_count_either_direction(monkeypatch):
    monkeypatch.setattr(sealed, "V2_REKEY_FRAMES", 10)
    for sender in (0, 1):
        ends = a, b = pair(False)
        for _ in range(10):
            assert a.tick(0) == []
            ends[1 - sender].open(ends[sender].seal(b"x", 0), 0)
        assert len(a.tick(0)) == 1 and b.tick(0) == []      # the client asks, only
    # What the server had sent under the old keys does not ask for newer ones yet.
    a, b = pair(False)
    for _ in range(10):
        a.open(b.seal(b"x", 0), 0)
    [asked] = a.tick(0)
    a.on_link2(b.on_link2(asked, 0)[0], 0)
    assert a.tick(100) == []
    monkeypatch.setattr(sealed, "V2_REKEY_FRAMES", 1 << 24)
    monkeypatch.setattr(sealed, "V2_REKEY_BYTES", 1000)
    a, b = pair(True)
    a.seal(bytes(1000), 0)
    assert len(a.tick(0)) == 1


def test_four_times_a_limit_closes(monkeypatch):
    a, b = pair(True)
    for link in (a, b):
        link.tick(0)
        link.tick(4 * 3600 - 1)
        with pytest.raises(LinkBroken):
            link.tick(4 * 3600)
    monkeypatch.setattr(sealed, "_FRAMES_HARD", 3)
    a, _ = pair(True)
    for _ in range(3):
        a.seal(b"", 0)
    with pytest.raises(LinkBroken):
        a.seal(b"", 0)
    monkeypatch.setattr(sealed, "V2_REKEY_FRAMES", 2)
    a, b = pair(False)
    for _ in range(8):
        b._rx.window.mark(b._rx.window.top + 1)
    with pytest.raises(LinkBroken):
        b.tick(0)


def test_new_keys_on_a_medium_that_loses_everything_once():
    a, b = pair(False)
    a.tick(0), b.tick(0)
    [asked] = a.tick(3600)
    a.seal(asked, 3600)                                     # lost
    assert a.tick(3604) == []
    assert a.tick(3605) == [asked]                          # the same, not another
    [lost] = deliver(b, a.seal(asked, 3605), 3605)          # the answer is lost
    assert lost[1] == 0                                     # under the old keys
    assert a.tick(3610) == [asked]
    [answer] = deliver(b, a.seal(asked, 3610), 3610)
    before = a.seal(b"before", 3610)
    [empty] = deliver(a, answer, 3610)                      # and so is step 9
    assert empty[1] == 1
    # b has heard nothing under the new keys: it sends under the old, a reads both.
    late = b.seal(b"late", 3611)
    assert late[1] == 0 and a.open(late, 3611) == b"late"
    assert b.open(before, 3611) == b"before"
    assert b.open(a.seal(b"new", 3612), 3612) == b"new"
    assert b.seal(b"", 3612)[1] == 1
    assert b._root == a._root


def test_the_old_keys_live_thirty_seconds_more():
    a, b = pair(False)
    a.tick(0)
    olds = [a.seal(b"old", 3600) for _ in range(3)]
    rekey(a, b, 3600)
    assert b.open(olds[0], 3629.9) == b"old"
    with pytest.raises(Dropped):
        b.open(olds[1], 3630)                               # whether tick ran or not
    b.tick(3630)
    assert b._rx_old is None
    # On a stream nothing old can follow something new.
    a, b = pair(True)
    a.tick(0)
    rekey(a, b, 3600)
    a._send_under(ROOT, 0)
    a._tx_seq = 1                                           # the next one, REKEY was 0
    with pytest.raises(LinkBroken):
        b.open(a.seal(b"old", 3600), 3600)


def test_a_repeated_rekey_gets_the_same_answer():
    a, b = pair(False)
    a.tick(0)
    [asked] = a.tick(3600)
    [answer] = b.on_link2(asked, 3600)
    assert b.on_link2(asked, 3601) == [answer]
    assert a.on_link2(answer, 3601) == [b"\x09"]
    root = a._root
    assert a.on_link2(answer, 3602) == []                   # for the current epoch
    b.open(a.seal(b"\x09", 3602), 3602)
    assert b.on_link2(asked, 3603) == [answer]              # a copy that came late
    assert a._root == b._root == root


def test_what_ends_the_link():
    def ready():
        a, b = pair(False)
        a.tick(0)
        [asked] = a.tick(3600)
        return a, b, asked
    a, b, asked = ready()
    other = b"\x06\x01" + exchange.kem.generate_kem_keypair()[0]
    for bad in (asked[:1] + b"\x02" + asked[2:], asked[:1] + b"\0" + asked[2:],
                asked + b"\0", asked[:-1], b"\x06", b"\x06\x01" + b"\xff" * 1184):
        with pytest.raises(LinkBroken):
            b.on_link2(bad, 3600)
    [answer] = b.on_link2(asked, 3600)
    for bad in (other, b"\x06\x02" + other[2:]):            # a different one; one too far
        with pytest.raises(LinkBroken):
            b.on_link2(bad, 3600)
    for bad in (answer[:1] + b"\x02" + answer[2:], answer[:-1], b"\x07"):
        with pytest.raises(LinkBroken):
            a.on_link2(bad, 3600)
    assert a.on_link2(answer, 3600)
    for link, bad in ((b, answer), (a, asked), (a, b""), (a, b"\x09\0"), (a, b"\x01"),
                      (a, answer[:-1] + bytes([answer[-1] ^ 1]))):
        with pytest.raises(LinkBroken):                     # wrong role; not a step
            link.on_link2(bad, 3600)
    a, b, asked = ready()
    with pytest.raises(LinkBroken):
        pair(False)[0].on_link2(b.on_link2(asked, 0)[0], 0)  # an answer to nothing


def test_a_tampered_answer_gives_keys_nobody_shares():
    a, b = pair(False)
    a.tick(0)
    [asked] = a.tick(3600)
    [answer] = b.on_link2(asked, 3600)
    a.on_link2(answer[:-1] + bytes([answer[-1] ^ 1]), 3600)
    with pytest.raises(Refused):
        b.open(a.seal(b"x", 3600), 3600)
