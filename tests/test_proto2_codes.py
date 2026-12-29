"""The two texts of an invitation (§8.2, §8.3 of the v2 document)."""
import base64
import importlib.util
import ipaddress
import itertools
import json
import pathlib
import random
import time

import pytest

from src import join_ticket
from src.proto2 import codes, wire
from src.proto2.codes import BadCode, Host, LongInvite, ShortCode, Why

_HERE = pathlib.Path(__file__).parent / "vectors/v2"
VECTORS = json.loads((_HERE / "vectors.json").read_text())
SHORT, LONG = VECTORS["short"], VECTORS["long"]
_spec = importlib.util.spec_from_file_location("v2_reference", _HERE / "reference.py")
reference = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reference)

NET, SECRET = bytes(range(32)), bytes(range(32, 64))
HOST = Host(b"\x01" * 20, ("tcp://192.0.2.1:9000",))


def _hex(text):
    return bytes.fromhex(text)


def _why(text):
    found = codes.classify(text)
    assert isinstance(found, BadCode), found
    return found.why


# -- the short code ----------------------------------------------------------

def test_the_vectors_of_the_short_code():
    code = codes.read_short(SHORT["code"])
    assert (code.slot, code.ip, code.port, code.secret, code.corrected, code.text) == (
        SHORT["slot"], SHORT["ip"], SHORT["port"], SHORT["secret"], (), SHORT["code"])
    assert codes.make_short(code.slot, code.ip, code.port, code.secret) == SHORT["code"]
    fixed = codes.read_short(SHORT["two_errors"])
    assert fixed.corrected == (4, 15) and fixed.text == SHORT["code"]
    assert codes.make_short(0, "203.0.113.7", 41234, 5) == SHORT["other_port"]
    other = codes.read_short(SHORT["other_port"])
    assert (other.slot, other.port, other.secret) == (0, 41234, 5)
    with pytest.raises(BadCode):
        codes.read_short(SHORT["three_errors"])
    assert codes.short_keys(code.secret, code.ip, code.port) == (
        _hex(SHORT["K_inv"]), _hex(SHORT["K_admit"]))


@pytest.mark.parametrize("text, why", list(zip(SHORT["refused"], [
    Why.NEWER, Why.ADDRESS, Why.ADDRESS, Why.ADDRESS, Why.LENGTH, Why.CHARACTER])))
def test_the_refusals_of_the_vectors(text, why):
    assert _why(text) == why


def _sample(rng):
    port = rng.choice([9000, rng.randrange(1, 65536)])
    return (rng.randrange(7), f"198.51.100.{rng.randrange(256)}", port,
            rng.getrandbits(50))


def test_a_code_says_what_was_put_in_it():
    rng = random.Random(1)
    for _ in range(300):
        slot, ip, port, secret = _sample(rng)
        text = codes.make_short(slot, ip, port, secret)
        assert text == reference.short_code(slot, ip, port, secret)
        assert len(text.replace(" ", "")) == (21 if port == 9000 else 25)
        code = codes.read_short(text)
        assert (code.slot, code.ip, code.port, code.secret) == (slot, ip, port, secret)


@pytest.mark.parametrize("port", [9000, 41234])
def test_every_one_or_two_wrong_symbols_are_corrected(port):
    rng = random.Random(port)
    text = codes.make_short(5, "192.0.2.77", port, rng.getrandbits(50))
    good = [codes._VALUE[c] for c in text.replace(" ", "")]
    places = range(len(good))
    for at in places:
        for error in range(1, 32):
            word = list(good)
            word[at] ^= error
            assert codes._correct(word) == (at,) and word == good
    for a, b in itertools.combinations(places, 2):
        for ea in range(1, 32):
            for eb in rng.sample(range(1, 32), 6):
                word = list(good)
                word[a] ^= ea
                word[b] ^= eb
                assert codes._correct(word) == (a, b) and word == good
    # And through the front door, where a correction must be announced.
    typed = text[:-1] + ("0" if text[-1] != "0" else "1")
    assert codes.read_short(typed).corrected == (len(good) - 1,)
    assert codes.read_short(typed).text == text


