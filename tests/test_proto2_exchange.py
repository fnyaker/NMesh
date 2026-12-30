"""The key exchange of protocol v2: the vectors, then somebody hostile."""
import functools
import json
import pathlib

import pytest

from src.crypto import CryptoIdentity
from src.proto2 import cpace, exchange as x, wire
from src.proto2.wire import CT, PUB, SIG, Refused, lp, node_id, seal, u8, u16, unseal

VECTORS = json.loads((pathlib.Path(__file__).parent / "vectors/v2/vectors.json").read_text())
DIRECT, OFFICE, JOINING = u8(1) + lp(b"a") + lp(b"m"), u8(3) + lp(b"a"), b"\xff"
PARAMS = x.encode_params({"core"})


@functools.lru_cache(maxsize=None)
def identity(name):
    return CryptoIdentity()


def ident(name):
    return node_id(identity(name).dsa_public_key)


class Forger:
    """Shows one key and signs as it likes."""

    def __init__(self, pub, sign):
        self.dsa_public_key, self.sign_as = pub, sign


class Kem:
    """Gives what the vector drew."""

    def __init__(self, ek=None, dk=None, ct=None, ss=None):
        self.pair, self.answer = (ek, dk), (ct, ss)
        self.kem_decapsulate = x.kem.kem_decapsulate

    def generate_kem_keypair(self):
        return self.pair

    def kem_encapsulate(self, ek):
        return self.answer


def vector(name):
    v = {k: bytes.fromhex(e) for k, e in VECTORS[name].items()
         if isinstance(e, str) and k not in ("client", "server")}
    v["pake"] = {k: bytes.fromhex(e) for k, e in VECTORS[name].get("cpace", {}).items()}
    who = VECTORS["documents"]
    v["client_pub"], v["server_pub"] = (bytes.fromhex(who[VECTORS[name][end] + "_pub"])
                                        for end in ("client", "server"))
    v["context"] = 2 if "client_sid" in v else 1
    v["server_sid"] = v.get("server_sid", b"")
    # What each box holds, to give back the signature that was drawn.
    clear = 33 + CT + (32 if v["pake"] else 0)
    v["body_s"] = x._parse_body(unseal(v["k_s"], bytes(12), v["th2"], v["RESP"][clear:]))
    v["body_c"] = x._parse_body(unseal(v["k_c"], bytes(12), v["th3"], v["FIN"][1:]))
    return v


NAMES = ["link", "session", "join_short", "join_long"]


@pytest.mark.parametrize("name", NAMES)
def test_client_reproduces_the_vector(name, monkeypatch):
    v = vector(name)
    init = x.parse_init(v["INIT"])
    monkeypatch.setattr(x, "random", lambda n: init.client_random)
    monkeypatch.setattr(wire, "random", lambda n: v["pake"]["ya"])
    monkeypatch.setattr(x, "kem", Kem(ek=init.ek, dk=v["kem_dk"]))
    me = Forger(v["client_pub"], lambda who, digest: v["body_c"][3])
    client = x.Client(me, v["context"], v["C"], expected=init.expected,
                      join=(init.ref, v["pake"]["k_inv"]) if v["pake"] else None)
    assert client.init == v["INIT"]
    peer = client.on_resp(v["RESP"], v["server_sid"])
    assert (peer.pub, peer.credential) == (v["server_pub"], v["body_s"][1])
    assert peer.params.features == {"core"}
    assert client.finish(v["body_c"][1], v["body_c"][2]) == v["FIN"]
    assert client.root_key == v["RK0"]


@pytest.mark.parametrize("name", NAMES)
def test_server_reproduces_the_vector(name, monkeypatch):
    v = vector(name)
    monkeypatch.setattr(x, "random", lambda n: v["RESP"][1:33])
    monkeypatch.setattr(wire, "random", lambda n: v["pake"]["yb"])
    monkeypatch.setattr(x, "kem", Kem(ct=v["RESP"][33:33 + CT], ss=v["ss_kem"]))
    me = Forger(v["server_pub"], lambda who, digest: v["body_s"][3])
    server = x.Server(me, v["context"], v["C"])
    server.on_init(v["INIT"], node_id(v["server_pub"]))
    assert server.respond(v["body_s"][1], v["body_s"][2], v["pake"].get("k_inv"),
                          server_sid=v["server_sid"]) == v["RESP"]
    peer = server.on_fin(v["FIN"], node_id(v["client_pub"]))
    assert (peer.pub, peer.credential) == (v["client_pub"], v["body_c"][1])
    if v["pake"]:
        assert peer.params.joiner_mac is not None
    assert server.root_key == v["RK0"]


