"""End-to-end sessions, over a mesh that loses, copies and invents packets."""
import collections
import functools
import json
import pathlib
from types import SimpleNamespace

import pytest

from src.crypto import CryptoIdentity
from src.mesh import constants
from src.proto2 import exchange as x, sessions as s
from src.proto2.exchange import Denied, Dropped
from src.proto2.wire import Refused, lp, node_id, u8, u64

VECTORS = {k: {n: bytes.fromhex(e) if isinstance(e, str) and n not in (
    "client", "server", "note") else e for n, e in v.items()}
    for k, v in json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json")
                           .read_text()).items() if k in ("session", "session_wire", "cookie")}
GOOD, BAD = u8(1) + lp(b"a") + lp(b"m"), u8(1) + lp(b"no") + lp(b"m")
PARAMS = x.encode_params({"core"})


@functools.lru_cache(maxsize=None)
def identity(name):
    return CryptoIdentity()


def ident(name):
    return node_id(identity(name).dsa_public_key)


def table(name, credential=GOOD, **more):
    return s.SessionTable(identity(name), lambda pub, cred, now: SimpleNamespace(
            ok=cred == GOOD, expires_at=None),
                          lambda: credential, lambda: PARAMS, lambda peer: True, **more)


class Mesh:
    """Carries packets when told to. ``lose`` says which never arrive."""

    def __init__(self, *names, **more):
        self.t = {ident(n): table(n, **more) for n in names}
        self.queue, self.seen, self.opened = collections.deque(), [], []
        self.now, self.lose = 1000.0, lambda src, out: False

    def send(self, src, outs):
        self.queue.extend((src, out) for out in outs)

    def one(self, src, out):
        """The receiver's side of one packet, as the node does it."""
        to = self.t[out.dst]
        if out.kind == s.HANDSHAKE:
            return to.on_handshake(src, out.payload, "relay", self.now)
        try:
            return to.on_data(src, out.nonce, out.tag, out.payload, self.now)
        except s.UnknownSession:
            return s.Handled(to.repair(src, "relay", self.now))

    def run(self):
        got = []
        while self.queue:
            src, out = self.queue.popleft()
            self.seen.append((src, out))
            if self.lose(src, out):
                continue
            try:
                done = self.one(src, out)
            except Refused:
                continue
            if done.opened:
                self.opened.append((out.dst, src))
            if done.content is not None:
                got.append((done.content, done.data))
            self.send(out.dst, done.out)
        return got

    def tick(self, seconds, step=1.0):
        got, end = [], self.now + seconds
        while self.now < end:
            self.now += step
            for own, each in self.t.items():
                self.send(own, each.tick(self.now))
            got += self.run()
        return got

    def connect(self, a, b):
        self.send(ident(a), self.t[ident(a)].connect(ident(b), self.now))
        return self.run()

    def say(self, a, b, data=b"hello"):
        out = s.Out(ident(b), s.DATA, *_order(self.t[ident(a)].encrypt(
            ident(b), s.APPLICATION, data, self.now)))
        self.send(ident(a), [out])
        return self.run()

    def __getitem__(self, name):
        return self.t[ident(name)]


def _order(sealed):
    nonce, tag, payload = sealed
    return payload, nonce, tag


def step(out):
    return out.payload[len(s.ENVELOPE) + 8] if out.kind == s.HANDSHAKE else None


def sessions(each):
    return [one for mine in each._sessions.values() for one in mine]


@pytest.fixture
def mesh():
    m = Mesh("alice", "bob")
    m.connect("alice", "bob")
    return m


# -- the vectors -------------------------------------------------------------

def test_envelopes():
    v, wire = VECTORS["session"], VECTORS["session_wire"]
    for name, to, sender in (("INIT", bytes(4), v["client_sid"]),
                             ("RESP", v["client_sid"], v["server_sid"]),
                             ("FIN", v["server_sid"], v["client_sid"])):
        payload = wire[name + "_payload"]
        assert s.wrap(to, sender, v[name]) == payload
        assert s.is_session_message(payload)
        assert s.unwrap(payload) == (to, sender, v[name])
    sid, none = b"sidc", bytes(4)
    for bad in (b"", s.ENVELOPE, s.wrap(sid, sid, b""), s.wrap(sid, sid, b"\x01"),
                s.wrap(none, none, b"\x01"), s.wrap(none, sid, b"\x02"),
                s.wrap(sid, none, b"\x03"), s.wrap(sid, sid, b"\x0a"),
                s.wrap(sid, sid, b"\x04"), b"X" + s.wrap(none, sid, b"\x01")):
        with pytest.raises(Refused):
            s.unwrap(bad)