def test_more_wrong_symbols_agree_with_the_exhaustive_search():
    rng, refused = random.Random(3), 0
    for n in range(3000):
        size = rng.choice((21, 25))
        word = [rng.randrange(32) for _ in range(size)]
        if n % 2:                 # three errors on a real one
            word = word[:-4] + codes._remainder(word[:-4])
            for at in rng.sample(range(size), 3):
                word[at] ^= rng.randrange(1, 32)
        try:
            fixed, places = reference.correct(word)
        except reference.Refused:
            refused += 1
            with pytest.raises(BadCode):
                codes._correct(word)
        else:
            assert codes._correct(word) == tuple(places) and word == fixed
            assert places         # three errors are never taken for none
    assert 0 < refused < 3000


def test_an_error_before_the_first_symbol_is_not_corrected():
    """A shortened code: the syndromes can name a place that is not in it."""
    for size in (21, 25):
        for before in range(1, 32 - size):
            longer = [0] * (before + size - 4)
            longer[0] = 9
            word = (longer + codes._remainder(longer))[before:]
            assert any(word)
            with pytest.raises(BadCode):
                codes._correct(word)


@pytest.mark.parametrize("change", [
    str.lower,
    lambda t: t.replace(" ", ""),
    lambda t: t.replace(" ", "-"),
    lambda t: t.replace(" ", " - "),
    lambda t: f"\n  {t[:12]}\r\n\t{t[12:]}\u00a0\n",
    lambda t: t.replace("0", "O").replace("1", "I"),
    lambda t: t.replace("0", "o").replace("1", "l"),
    lambda t: t.replace("1", "L"),
    lambda t: t.replace("1", "i"),
])
def test_what_a_hand_does_to_a_code(change):
    text = codes.make_short(1, "192.0.2.1", 9000, 0x0400200100801)
    assert "0" in text and "1" in text
    code = codes.classify(change(text))
    assert code == codes.read_short(text) and code.corrected == ()


@pytest.mark.parametrize("bad", ["U", "u", ">", ".", "é", "ı", "ſ", "\u200b", "\ud800", "٣"])
def test_a_character_no_code_contains_is_named(bad):
    found = codes.classify(SHORT["code"][:7] + bad + SHORT["code"][8:])
    assert found.why == Why.CHARACTER and found.character == bad


@pytest.mark.parametrize("size, count", [
    (1, -20), (18, -3), (20, -1), (22, 1), (23, 2), (24, -1), (26, 1), (40, 15)])
def test_the_wrong_length_is_counted(size, count):
    found = codes.classify("2" * size)
    assert found.why == Why.LENGTH and found.count == count


def _raw_code(value, count):
    symbols = [value >> 5 * i & 31 for i in reversed(range(count))]
    return "".join(codes.ALPHABET[s] for s in symbols + codes._remainder(symbols))


def test_the_long_form_is_read_strictly():
    ip = 0xC0000201
    good = (ip << 16 | 9001) << 54 | 5 << 4
    assert codes.read_short(_raw_code(good, 21)).secret == 5
    for value, why in ((good | 1, Why.DAMAGED), (good | 8, Why.DAMAGED),
                       ((ip << 16 | 9000) << 54, Why.DAMAGED),
                       (ip << 70, Why.ADDRESS)):
        assert _why(_raw_code(value, 21)) == why


@pytest.mark.parametrize("ip", ["0.0.0.0", "127.0.0.1", "127.9.9.9", "240.0.0.1",
                                "255.255.255.255", *map(str, (
                                    ipaddress.IPv4Address(0xE0000001),    # multicast
                                    ipaddress.IPv4Address(0xEFFFFFFF)))])