def test_challenge():
    c = x.make_challenge()
    assert x.speaks_v2(c) and c != x.make_challenge()
    assert x.speaks_v2(bytes.fromhex(VECTORS["link"]["C"]))
    assert x.speaks_v2(c[:30] + b"\x00\x03")              # and a later version
    for other in (c[:30] + b"\x00\x02", c[:31], c + b"\0", bytes(32),
                  c[:24] + b"NMESH1" + c[30:]):
        assert not x.speaks_v2(other)


# -- between two of ours -----------------------------------------------------

def start(client="alice", server="bob", *, c=None, expected="bob", join=None,
          k_inv=None, context=1, sid=b"", **more):
    c = c or x.make_challenge()
    a = x.Client(identity(client), context, c,
                 expected=ident(expected) if expected else None, join=join, **more)
    b = x.Server(identity(server), context, c)
    b.on_init(a.init, ident(server))
    return a, b, b.respond(DIRECT, PARAMS, k_inv, server_sid=sid)


def end(a, b, resp, credential=DIRECT, sid=b"", expected=None):
    a.on_resp(resp, sid)
    peer = b.on_fin(a.finish(credential, PARAMS), expected)
    assert a.root_key == b.root_key and len(a.root_key) == 32
    return peer


def test_both_ends_agree_and_know_each_other():
    a, b, resp = start()
    seen = a.on_resp(resp)
    assert seen.pub == identity("bob").dsa_public_key and seen.credential == DIRECT
    assert a.root_key is None
    params = x.encode_params({"core", "e2e"}, address="tcp://192.0.2.7:9000")
    seen = b.on_fin(a.finish(OFFICE, params))
    assert seen.pub == identity("alice").dsa_public_key and seen.credential == OFFICE
    assert seen.params == ({"core", "e2e"}, "tcp://192.0.2.7:9000", None, "", b"")
    assert a.root_key == b.root_key


def test_anybody_will_do_when_nobody_is_named():
    end(*start(expected=None))


def test_the_node_wanted_is_the_one_that_answers():
    a = x.Client(identity("alice"), 1, c := x.make_challenge(), expected=ident("bob"))
    with pytest.raises(x.Denied) as refusal:
        x.Server(identity("carol"), 1, c).on_init(a.init, ident("carol"))
    assert refusal.value.code == x.R_NOT_EXPECTED
    # And one that does not say so is found out.
    carol = x.Server(identity("carol"), 1, c)
    carol.on_init(a.init, ident("bob"))
    with pytest.raises(x.Denied) as refusal:
        a.on_resp(carol.respond(DIRECT, PARAMS))
    assert refusal.value.code == x.R_NOT_EXPECTED


def test_the_echo_is_the_challenge():
    a = x.Client(identity("alice"), 1, x.make_challenge())
    b = x.Server(identity("bob"), 1, c := x.make_challenge())
    with pytest.raises(x.Dropped):
        b.on_init(a.init, ident("bob"))                   # also: INIT replayed later
    good = x.Client(identity("alice"), 1, c)
    b.on_init(good.init, ident("bob"))                    # it went on waiting
    end(good, b, b.respond(DIRECT, PARAMS))


def test_nobody_talks_to_itself():
    a, b, resp = start("bob", "bob")
    with pytest.raises(x.Denied, match="own identity"):
        a.on_resp(resp)
    c = x.make_challenge()
    a = x.Client(identity("bob"), 1, c)
    b = x.Server(identity("carol"), 1, c)
    b.on_init(a.init, ident("carol"))
    a.on_resp(b.respond(DIRECT, PARAMS))
    b._identity = identity("bob")
    with pytest.raises(x.Denied, match="own identity"):
        b.on_fin(a.finish(DIRECT, PARAMS))