def test_cookie():
    v, session = VECTORS["cookie"], VECTORS["session"]
    t = table("alice")
    t._cookie_key = v["key"]
    assert t._cookie(session["client_id"], session["client_sid"], v["client_random"],
                     int(v["time"] / 30)) == v["cookie"]


def test_data():
    v, w = VECTORS["session"], VECTORS["session_wire"]
    ends = {}
    for own, peer, sid, theirs, is_client in (
            ("client_id", "server_id", "client_sid", "server_sid", True),
            ("server_id", "client_id", "server_sid", "client_sid", False)):
        t = ends[is_client] = table("alice")
        t._own_id = v[own]
        t._install(s._Session(None, v[peer], v[own], v[sid], v[theirs], v["RK0"],
                              is_client, 0, 0))
    sessions(ends[True])[0].tx_seq = w["data_seq"]
    plain = w["data_plaintext"]
    sealed = ends[True].encrypt(v["server_id"], plain[0], plain[1:], 0)
    assert sealed == (w["data_nonce"], w["data_tag"], w["data_ciphertext"])
    assert ends[False].decrypt(v["client_id"], *sealed, 0) == (0, b"hello")


# -- an exchange -------------------------------------------------------------

def test_two_nodes_meet_and_talk(mesh):
    assert sorted(mesh.opened) == sorted([(ident("alice"), ident("bob")),
                                          (ident("bob"), ident("alice"))])
    # A cookie first, since a source is only a claim; nobody waits for a tick.
    assert [step(o) for _, o in mesh.seen] == [1, 10, 1, 2, 3, None, None]
    assert mesh.say("alice", "bob") == [(0, b"hello")]
    assert mesh.say("bob", "alice", b"x" * constants.V2_APP_MAX)[0][1][:1] == b"x"
    with pytest.raises(ValueError):
        mesh["bob"].encrypt(ident("alice"), 0, b"x" * 60_000, mesh.now)
    with pytest.raises(s.NoSession):
        mesh["bob"].encrypt(ident("carol"), 0, b"", mesh.now)
    assert not mesh["alice"]._dials and not mesh["bob"]._answers


def test_a_direct_link_needs_no_cookie():
    a, b = table("alice"), table("bob")
    [init] = a.connect(ident("bob"), 0)
    [resp] = b.on_handshake(ident("alice"), init.payload, "link", 0, direct=True).out
    assert step(resp) == 2


def test_nothing_is_kept_before_the_cookie():
    a, b = table("alice"), table("bob")
    [init] = a.connect(ident("bob"), 0)
    for _ in range(100):                                   # and no quota is spent
        [retry] = b.on_handshake(ident("alice"), init.payload, "relay", 0).out
        assert step(retry) == 10 and len(retry.payload) < len(init.payload)
    assert not b._answers and not b._by_sid and not b._init_source._at
    [again] = a.on_handshake(ident("bob"), retry.payload, "relay", 0).out
    [resp] = b.on_handshake(ident("alice"), again.payload, "relay", 0).out
    assert step(resp) == 2


def test_a_cookie_forged_borrowed_or_old():
    def answer(b, init, src="alice", now=100.0):
        return step(b.on_handshake(ident(src), init, "relay", now).out[0])
    a, b = table("alice"), table("bob")
    [init] = a.connect(ident("bob"), 100)
    [retry] = b.on_handshake(ident("alice"), init.payload, "relay", 100).out
    [good] = a.on_handshake(ident("bob"), retry.payload, "relay", 100).out
    at = len(s.ENVELOPE) + 8 + 4                           # the echo
    assert answer(b, good.payload[:at] + b"\1" * 32 + good.payload[at + 32:]) == 10
    assert answer(b, good.payload, "carol") == 10          # another source
    rnd = bytearray(good.payload)
    rnd[at + 32] ^= 1
    assert answer(b, bytes(rnd)) == 10                     # another client_random
    sid = bytearray(good.payload)
    sid[len(s.ENVELOPE) + 4] ^= 1
    assert answer(b, bytes(sid)) == 10                     # another sid
    assert answer(b, good.payload, now=150.0) == 10        # 100 is period 3, 150 is 5
    assert answer(table("bob"), good.payload) == 10        # a restart: another key
    assert answer(b, good.payload, now=149.0) == 2


