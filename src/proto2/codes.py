"""The two texts an invitation travels as, and the keys drawn from them (§8.2, §8.3).

Both are typed or pasted by a person, so a refusal says which mistake it was.
Both are bearer secrets: neither text nor secret appears in a ``repr`` or in the
message of an exception."""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import re
from dataclasses import dataclass, field
from enum import Enum

from ..ip_utils import split_host_port
from ..mesh.constants import V2_INVITE_HOSTS, V2_INVITE_TEXT_MAX, V2_SHORT_SLOTS
from ..uri import _validate_uri
from . import wire
from .wire import KH_LEN, L, Refused

DEFAULT_PORT = 9000
SECRET_BITS = 50
SECRET_LEN = 32
HOST_ADDRESSES = 4
URI_MAX = 255                     # bytes: its length travels in one


class Why(str, Enum):
    """What is wrong with a pasted text, for the page to put in words."""
    EMPTY = "empty"
    OLD = "old"                   # an invitation of version 1
    NEWER = "newer"               # made by a version after this one
    CUT = "cut"                   # one end is missing
    DAMAGED = "damaged"           # whole, but altered beyond repair
    LENGTH = "length"             # BadCode.count characters too many, or too few
    CHARACTER = "character"       # BadCode.character cannot be in it
    ADDRESS = "address"           # it leads to an address nobody can dial


class BadCode(Refused):
    """``count``: characters too many (positive) or missing (negative)."""

    def __init__(self, why: Why, text: str, *, count: int = 0,
                 character: str = "") -> None:
        super().__init__(text)
        self.why, self.count, self.character = why, count, character


# -- the short code (§8.2) ---------------------------------------------------

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CHECKS = 4
_LENGTHS = (21, 25)
_VALUE = {c: i for i, c in enumerate(ALPHABET)}
_VALUE |= {c.lower(): i for c, i in _VALUE.items()}
_VALUE |= dict.fromkeys("oO", 0) | dict.fromkeys("iIlL", 1)
# "Local network only". Listed, because what `is_private` covers has changed
# between Python releases and includes the documentation ranges.
_LOCAL = tuple(map(ipaddress.ip_network, (
    "10.0.0.0/8", "100.64.0.0/10", "169.254.0.0/16", "172.16.0.0/12",
    "192.168.0.0/16")))


@dataclass(frozen=True)
class ShortCode:
    slot: int
    ip: str
    port: int
    secret: int = field(repr=False)
    corrected: tuple[int, ...]    # not empty: show `text` and wait for a yes
    text: str = field(repr=False)
    private: bool


def make_short(slot: int, ip: str, port: int, secret: int) -> str:
    """The code, in groups of four. ``secret`` is 50 fresh random bits."""
    try:
        address = ipaddress.IPv4Address(ip)
    except ValueError:
        raise BadCode(Why.ADDRESS, "a short code needs an IPv4 address") from None
    if not (0 <= slot < V2_SHORT_SLOTS and 0 <= secret < 1 << SECRET_BITS):
        raise Refused("slot or secret out of range")
    _check_endpoint(address, port)
    value, count = slot << 32 | int(address), 17
    if port == DEFAULT_PORT:
        value = value << SECRET_BITS | secret
    else:
        value, count = (value << 16 | port) << 54 | secret << 4, 21
    symbols = [value >> 5 * i & 31 for i in reversed(range(count))]
    return _spell(symbols + _remainder(symbols))


def read_short(text: str) -> ShortCode:
    word = []
    for c in text:
        if c in _VALUE:
            word.append(_VALUE[c])
        elif c != "-" and not c.isspace():
            raise BadCode(Why.CHARACTER, "a character no code contains", character=c)
    if not word:
        raise BadCode(Why.EMPTY, "nothing to read")
    if len(word) not in _LENGTHS:
        # The nearer length; between the two, the usual one.
        count = min((len(word) - n for n in _LENGTHS), key=abs)
        raise BadCode(Why.LENGTH, "wrong number of characters", count=count)
    corrected = _correct(word)
    value = 0
    for symbol in word[:-_CHECKS]:
        value = value << 5 | symbol
    port = DEFAULT_PORT
    if len(word) == _LENGTHS[1]:
        if value & 15:
            raise BadCode(Why.DAMAGED, "the padding is not zero")
        value >>= 4
        port = value >> SECRET_BITS & 0xFFFF
        if port == DEFAULT_PORT:  # one code, one spelling
            raise BadCode(Why.DAMAGED, "the long form of the default port")
        value = value >> 16 + SECRET_BITS << SECRET_BITS | value & (1 << SECRET_BITS) - 1
    secret = value & (1 << SECRET_BITS) - 1
    slot, address = value >> SECRET_BITS + 32, ipaddress.IPv4Address(
        value >> SECRET_BITS & 0xFFFFFFFF)
    if slot >= V2_SHORT_SLOTS:
        raise BadCode(Why.NEWER, "made by a newer version")
    _check_endpoint(address, port)
    return ShortCode(slot, str(address), port, secret, corrected, _spell(word),
                     any(address in net for net in _LOCAL))