def test_a_stolen_name_needs_its_signature():
    """Identity misbinding: Mallory shows Bob's key and everything she can sign."""
    bob, mallory = identity("bob"), identity("mallory")
    earlier = bob.sign_as(b"nmesh2 server", bytes(32))
    for sign in (mallory.sign_as,                               # her own
                 lambda who, digest: earlier,                   # another exchange's
                 lambda who, digest: bob.sign(digest),          # v1's empty context
                 lambda who, digest: bob.sign_as(b"nmesh2 client", digest),
                 lambda who, digest: bob.sign_as(b"nmesh2 e2e server", digest)):
        a = x.Client(identity("alice"), 1, c := x.make_challenge(), expected=ident("bob"))
        m = x.Server(Forger(bob.dsa_public_key, sign), 1, c)
        m.on_init(a.init, ident("bob"))
        with pytest.raises(x.Denied, match="signature"):
            a.on_resp(m.respond(DIRECT, PARAMS))
        assert a.root_key is None


def test_a_stolen_name_does_not_pass_a_server_either():
    alice = identity("alice")
    a, b, resp = start()
    a.on_resp(resp)
    a._identity = Forger(alice.dsa_public_key, identity("mallory").sign_as)
    with pytest.raises(x.Denied, match="signature"):
        b.on_fin(a.finish(DIRECT, PARAMS))
    assert b.root_key is None


def test_what_belongs_to_another_exchange_is_worth_nothing():
    a, b, resp = start()
    a2, b2, resp2 = start()
    with pytest.raises(x.Dropped):
        a.on_resp(resp2)
    a.on_resp(resp)
    a2.on_resp(resp2)
    fin, fin2 = a.finish(DIRECT, PARAMS), a2.finish(DIRECT, PARAMS)
    with pytest.raises(x.Dropped):
        b.on_fin(fin2)
    b.on_fin(fin)                                          # both refusals cost nothing
    for again in (lambda: b.on_fin(fin), lambda: a.on_resp(resp),
                  lambda: b.on_init(a.init, ident("bob"))):
        with pytest.raises(x.Dropped):
            again()


def test_steps_out_of_order():
    c = x.make_challenge()
    a, b = x.Client(identity("alice"), 1, c), x.Server(identity("bob"), 1, c)
    with pytest.raises(x.Dropped):
        b.on_fin(b"\x03" + bytes(64))
    with pytest.raises(ValueError):
        b.respond(DIRECT, PARAMS)
    with pytest.raises(ValueError):
        a.finish(DIRECT, PARAMS)
    with pytest.raises(Refused):
        a.on_resp(a.init)
    b.on_init(a.init, ident("bob"))
    resp = b.respond(DIRECT, PARAMS)
    with pytest.raises(ValueError):
        b.respond(DIRECT, PARAMS)                          # one zero nonce, once
    with pytest.raises(Refused):
        b.on_fin(resp)
    end(a, b, resp)


INIT_FIELDS = {"step": 0, "version": 1, "context": 2, "mode": 3, "echo": 4,
               "client_random": 36, "expected": 68, "ek": 88 + 700}


@pytest.mark.parametrize("field", INIT_FIELDS)
def test_init_altered(field):
    """Refused at once, or the two ends never agree."""
    a = x.Client(identity("alice"), 1, c := x.make_challenge(), expected=ident("bob"))
    b = x.Server(identity("bob"), 1, c)
    bad = bytearray(a.init)
    bad[INIT_FIELDS[field]] ^= 1
    if field in ("client_random", "ek"):
        try:
            b.on_init(bytes(bad), ident("bob"))
        except Refused:
            return                                        # no longer below the modulus
        with pytest.raises(x.Dropped):
            a.on_resp(b.respond(DIRECT, PARAMS))
    else:
        with pytest.raises(Refused):
            b.on_init(bytes(bad), ident("bob"))
        end(*(a, b, b.on_init(a.init, ident("bob")) and b.respond(DIRECT, PARAMS)))