def test_a_copied_init_installs_nothing(mesh):
    """v1 installed a dead session from it."""
    init = [o for _, o in mesh.seen if step(o) == 1][-1]
    before = sessions(mesh["bob"])
    done = mesh["bob"].on_handshake(ident("alice"), init.payload, "relay", mesh.now)
    assert step(done.out[0]) == 2 and done.opened is None
    assert sessions(mesh["bob"]) == before
    with pytest.raises(Refused):                           # nor its answer, nor FIN
        mesh["alice"].on_handshake(ident("bob"), done.out[0].payload, "relay", mesh.now)
    fin = [o for _, o in mesh.seen if step(o) == 3][-1]
    with pytest.raises(Refused):
        mesh["bob"].on_handshake(ident("alice"), fin.payload, "relay", mesh.now)
    assert mesh.say("bob", "alice") == [(0, b"hello")]
    mesh.tick(61)
    assert not mesh["bob"]._answers


def test_somebody_else_answers():
    """Mallory is on the path, sees INIT and answers it with her own identity."""
    m = Mesh("alice", "bob")
    [init] = m["alice"].connect(ident("bob"), m.now)
    mallory = table("mallory")
    mallory._own_id = ident("bob")                         # so that INIT passes
    [fake] = mallory.on_handshake(ident("alice"), init.payload, "l", m.now, direct=True).out
    with pytest.raises(Denied):
        m["alice"].on_handshake(ident("bob"), fake.payload, "l", m.now)
    with pytest.raises(Refused):                           # nor under her own name
        m["alice"].on_handshake(ident("mallory"), fake.payload, "l", m.now)
    assert m["alice"].connecting(ident("bob"))             # she did not end it either
    m.send(ident("alice"), [init])
    m.run()
    assert m["alice"].has(ident("bob"))


def test_a_claimed_source_is_found_out_at_fin():
    """Mallory, a member, dials under Alice's name."""
    bob, mallory = table("bob"), table("mallory")
    mallory._own_id = ident("alice")
    [init] = mallory.connect(ident("bob"), 0)
    [resp] = bob.on_handshake(ident("alice"), init.payload, "l", 0, direct=True).out
    mallory._own_id = ident("alice")
    fin = mallory.on_handshake(ident("bob"), resp.payload, "l", 0).out[0]
    with pytest.raises(Denied, match="not the node expected"):
        bob.on_handshake(ident("alice"), fin.payload, "l", 0)
    assert not bob._sessions and not bob._answers and not bob._by_sid


@pytest.mark.parametrize("who", ["alice", "bob"])
def test_who_is_not_a_member_gets_no_session(who):
    m = Mesh("alice", "bob")
    m[who]._credential = lambda: BAD
    m.connect("alice", "bob")
    judge = m["alice" if who == "bob" else "bob"]
    assert not judge._sessions and not judge._by_sid


def test_steps_and_sids_that_do_not_fit(mesh):
    t, bob = mesh["alice"], ident("bob")
    [init] = t.connect(ident("carol"), mesh.now)
    sid = init.payload[len(s.ENVELOPE) + 4:][:4]
    for src, payload in ((ident("carol"), s.wrap(sid, b"abcd", b"\x03" + bytes(64))),
                         (bob, s.wrap(sid, bytes(4), x.encode_retry(b"c" * 32))),
                         (ident("carol"), s.wrap(b"zzzz", b"abcd", b"\x02")),
                         (ident("alice"), init.payload), (bob, init.payload)):
        with pytest.raises(Refused):
            t.on_handshake(src, payload, "l", mesh.now)
    assert t.connect(ident("carol"), mesh.now) == []       # one at a time
    with pytest.raises(ValueError):
        t.connect(ident("alice"), mesh.now)


def test_simultaneous_exchanges_both_succeed():
    m = Mesh("alice", "bob")
    m.send(ident("alice"), m["alice"].connect(ident("bob"), m.now))
    m.send(ident("bob"), m["bob"].connect(ident("alice"), m.now))
    m.run()
    assert len(sessions(m["alice"])) == len(sessions(m["bob"])) == 2
    for _ in range(3):
        assert m.say("alice", "bob") == m.say("bob", "alice") == [(0, b"hello")]
        m.tick(40)


