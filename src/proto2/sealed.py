"""A sealed link (§6): every frame encrypted, numbered, and good only once.

One :class:`SealedLink` per link, fed frames, payloads and the time. It sends
nothing: :meth:`tick` and :meth:`on_link2` return the ``LINK2`` payloads to put in
packets and pass back through :meth:`seal`, in that order and at once.
"""
from __future__ import annotations

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ..mesh.constants import (V2_LINK_WINDOW, V2_REKEY_BYTES, V2_REKEY_FRAMES,
                              V2_REKEY_HARD, V2_REKEY_OVERLAP, V2_REKEY_REPEAT,
                              V2_REKEY_SECONDS)
from .exchange import S_EMPTY, S_REKEY, S_REKEY_ACK, Dropped, kem
from .wire import CT, EK, H, L, Refused, check_kem_key, expand, extract, lp, u8

OVERHEAD = 26
_FRAME, _PACKET_V1 = 2, 1
_HEAD = struct.Struct("!BBQ")
_FRAMES_HARD = V2_REKEY_FRAMES * V2_REKEY_HARD


class LinkBroken(Refused):
    """Nothing honest causes this: the link must be closed."""


def direction_keys(root: bytes, direction: bytes) -> tuple[AESGCM, int]:
    """The cipher and the IV of ``c2s`` or ``s2c``. The IV is a number: a nonce is
    that number xor ``seq``."""
    return (AESGCM(expand(root, L + b"key " + direction, 32)),
            int.from_bytes(expand(root, L + b"iv " + direction, 12), "big"))


class Window:
    """Which sequence numbers have been seen, over the last ``size``."""

    __slots__ = ("size", "top", "_seen", "_mask")

    def __init__(self, size: int) -> None:
        self.size, self.top, self._seen = size, -1, 0
        self._mask = (1 << size) - 1

    def fresh(self, seq: int) -> bool:
        age = self.top - seq
        return age < 0 or (age < self.size and not self._seen >> age & 1)

    def mark(self, seq: int) -> None:
        """Only once the tag has verified, or a forger moves the window."""
        ahead = seq - self.top
        if ahead >= self.size:
            self._seen = 1              # and never shift by what a peer chose
        elif ahead > 0:
            self._seen = (self._seen << ahead | 1) & self._mask
        else:
            self._seen |= 1 << -ahead
        if ahead > 0:
            self.top = seq


class _Receiving:
    """One epoch's receive side."""

    __slots__ = ("epoch", "aead", "iv", "window", "bytes")

    def __init__(self, root: bytes, direction: bytes, epoch: int) -> None:
        self.epoch = epoch
        self.aead, self.iv = direction_keys(root, direction)
        self.window, self.bytes = Window(V2_LINK_WINDOW), 0