@pytest.mark.parametrize("at", [0, 1, 33, 33 + CT - 1, 33 + CT, 33 + CT + PUB + 2, -20, -1])
def test_resp_and_fin_altered(at):
    a, b, resp = start()

    def broken(message, i):
        bad = bytearray(message)
        bad[i] ^= 1
        return bytes(bad)
    with pytest.raises(Refused) as refusal:
        a.on_resp(broken(resp, at))
    assert not isinstance(refusal.value, x.Denied)
    for bad in (resp[:-1], resp + b"\0", resp[:40], b""):
        with pytest.raises(Refused):
            a.on_resp(bad)
    a.on_resp(resp)
    fin = a.finish(DIRECT, PARAMS)
    for bad in (broken(fin, at), fin[:-1], fin + b"\0", b"", b"\x03"):
        with pytest.raises(Refused) as refusal:
            b.on_fin(bad)
        assert not isinstance(refusal.value, x.Denied)
    b.on_fin(fin)
    assert a.root_key == b.root_key


def test_a_bad_encapsulation_key_is_refused_before_any_kem():
    a = x.Client(identity("alice"), 1, c := x.make_challenge())
    bad = a.init[:88] + b"\xff" * 1184
    with pytest.raises(Refused, match="ML-KEM"):
        x.Server(identity("bob"), 1, c).on_init(bad, ident("bob"))


# -- contexts ----------------------------------------------------------------

def test_a_link_and_a_session_do_not_mix():
    c = x.make_challenge()
    session = x.Client(identity("alice"), 2, c, expected=ident("bob"), echo=c)
    with pytest.raises(x.Dropped):
        x.Server(identity("bob"), 1, c).on_init(session.init, ident("bob"))
    link = x.Client(identity("alice"), 1, c, expected=ident("bob"))
    with pytest.raises(x.Dropped):
        x.Server(identity("bob"), 2, c).on_init(link.init, ident("bob"))
    # Relabelled on the way: accepted as a session, and useless to the client.
    relabelled = link.init[:2] + b"\x02" + link.init[3:]
    b = x.Server(identity("bob"), 2, c)
    b.on_init(relabelled, ident("bob"))
    with pytest.raises(x.Dropped):
        link.on_resp(b.respond(DIRECT, PARAMS, server_sid=b"abcd"))


def test_a_session_names_both_ends():
    a, b, resp = start(context=2, sid=b"abcd")
    with pytest.raises(x.Dropped):
        a.on_resp(resp, b"abce")                           # the server's sid is signed
    end(a, b, resp, sid=b"abcd", expected=ident("alice"))
    a, b, resp = start(context=2, sid=b"abcd")
    a.on_resp(resp, b"abcd")
    with pytest.raises(x.Denied):
        b.on_fin(a.finish(DIRECT, PARAMS), ident("carol"))  # not the packet's source
    with pytest.raises(x.Dropped):                          # and nobody in INIT
        x.Server(identity("bob"), 2, bytes(44)).on_init(
            a.init[:68] + bytes(20) + a.init[88:], ident("bob"))
    with pytest.raises(ValueError):
        x.Client(identity("alice"), 2, bytes(44), expected=ident("bob"),
                 join=(b"\0", bytes(32)))
    with pytest.raises(ValueError):
        start(context=2, sid=b"")


def test_a_cookie_changes_the_transcript_and_either_answer_is_good():
    for answered in (0, 1):
        c = bytes(44)
        a = x.Client(identity("alice"), 2, c, expected=ident("bob"))
        inits = [a.init, a.retry(b"k" * 32)]
        assert inits[0][36:] == inits[1][36:] and a.init == inits[1]
        b = x.Server(identity("bob"), 2, c)
        b.on_init(inits[answered], ident("bob"))
        resp = b.respond(DIRECT, PARAMS, server_sid=b"abcd")
        end(a, b, resp, sid=b"abcd")
    a = x.Client(identity("alice"), 2, c, expected=ident("bob"))
    for n in range(a.MAX_INITS - 1):
        a.retry(bytes([n + 1]) * 32)
    with pytest.raises(x.Dropped):
        a.retry(b"z" * 32)


# -- joining -----------------------------------------------------------------

K = b"k" * 32