@pytest.mark.parametrize("lost", [1, 10, 2, 3])
def test_a_step_lost_once(lost):
    m, dropped = Mesh("alice", "bob"), []

    def lose(src, out):
        if step(out) == lost and not dropped:
            dropped.append(out)
            return True
    m.lose = lose
    m.connect("alice", "bob")
    m.tick(12)
    assert dropped and m.say("alice", "bob") == [(0, b"hello")]
    assert m.say("bob", "alice") == [(0, b"hello")]
    assert len(m["bob"]._answers) == 0


def test_an_exchange_gives_up():
    m = Mesh("alice", "bob")
    m.lose = lambda src, out: True
    m.connect("alice", "bob")
    m.tick(59)
    assert m["alice"].connecting(ident("bob"))
    m.tick(1)
    assert not m["alice"]._dials and not m["alice"]._by_sid
    assert len(m.seen) == 6


def test_a_network_that_travels_by_usb_stick():
    m = Mesh("alice", "bob", wait=6 * 86400)
    m.send(ident("alice"), m["alice"].connect(ident("bob"), m.now))
    for _ in range(6):                                     # half a day each way
        src, out = m.queue.popleft()
        m.now += 43200
        m.send(out.dst, m.one(src, out).out)
    assert m["alice"].has(ident("bob")) and m["bob"].has(ident("alice"))
    m.queue.clear()
    [init] = m["alice"].connect(ident("carol"), m.now)
    late = m["alice"].tick(m.now + 86399)                  # repeats follow too
    assert init not in late and init in m["alice"].tick(m.now + 86400)
    # A renewal may take the days it takes: the old session waits for it.
    m["alice"].tick(m.now + 6 * 86400 - 1)
    assert m["alice"].has(ident("bob"))


# -- data --------------------------------------------------------------------

def test_a_message_is_good_once_and_only_as_sent(mesh):
    a, b, now = mesh["alice"], mesh["bob"], mesh.now
    nonce, tag, sealed = a.encrypt(ident("bob"), 0, b"secret", now)
    flip = lambda b, at: b[:at] + bytes([b[at] ^ 1]) + b[at + 1:]   # noqa: E731
    for src, n, t, c in ((ident("alice"), flip(nonce, 11), tag, sealed),
                         (ident("alice"), nonce, flip(tag, 0), sealed),
                         (ident("alice"), nonce, tag, flip(sealed, 0)),
                         (ident("alice"), nonce, tag, b""),
                         (ident("alice"), nonce, tag[:-1], sealed),
                         (ident("alice"), nonce[:-1], tag, sealed)):
        with pytest.raises(Refused) as refusal:
            b.decrypt(src, n, t, c, now)
        assert not isinstance(refusal.value, s.UnknownSession)
    for src, n in ((ident("carol"), nonce), (ident("alice"), flip(nonce, 0))):
        with pytest.raises(s.UnknownSession):
            b.decrypt(src, n, tag, sealed, now)
    assert b.decrypt(ident("alice"), nonce, tag, sealed, now) == (0, b"secret")
    with pytest.raises(Dropped):
        b.decrypt(ident("alice"), nonce, tag, sealed, now)
    with pytest.raises(Refused):                           # sent back to its author
        a.decrypt(ident("bob"), nonce, tag, sealed, now)


def test_paths_that_differ(mesh):
    a, b = mesh["alice"], mesh["bob"]
    sent = [a.encrypt(ident("bob"), 0, b"%d" % n, 0) for n in range(4100)]
    assert b.decrypt(ident("alice"), *sent[4099], 0)[1] == b"4099"
    assert b.decrypt(ident("alice"), *sent[4], 0)[1] == b"4"
    with pytest.raises(Dropped):
        b.decrypt(ident("alice"), *sent[3], 0)


def test_unknown_content_is_refused(mesh):
    for content in (7, 255):
        sealed = mesh["alice"].encrypt(ident("bob"), content, b"", mesh.now)
        with pytest.raises(Refused, match="unknown content"):
            mesh["bob"].on_data(ident("alice"), *sealed, mesh.now)


def test_an_echo_is_answered_and_a_large_one_is_not(mesh):
    b, now = mesh["bob"], mesh.now
    done = b.on_data(ident("alice"), *mesh["alice"].encrypt(
        ident("bob"), s.ECHO_REQUEST, b"n" * 64, now), now)
    assert len(done.out) == 1 and done.content is None
    with pytest.raises(Refused):
        b.on_data(ident("alice"), *mesh["alice"].encrypt(
            ident("bob"), s.ECHO_REQUEST, b"n" * 65, now), now)