def test_an_address_nobody_dials(ip):
    with pytest.raises(BadCode) as refusal:
        codes.make_short(0, ip, 9000, 1)
    assert refusal.value.why == Why.ADDRESS
    assert _why(reference.short_code(0, ip, 9000, 1)) == Why.ADDRESS


@pytest.mark.parametrize("ip, private", [
    ("10.1.2.3", True), ("172.16.0.1", True), ("172.31.255.1", True),
    ("192.168.1.2", True), ("169.254.1.1", True), ("100.64.0.1", True),
    ("192.0.2.1", False), ("203.0.113.9", False)])
def test_a_private_address_is_announced(ip, private):
    assert codes.read_short(codes.make_short(0, ip, 9000, 1)).private is private


@pytest.mark.parametrize("args", [
    (7, "192.0.2.1", 9000, 1), (-1, "192.0.2.1", 9000, 1), (0, "192.0.2.1", 0, 1),
    (0, "192.0.2.1", 65536, 1), (0, "192.0.2.1", 9000, 1 << 50),
    (0, "192.0.2.1", 9000, -1), (0, "2001:db8::1", 9000, 1), (0, "host", 9000, 1)])
def test_no_code_is_made_that_could_not_be_read(args):
    with pytest.raises(wire.Refused):
        codes.make_short(*args)


# -- the long invitation -----------------------------------------------------

def test_the_vectors_of_the_long_invitation():
    secret, net = _hex(LONG["secret"]), _hex(VECTORS["documents"]["NET"])
    host = wire.node_id(_hex(VECTORS["documents"]["host_pub"]))
    desk = wire.node_id(_hex(VECTORS["documents"]["designated_pub"]))
    hosts = (Host(host, ("tcp://203.0.113.7:9000", "tcp://[2001:db8::7]:9000")),
             Host(desk, ("tcp://nmesh.example:443",)))
    invite = LongInvite(secret, net, LONG["expires_at_minutes"] * 60, hosts)
    assert codes.read_long(LONG["text"]) == invite
    assert codes.classify(LONG["pasted"]) == invite
    assert codes.make_long(secret, net, LONG["expires_at_minutes"], hosts) == LONG["text"]
    assert codes.invite_id(secret) == _hex(LONG["invite_id"])
    assert codes.k_inv_for(secret, host) == _hex(LONG["K_inv_host"])
    assert codes.k_admit(secret) == _hex(LONG["K_admit"])
    joiner = wire.key_hash(_hex(VECTORS["documents"]["joiner_pub"]))
    assert codes.joiner_mac(codes.k_admit(secret), net, joiner) == _hex(LONG["joiner_mac"])
    assert codes.network_mark(net) == VECTORS["documents"]["network_mark"]
    assert [_why(t) for t in LONG["refused"]] == [Why.CUT, Why.DAMAGED, Why.DAMAGED]


def test_the_mac_covers_the_hash_of_the_key():
    with pytest.raises(wire.Refused):
        codes.joiner_mac(b"k" * 32, NET, b"p" * wire.PUB)


ADDRESSES = [
    ("tcp://192.0.2.1:9000", 1), ("tcp://[2001:db8::1]:443", 2),
    ("udp://192.0.2.1:9001", 3), ("udp://[2001:db8::1]:9001", 4),
    ("tcp://node.example:9000", 0), ("veil://192.0.2.1:443", 0),
    ("ble://aa-bb-cc", 0), ("tcp://192.0.2.1:9000/x", 0),
    ("tcp://[fe80::1%eth0]:9000", 0), ("tcp://192.0.2.1:0", 0),
    ("tcp://192.0.2.1:65536", 0), ("tcp://2001:db8::1", 0), ("tcp://[192.0.2.1]:9000", 0),
]


@pytest.mark.parametrize("uri, kind", ADDRESSES)
def test_an_address_comes_back_as_it_was(uri, kind):
    assert codes.encode_uri(uri)[0] == kind
    text = codes.make_long(SECRET, NET, 1, [Host(b"\x01" * 20, (uri,))])
    assert codes.read_long(text).hosts[0].addresses == (uri,)


