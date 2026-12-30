# Links and sessions, version 2

How two neighbours prove who they are and seal what passes between them, and how
two nodes anywhere in the mesh do the same through relays. The format and the
reasons are in [`Docs/Design/protocol-v2.md`](../Design/protocol-v2.md); this page
says how the code does it. Who may *be* in the network, and how a machine enters,
is [`network.md`](network.md).

| Code | What it holds |
|---|---|
| `src/proto2/wire.py` | The small pieces: a strict `Reader`, `Refused`, hashing, key derivation, `seal`/`unseal`. |
| `src/proto2/exchange.py` | The three messages INIT, RESP, FIN, for a link and for a session. |
| `src/proto2/sealed.py` | One direction of a sealed link: keys, counter, window, replacement of keys. |
| `src/proto2/sessions.py` | Every end-to-end session, with the clock passed in. |
| `src/proto2/contract.py`, `src/proto2/proofs.py` | What two ends agreed to say, and proofs of a breach. **Not used by a node yet**: see [`security.md`](security.md#contracts-and-proofs-of-a-breach). |
| `src/mesh/sealing.py` | `SealingMixin`: the link exchange on real links, and the once-a-second pass. |
| `src/mesh/sessions.py` | `SessionsMixin`: carries what the session table wants sent, and the fall-back to version 1. |

`src/proto2/` opens no socket and reads no clock. `tests/vectors/v2/` holds its
reference values.

## Which version a link speaks

The server speaks first, as it always did: a `CHALLENGE`. The version is read in
its 32 bytes (`exchange.make_challenge`): 24 random ones, `NMESH2`, a version
number. A version-1 node sees 32 random bytes. A client that reads the mark
answers with the version-2 exchange; one that does not, or a client from before
version 2, carries on with the `HANDSHAKE` of
[`security.md`](security.md#the-version-1-handshake).

Version 1 is refused with a node, before any signature, as soon as one of these
holds (`_may_speak_v1`): the network's AUTHORITY has `legacy_allowed` off, that peer
is known to have confirmed version 2 (a COMMIT), or it is banned. Once version 1 is
closed for the whole network the `CHALLENGE` no longer names its sender.

> **A version-1 link does not encrypt its frames.** The two ends authenticate each
> other and derive a key, and nothing is sealed under it. Application data is
> encrypted end to end there too; the routing metadata, the announcements and the
> pings are not. Only a version-2 link closes that.

## The link exchange

Everything travels in `LINK2` (0x35): TTL 1, both addresses zero, one byte for the
step. A `LINK2` packet is never forwarded.

| Step | From | Says |
|---|---|---|
| 1 INIT | client | the challenge back, a random, **the identity it expects (in the clear)**, an ML-KEM key; when joining, the invitation's reference and the code exchange |
| 2 RESP | server | the KEM answer, then **sealed**: its key, its credential, a signature over the transcript |
| 3 FIN | client | sealed: the same for the client, what it speaks, the address it sees the server at, the version it runs |
| 4 WELCOME | server | sealed: accepted; the same three things about the server; the documents a newcomer needs |
| 5 REFUSE | either | a code (below); sealed once there is a key |
| 6, 7 | REKEY, REKEY_ACK | new keys (below) |
| 8 JOINED | client | a newcomer wrote down what it received |
| 9 EMPTY, 10 RETRY | | a keepalive and a cookie, used by sessions |

- **The client learns nothing about itself to a stranger.** It proves who it is
  only after it judged the server: identity expected, membership
  (`NetworkMixin._judge`), signature.
- **Three circles.** Whoever dials learns who answers and which network it belongs
  to, nothing else: RESP leaves before the server knows who asks. A member learns what
  the link needs, and the version. The rest is for the nodes a person chose:
  `version_shown_to` narrows the version to them, Fleet grants everything else.
- **The server is told whom the client wants** and answers `REFUSE 2` when it is
  somebody else, before any signature.
- **Two proofs in one transcript.** The signature covers the hash of both sides'
  messages, so neither can be moved to another exchange; the KEM secret, the code
  exchange when there is one, and that hash make the keys.
- The features of [`features.py`](../../src/features.py) are inside the signed
  part, so nobody in the middle can strip one. A version-1 link announces them
  unsigned, then again once authenticated.
- An exchange has `V2_EXCHANGE_SECONDS` (10). One source gets 10 INIT in ten
  seconds, counted before any cryptography.

Refusals (`exchange.py`, `R_*`): 1 busy, 2 another node answers here, 3 no such
invitation, 4 invitation already used, 5 banned, 6 not a member, 7 this version is
too old. Codes 4 to 7 are sent sealed only, to somebody who proved an identity;
code 7 is defined and nothing sends it. A refusal that is not sealed
ends the attempt on a stream, where only the other end or somebody on the path can
write; on a datagram medium it is ignored, since anybody can forge one.

### Places for links that have not proved anything

`_make_room_for_stranger` (`node.py`): `_MAX_UNAUTH_PEERS` (64) such links in all,
of which 16 (`_UNAUTH_FOR_MEMBERS`) are only for addresses known to be a member's,
so strangers share 48; `_MAX_UNAUTH_PER_SOURCE` (16) for one source. When the
places are full the oldest link of the source holding the most gives way, silent
ones first. A flood from one address evicts itself.

## Sealed frames

After the exchange every frame of the link, header included, is one AES-256-GCM
box: 26 bytes more than the packet (`packet.SEALED_OVERHEAD`). What an observer
reads is a length and a counter.

- One key each way. The counter is taken when the medium takes the frame
  (`SealedFrame.pack`), so a frame dropped from a send queue leaves no gap.
- **On a medium that keeps order** (`ORDERED` in the transport: TCP, veil) the next
  counter is the only valid one. Anything else, or a frame that does not open,
  closes the link: there it can only be tampering or a bug.
- **On one that does not** (UDP, spool) a window of 1 024 frames accepts disorder and
  refuses replays; what does not open is dropped, and counted against nobody,
  because anybody can send a datagram from a forged address.
- A packet that arrives unsealed on a sealed link is dropped on every medium.

**New keys** come after an hour, 2^24 frames or 64 GiB, whichever is first. The
client starts, says it again every five seconds, and the server answers the same
request with the same answer. The new root mixes the previous one with a fresh KEM
exchange, then the previous root is erased **as soon as the new keys are derived**.
Old receive keys stay 30 seconds on a medium without order, and not at all on a
stream. At four times any limit the link closes: a neighbour that never answers
does not make the node seal for ever under one key.

**Two links to one node.** Sealed links are kept before unsealed ones when
duplicates are dropped. A link on which a machine is entering is never taken for a
duplicate before its `JOINED`: closed earlier, its invitation would stay open.

## End-to-end sessions

The same exchange, with the context byte set to "session", carried in
`E2E_HANDSHAKE` packets that any relay forwards. Both ends check the membership of
the other. Data then travels in `DATA`, under a header naming the session.

`Sessions` (`proto2/sessions.py`) is the whole of it: the mixin gives it what
arrives and the time, and sends what it asks. **A session is never "broken until
somebody notices"**, which is what version 1 had to patch case by case:

- **A message for a session we do not have** (the other end restarted, or kept the
  older one) is answered by opening a new one, not by silence. At most one such
  repair per source every 30 seconds, 8 a minute per link, 32 a minute in all, half
  of which only nodes already known may use.
- **We send on the session last heard on.** So after both ends dial at once, or one
  is replaced, they settle on one without a message to say so.
- **Echo.** When something sent has had no answer at all, a small echo is asked for;
  three without an answer drop the session and dial again. A quiet session sends
  nothing.
- **Loss.** INIT is repeated while there is no answer (six times in the minute an
  exchange has), and FIN is repeated until something is heard on the session.
- **Renewal** after 24 hours, 2^24 messages or 64 GiB. The client of the old session
  opens the next one; the server does it itself if nothing came after one more
  `wait`. The old session stops being used for sending as soon as the new one was
  heard, and is erased 300 seconds later (never less than `wait`), so what was on
  its way still opens. A session that reaches four times a limit is dropped.

**Bounds.** 4 sessions per node and 4 096 in all; the one longest without hearing
anything goes first. 1 024 exchanges at once, 4 per source; when that is full the
oldest *answer* of the link holding the most is dropped, never a call we made. Per
source 8 INIT a minute, per link 64. A node that is not on a sealed link of ours
must first send back a cookie (RETRY), so a forged source address costs one hash.

**Nothing of a session is written to disk.** A restart opens new ones. Version-1
sessions are still stored (`session_store.py`).

### With a node that is not upgraded

Nobody can tell from afar which version a node speaks, so `SessionsMixin` asks
version 2 first and, after `_V1_AFTER` (5 s) with no answer, version 1 as well. It
asks version 2 again once an hour. Version 1 is never tried with a direct sealed
neighbour, a node whose COMMIT we hold, a banned one, or once the network has closed
it. Version-1 sessions work as described in
[`security.md`](security.md#version-1-sessions).

## Between the two: what a relay still sees

On sealed links an observer of the wire sees lengths, times and addresses. A
**relay** opens each frame and sees source, destination, type and TTL of what it
carries, as before, and never the application's data.

## Tests

`tests/test_proto2_*.py` and `tests/test_protocol_v2_vectors.py` for the pure part,
`tests/air.py` for a lossy, reordering medium, and `tests/network_kit.py` for real
nodes. The fuzz targets of every reader are
the `tests/fuzz/v2_*.py`; `tests/test_v2_links.py` and `tests/test_v2_sessions.py` drive the node's part.