def test_close_tells_the_other_end(mesh):
    mesh.send(ident("alice"), mesh["alice"].close(ident("bob"), mesh.now))
    mesh.run()
    assert not mesh["alice"]._by_sid and not mesh["bob"]._by_sid
    assert mesh["bob"]._count == mesh["alice"]._count == 0


# -- losing one, and noticing ------------------------------------------------

def test_a_session_one_end_lost_is_made_again(mesh):
    known = mesh["bob"].known()
    assert known == [ident("alice")]
    mesh.t[ident("bob")] = table("bob", known=known)       # restarted
    assert mesh.say("alice", "bob") == []                  # in flight, so lost
    assert mesh["bob"].has(ident("alice"))
    assert mesh.say("bob", "alice") == mesh.say("alice", "bob") == [(0, b"hello")]


def test_silence_ends_a_session(mesh):
    # Nothing to answer, nothing to ask: an idle session costs no packet.
    mesh.tick(100)
    count = len(mesh.seen)
    mesh.tick(500)
    assert len(mesh.seen) == count
    mesh.lose = lambda src, out: src == ident("alice")
    mesh.say("alice", "bob")
    times = []
    for _ in range(45):
        mesh.tick(1)
        times += [mesh.now] * sum(src == ident("alice") for src, _ in mesh.seen[count + 1:])
        count = max(count, len(mesh.seen) - 1)
        if not mesh["alice"].has(ident("bob")):
            break
    assert [b - a for a, b in zip(times, times[1:])] == [10, 10]
    assert mesh.now == times[-1] + 10


def test_one_answer_is_enough(mesh):
    lost = iter([True, True, True, False] * 50)            # data, two echoes; then one
    mesh.lose = lambda src, out: src == ident("alice") and next(lost)
    mesh.say("alice", "bob")
    mesh.tick(200)
    assert mesh["alice"].has(ident("bob"))
    assert sessions(mesh["alice"])[0].due is None


def test_echoes_wait_for_a_slow_path(mesh):
    one = sessions(mesh["alice"])[0]
    one.rtt = 0.0
    [out] = mesh["alice"].probe(ident("bob"), mesh.now)
    mesh.now += 20
    mesh.send(ident("alice"), [out])
    mesh.run()
    assert one.rtt == 20 and mesh["alice"]._spacing(one) == 40


def test_the_one_received_on_is_the_one_sent_on():
    m = Mesh("alice", "bob")
    m.connect("alice", "bob"), m.connect("alice", "bob")
    first, second = m["alice"]._sessions[ident("bob")]
    theirs = {one.sid: one for one in sessions(m["bob"])}
    for ours in (first, second, first):
        m.send(ident("bob"), [m["bob"]._send(theirs[ours.their_sid], 0, b"x", m.now)])
        m.run()
        nonce, _, _ = m["alice"].encrypt(ident("bob"), 0, b"", m.now)
        assert nonce[:4] == ours.their_sid


def test_four_at_most_and_the_quietest_goes():
    m = Mesh("alice", "bob")
    for _ in range(4):
        m.now += 1
        m.connect("alice", "bob")
    old = m["alice"]._sessions[ident("bob")][0]
    theirs = m["bob"]._by_sid[old.their_sid]
    m.now += 1
    m.send(ident("bob"), [m["bob"]._send(theirs, 0, b"x", m.now)])
    m.run()
    m.connect("alice", "bob")
    mine = sessions(m["alice"])
    assert len(mine) == 4 and old in mine and m["alice"]._count == 4
    assert len(m["alice"]._by_sid) == 4


def test_the_whole_table_evicts_by_last_reception(monkeypatch):
    monkeypatch.setattr(s, "V2_SESSIONS", 2)
    m = Mesh("alice", "bob", "carol", "dave")
    m.connect("alice", "bob")
    m.now += 1
    m.connect("alice", "carol")
    m.now += 1
    m.say("bob", "alice")
    m.connect("alice", "dave")
    assert set(m["alice"].peers()) == {ident("bob"), ident("dave")}


# -- renewal -----------------------------------------------------------------