def test_an_address_comes_back_in_its_canonical_form():
    text = codes.make_long(SECRET, NET, 1, [
        Host(b"\x01" * 20, ("tcp://[2001:DB8:0:0:0:0:0:1]:09000",))])
    assert codes.read_long(text).hosts[0].addresses == ("tcp://[2001:db8::1]:9000",)


@pytest.mark.parametrize("uri", ["", "192.0.2.1:9000", "TCP://192.0.2.1:9000",
                                 "tcp://a\nb:1", "x://" + "a" * 252, "tcp://\ud800:1"])
def test_what_is_not_an_address_is_not_sent(uri):
    with pytest.raises(wire.Refused):
        codes.encode_uri(uri)


def test_the_largest_invitation_fits_the_reader():
    hosts = [Host(bytes((i,)) * 20, tuple(f"x://{i}{n}" + "a" * 100 for n in range(3)))
             for i in range(10, 26)]
    text = codes.make_long(SECRET, NET, 1, hosts)
    assert codes.read_long(text).hosts == tuple(hosts)


@pytest.mark.parametrize("hosts", [
    [], [HOST, HOST], [Host(b"\x01" * 19, HOST.addresses)], [Host(b"\x01" * 20, ())],
    [Host(b"\x01" * 20, HOST.addresses * 2)],
    [Host(b"\x01" * 20, tuple(f"tcp://192.0.2.1:{p}" for p in range(1, 6)))],
    [Host(bytes((i,)) * 20, HOST.addresses) for i in range(17)]])
def test_no_invitation_is_made_that_could_not_be_read(hosts):
    with pytest.raises(wire.Refused):
        codes.make_long(SECRET, NET, 1, hosts)


def _text(body):
    raw = body + wire.H(body)[:4]
    return "nmesh2:" + base64.b64encode(raw, altchars=b"+-").decode().rstrip("=") + ";"


HEAD = b"\x01" + SECRET + NET + bytes(4)
ENTRY = b"\x01" * 20 + b"\x01"
V4 = b"\x01\xc0\x00\x02\x01\x23\x28"


def test_the_hand_made_blob_is_a_good_one():
    assert codes.read_long(_text(HEAD + b"\x01" + ENTRY + V4)).hosts == (HOST,)


@pytest.mark.parametrize("body, why", [
    (b"\x02" + HEAD[1:] + b"\x01" + ENTRY + V4, Why.NEWER),
    (HEAD + b"\x00", Why.DAMAGED),
    (HEAD + b"\x11" + ENTRY + V4, Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + V4 + b"\x00", Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + V4[:-1], Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + b"\x05" + V4[1:], Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + V4[:-2] + b"\x00\x00", Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY[:-1] + b"\x00", Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY[:-1] + b"\x05" + V4 * 5, Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY[:-1] + b"\x02" + V4 * 2, Why.DAMAGED),
    (HEAD + b"\x02" + (ENTRY + V4) * 2, Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + b"\x00\x03\xff\xfe\xfd", Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + b"\x00\x05hello", Why.DAMAGED),
    (HEAD + b"\x01" + ENTRY + b"\x00\x14tcp://192.0.2.1:9000", Why.DAMAGED),
    (b"", Why.DAMAGED),
])
def test_a_blob_that_breaks_a_rule(body, why):
    assert _why(_text(body)) == why


def test_base64_has_one_spelling():
    text = codes.make_long(SECRET, NET, 1, [HOST, Host(b"\x02" * 20, ("ble://abc",))])
    inner = text[7:-1]
    assert len(inner) % 4         # else the last character has no spare bit
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-"
    loose = inner[:-1] + alphabet[alphabet.index(inner[-1]) | 1]
    assert _why(f"nmesh2:{loose};") == Why.DAMAGED
    for bad in "=/_":
        found = codes.classify(f"nmesh2:{inner[:20]}{bad}{inner[21:]};")
        assert found.why == Why.CHARACTER and found.character == bad