def short_keys(secret: int, ip: str, port: int) -> tuple[bytes, bytes]:
    """``(K_inv, K_admit)``. 64 MiB and about 0.15 s: never on the event loop."""
    salt = wire.H(L + b"short salt" + ipaddress.IPv4Address(ip).packed
                  + wire.u16(port))[:16]
    out = hashlib.scrypt(secret.to_bytes(7, "big"), salt=salt, n=65536, r=8, p=1,
                         maxmem=1 << 27, dklen=64)
    return out[:32], out[32:]


def _check_endpoint(address: ipaddress.IPv4Address, port: int) -> None:
    if (address.is_unspecified or address.is_loopback or address.is_multicast
            or int(address) >> 28 == 15 or not 1 <= port <= 65535):
        raise BadCode(Why.ADDRESS, "an address nobody can dial")


def _spell(symbols: list[int]) -> str:
    text = "".join(ALPHABET[s] for s in symbols)
    return " ".join(text[i:i + 4] for i in range(0, len(text), 4))


# Reed-Solomon over GF(32), x^5+x^2+1, roots α..α⁴: corrects two symbols.
_EXP, _LOG = [1] * 62, [0] * 32
for _i in range(1, 62):
    _EXP[_i] = _EXP[_i - 1] << 1 ^ (0x25 if _EXP[_i - 1] & 16 else 0)
for _i in range(31):
    _LOG[_EXP[_i]] = _i


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _div(a: int, b: int) -> int:
    return _EXP[_LOG[a] - _LOG[b] + 31] if a else 0


def _generator() -> list[int]:
    g = [1]
    for i in range(1, _CHECKS + 1):
        g = [a ^ _mul(b, _EXP[i]) for a, b in zip(g + [0], [0] + g)]
    return g


_GENERATOR = _generator()


def _remainder(symbols: list[int]) -> list[int]:
    rest = symbols + [0] * _CHECKS
    for i in range(len(symbols)):
        lead = rest[i]
        for j, g in enumerate(_GENERATOR):
            rest[i + j] ^= _mul(lead, g)
    return rest[-_CHECKS:]


def _syndromes(word: list[int]) -> list[int]:
    out = []
    for i in range(1, _CHECKS + 1):
        acc = 0
        for symbol in word:
            acc = _mul(acc, _EXP[i]) ^ symbol
        out.append(acc)
    return out


def _correct(word: list[int]) -> tuple[int, ...]:
    """Repairs ``word`` in place and says where (Peterson, in closed form).

    An error ``e`` at locator ``X`` adds ``e·Xⁱ`` to the i-th syndrome, so the
    locators are the roots of ``z² + az + b`` with ``a``, ``b`` solved from the
    four syndromes; a zero determinant means at most one error."""
    s1, s2, s3, s4 = _syndromes(word)
    if not (s1 | s2 | s3 | s4):
        return ()
    last = len(word) - 1
    det = _mul(s2, s2) ^ _mul(s1, s3)
    if det:
        a = _div(_mul(s1, s4) ^ _mul(s2, s3), det)
        b = _div(_mul(s2, s4) ^ _mul(s3, s3), det)
        places = [p for p in range(last + 1)
                  if not _mul(x := _EXP[last - p], x ^ a) ^ b]
        if len(places) == 2:
            x0, x1 = (_EXP[last - p] for p in places)
            word[places[0]] ^= _div(_mul(s1, x1) ^ s2, _mul(x0, x0 ^ x1))
            word[places[1]] ^= _div(_mul(s1, x0) ^ s2, _mul(x1, x0 ^ x1))
            return tuple(places)
    elif s1 and s2:
        x = _div(s2, s1)
        place = last - _LOG[x]
        if place >= 0 and s3 == _mul(s2, x) and s4 == _mul(s3, x):
            word[place] ^= _div(s1, x)
            return (place,)
    raise BadCode(Why.DAMAGED, "too many wrong characters")


# -- where a host answers ----------------------------------------------------

_KINDS = {1: ("tcp", 4), 2: ("tcp", 16), 3: ("udp", 4), 4: ("udp", 16)}
_KIND_OF = {value: kind for kind, value in _KINDS.items()}


@dataclass(frozen=True)
class Host:
    node_id: bytes
    addresses: tuple[str, ...]    # 1 to 4 URIs


