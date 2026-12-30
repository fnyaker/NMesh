"""Fuzz targets for protocol v2's documents, credential, ``GOV`` and registry.

The parsers' contract is ``Refused`` or a value whose encoding is the input: a
second encoding of one document would be a second name for it. The registry's is
to raise nothing at all, whatever a peer that can sign puts in a document.
"""
from __future__ import annotations

import functools
from unittest import mock

from src.crypto import CryptoIdentity
from src.proto2 import documents as docs
from src.proto2.registry import Registry
from src.proto2.wire import H, Refused, key_hash

from .engine import Target

T0 = 1_800_000_000
_INVITE = b"\x05" * 16


@functools.lru_cache(maxsize=1)
def _world() -> dict:
    """A small network with one document of every kind."""
    root, desk = CryptoIdentity(), CryptoIdentity()
    net, desk_kh = key_hash(root.dsa_public_key), key_hash(desk.dsa_public_key)
    subject = b"\x07" * 32
    authority = docs.Authority.make(
        root, root_pub=root.dsa_public_key, epoch=1, issued_at=T0,
        legacy_allowed=True, member_days=365, network_name="maison",
        listed=(docs.Designated(desk.dsa_public_key),))
    member = docs.Member.make(root, net=net, issuer=net, subject=desk_kh,
                              invite_id=bytes(16), issued_at=T0,
                              expires_at=T0 + 86400)
    grant = docs.Grant.make(desk, net=net, issuer=desk_kh, invite_id=_INVITE,
                            issued_at=T0, expires_at=T0 + 86400,
                            hosts=(desk_kh, net))
    admit = docs.Admit.make(desk, net=net, grant=grant.name,
                            host_pub=desk.dsa_public_key, subject=subject,
                            admitted_at=T0, joiner_mac=bytes(32))
    ban = docs.Ban.make(desk, net=net, issuer=desk_kh, subject=subject, seq=1,
                        state=1, reason=1, at=T0)
    lift = docs.Lift.make(root, net=net, subject=subject, seq=1, pairs=((desk_kh, 1),))
    commit = docs.Commit.make(desk, net=net, node_pub=desk.dsa_public_key, seq=1,
                              on=True)
    return dict(desk=desk.dsa_public_key, authority=authority, member=member,
                grant=grant, admit=admit, ban=ban, lift=lift, commit=commit,
                admission=docs.pack_admission(grant, admit))


def _puts() -> list[tuple[int, bytes]]:
    w = _world()
    return [(docs.AUTHORITY, w["authority"].raw), (docs.MEMBER, w["member"].raw),
            (docs.BAN, w["ban"].raw), (docs.ADMIT, w["admission"]),
            (docs.LIFT, w["lift"].raw), (docs.COMMIT, w["commit"].raw)]


def _credentials() -> list[bytes]:
    w, make = _world(), docs.Credential
    return [make(docs.LEGACY, chain=b"chain").encode(),
            make(docs.DIRECT, w["authority"], member=w["member"]).encode(),
            make(docs.PROVISIONAL, w["authority"], grant=w["grant"],
                 admit=w["admit"]).encode(),
            make(docs.OFFICE, w["authority"]).encode(),
            make(docs.JOINING).encode()]


def _registry() -> Registry:
    w = _world()
    out = Registry(w["desk"])
    out.adopt_first(w["authority"])
    return out


@functools.lru_cache(maxsize=1)
def _full_dump() -> bytes:
    registry = _registry()
    for kind, raw in _puts():
        assert registry.absorb(kind, raw, T0).refused is None
    return registry.dump()


def _exact(encoded: bytes, data: bytes) -> None:
    if encoded != data:
        raise AssertionError("two encodings of one value")


def _document(cls):
    return lambda data: _exact(cls.parse(data).raw, data)


def _admission(data: bytes) -> None:
    _exact(docs.pack_admission(*docs.parse_admission(data)), data)


def _credential(data: bytes) -> None:
    _exact(docs.Credential.parse(data).encode(), data)


def _gov(data: bytes) -> None:
    _exact(docs.parse_gov(data).encode(), data)


def _load(data: bytes) -> None:
    """The hash at the end is redone: it finds damage, it is not what protects."""
    whole = data + H(data)
    _exact(Registry.load(whole, _world()["desk"], trusted=True).dump(), whole)


def _signed_by_anybody():
    return mock.patch.object(docs, "verify_signature", lambda *_a, **_k: True)


def _absorb(data: bytes) -> None:
    registry = _registry()
    with _signed_by_anybody():
        for now in (T0, T0 + 10 ** 9):
            registry.absorb(data[0] if data else 0, data[1:], now)
            registry.members(now)
            registry.own_credential(now)
        Registry.load(registry.dump(), _world()["desk"])


def _judge(data: bytes) -> None:
    with _signed_by_anybody():
        for registry in (_registry(), Registry(b"")):
            registry.judge(_world()["desk"], data, T0, legacy=lambda *_a: True)


TARGETS = [
    *(Target(f"v2_{name}", _document(cls), (Refused,),
             (lambda name=name: [_world()[name].raw]), max_len=16384)
      for name, cls in (("authority", docs.Authority), ("member", docs.Member),
                        ("grant", docs.Grant), ("admit", docs.Admit),
                        ("ban", docs.Ban), ("lift", docs.Lift),
                        ("commit", docs.Commit))),
    Target("v2_admission", _admission, (Refused,), lambda: [_world()["admission"]],
           max_len=16384),
    Target("v2_credential", _credential, (Refused,), _credentials, max_len=32768),
    Target("v2_gov", _gov, (Refused,),
           lambda: [docs.Renew().encode(), docs.Have(docs.BAN, (b"a" * 8, b"b" * 8))
                    .encode(), docs.Sum(docs.BAN, (b"d" * 16,) * 4).encode(),
                    docs.Have(docs.BAN, (b"a" * 8,), 2, frozenset((1, 3)), True)
                    .encode(), *(docs.Put(*put).encode() for put in _puts())],
           max_len=16384),
    Target("v2_registry_file", _load, (Refused,), lambda: [_full_dump()[:-32]],
           max_len=65536),
    Target("v2_absorb", _absorb, (),
           lambda: [bytes([kind]) + raw for kind, raw in _puts()], max_len=16384),
    Target("v2_judge", _judge, (), _credentials, max_len=32768),
]
