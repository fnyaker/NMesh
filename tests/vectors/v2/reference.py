"""
Reference code for ``Docs/Design/protocol-v2.md`` — it makes the vectors.

Not the implementation: it is written to be compared with the document, one
section at a time. It keeps no state, bounds nothing and is not constant-time.
Nothing in ``src/`` may import it.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import struct

from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey, X25519PublicKey)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

L = b"nmesh2 "
PUB, SIG, EK, CT = 1952, 3309, 1184, 1088


class Refused(Exception):
    """The input is not what the document allows."""


# -- §2 ----------------------------------------------------------------------

def H(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def u8(n): return struct.pack("!B", n)
def u16(n): return struct.pack("!H", n)
def u32(n): return struct.pack("!I", n)
def u64(n): return struct.pack("!Q", n)
def lp(x: bytes) -> bytes: return u32(len(x)) + x


def extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def expand(prk: bytes, info: bytes, n: int) -> bytes:
    out, block, i = b"", b"", 1
    while len(out) < n:
        block = hmac.new(prk, block + info + u8(i), hashlib.sha256).digest()
        out, i = out + block, i + 1
    return out[:n]


def node_id(pub: bytes) -> bytes:
    return H(pub)[:20]


def seal(key, nonce, aad, plain): return AESGCM(key).encrypt(nonce, plain, aad)
def unseal(key, nonce, aad, box): return AESGCM(key).decrypt(nonce, box, aad)


def frame_nonce(iv: bytes, seq: int) -> bytes:
    return bytes(a ^ b for a, b in zip(iv, bytes(4) + u64(seq)))


# -- §3 ----------------------------------------------------------------------

def challenge(random24: bytes, versions: int = 1) -> bytes:
    return random24 + b"NMESH2" + u16(versions)


def speaks_v2(c: bytes) -> bool:
    return (len(c) == 32 and c[24:30] == b"NMESH2"
            and bool(int.from_bytes(c[30:], "big") & 1))


# -- §4 ----------------------------------------------------------------------

def authority_body(root_pub, epoch, issued_at, flags, member_days, name, listed):
    raw = name.encode()
    return (u8(1) + root_pub + u64(epoch) + u64(issued_at) + u8(flags)
            + u16(member_days) + u8(len(raw)) + raw + u8(len(listed))
            + b"".join(pub + u8(status) + u64(retired)
                       for pub, status, retired in listed))


def member_body(net, issuer, subject, invite_id, issued_at, expires_at):
    return (u8(1) + net + issuer + subject + invite_id
            + u64(issued_at) + u64(expires_at))


def grant_body(net, issuer, invite_id, issued_at, expires_at, hosts):
    return (u8(1) + net + issuer + invite_id + u64(issued_at) + u64(expires_at)
            + u8(len(hosts)) + b"".join(hosts))


def admit_body(net, grant, host_pub, subject, admitted_at, joiner_mac):
    return (u8(1) + net + H(grant) + host_pub + subject + u64(admitted_at)
            + joiner_mac)


def ban_body(net, issuer, subject, seq, state, reason, at):
    return (u8(1) + net + issuer + subject + u64(seq) + u8(state)
            + u8(reason) + u64(at))


def lift_body(net, subject, seq, pairs):
    return (u8(1) + net + subject + u64(seq) + u8(len(pairs))
            + b"".join(issuer + u64(n) for issuer, n in pairs))


def commit_body(net, pub, seq, state):
    return u8(1) + net + pub + u64(seq) + u8(state)


def credential(kind: int, *fields: bytes) -> bytes:
    return u8(kind) + b"".join(lp(f) for f in fields)


# -- §5 ----------------------------------------------------------------------

def init_message(context, mode, echo, client_random, expected, ek,
                 ref=b"", ya_pub=b""):
    out = (u8(1) + u8(2) + u8(context) + u8(mode) + echo + client_random
           + expected + ek)
    if mode == 1:
        out += u8(len(ref)) + ref + ya_pub
    return out


def resp_clear(server_random, ct, yb_pub=b""):
    return u8(2) + server_random + ct + yb_pub


def th1(context, c, init): return H(L + b"th1" + u8(context) + lp(c) + lp(init))
def th2(t1, clear): return H(L + b"th2" + t1 + lp(clear))
def th3(t2, box_s): return H(L + b"th3" + t2 + lp(box_s))
def th4(t3, box_c): return H(L + b"th4" + t3 + lp(box_c))


def handshake_keys(t2, ss_kem, isk=b""):
    prk = extract(t2, lp(ss_kem) + lp(isk))
    return prk, expand(prk, L + b"hs server", 32), expand(prk, L + b"hs client", 32)


def signed_part(transcript, pub, cred, params):
    """What the signature covers, before the ML-DSA context string."""
    return H(transcript + pub + lp(cred) + lp(params))


def body(pub, cred, params, signature):
    return pub + lp(cred) + lp(params) + signature


def root_key(prk, t4): return expand(prk, L + b"root" + t4, 32)


# -- §6 ----------------------------------------------------------------------

def direction_keys(rk, direction: bytes):
    return expand(rk, L + b"key " + direction, 32), expand(rk, L + b"iv " + direction, 12)


def frame(rk, direction, epoch, seq, packet):
    key, iv = direction_keys(rk, direction)
    head = u8(2) + u8(epoch % 256) + u64(seq)
    return head + seal(key, frame_nonce(iv, seq), head, packet)


def open_frame(rk, direction, data):
    if len(data) < 26 or data[0] != 2:
        raise Refused("not a sealed frame")
    key, iv = direction_keys(rk, direction)
    seq = int.from_bytes(data[2:10], "big")
    return unseal(key, frame_nonce(iv, seq), data[:10], data[10:])


def next_root(rk, ss, rekey, ack):
    return extract(rk, lp(ss) + H(lp(rekey) + lp(ack)))


# -- §7 ----------------------------------------------------------------------

E2E_ENVELOPE = b"NMESH2E2" + bytes(24) + b"\xff" * 6


def e2e_challenge(client, server, sid_c): return client + server + sid_c


def session_message(to_sid, from_sid, message):
    return E2E_ENVELOPE + to_sid + from_sid + message


def cookie(key, client, sid_c, client_random, half_minute):
    return hmac.new(key, client + sid_c + client_random + u64(half_minute),
                    hashlib.sha256).digest()


def data_aad(src, dst, nonce): return u8(1) + u8(0) + src + dst + nonce


# -- §8.2 --------------------------------------------------------------------

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_EXP, _LOG = [0] * 62, [0] * 32
_x = 1
for _i in range(31):
    _EXP[_i] = _EXP[_i + 31] = _x
    _LOG[_x] = _i
    _x = (_x << 1) ^ (0x25 if _x & 16 else 0)


def _mul(a, b): return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _generator():
    g = [1]
    for i in range(1, 5):
        g = [a ^ b for a, b in zip(g + [0], [0] + [_mul(c, _EXP[i]) for c in g])]
    return g


def _remainder(symbols):
    rest = list(symbols) + [0] * 4
    for i in range(len(symbols)):
        lead = rest[i]
        for j, g in enumerate(_generator()):
            rest[i + j] ^= _mul(lead, g)
    return rest[-4:]


def _syndromes(word):
    out = []
    for i in range(1, 5):
        acc = 0
        for symbol in word:
            acc = _mul(acc, _EXP[i]) ^ symbol
        out.append(acc)
    return out


def correct(word):
    """``(word, positions corrected)``: exhaustive search, for clarity."""
    if not any(_syndromes(word)):
        return list(word), []
    n = len(word)
    for a in range(n):
        for b in range(a, n):
            fixed = _try(word, sorted({a, b}))
            if fixed is not None:
                return fixed, [i for i in range(n) if fixed[i] != word[i]]
    raise Refused("too many wrong characters")


def _try(word, places):
    s, n = _syndromes(word), len(word)
    x = [_EXP[(n - 1 - p) % 31] for p in places]
    if len(x) == 1:
        e = [_mul(s[0], _EXP[(31 - _LOG[x[0]]) % 31])]
    else:
        # s1 = e0 x0 + e1 x1 ; s2 = e0 x0^2 + e1 x1^2
        det = _mul(x[0], _mul(x[1], x[0] ^ x[1]))
        inv = _EXP[(31 - _LOG[det]) % 31]
        e = [_mul(inv, _mul(x[1], _mul(s[0], x[1]) ^ s[1])),
             _mul(inv, _mul(x[0], _mul(s[0], x[0]) ^ s[1]))]
    out = list(word)
    for p, value in zip(places, e):
        out[p] ^= value
    return None if any(_syndromes(out)) else out


def short_code(slot: int, ip: str, port: int, secret: int) -> str:
    value = (slot << 32) | int(ipaddress.IPv4Address(ip))
    if port == 9000:
        value, count = (value << 50) | secret, 17
    else:
        value, count = (((value << 16) | port) << 54) | (secret << 4), 21
    symbols = [(value >> (5 * i)) & 31 for i in reversed(range(count))]
    text = "".join(ALPHABET[s] for s in symbols + _remainder(symbols))
    return " ".join(text[i:i + 4] for i in range(0, len(text), 4))


def read_short_code(text: str) -> dict:
    clean = "".join(text.upper().split()).replace("-", "")
    clean = clean.replace("O", "0").replace("I", "1").replace("L", "1")
    if len(clean) not in (21, 25) or any(c not in ALPHABET for c in clean):
        raise Refused("not a code")
    word, fixed = correct([ALPHABET.index(c) for c in clean])
    value = 0
    for symbol in word[:-4]:
        value = (value << 5) | symbol
    port = 9000
    if len(clean) == 25:
        if value & 15:
            raise Refused("padding")
        value >>= 4
        secret, value = value & ((1 << 50) - 1), value >> 50
        port, value = value & 0xFFFF, value >> 16
    else:
        secret, value = value & ((1 << 50) - 1), value >> 50
    slot, ip = value >> 32, ipaddress.IPv4Address(value & 0xFFFFFFFF)
    if slot == 7 or port == 0:
        raise Refused("slot or port")
    if (ip.is_unspecified or ip.is_loopback or ip.is_multicast
            or int(ip) >> 28 == 15):
        raise Refused("address")
    return {"slot": slot, "ip": str(ip), "port": port, "secret": secret,
            "corrected": fixed}


def short_keys(secret: int, ip: str, port: int):
    """``(K_inv, K_admit)``"""
    salt = H(L + b"short salt" + ipaddress.IPv4Address(ip).packed + u16(port))[:16]
    out = hashlib.scrypt(secret.to_bytes(7, "big"), salt=salt, n=65536, r=8, p=1,
                         maxmem=1 << 27, dklen=64)
    return out[:32], out[32:]


# -- §8.3 --------------------------------------------------------------------

def address(kind: int, value, port: int = 0) -> bytes:
    if kind == 0:
        raw = value.encode()
        return u8(0) + u8(len(raw)) + raw
    return u8(kind) + ipaddress.ip_address(value).packed + u16(port)


def host_entry(nid: bytes, addresses) -> bytes:
    return nid + u8(len(addresses)) + b"".join(addresses)


def long_text(secret, net, expires_minutes, hosts) -> str:
    raw = (u8(1) + secret + net + u32(expires_minutes) + u8(len(hosts))
           + b"".join(hosts))
    coded = base64.b64encode(raw + H(raw)[:4], altchars=b"+-").rstrip(b"=")
    return "nmesh2:" + coded.decode() + ";"


def read_long_blob(text: str) -> bytes:
    if len(text) > 8192 or "nmesh2:" not in text:
        raise Refused("not an invitation")
    inner, end, _ = text.split("nmesh2:", 1)[1].partition(";")
    if not end:
        raise Refused("cut short")
    clean = "".join(inner.split()).replace(">", "")
    try:
        raw = base64.b64decode(clean + "=" * (-len(clean) % 4),
                               altchars=b"+-", validate=True)
    except ValueError:
        raise Refused("not an invitation") from None
    if len(raw) < 5 or H(raw[:-4])[:4] != raw[-4:]:
        raise Refused("damaged")
    return raw[:-4]


def long_invite_id(secret): return expand(secret, L + b"invite id", 16)
def long_k(secret, nid): return expand(secret, L + b"invite host" + nid, 32)
def long_k_admit(secret): return expand(secret, L + b"admit", 32)


def joiner_mac(k_admit, net, joiner_pub):
    return hmac.new(k_admit, L + b"admit" + net + H(joiner_pub), hashlib.sha256).digest()


def network_mark(net: bytes) -> str:
    value = int.from_bytes(net[:5], "big")
    return "".join(ALPHABET[(value >> (5 * i)) & 31] for i in reversed(range(8)))


# -- §8.5: CPace, draft-irtf-cfrg-cpace-21, G_X25519 with SHA-512 -------------

_P = 2 ** 255 - 19


def _lv(x: bytes) -> bytes:
    n, head = len(x), b""
    while True:
        head += u8((n & 127) | (128 if n > 127 else 0))
        n >>= 7
        if not n:
            return head + x


def _elligator2(r: int) -> int:
    a = 486662
    v = (-a * pow(1 + 2 * r * r, _P - 2, _P)) % _P
    e = pow((v ** 3 + a * v * v + v) % _P, (_P - 1) // 2, _P)
    e = -1 if e == _P - 1 else e
    return (e * v - (1 - e) * a * pow(2, _P - 2, _P)) % _P


def cpace_generator(prs: bytes, ci: bytes, sid: bytes) -> bytes:
    pad = max(0, 128 - 1 - len(_lv(prs)) - len(_lv(b"CPace255")))
    text = _lv(b"CPace255") + _lv(prs) + _lv(bytes(pad)) + _lv(ci) + _lv(sid)
    r = int.from_bytes(hashlib.sha512(text).digest()[:32], "little") & ((1 << 255) - 1)
    return _elligator2(r % _P).to_bytes(32, "little")


def x25519(scalar: bytes, point: bytes) -> bytes:
    """Raises ValueError on an all-zero result, as the document asks."""
    return X25519PrivateKey.from_private_bytes(scalar).exchange(
        X25519PublicKey.from_public_bytes(point))


def cpace_isk(sid, k, ya_pub, yb_pub, ada=b"", adb=b""):
    return hashlib.sha512(_lv(b"CPace255_ISK") + _lv(sid) + _lv(k) + _lv(ya_pub)
                          + _lv(ada) + _lv(yb_pub) + _lv(adb)).digest()


def pake_sid(c, client_random): return H(L + b"pake sid" + c + client_random)[:16]