def encode_uri(uri: str) -> bytes:
    """One ``address`` of §8.3, in the only form it has."""
    raw = check_uri(uri)
    return _compact(uri) or wire.u8(0) + wire.u8(len(raw)) + raw


def check_uri(uri: str) -> bytes:
    """Its UTF-8 bytes, or a refusal."""
    try:
        raw = uri.encode("utf-8")
        if len(raw) <= URI_MAX and _validate_uri(uri) is not None:
            return raw
    except UnicodeEncodeError:
        pass
    raise Refused("not an address")


def _compact(uri: str) -> bytes | None:
    """The compact form, or ``None`` for what is not an IP and a port."""
    scheme, _, opaque = uri.partition("://")
    host, port = split_host_port(opaque) or ("", "")
    if not (scheme in ("tcp", "udp") and port.isascii() and port.isdigit()
            and len(port) <= 5 and 1 <= int(port) <= 65535):
        return None
    try:
        # An IPv6 zone means nothing on another machine and has no compact form.
        packed = ipaddress.ip_address("%" if "%" in host else host).packed
    except ValueError:
        return None
    if (len(packed) == 16) != opaque.startswith("["):
        return None
    return wire.u8(_KIND_OF[scheme, len(packed)]) + packed + wire.u16(int(port))


def _read_uri(r: wire.Reader) -> str:
    kind = r.u8()
    if kind == 0:
        uri = r.text(r.u8())
        check_uri(uri)
        if _compact(uri):         # else the same address could be listed twice
            raise Refused("an address with a compact form, written out")
        return uri
    if kind not in _KINDS:
        raise Refused("unknown kind of address")
    scheme, size = _KINDS[kind]
    ip, port = ipaddress.ip_address(r.take(size)), r.u16()
    if not port:
        raise Refused("port 0")
    return f"{scheme}://[{ip}]:{port}" if size == 16 else f"{scheme}://{ip}:{port}"


def encode_hosts(hosts) -> bytes:
    """``u8 count ‖ count × host``: also the entry points of §8.5."""
    if len(hosts) > V2_INVITE_HOSTS or len({h.node_id for h in hosts}) != len(hosts):
        raise Refused("too many hosts, or one listed twice")
    out = [wire.u8(len(hosts))]
    for host in hosts:
        addresses = [encode_uri(uri) for uri in host.addresses]
        if (len(host.node_id) != wire.ID_LEN or len(set(addresses)) != len(addresses)
                or not 1 <= len(addresses) <= HOST_ADDRESSES):
            raise Refused("not a host")
        out += [host.node_id, wire.u8(len(addresses)), *addresses]
    return b"".join(out)


def read_hosts(r: wire.Reader) -> tuple[Host, ...]:
    count = r.u8()
    if count > V2_INVITE_HOSTS:
        raise Refused("too many hosts")
    hosts = []
    for _ in range(count):
        node_id, n = r.take(wire.ID_LEN), r.u8()
        if not 1 <= n <= HOST_ADDRESSES:
            raise Refused("wrong number of addresses")
        addresses = tuple(_read_uri(r) for _ in range(n))
        if len(set(addresses)) != n:
            raise Refused("an address listed twice")
        hosts.append(Host(node_id, addresses))
    if len({h.node_id for h in hosts}) != count:
        raise Refused("a host listed twice")
    return tuple(hosts)


# -- the long invitation (§8.3) ----------------------------------------------

_MARK = re.compile(r"nmesh2:", re.IGNORECASE | re.ASCII)
_NEWER = re.compile(r"nmesh(?:[3-9]|[1-9][0-9]{1,3}):", re.IGNORECASE | re.ASCII)
_BASE64 = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-")


@dataclass(frozen=True)
class LongInvite:
    secret: bytes = field(repr=False)
    net: bytes
    expires_at: int               # seconds; a hint, the host's clock decides
    hosts: tuple[Host, ...]


def make_long(secret: bytes, net: bytes, expires_minutes: int, hosts) -> str:
    if (len(secret) != SECRET_LEN or len(net) != KH_LEN or not hosts
            or not 0 <= expires_minutes < 1 << 32):
        raise Refused("not an invitation")
    raw = (wire.u8(1) + secret + net + wire.u32(expires_minutes)
           + encode_hosts(hosts))
    return f"nmesh2:{_base64(raw + wire.H(raw)[:4])};"


