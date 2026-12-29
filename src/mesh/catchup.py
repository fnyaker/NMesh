"""
What a new link is told of what this node knows, and no more than it lacks.

Every gossiped record used to be sent again over every new link: some 360 kB
each time, to a neighbour that had held most of it for days. Both ends now say
first what they hold (HAVE), and each sends the other only what is not in it.
A neighbour that does not know HAVE is sent everything, as before.

Everything, up to what it takes: a node reads 64 names and 64 packages per ten
seconds from one link and drops the rest, so half of a burst of 128 was lost.
"""
from __future__ import annotations

import hashlib
import struct
from typing import Callable, NamedTuple

from .. import features
from ..packet import Packet
from .constants import (_BROADCAST_ID, _CATCH_UP_BATCH, _HAVE_NAMES, _PKG_SYNC_MAX,
                        _PSEUDO_SYNC_MAX, _REVOKE_SYNC_MAX)
from .messages import (CATALOG_ANNOUNCE, CERT_REVOKE, HAVE, PKG_ANNOUNCE,
                       PSEUDO_ANNOUNCE)

_NAME = 8
_HEAD = struct.Struct("!BH")            # the message it is about, how many names


class Shelf(NamedTuple):
    """One kind of record: what carries it, and what is worth sending of it, in
    that order."""
    message: int
    feature: str
    records: Callable[[], list]
    speaks: Callable[..., bool]
    most: int | None = None         # sent over one new link


def name_of(record: bytes) -> bytes:
    """Not a proof of anything: one made to match another hides itself."""
    return hashlib.blake2b(record, digest_size=_NAME).digest()


def encode_have(shelves) -> bytes:
    """``shelves``: ``(message type, records)``."""
    out = []
    for message, records in shelves:
        names = [name_of(record) for record in records[:_HAVE_NAMES]]
        out += [_HEAD.pack(message, len(names)), *names]
    return b"".join(out)


def parse_have(data: bytes) -> dict[int, frozenset] | None:
    """``{message type: names}``, or None. A type nobody here knows is read and
    left: the next version may have one more."""
    found: dict[int, frozenset] = {}
    at = 0
    while at < len(data):
        if at + _HEAD.size > len(data):
            return None
        message, count = _HEAD.unpack_from(data, at)
        at += _HEAD.size
        end = at + count * _NAME
        if count > _HAVE_NAMES or end > len(data) or message in found:
            return None
        found[message] = frozenset(data[i:i + _NAME] for i in range(at, end, _NAME))
        at = end
    return found


class CatchUpMixin:
    """Composed into ``MeshNode``."""

    def _init_catch_up(self) -> None:
        self._shelves = (
            Shelf(CATALOG_ANNOUNCE, features.CATALOG,
                  lambda: self._catalog.releases(), self.peer_speaks),
            Shelf(PSEUDO_ANNOUNCE, features.PSEUDO, self._names_to_share,
                  self.peer_speaks, _CATCH_UP_BATCH),
            Shelf(PKG_ANNOUNCE, features.PACKAGES, self._packages_to_share,
                  self.peer_announces, _CATCH_UP_BATCH),
            Shelf(CERT_REVOKE, features.REVOKE,
                  lambda: self._cert_store.revocations_to_share(_REVOKE_SYNC_MAX),
                  self.peer_speaks))

    def _names_to_share(self) -> list[bytes]:
        """Ours first, the one thing a neighbour certainly wants, then whom we
        know and the last heard: the book holds more than belongs in a burst."""
        mine = [self._pseudo_claim] if self._pseudo_claim is not None else []
        return mine + [raw for raw in self._pseudo_book.recent(_PSEUDO_SYNC_MAX)
                       if raw not in mine]

    def _packages_to_share(self) -> list[bytes]:
        mine = list(self._package_records.values())
        return (mine + [raw for raw in self._package_book.recent(_PKG_SYNC_MAX)
                        if raw not in mine])[:_PKG_SYNC_MAX]

    def _catch_up(self, peer) -> None:
        """A link just came up."""
        self._links_grew()
        self._spawn_bounded(self._say_what_we_have(peer)
                            if self.peer_announces(peer, features.HAVE)
                            else self._send_missing(peer, {}))

    async def _say_what_we_have(self, peer) -> None:
        body = encode_have((shelf.message, shelf.records()) for shelf in self._shelves)
        try:
            await peer.send(Packet.create(HAVE, self._id.raw, _BROADCAST_ID, body,
                                          ttl=1))
        except Exception:                       # noqa: BLE001 — the link went
            pass

    async def _handle_have(self, peer, packet: Packet) -> None:
        if peer.caught_up:
            return                  # once per link: an answer is a burst
        theirs = parse_have(packet.payload)
        if theirs is None:
            self._charge_abuse(peer)
            return
        peer.caught_up = True
        self._spawn_bounded(self._send_missing(peer, theirs))

    async def _send_missing(self, peer, theirs: dict) -> None:
        """The records ``theirs`` does not name, best first. Never raises."""
        for shelf in self._shelves:
            if not shelf.speaks(peer, shelf.feature):
                continue
            known = theirs.get(shelf.message, ())
            for record in [r for r in shelf.records()
                           if name_of(r) not in known][:shelf.most]:
                if peer.authenticated_id is None or peer.session is None:
                    return
                try:
                    await peer.send(Packet.create(
                        shelf.message, self._id.raw, _BROADCAST_ID,
                        bytes(record)))
                except Exception:               # noqa: BLE001 — the link went
                    return

    def _links_grew(self) -> None:
        """File what we publish again, but only when there are twice as many to
        file it with as the last time: each filing asks half the network."""
        if len(self._authenticated_peers()) >= 2 * self._directory_filed_with:
            self._wake_directory_publish()


__all__ = ["CatchUpMixin", "encode_have", "name_of", "parse_have"]