class SealedLink:
    """``ordered``: the medium is a stream, where a gap or a bad frame can only be
    an attack and raises :class:`LinkBroken`. Elsewhere anybody can throw bytes at
    a port: ``Dropped``, counted in ``dropped`` and never charged to the peer.

    ``now`` is any clock that does not go back."""

    def __init__(self, root_key: bytes, is_client: bool, ordered: bool) -> None:
        self._is_client, self._ordered = is_client, ordered
        self._out, self._in = (b"c2s", b"s2c") if is_client else (b"s2c", b"c2s")
        # One number both ends have and nobody else: orders two links alike.
        self.tag = H(b"link tag" + root_key)[:8]
        self._root, self._epoch = root_key, 0       # the last one derived, mod 256
        self._rx = _Receiving(root_key, self._in, 0)
        self._rx_next: _Receiving | None = None     # derived, nothing heard yet
        self._rx_old: _Receiving | None = None
        self._old_until = 0.0
        self._tx_next: tuple[bytes, int] | None = None   # server: root and epoch
        self._since: float | None = None            # when the keys in use began
        self._send_under(root_key, 0)
        self._rekey = self._dk = None               # client: what waits an answer
        self._rekey_at = 0.0
        self._acked: bytes | None = None
        self._answered: tuple[bytes, bytes] | None = None   # server: REKEY, its ACK
        self.dropped = 0

    def _send_under(self, root: bytes, epoch: int) -> None:
        self._tx_aead, self._tx_iv = direction_keys(root, self._out)
        self._tx_epoch, self._tx_seq, self._tx_bytes = epoch, 0, 0

    # -- frames --------------------------------------------------------------

    def seal(self, packet: bytes, now: float) -> bytes:
        """Call when the medium takes the frame, after any wait for room: ``seq``
        is spent here, and a frame made and not sent is a gap."""
        seq = self._tx_seq
        if seq >= _FRAMES_HARD:
            raise LinkBroken("no new keys in time")
        head = _HEAD.pack(_FRAME, self._tx_epoch, seq)
        frame = head + self._tx_aead.encrypt((self._tx_iv ^ seq).to_bytes(12, "big"),
                                             packet, head)
        self._tx_seq = seq + 1
        self._tx_bytes += len(frame)
        return frame

    def open(self, frame: bytes, now: float) -> bytes:
        if len(frame) < OVERHEAD:
            raise self._bad("cut short")
        kind, epoch, seq = _HEAD.unpack_from(frame)
        if kind != _FRAME:
            if kind == _PACKET_V1:          # dropped on any medium, says §6
                self.dropped += 1
                raise Dropped("an unsealed packet on a sealed link")
            raise self._bad("not a sealed frame")
        rx = self._rx
        if epoch != rx.epoch:
            rx = self._other_epoch(epoch, now)
        window = rx.window
        if not (seq == window.top + 1 if self._ordered else window.fresh(seq)):
            raise self._bad("not a frame we wait for")
        try:
            packet = rx.aead.decrypt((rx.iv ^ seq).to_bytes(12, "big"),
                                     memoryview(frame)[10:], frame[:10])
        except InvalidTag:
            raise self._bad("the frame does not verify") from None
        if self._ordered:
            window.top = seq                # no gaps, so nothing to remember
        else:
            window.mark(seq)
        rx.bytes += len(frame)
        if rx is self._rx_next:
            self._heard_new_epoch(now)
        return packet

    def _bad(self, why: str) -> Refused:
        self.dropped += 1
        return LinkBroken(why) if self._ordered else Dropped(why)

    def _other_epoch(self, epoch: int, now: float) -> _Receiving:
        if self._rx_next is not None and epoch == self._rx_next.epoch:
            return self._rx_next
        old = self._rx_old
        if old is not None and epoch == old.epoch and now < self._old_until:
            return old
        raise self._bad("an epoch we hold no key for")

    def _heard_new_epoch(self, now: float) -> None:
        """The first frame under the new keys: the peer has them."""
        # On a stream nothing older can still arrive, so nothing is kept.
        self._rx_old = None if self._ordered else self._rx
        self._old_until = now + V2_REKEY_OVERLAP
        self._rx, self._rx_next = self._rx_next, None
        if self._tx_next is not None:
            self._send_under(*self._tx_next)
            self._tx_next, self._since = None, now

    # -- new keys ------------------------------------------------------------

    def tick(self, now: float) -> list[bytes]:
        """Call about once a second. ``LinkBroken`` past the hard limit."""
        if self._since is None:
            self._since = now
        if self._rx_old is not None and now >= self._old_until:
            self._rx_old = None
        if self._reached(V2_REKEY_HARD, self._rx, now):
            raise LinkBroken("no new keys in time")
        if not self._is_client:
            return []
        if self._rekey is None:
            # What the peer still sends under the old keys is not a reason for
            # yet newer ones.
            if not self._reached(1, self._rx_next or self._rx, now):
                return []
            ek, self._dk = kem.generate_kem_keypair()
            self._rekey = u8(S_REKEY) + u8(self._epoch + 1 & 255) + ek
        elif now < self._rekey_at + V2_REKEY_REPEAT:
            return []
        self._rekey_at = now
        return [self._rekey]

    def _reached(self, times: int, rx: _Receiving, now: float) -> bool:
        return (now - self._since >= V2_REKEY_SECONDS * times
                or max(self._tx_seq, rx.window.top + 1) >= V2_REKEY_FRAMES * times
                or max(self._tx_bytes, rx.bytes) >= V2_REKEY_BYTES * times)

    def on_link2(self, payload: bytes, now: float) -> list[bytes]:
        """Steps 6, 7 and 9, out of a frame that opened. The caller keeps for
        itself the steps that belong to joining."""
        step = payload[0] if payload else 0
        if step == S_EMPTY and len(payload) == 1:
            return []
        if step == S_REKEY and not self._is_client:
            return [self._answer(payload)]
        if step == S_REKEY_ACK and self._is_client:
            return self._switch(payload, now)
        raise LinkBroken("not a step of a link that is up")

    def _answer(self, rekey: bytes) -> bytes:
        if self._answered is not None and rekey == self._answered[0]:
            return self._answered[1]
        # `_rx_next` still there: the last keys we agreed were never used.
        if (len(rekey) != 2 + EK or rekey[1] != self._epoch + 1 & 255
                or self._rx_next is not None):
            raise LinkBroken("not the next keys")
        try:
            check_kem_key(rekey[2:])
        except Refused as exc:
            raise LinkBroken(str(exc)) from None
        ct, ss = kem.kem_encapsulate(rekey[2:])
        ack = u8(S_REKEY_ACK) + rekey[1:2] + ct
        self._derive(ss, rekey, ack)
        self._tx_next, self._answered = (self._root, self._epoch), (rekey, ack)
        return ack

    def _switch(self, ack: bytes, now: float) -> list[bytes]:
        if ack == self._acked:
            return []                       # the answer to a REKEY sent twice
        # `_rx_next` still there: the server answers without having used, as it
        # must have, the keys this REKEY was sealed under.
        if (len(ack) != 2 + CT or self._rekey is None or ack[1] != self._rekey[1]
                or self._rx_next is not None):
            raise LinkBroken("not the next keys")
        self._derive(kem.kem_decapsulate(ack[2:], self._dk), self._rekey, ack)
        self._rekey = self._dk = None
        self._acked = ack
        self._send_under(self._root, self._epoch)
        self._since = now
        return [u8(S_EMPTY)]                # what tells the server to switch too

    def _derive(self, ss: bytes, rekey: bytes, ack: bytes) -> None:
        # The old root goes here, earlier than the document asks: the old receive
        # keys are derived, and nothing else needs it.
        self._root = extract(self._root, lp(ss) + H(lp(rekey) + lp(ack)))
        self._epoch = self._epoch + 1 & 255
        self._rx_next = _Receiving(self._root, self._in, self._epoch)
