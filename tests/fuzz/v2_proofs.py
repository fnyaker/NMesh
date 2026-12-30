"""Fuzz targets for contracts and proofs (`src/proto2/contract.py`, `proofs.py`).

A proof goes to every node, so its parser reads what an adversary wrote on every
machine at once. Its contract is ``Refused``, or a fault whose subject signed it."""
from __future__ import annotations

import functools

from src.crypto import CryptoIdentity
from src.proto2 import contract, proofs
from src.proto2.wire import Refused, key_hash

from .engine import Target

T0 = 1_800_000_000


@functools.lru_cache(maxsize=1)
def _world():
    one, two = CryptoIdentity(), CryptoIdentity()
    (key, light), (_, other) = contract.light_key(), contract.light_key()
    terms = contract.Terms(
        b"\x01" * 32, (key_hash(one.dsa_public_key), key_hash(two.dsa_public_key)),
        (light, other), T0, T0 + 3600, (1 << 20, 1 << 20),
        (contract.Rule(0, 60000, False), contract.Rule(54, 100)))
    label = key.sign(contract._labelled(terms.name, 0, 99, 5, contract.H(b"hello")))
    breach = contract.hear(terms, 0, 99, b"hello", label)
    return terms, proofs.prove_breach(terms, 0, one.dsa_public_key, terms.sign(one), breach)


def _terms(data: bytes):
    if contract.Terms.parse(data).raw != data:
        raise AssertionError("two encodings of one contract")


def _proof(data: bytes):
    if proofs.parse(data).raw != data or data != _world()[1]:
        # Nothing here holds a key: whatever verifies is the seed itself.
        raise AssertionError("a proof nobody signed")


def _book(data: bytes):
    book = proofs.Book(b"\x01" * 32, b"\x02" * 32)
    book.absorb(data, T0, lambda _kh: True)


TARGETS = [
    Target("v2_contract", _terms, (Refused,), lambda: [_world()[0].raw]),
    Target("v2_proof", _proof, (Refused,), lambda: [_world()[1]], max_len=16384),
    Target("v2_proof_book", _book, (Refused,), lambda: [_world()[1]], max_len=16384),
]
