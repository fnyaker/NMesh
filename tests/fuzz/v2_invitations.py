"""What the fuzzer aims at in protocol v2's invitations: both texts, the messages,
the join bundle and the two books read back from disk.

The contract is ``Refused`` and nothing else, and one spelling for one meaning:
whatever parses is written again and has to give the same bytes."""
from __future__ import annotations

from src.proto2 import codes, cpace, invitations as inv, wire
from src.proto2.codes import Host

from .engine import Target

_HOSTS = (Host(b"\x01" * 20, ("tcp://192.0.2.1:9000", "udp://[2001:db8::1]:9001")),
          Host(b"\x02" * 20, ("tcp://node.example:443", "ble://ab")))
_NOW = 1_800_000_000


def _same(ours: bytes, theirs: bytes) -> None:
    if ours != theirs:
        raise AssertionError("parsed, but written back differently")


def _short(data: bytes) -> None:
    code = codes.read_short(data.decode("latin-1"))
    _same(codes.make_short(code.slot, code.ip, code.port, code.secret).encode(),
          code.text.encode())
    again = codes.read_short(code.text)
    _same(b"", bytes(again.corrected))


def _short_symbols(data: bytes) -> None:
    """Past the alphabet: any bytes become a word with good check symbols, one
    of them then altered."""
    count = 21 if data[:1] > b"\x7f" else 17
    word = [b & 31 for b in data[1:1 + count].ljust(count, b"\0")]
    word += codes._remainder(word)
    if len(data) > 24:
        word[data[23] % len(word)] ^= data[24] & 31
    _short(codes._spell(word).encode())


def _remake(invite: codes.LongInvite) -> str:
    return codes.make_long(invite.secret, invite.net, invite.expires_at // 60,
                           invite.hosts)


def _long(data: bytes) -> None:
    text = data.decode("latin-1")
    remade = _remake(codes.read_long(text))
    start = text.lower().index("nmesh2:") + 7
    clean = "".join(text[start:text.index(";", start)].split()).replace(">", "")
    _same(remade.encode(), f"nmesh2:{clean};".encode())


def _long_body(data: bytes) -> None:
    """Past the checksum, which anybody can compute."""
    text = f"nmesh2:{codes._base64(data + wire.H(data)[:4])};"
    _same(_remake(codes.read_long(text)).encode(), text.encode())


def _classify(data: bytes) -> None:
    found = codes.classify(data.decode("utf-8", "surrogateescape"))
    if not isinstance(found, (codes.ShortCode, codes.LongInvite, codes.BadCode)):
        raise AssertionError("neither an invitation nor a reason")


def _hosts(data: bytes) -> None:
    r = wire.Reader(data)
    hosts = codes.read_hosts(r)
    r.end()
    _same(codes.encode_hosts(hosts), data)


def _share(data: bytes) -> None:
    cpace.finish(b"s" * 16, b"\x07" * 32, data, data, data)


def _long_text() -> str:
    return codes.make_long(b"s" * 32, b"n" * 32, _NOW // 60, _HOSTS)


def _short_seeds() -> list[bytes]:
    return [codes.make_short(3, "192.0.2.1", 9000, 12345).encode(),
            codes.make_short(0, "198.51.100.7", 443, 1 << 49).encode()]


def _long_seeds() -> list[bytes]:
    text = _long_text()
    return [text.encode(), f"hi\n> {text[:50]}\n> {text[50:]}".encode()]


def _body_seeds() -> list[bytes]:
    return [b"\x01" + b"s" * 32 + b"n" * 32 + wire.u32(1) + codes.encode_hosts(_HOSTS)]


def _message_seeds() -> list[bytes]:
    return [m.pack() for m in (
        inv.Place(b"grant", inv.Form.SHORT, b"k" * 32),
        inv.Placed(b"i" * 16, inv.PlaceStatus.OK, 2),
        inv.Placed(b"i" * 16, inv.PlaceStatus.CLOCK), inv.Withdraw(b"i" * 16),
        inv.Used(b"grant", b"admit"),
        inv.Probe(b"t" * 8, b"\x01" * 20, "tcp://192.0.2.1:9000"),
        inv.Probed(b"t" * 8, inv.ProbeResult.PROVED))]


def _bundle_seeds() -> list[bytes]:
    return [inv.Bundle(b"grant", b"admit", _HOSTS, b"cert", b"chain").pack(),
            inv.Bundle(b"grant", b"admit", ()).pack()]


def _host_book_seeds() -> list[bytes]:
    book = inv.HostBook()
    for n, (form, slot) in enumerate(((inv.Form.SHORT, 0), (inv.Form.LONG, inv.NO_SLOT))):
        name = bytes((n,)) * 16
        book._held[name] = inv.Hosted(b"grant", name, b"i" * 32, _NOW, _NOW + 900,
                                      form, b"k" * 32, slot)
        book.mark_used(name, b"j" * 32)
        book.keep_admit(name, b"j" * 32, b"admit", _NOW)
    return [book.dump(), inv.HostBook().dump()]


def _issuer_book_seeds() -> list[bytes]:
    book = inv.IssuerBook(b"n" * 32)
    for n in range(2):
        book.add(bytes((n,)) * 16, inv.Form.LONG, b"k" * 32, _NOW, [b"h" * 32],
                 "laptop", _NOW)
    book.accept(bytes(16), b"j" * 32,
                codes.joiner_mac(b"k" * 32, b"n" * 32, b"j" * 32), _NOW)
    return [book.dump()]


_REFUSED = (wire.Refused,)

TARGETS = [
    Target("v2_short_code", _short, _REFUSED, _short_seeds, max_len=128),
    Target("v2_short_symbols", _short_symbols, _REFUSED,
           lambda: [b"\0" + b"\x01" * 24, b"\xff" + b"\x10" * 24], max_len=32),
    Target("v2_long_text", _long, _REFUSED, _long_seeds),
    Target("v2_long_body", _long_body, _REFUSED, _body_seeds),
    Target("v2_pasted", _classify, (), lambda: _short_seeds() + _long_seeds()),
    Target("v2_hosts", _hosts, _REFUSED, lambda: [codes.encode_hosts(_HOSTS)]),
    Target("v2_invite_message", lambda d: _same(inv.read_message(d).pack(), d),
           _REFUSED, _message_seeds, max_len=8192),
    Target("v2_join_bundle", lambda d: _same(inv.read_bundle(d).pack(), d),
           _REFUSED, _bundle_seeds, max_len=8192),
    Target("v2_host_book", lambda d: _same(inv.HostBook.load(d).dump(), d),
           _REFUSED, _host_book_seeds),
    Target("v2_issuer_book", lambda d: _same(inv.IssuerBook.load(d).dump(), d),
           _REFUSED, _issuer_book_seeds),
    Target("v2_cpace_share", _share, _REFUSED, lambda: [b"\x09" + bytes(31)],
           max_len=64),
]