def test_renewal_after_a_day_loses_nothing(mesh):
    [old] = sessions(mesh["alice"])
    mesh.now += 86400 - 2
    mesh.tick(1)
    assert sessions(mesh["alice"]) == [old]
    exchanges = sum(step(o) == 3 for _, o in mesh.seen)
    mesh.tick(3)
    assert len(sessions(mesh["alice"])) == len(sessions(mesh["bob"])) == 2
    for _ in range(4):                                     # sent on the new, both ways
        for a, b in (("alice", "bob"), ("bob", "alice")):
            assert mesh.say(a, b) == [(0, b"hello")]
            assert mesh.seen[-1][1].nonce[:4] != old.their_sid
    late = mesh["bob"]._send(mesh["bob"]._by_sid[old.their_sid], 0, b"late", mesh.now)
    mesh.send(ident("bob"), [late])
    assert mesh.run() == [(0, b"late")]
    mesh.tick(301)
    assert len(sessions(mesh["alice"])) == len(sessions(mesh["bob"])) == 1
    assert old not in sessions(mesh["alice"])
    assert sum(step(o) == 3 for _, o in mesh.seen) == exchanges + 1     # one exchange


def test_a_renewal_is_not_asked_twice_while_unconfirmed(mesh):
    mesh.now += 86400
    mesh.lose = lambda src, out: src == ident("bob") and out.kind == s.DATA
    mesh.tick(8)                                           # the client has heard nothing
    assert len(sessions(mesh["alice"])) == 2
    assert len({o.payload[len(s.ENVELOPE) + 4:][:4] for _, o in mesh.seen
                if step(o) == 1}) == 2                     # the first, and one renewal


@pytest.mark.parametrize("name,limit", [("V2_REKEY_FRAMES", 5), ("V2_REKEY_BYTES", 90)])
def test_renewal_after_so_much(mesh, monkeypatch, name, limit):
    monkeypatch.setattr(s, name, limit)
    for _ in range(4):
        mesh.say("alice", "bob", b"x" * 20)
    [old] = sessions(mesh["alice"])
    mesh.tick(2)
    assert any(one is not old for one in sessions(mesh["alice"]))


def test_a_renewal_nobody_answers_is_not_asked_for_ever(mesh):
    mesh.now += 86400
    mesh.lose = lambda src, out: True
    mesh.tick(70)
    assert not mesh["alice"]._sessions and not mesh["alice"]._dials
    count = len(mesh.seen)
    mesh.tick(200)
    assert all(src != ident("alice") for src, _ in mesh.seen[count:])


def test_judged_again(mesh):
    mesh.connect("bob", "alice")
    assert mesh["alice"].rejudge(mesh.now) == []
    mesh["alice"]._judge = lambda pub, cred, now: SimpleNamespace(ok=False, expires_at=None)
    assert mesh["alice"].rejudge(mesh.now) == [ident("bob")]
    assert not mesh["alice"]._by_sid and mesh["alice"]._count == 0


# -- floods ------------------------------------------------------------------

def asked(t, src, link, now, n=0):
    """An INIT from any NodeID that has its cookie, as whoever is on the path can."""
    sid, rnd = b"%04d" % (n + 1), bytes(32)
    init = (b"\x01\x02\x02\x00" + t._cookie(src, sid, rnd, int(now / 30)) + rnd + t._own_id
            + _ek())
    return t.on_handshake(src, s.wrap(bytes(4), sid, init), link, now)


@functools.lru_cache(maxsize=1)
def _ek():
    return x.kem.generate_kem_keypair()[0]


def test_a_source_has_four_places_and_eight_a_minute():
    t = table("bob")
    asked(t, b"a" * 20, "l", 60, 1)
    for n in range(10, 18):
        asked(t, b"m" * 20, "l", 60 + n / 100, n)
    assert sorted(sid for src, sid in t._answers if src == b"m" * 20) == [
        b"%04d" % (n + 1) for n in range(14, 18)]          # its own oldest went
    assert (b"a" * 20, b"0002") in t._answers
    with pytest.raises(Dropped, match="too many"):
        asked(t, b"m" * 20, "l", 61, 20)
    asked(t, b"m" * 20, "l", 121, 20)                      # a minute later


def test_a_link_has_sixty_four_a_minute():
    t = table("bob")
    for n in range(64):
        asked(t, b"%020d" % n, "bad", 60, n)
    for _ in range(9):                                     # refused ones cost no quota
        with pytest.raises(Dropped, match="too many"):
            asked(t, b"v" * 20, "bad", 60)
    assert step(asked(t, b"v" * 20, "good", 60).out[0]) == 2


