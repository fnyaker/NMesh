"""
The node's side of a release passing from one linked node to another.

What is said, checked and served is ``release_transfer.MeshSource``'s; here are
only the links it speaks over. A type per message, all four about one link: who
asked is its authenticated other end, and the answer goes there and nowhere
else. See ``Docs/Architecture/updates.md`` ("Between nodes").
"""
from __future__ import annotations

from .. import features, release_transfer
from ..conduct import BAD_RELEASE
from ..packet import Packet
from .messages import RELEASE2_ANNOUNCE, RELEASE2_ANSWER, RELEASE2_ASK, RELEASE2_SLICE

_TYPES = {release_transfer.ANNOUNCE: RELEASE2_ANNOUNCE,
          release_transfer.ENVELOPE_ASK: RELEASE2_ASK,
          release_transfer.SLICE_ASK: RELEASE2_SLICE,
          release_transfer.ANSWER: RELEASE2_ANSWER}
_KINDS = {number: kind for kind, number in _TYPES.items()}


class ReleasesMixin:
    """Composed into ``MeshNode``."""

    def _init_releases(self) -> None:
        # Whose signature counts, asked each time: the launcher points this at
        # the update service, which reads the files.
        self.update_keys = dict
        self.releases = release_transfer.MeshSource(
            self._send_release,
            lambda: [peer.authenticated_id.raw for peer in self._authenticated_peers()
                     if self._speaks_releases(peer)],
            lambda: self.update_keys(), self._identity.verify,
            report=self._distrust_release_from)

    def _speaks_releases(self, peer) -> bool:
        return (peer.authenticated_id is not None and peer.session is not None
                and self.peer_announces(peer, features.RELEASE2))

    async def _send_release(self, node_id: bytes, kind: str, payload: bytes) -> None:
        """From a task of the transfer, never from a receive loop: it waits."""
        for peer in self._authenticated_peers():
            if peer.authenticated_id.raw == node_id and self._speaks_releases(peer):
                await peer.send(Packet.create(_TYPES[kind], self._id.raw, node_id,
                                              payload, ttl=1))
                return
        raise ConnectionError("no link to this node")

    def _distrust_release_from(self, node_id: bytes, why: str) -> None:
        self.log(f"release from {node_id.hex()[:16]}: {why}", source="updates",
                 level="warn")
        for peer in self._authenticated_peers():
            if peer.authenticated_id.raw == node_id:
                self._charge_abuse(peer, BAD_RELEASE)
                return

    async def _handle_release2(self, peer, packet: Packet) -> None:
        if not self._speaks_releases(peer):
            return
        if not self.releases.on_message(peer.authenticated_id.raw,
                                        _KINDS[packet.type], packet.payload):
            self._charge_abuse(peer)