def test_a_join():
    a, b, resp = start(expected=None, join=(b"\x03", K), k_inv=K)
    assert b._info.ref == b"\x03"
    assert end(a, b, resp, JOINING).credential == JOINING


def test_a_wrong_code_opens_nothing():
    a, b, resp = start(expected=None, join=(b"\x03", K), k_inv=b"K" * 32)
    with pytest.raises(x.Dropped):
        a.on_resp(resp)
    with pytest.raises(ValueError):
        start(expected=None, join=(b"\x03", K))            # the host forgets K_inv
    with pytest.raises(ValueError):
        start(k_inv=K)


def test_a_machine_in_the_middle_of_a_join():
    """She has everything but the code. The theft of v1 was to relay the proof."""
    joiner = x.Client(identity("joiner"), 1, c := x.make_challenge(), join=(b"\x03", K))
    # She answers in the host's place: she would need the code.
    fake = x.Server(identity("mallory"), 1, c)
    fake.on_init(joiner.init, ident("mallory"))
    with pytest.raises(x.Dropped):
        joiner.on_resp(fake.respond(OFFICE, PARAMS, b"?" * 32))
    # She passes INIT on with a KEM key of her own, to read what follows.
    ek, dk = x.kem.generate_kem_keypair()
    host = x.Server(identity("host"), 1, c)
    host.on_init(joiner.init[:88] + ek + joiner.init[88 + 1184:], ident("host"))
    resp = host.respond(OFFICE, PARAMS, K)
    with pytest.raises(x.Dropped):
        joiner.on_resp(resp)
    hers = x.Client(identity("mallory"), 1, c, join=(b"\x03", b"?" * 32))
    hers._inits, hers._dk = [host._init], dk
    with pytest.raises(x.Dropped):
        hers.on_resp(resp)
    # She changes only the CPace share.
    host = x.Server(identity("host"), 1, c)
    _, y = cpace.start(b"?" * 32, bytes(16))
    host.on_init(joiner.init[:-32] + y, ident("host"))
    with pytest.raises(x.Dropped):
        joiner.on_resp(host.respond(OFFICE, PARAMS, K))
    # Two connections of her own: the joiner's proof is bound to hers.
    host = x.Server(identity("host"), 1, x.make_challenge())
    with pytest.raises(x.Dropped):
        host.on_init(joiner.init, ident("host"))


def test_a_share_that_gives_zero_ends_it():
    joiner = x.Client(identity("joiner"), 1, c := x.make_challenge(), join=(b"\x03", K))
    host = x.Server(identity("host"), 1, c)
    host.on_init(joiner.init[:-32] + bytes(32), ident("host"))
    with pytest.raises(x.Denied):
        host.respond(OFFICE, PARAMS, K)
    with pytest.raises(x.Denied):
        joiner.on_resp(b"\x02" + bytes(32 + CT) + bytes(32) + bytes(64))


def test_kind_255_is_for_joiners():
    a, b, resp = start(expected=None, join=(b"\x03", K), k_inv=K)
    a.on_resp(resp)
    with pytest.raises(x.Denied):
        b.on_fin(a.finish(DIRECT, PARAMS))
    a, b, resp = start()
    a.on_resp(resp)
    with pytest.raises(x.Denied):
        b.on_fin(a.finish(JOINING, PARAMS))
    a = x.Client(identity("alice"), 1, c := x.make_challenge())
    b = x.Server(identity("bob"), 1, c)
    b.on_init(a.init, ident("bob"))
    with pytest.raises(x.Denied):
        a.on_resp(b.respond(JOINING, PARAMS))


# -- the small messages ------------------------------------------------------