def test_a_long_invitation_as_it_is_pasted():
    text = codes.make_long(SECRET, NET, 5, [HOST])
    invite = codes.read_long(text)
    lines = [text[i:i + 30] for i in range(0, len(text), 30)]
    for pasted in ("Here; take this:\n> > " + "\r\n> > ".join(lines) + "\n> bye; now",
                   "NMesh2:" + text[7:], text + text[:40],
                   codes.file_text("Invitation to nmesh2: home\nKeep it secret", text)):
        assert codes.classify(pasted) == invite
    # The first mark is the one, even when a good invitation follows.
    assert _why("nmesh2:AAAA; " + text) == Why.DAMAGED


def test_a_long_invitation_cut_at_either_end():
    text = codes.make_long(SECRET, NET, 5, [HOST])
    for at in range(7, len(text)):
        assert _why(text[:at]) == Why.CUT
    for at in range(1, 40):
        assert _why(text[at:]) == Why.CUT
    assert _why("nmesh2:" + "A" * 8193 + ";") == Why.CUT
    assert _why("nmesh2:" + "A" * 8192 + ";") == Why.DAMAGED


# -- what somebody pasted ----------------------------------------------------

def test_the_two_forms_are_told_apart():
    assert isinstance(codes.classify(SHORT["code"]), ShortCode)
    assert isinstance(codes.classify(LONG["text"]), LongInvite)


@pytest.mark.parametrize("text", ["", "  \n", "\u00a0"])
def test_nothing_is_nothing(text):
    assert _why(text) == Why.EMPTY


@pytest.mark.parametrize("text", ["-", " - - "])
def test_only_separators_is_nothing_either(text):
    assert _why(text) == Why.EMPTY


@pytest.mark.parametrize("text", ["nmesh3:abc;", "see NMESH12:AAAA"])
def test_a_mark_from_the_future(text):
    assert _why(text) == Why.NEWER


def _old():
    seed, later = bytes(range(8)), time.time() + 600
    ticket = join_ticket.encode("203.0.113.7", 9000, seed, later)
    block = base64.b64encode(b'{"v":1,"code":"aZ3dE5fG7h","uris":[]}').decode()
    relay = base64.b64encode(b'{"v":3,"kind":"relay-inv","code":"x"}').decode()
    return [ticket, ticket.lower(), ticket[:9] + " " + ticket[9:],
            join_ticket.encode("2001:db8::1", 9000, seed, later),
            join_ticket.encode("", 0, seed, later, relay=("192.0.2.1", 9000),
                               node_id=b"\x01" * 20),
            join_ticket.code_from_seed(seed), "aZ3dE5fG7h", block, relay,
            "nmesh-join:whatever"]


@pytest.mark.parametrize("text", _old())
def test_an_invitation_of_version_1_is_recognised(text):
    assert _why(text) == Why.OLD


def test_a_short_code_cut_short_is_not_taken_for_an_old_one():
    for size in range(1, 25):     # as printed, in groups of four
        assert _why(SHORT["code"][:size]) == Why.LENGTH


def test_no_text_raises():
    rng = random.Random(9)
    pieces = ["nmesh2:", ";", "nmesh3:", "\ud800", "é", ">", "\n", "=", "A" * 60,
              SHORT["code"], LONG["text"], LONG["text"][:90], "eyJ2Ijo", "U", "0"]
    for _ in range(3000):
        text = "".join(rng.choices(pieces, k=rng.randrange(6)))
        assert isinstance(codes.classify(text), (ShortCode, LongInvite, BadCode))


def test_no_secret_shows_in_a_repr_or_a_refusal():
    code = codes.read_short(SHORT["code"])
    invite = codes.read_long(LONG["text"])
    assert str(code.secret) not in repr(code) and code.text not in repr(code)
    assert repr(invite.secret) not in repr(invite)
    for bad in (SHORT["three_errors"], LONG["refused"][1]):
        assert bad[:12] not in str(codes.classify(bad))