def test_a_flood_pays_for_itself(monkeypatch):
    monkeypatch.setattr(s, "V2_SESSION_EXCHANGES", 20)
    t = table("bob")
    t.connect(ident("alice"), 60)
    asked(t, b"q" * 20, "quiet", 60)
    for n in range(60):
        asked(t, b"%020d" % n, "bad", 61, n)
    assert len(t._answers) == 19 and len(t._by_sid) == 20
    assert (b"q" * 20, b"0001") in t._answers and t.connecting(ident("alice"))
    asked(t, b"r" * 20, "quiet", 62)                       # and there is still a place
    assert sum(a.link == "quiet" for a in t._answers.values()) == 2
    # When every place is one of ours, nobody is put out and nobody gets in.
    t = table("bob")
    for n in range(20):
        assert t.connect(b"%020d" % n, 60)
    assert t.connect(b"z" * 20, 60) == []
    with pytest.raises(Dropped, match="no place"):
        asked(t, b"q" * 20, "quiet", 60)
    assert len(t._dials) == 20


def test_repairs_are_counted():
    known = [b"k%019d" % n for n in range(40)]
    t = table("bob", known=known)
    assert t.repair(known[0], "l0", 0) and not t.repair(known[0], "l0", 1)
    t.forget(known[0])
    assert not t.repair(known[0], "l0", 29) and t.repair(known[0], "l0", 30)
    # A stranger has half of each limit, and cannot take the other half.
    t = table("bob", known=known)
    strangers = [b"s%019d" % n for n in range(400)]
    done = [who for n, who in enumerate(strangers) if t.repair(who, f"l{n % 40}", 0)]
    assert len(done) == 16
    t = table("bob", known=known)
    assert sum(bool(t.repair(who, "one", 0)) for who in strangers) == 4
    assert sum(bool(t.repair(who, "one", 0)) for who in known) == 4
    assert sum(bool(t.repair(who, f"l{n}", 0)) for n, who in enumerate(known)) == 24
    assert not t.repair(strangers[-1], "new", 59) and t.repair(strangers[-1], "new", 60)
    # Nobody at all for who is not a member.
    t = table("bob")
    t._is_member = lambda peer: False
    assert t.repair(ident("alice"), "l", 0) == [] and not t._repair_source._at


def test_known_is_bounded_and_forgets_the_oldest(monkeypatch, mesh):
    monkeypatch.setattr(s, "V2_REPAIR_KNOWN", 3)
    t = table("bob", known=[b"%020d" % n for n in range(5)])
    assert t.known() == [b"%020d" % n for n in range(2, 5)]
    m = Mesh("alice", "bob")
    m.t[ident("bob")] = t
    m.connect("alice", "bob")
    assert t.known() == [b"%020d" % n for n in (3, 4)] + [ident("alice")]


def test_rates_leave_nothing_behind():
    t = table("bob", known=[b"k" * 20])
    asked(t, b"m" * 20, "l", 60)
    t.repair(b"k" * 20, "l", 60), t.repair(b"n" * 20, "l", 60)
    t.tick(200)
    rates = (t._init_source, t._init_link, t._repair_source, *t._repairs, *t._repairs_new)
    assert not any(rate._at for rate in rates)
    assert not t._by_sid and not t._dials and not t._answers


def test_data_ahead_of_fin_is_not_a_lost_session():
    a, b = table("alice"), table("bob")
    [init] = a.connect(ident("bob"), 0)
    [resp] = b.on_handshake(ident("alice"), init.payload, "l", 0, direct=True).out
    fin, echo = a.on_handshake(ident("bob"), resp.payload, "l", 0).out
    with pytest.raises(Dropped) as refusal:
        b.on_data(ident("alice"), echo.nonce, echo.tag, echo.payload, 0)
    assert not isinstance(refusal.value, s.UnknownSession)
    at = len(s.ENVELOPE)
    with pytest.raises(Dropped, match="sid"):
        b.on_handshake(ident("alice"), fin.payload[:at + 4] + b"zzzz" + fin.payload[at + 8:],
                       "l", 0)
    assert b.on_handshake(ident("alice"), fin.payload, "l", 0).opened
    assert b.on_data(ident("alice"), echo.nonce, echo.tag, echo.payload, 0).out
    assert u64(0) in sessions(a)[0].echoes