def test_params():
    raw = x.encode_params({"core"}, "udp://[2001:db8::1]:9001", b"m" * 32)
    assert x.parse_params(raw) \
        == ({"core"}, "udp://[2001:db8::1]:9001", b"m" * 32, "", b"")
    for release in (b"", b"r" * x.RELEASE_LEN):
        said = x.parse_params(x.encode_params({"core"}, version=("1.2.3-rc1", release)))
        assert (said.version, said.release) == ("1.2.3-rc1", release)
    # Of a release's 32 bytes, as many as fit the announcement.
    said = x.parse_params(x.encode_params((), version=("1.2.3", bytes(range(32)))))
    assert said.release == bytes(range(16))
    for bad in (("", b""), ("1 2", b""), ("1" * 65, b""), ("1.2.3", b"short")):
        with pytest.raises(ValueError):
            x.encode_params((), version=bad)

    def one(kind, value):
        return u8(kind) + u16(len(value)) + value
    assert x.parse_params(PARAMS + one(9, b"later")) == ({"core"}, None, None, "", b"")
    for bad in (b"", one(3, b"tcp://192.0.2.1:1"),              # features are mandatory
                PARAMS + PARAMS, PARAMS + one(9, b"") * 2, PARAMS + one(4, b"m" * 31),
                PARAMS + one(3, b"\xff"), one(1, b""), one(1, b"\x02\0\0"),
                PARAMS + one(5, b""), PARAMS + one(5, b"\0"), PARAMS + one(5, b"\x011.2.3"),
                PARAMS + one(5, b"\0<b>"), PARAMS + one(5, b"\x101.2.3"),
                PARAMS + b"\x03", PARAMS + b"\x03\x00\x05abc"):
        with pytest.raises(Refused):
            x.parse_params(bad)


def test_bad_params_in_a_box_end_the_exchange():
    a = x.Client(identity("alice"), 1, c := x.make_challenge())
    b = x.Server(identity("bob"), 1, c)
    b.on_init(a.init, ident("bob"))
    with pytest.raises(x.Denied):
        a.on_resp(b.respond(DIRECT, PARAMS * 2))


def test_a_box_with_more_than_a_body():
    a, b, resp = start()
    prk_k_c = b._wait
    a.on_resp(resp)
    body = unseal(prk_k_c[1], bytes(12), prk_k_c[2], a.finish(DIRECT, PARAMS)[1:])
    for bad in (body + b"\0", body[:-1], body[:PUB], b""):
        with pytest.raises(x.Denied):
            b.on_fin(b"\x03" + seal(prk_k_c[1], bytes(12), prk_k_c[2], bad))
    assert len(body) == PUB + 4 + len(DIRECT) + 4 + len(PARAMS) + SIG


def test_welcome_refuse_retry():
    said = x.parse_params(PARAMS)
    assert x.parse_welcome(x.encode_welcome(PARAMS, b"u"), False) == (said, b"u", None)
    assert x.parse_welcome(x.encode_welcome(PARAMS, b"", b"bundle"), True) \
        == (said, b"", b"bundle")
    for message, join in ((x.encode_welcome(PARAMS, b"u"), True),
                          (x.encode_welcome(PARAMS, b"", b"b"), False),
                          (x.encode_welcome(b"", b"u"), False),
                          (b"\x04", False), (b"\x05\0\0\0\0", False), (b"", False)):
        with pytest.raises(Refused):
            x.parse_welcome(message, join)
    assert [x.parse_refuse(x.encode_refuse(n)) for n in range(1, 9)] == list(range(1, 9))
    for bad in (b"\x05\0", b"\x05\x09", b"\x05", b"\x05\x01\0"):
        with pytest.raises(Refused):
            x.parse_refuse(bad)
    assert x.parse_retry(x.encode_retry(b"c" * 32)) == b"c" * 32
    for bad in (b"\x0a" + b"c" * 31, b"\x0a" + b"c" * 33, b"\x05" + b"c" * 32):
        with pytest.raises(Refused):
            x.parse_retry(bad)
    assert x.JOINED == b"\x08"


def test_init_structure():
    member = x.Client(identity("alice"), 1, x.make_challenge()).init
    join = x.Client(identity("alice"), 1, x.make_challenge(), join=(b"r" * 16, K)).init
    assert x.parse_init(join).ref == b"r" * 16
    size = 88 + 1184
    for bad in (member + b"\0", member[:-1], join[:-1], join + b"\0",
                join[:2] + b"\x02" + join[3:],              # a join in a session
                member[:3] + b"\x02" + member[4:], member[:2] + b"\x03" + member[3:],
                join[:size] + b"\x02rr" + join[-32:], join[:size] + b"\0" + join[-32:]):
        with pytest.raises(Refused):
            x.parse_init(bad)