def read_long(text: str) -> LongInvite:
    mark = _MARK.search(text)
    if mark is None:
        raise BadCode(Why.CUT, "the start is missing")
    end = text.find(";", mark.end(), mark.end() + V2_INVITE_TEXT_MAX + 1)
    if end < 0:
        raise BadCode(Why.CUT, "the end is missing")
    clean = "".join(text[mark.end():end].split()).replace(">", "")
    for c in clean:
        if c not in _BASE64:
            raise BadCode(Why.CHARACTER, "a character no invitation contains",
                          character=c)
    try:
        raw = base64.b64decode(clean + "=" * (-len(clean) % 4), altchars=b"+-")
    except ValueError:            # one character over a multiple of four
        raise BadCode(Why.DAMAGED, "not a whole number of bytes") from None
    body = raw[:-4]
    if _base64(raw) != clean or wire.H(body)[:4] != raw[-4:]:
        raise BadCode(Why.DAMAGED, "the checksum does not match")
    if body and body[0] != 1:
        raise BadCode(Why.NEWER, "made by a newer version")
    try:
        r = wire.Reader(body)
        r.version()
        invite = LongInvite(r.take(SECRET_LEN), r.take(KH_LEN), r.u32() * 60,
                            read_hosts(r))
        r.end()
    except Refused as exc:
        raise BadCode(Why.DAMAGED, str(exc)) from None
    if not invite.hosts:
        raise BadCode(Why.DAMAGED, "no host")
    return invite


def file_text(about: str, text: str) -> str:
    """A ``.nmesh`` file: a few lines saying what it is, then the invitation.

    The reader stops at the first ``nmesh2:``, so ``about`` may not hold one: it
    quotes the network's name, which somebody chose."""
    return f"{_MARK.sub('nmesh2 ', about).strip()}\n\n{text}\n"


def _base64(raw: bytes) -> str:
    return base64.b64encode(raw, altchars=b"+-").decode("ascii").rstrip("=")


# -- what somebody pasted ----------------------------------------------------

def classify(text: str) -> ShortCode | LongInvite | BadCode:
    """The invitation in ``text``, or what is wrong with it. Raises nothing."""
    try:
        if not text.strip():
            raise BadCode(Why.EMPTY, "nothing to read")
        if _MARK.search(text):
            return read_long(text)
        if _NEWER.search(text):
            raise BadCode(Why.NEWER, "made by a newer version")
        if _is_old(text):
            raise BadCode(Why.OLD, "an invitation of version 1")
        # Longer than any code and all base64: a long one that lost its start.
        tail = "".join(text.rpartition(":")[2].split()).replace(">", "").rstrip(";")
        if len(tail) > 2 * max(_LENGTHS) and _BASE64.issuperset(tail):
            raise BadCode(Why.CUT, "the start is missing")
        return read_short(text)
    except BadCode as exc:
        return exc


def _is_old(text: str) -> bool:
    """The four shapes of v1: ticket, block of base64 JSON, and the two codes."""
    text = text.strip()
    if re.match(r"nmesh-join:|eyJ2Ijo", text, re.IGNORECASE | re.ASCII):
        return True
    # Ten letters and digits of either case, or 13 of base32 in one piece. A
    # short code cut there is printed in capitals and in groups of four.
    if re.fullmatch(r"(?=.*[a-z])(?=.*[A-Z])[A-Za-z0-9]{10}|[A-Z2-7]{13}", text):
        return True
    # A ticket: base32 whose last two bytes are the checksum of the rest.
    clean = "".join(text.split()).replace("-", "")
    try:
        raw = base64.b32decode(clean + "=" * (-len(clean) % 8), casefold=True)
    except ValueError:
        return False
    return len(clean) <= 128 and len(raw) >= 21 and raw[-2:] == hashlib.sha256(
        b"nmesh-join-ticket-v1" + raw[:-2]).digest()[:2]


# -- keys (§8.3, §8.5) -------------------------------------------------------

def invite_id(secret: bytes) -> bytes:
    return wire.expand(secret, L + b"invite id", 16)


def k_inv_for(secret: bytes, node_id: bytes) -> bytes:
    """What one host checks the joiner by; useless at another host."""
    return wire.expand(secret, L + b"invite host" + node_id, 32)


def k_admit(secret: bytes) -> bytes:
    """Never sent to a host: it is what a host cannot forge."""
    return wire.expand(secret, L + b"admit", 32)


def joiner_mac(admit_key: bytes, net: bytes, joiner_kh: bytes) -> bytes:
    """Tells the issuer that whoever had the code asked for this very key."""
    if len(joiner_kh) != KH_LEN:
        raise Refused("the MAC covers the hash of the key, not the key")
    return hmac.new(admit_key, L + b"admit" + net + joiner_kh, hashlib.sha256).digest()


def network_mark(net: bytes) -> str:
    value = int.from_bytes(net[:5], "big")
    return "".join(ALPHABET[value >> 5 * i & 31] for i in reversed(range(8)))
