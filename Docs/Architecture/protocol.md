# Inter-node protocol

Source of truth: `src/packet.py`, `src/mesh/messages.py` (the type table),
`src/mesh/constants.py` (the bounds), `src/node.py` (`_handle_packet`).

## Packet format

`HEADER_FORMAT = '!BBB20s20sQ12s16s'` → a **79-byte header**, followed by the
payload.

| Field | Size | Notes |
|---|---|---|
| version | 1 | protocol (=1). Any other value is refused at parsing (`Packet.unpack`) |
| type | 1 | see the type table |
| ttl | 1 | decremented at every hop; **excluded from the AAD and from `msg_id`** |
| src_id | 20 | sender NodeID |
| dst_id | 20 | recipient NodeID (`0xff…ff` = broadcast) |
| msg_id | 8 | uint64, see below — **per link**, rewritten at each hop like the TTL |
| nonce | 12 | `os.urandom(12)`, unique per packet (AES-GCM) |
| gcm_tag | 16 | AES-256-GCM authenticity tag |
| payload | ≤ 60000 | in the clear for control, encrypted for DATA/E2E |

> **Correction.** The old "75 bytes / CRC32" note is wrong: it is 79 bytes and a uint64
> `msg_id` derived from sha256.

### Every expensive plane has a valve

Answering costs more than asking, everywhere: a `FIND_NODE` buys a chain-building
sweep, a `DIR_FIND` buys up to 56 kB of signed claims, a `RELEASE_FETCH` buys a
48 kB slice, a `STORE` buys a slot in a store whose eviction is one global LRU,
a `PUNCH_REQUEST` buys two packets — one of them on a link the requester does not
pay for — and a raw punch datagram buys an ML-DSA verification with no link at
all. So each of them is metered per ingress link, through one implementation
(`_gossip_allowed`), with the constants stated next to what they protect.

Two rules about those meters:

- **They are keyed on the peer's identity** (`_rate_key`), or on the remote
  address for the pre-auth planes — never on `id(peer)`. That is the object's
  address, CPython reuses it once the object is collected, and these tables are
  pruned by window expiry rather than by peer lifetime: an entry outlived the
  peer it described, so an honest peer could be born already throttled and an
  adversary could shed an exhausted budget by reconnecting.
- **A bound set at the legitimate peak breaks legitimate traffic** — see
  `gotchas.md` §12, which is why `_QUERY_RATE_MAX` is 512 and not 64. These are
  flood valves, not traffic shaping.

### `msg_id` (anti-replay / anti-amplification)

The id of a packet's content, under one of two hashes of the same pre-image:

```
pre-image = version‖type‖src‖dst‖nonce‖gcm_tag‖payload
SHA-256 id = int(sha256(pre-image)[:8])                              # every build
BLAKE2b id = int(blake2b(pre-image, digest_size=8, person="nmesh-msg-id"))
```

(`Packet.id_under`, `Packet.msg_id_over`). **TTL and msg_id are excluded** from
both.

It *binds the content* of the packet: a relay cannot forge a new `msg_id` for
the same payload to sidestep deduplication and amplify a flood. Verified on
receipt for routable types (see the gates).

**Which hash, per link.** SHA-256 is the one every build has always computed and
the only one a link may carry until the peer has *said* it accepts the other —
the feature `msgid_b2b` (`features.BLAKE2B_IDS`, in `SINCE_NEGOTIATION`, so
silence means no). Once it has, everything this node sends on that link carries
the BLAKE2b id (`_Peer.send` → `Packet.for_link`). The reason is cost: on a
60 kB packet SHA-256 took 175 µs against 20 µs for the AES-GCM beside it — over
half of what the packet cost a node — and BLAKE2b binds the same bytes in 97 µs
(4-core Xeon VM without SHA instructions; on a CPU with them SHA-256 is the
faster of the two, and the mesh optimises for the slow relay, not the fast one).
The two are equally strong — each is a 64-bit truncation of a hash nobody can
invert — so the name chooses a speed, never a check (`features.py`, rule 3).

The id is therefore **rewritten per hop**, exactly like the TTL and for the same
reason it can be: it is outside the AAD. A relay between a link that speaks
BLAKE2b and one that does not re-heads the packet for the old one, which is what
lets an updated node keep talking to every node that has not updated. Each hash
is computed at most once per packet and travels with its TTL-decremented and
per-link copies, so a relay trying five candidates hashes once.

**The receiver accepts either id, whatever the link agreed** (`Packet.replay_key`).
The two ends learn each other's record at different moments; holding the sender
to the agreement would drop everything sent in that gap. Accepting both costs
nothing: neither is a secret, both bind the same bytes, anyone could compute
either.

**The replay window never keys on the header.** It keys on the BLAKE2b id, which
the node computes itself. One packet can reach a node down a SHA-256 link and
again down a BLAKE2b one; filed under the header it would be two packets, and a
relay holding one link of each kind could replay anything once more. So a packet
arriving with a SHA-256 header costs an updated node both hashes — the price of
a mesh that is not all on one build yet, paid on traffic from old links only,
and gone once they update.

### AAD and encryption (`Packet.aad`, `create_encrypted`, `decrypt_payload`)

- **AAD** (authenticated, not encrypted) = `version‖type‖src‖dst‖nonce` — **the
  TTL is not in it** (it changes at every hop).
- The DATA/E2E payload is encrypted with AES-256-GCM under the session key; the
  `gcm_tag` covers AAD + payload.
- The header is therefore *in the clear but authenticated*.

## Type table (`src/mesh/messages.py`)

| Type | Val | Role |
|---|---|---|
| DATA | 0x00 | application data (E2E encrypted) |
| PING / PONG | 0x01 / 0x02 | liveness + **address gossip** (the PING carries `announced_uris` — at most eight, every medium keeping a share; the PONG is **unconditional** — a node with no announceable address is entitled to one). The PING may carry a trailer, and the PONG then echoes its token — see below |
| FIND_NODE / FOUND_NODE | 0x03 / 0x04 | Kademlia lookup (nearby nodes) |
| FIND_VALUE / FOUND_VALUE | 0x05 / 0x06 | DHT lookup by key |
| STORE | 0x07 | store a DHT value (content-addressed) |
| HANDSHAKE / HANDSHAKE_ACK | 0x08 / 0x09 | per-hop session (ML-KEM + ML-DSA + cert) |
| INVITE / INVITE_ACK | 0x0A / 0x0B | presenting an invitation code: `HMAC(code, challenge)`, answered `status(1)`, or `status(1) ‖ reason(1)` on a refusal. An older node reads the first byte only (see [`security.md`](security.md#invitation-invitepy)) |
| CHALLENGE | 0x0C | authentication challenge |
| E2E_HANDSHAKE / _ACK | 0x0D / 0x0E | end-to-end session (re-keying with a live session: the candidate is probed by DATA, see `security.md`) |
| OBSERVED_ADDR | 0x0F | "here is the IP I see you from" (public address discovery) |
| PUNCH_REQUEST / _RELAY | 0x10 / 0x11 | coordinating a NAT hole punch through a relay. `PUNCH_RELAY` = `peer_id(20) ‖ len(2) ‖ peer_addr ‖ len(2) ‖ receiver_addr`: the other node's address, then **the receiver's own** as the relay sees it. Older relays put the other node's in both, so nothing is learnt from the last field. A port of 0 is refused |
| PUNCH_PROBE / _ACK | 0x12 / 0x13 | **raw UDP datagrams** (not mesh Packets), ML-DSA signed |
| INVITE_SEEK | 0x14 | relayed invitation, **routable BEFORE auth**, token-gated. A 40-byte payload is the *short* form — an expiry and a code hash, honoured only where the inviter left a rendezvous (`INVITE_OFFER`) for that code |
| RELAY_CARRY | 0x15 | carries a handshake packet between two nodes through a relay |
| REACH_PROBE / _ACK | 0x16 / 0x17 | AutoNAT: "call me back to confirm I am reachable". The answer may end with the port and address dialled; an older node ignores them (see [`transports.md`](transports.md)) |
| CATALOG_ANNOUNCE | 0x18 | gossip of a **signed release** for the app store catalogue |
| DIR_STORE / _FIND / _FOUND | 0x19 / 0x1A / 0x1B | pseudo directory: store/seek/answer a **signed claim** pseudo→node_id. A claim is filed under the whole folded name **and each word's prefixes**, so a lookup answers a partial name too (see [`routing.md`](routing.md)) |
| ECHO_REQUEST / _REPLY | 0x1C / 0x1D | **routable liveness probe**: reach a node id multi-hop (a remote ping through relays) |
| RELEASE_ANNOUNCE | 0x1E | gossip of a **signed release of the node's own code**, prefixed by a `have` byte saying whether the sender holds the package (see [`../Updates/guide`](../Updates/guide)) |
| RELEASE_FETCH / _DATA | 0x1F / 0x20 | "send me this release's package from this offset" and a slice in answer — **routable**, so a holder several hops away is reachable |
| PSEUDO_ANNOUNCE | 0x21 | gossip of a **signed claim** binding a node's chosen name to its id (see [`routing.md`](routing.md)) |
| CERT_RENEW / _RENEWED | 0x22 / 0x23 | "re-issue the membership you signed for me", and the fresh certificate — **routable**, the issuer is rarely still a neighbour a year on. A payload starting with `_COMPACT_MAGIC` carries a whole chain instead, asking the **root** to sign the member directly ([`security.md`](security.md#compaction-a-chain-that-does-not-grow-with-the-mesh-lineagepy)) |
| CERT_REVOKE | 0x24 | gossip of a **signed revocation**: an issuer taking back a membership it granted (see [`security.md`](security.md)) |
| ABUSE_REPORT | 0x25 | gossip of a **signed accusation**: one node's opinion that another is misbehaving. Carries no authority — the receiver weighs it (see [`security.md`](security.md)) |
| CAPABILITIES | 0x26 | "here is what I can speak": a **set of feature names**, not a version. Sent pre-auth alongside the challenge and again once authenticated; silence means the classic set (see [`security.md`](security.md)) |
| KA_PROPOSE | 0x27 | "the cadences I can work with", a range per mode: `fast_min(I) ‖ fast_max(I) ‖ slow_min(I) ‖ slow_max(I)`. Both ends compute the same accord from the two declarations; nothing is exchanged to settle it. Four and not two because with one range the ceiling is a `min`, and a `min` is a lever anybody can pull (see [`transports.md`](transports.md)) |
| KA_REQUEST | 0x28 | "slow your probes on this link to `wanted_ms(I)`, for now". Only ever *less* — a request that asks for more is dropped, or four bytes would buy somebody else's battery — and it lapses rather than sticking: the durable mechanism is the declaration above |
| PKG_STORE / _FIND / _FOUND | 0x29 / 0x2A / 0x2B | package directory: store/seek/answer a **signed record** in which a node says "I hold this release and I serve it". Filed under the **node id**, under the **release** it names, and under the package name's prefixes — so "what does this machine offer?", "who can serve this release?" and "who offers something called this?" are one lookup with three keys. A record may carry a second signature by the key that signed the release, proving the node published it (see [`../Updates/guide`](../Updates/guide)) |
| PKG_ANNOUNCE | 0x2C | gossip of the same record — the epidemic half of the plane, terminating on "only re-gossip when our view changed" like the others |
| KEY_OFFER / KEY_ACCEPT / KEY_GRANT | 0x2D / 0x2E / 0x2F | handing a **publisher secret key** to another node, in three steps: the offer is signed *by the publisher key* (proof of possession, both node ids inside the signature), the acceptance is signed by the recipient's identity over a **fresh ML-KEM public key** (there is no long-term encryption key to seal to, so consent is what produces one), and the grant is that secret sealed to it — unsigned, because the recipient checks the delivered secret against the public half from the offer (see [`../Updates/guide`](../Updates/guide)) |
| SPEED_PROBE | 0x31 | padding sent to measure a link by **loading** it. Answered only on a direct authenticated link, only when addressed to us, and only up to `_SPEED_CHUNK` — a stranger must never be able to make this node generate traffic, and a peer must never be able to make it answer *to somebody else* |
| SPEED_ECHO | 0x32 | the same padding back, **one for one and byte for byte**. The handler copies the payload rather than producing one, because a reflector that answers more than it was sent is an amplifier — which is the single worst thing this pair could be. The answering side keeps its own ceiling per identity; the asking side cannot raise it |
| STOP_RELAY | 0x33 | a destination's **signed** "stop relaying that node to me", for at most `stop_relay.MAX_TTL` — **direct**, re-stamped at each hop: a relay passes the same record back to the link that fed it the refused traffic. Honoured only for the destination that signed it (see [`security.md`](security.md#refusing-a-node-all-the-way-back-stop_relaypy)), negotiated as `stoprelay` |
| LINK_RELEASE | 0x34 | **direct**, empty: "I am closing this link on purpose". The receiver only stops treating its end as a loss to chase (`peer.released`, read by `_note_node_lost`); a payload is charged as abuse and ignored. Sent by `_prune_idle_links` to a peer that announced `linkrelease`, never to one that did not |
| INVITE_OFFER | 0x30 | a **rendezvous** an inviter leaves with a relay: "expect a seek for this code, and here is the proof I authorised it". Authenticated link only, and only ever about its own sender. It is what lets an invitation reach a node with no address of its own out of a string short enough for a QR code — the ML-DSA key and signature a relayed invitation needs stay with the relay, and the joiner sends 40 bytes. A 33-byte payload is the relay's **answer**, `status(1) ‖ h_code(32)` (0 = held), sent only to a peer that announced `rdvanswer` and believed only from the relay that was asked, while it is being waited for |

Groupings (constants):
- `_DIRECT_TYPES`: a single authenticated hop → **they require an authenticated
  peer and `src_id == the authenticated peer`**. Only what is intrinsically
  per-link: `PING`/`PONG` (keepalive), `OBSERVED_ADDR`, the punch signalling
  (`PUNCH_*`, `REACH_PROBE*`), the keepalive accord (`KA_PROPOSE`,
  `KA_REQUEST` — a cadence is a property of the pair, so it can only ever be
  stated by the peer at the other end of it), and the six gossip planes
  `CATALOG_ANNOUNCE` / `RELEASE_ANNOUNCE` / `PSEUDO_ANNOUNCE` / `PKG_ANNOUNCE` /
  `CERT_REVOKE` / `ABUSE_REPORT` (re-stamped at every hop during epidemic
  gossip).
- `_ROUTABLE_TYPES`: **everything addressed to a `node id`** → relayed multi-hop
  towards `dst_id` (`_forward_packet`). Includes `DATA`, `E2E_HANDSHAKE`/`_ACK`,
  `ECHO_REQUEST`/`_REPLY`, **and the Kademlia/DHT control plane**: `FIND_NODE`/
  `FOUND_NODE`, `STORE`/`FIND_VALUE`/`FOUND_VALUE`, `DIR_STORE`/`DIR_FIND`/
  `DIR_FOUND`, `PKG_STORE`/`PKG_FIND`/`PKG_FOUND`, plus the release transfer
  `RELEASE_FETCH`/`RELEASE_DATA`, the membership renewal
  `CERT_RENEW`/`CERT_RENEWED`, and the publisher-key handover
  `KEY_OFFER`/`KEY_ACCEPT`/`KEY_GRANT`. → the DHT, both directories, a package
  download, a renewal and a key handover work `A→X` through relays, not only
  towards a direct peer.
- `INVITE_SEEK` and `RELAY_CARRY` are handled **before** the gates (pre-auth,
  strictly bounded/token-gated).
- `SPEED_PROBE` / `SPEED_ECHO` (0x31/0x32) are the one plane whose *purpose*
  is to spend a link, so the design is the list of what it refuses: a direct
  authenticated link or nothing, addressed to us or nothing, one echo per probe
  of exactly the size that arrived, a ceiling the **answering** side owns and
  counts per identity (so reconnecting sheds none of it), and a feature name of
  its own — `speed` — so a node on a metered connection declines this and
  nothing else. The side asking bounds itself twice over, in bytes and in
  seconds, whichever ends first — and keeps the far end's count too
  (`_speed_spend`): the answering side stops echoing at
  `_SPEED_MAX_PER_WINDOW` a minute, silently, so a test run past it reads the
  ceiling as loss on a link that lost nothing. A test that could pass it is
  refused before a probe leaves, with `retry_after` in seconds; each test
  reserves the most it could send and gives back what it did not. It measures in two phases: a few probes one at
  a time for the latency **at rest**, then a sliding window — a new probe
  leaves as each echo lands — for the rate and the latency **under load**. The
  window starts at `_SPEED_INFLIGHT` and opens by one per echo, up to
  `_SPEED_INFLIGHT_MAX` (1 MB in flight), until the round trip under load passes
  twice the one at rest plus `_SPEED_QUEUE_SLACK_MS` (a queue is filling: the
  link is full) or a probe is lost (it halves). A fixed eight read at most eight
  probes per round trip, about 1 MB/s on a 130 ms path whatever the link could
  carry. With `bundle`, every **direct** member of the node's active bundle is
  loaded at once, each with its own window, and the answer gives the sum and
  each link (`links`): a single link cannot show what multi-link adds. Routed
  members are left out — the far end answers only probes that arrive directly. A probe not echoed within
  `_SPEED_PROBE_TIMEOUT` is counted lost and its slot reused, so one dropped
  datagram costs that slot two seconds rather than the whole test; past the
  deadline nothing new leaves and what is in flight gets a second to land. The
  rate is read between the first echo of the load and the last, so a long link
  is not under-read by the round trip it took the window to fill.
- `INVITE_OFFER` (0x30) is the opposite: it is only ever accepted from an
  **authenticated** peer, and only about that peer itself — the key in it has to
  hash to the sender's own id and to have signed the token, which is the same
  pair of checks a full seek goes through. Holding one is holding a statement
  the sender could have made to anybody, never an authority over a third node.

### Application sections (inside the DATA payload)

**Management** (everything else in the table: PING, routing, DHT, handshakes…)
lives in **distinct packet types** — never in DATA. **Application data**, on the
other hand, lives only in `DATA`, and is subdivided into **per-app sections**:
the E2E-decrypted DATA payload is `app_id(8) ‖ payload` (see
`src/app_channel.py`). The node treats the payload as opaque; it is the
**connector** that adds/removes the frame and demultiplexes by `app_id`, so that
an app sees only its own section. A payload too short to carry an `app_id` is
dropped. `app_id` is reserved for built-in apps (`builtin_id`) and bound to the
author key for deployed apps (`deployed_id`, signed package).

Built-in apps each occupy their own section: `builtin_id("chat")`,
`builtin_id("fleet")`. The management app **adds no packet type** — its protocol
(enrolment, status, update, shell, scan, provisioning) lives entirely inside its
`DATA` section, so the node's management plane is untouched. See
[`Docs/Apps/fleet`](../Apps/fleet).

## Validation gates (`_handle_packet`) — the security core

The exact order applied to every packet received:

1. `INVITE_SEEK` → dedicated pre-auth handler (rate-limited per link, bounded).
   Forwarded to `_SEEK_FANOUT = 2` neighbours per hop, not one: greedy XOR to a
   single neighbour fails precisely when that neighbour has no path to the
   inviter, and a seek has no reply, no retry and no second attempt — it either
   arrives or the join does not happen. It does not become a flood, because a
   node forwards any given seek at most once (node-wide dedup on `msg_id`), so
   the width is a factor on what a join costs and never an exponent; the TTL is
   already cut for a pre-auth ingress (`_SEEK_TTL_PREAUTH`) and `_seek_allowed`
   bounds how many seeks one link may inject at all.
   Return.
2. `RELAY_CARRY` → dedicated handler. Return.

> **Order inside the two pre-auth handlers.** TTL, then the **rate limit**, then
> `msg_id`, then dedup, then the signature. The rate limit sits above `_is_seen`
> because `_is_seen` is not a query — it *inserts*, into the node-wide dedup
> table. These handlers run before every authentication gate, so any socket that
> connects reaches them; with the limit below the insert, an unauthenticated
> peer could flush the whole replay window (`_MSG_DEDUP_MAX`) at line rate, and
> dedup is what stops a routed packet looping and a relay re-injecting the same
> payload. The expensive ML-DSA verification stays last.
3. If `type ∈ _DIRECT_TYPES`: reject if the peer is not authenticated, or if
   `src_id != authenticated_id`. ("reject by default".)
4. If `type ∈ _ROUTABLE_TYPES`:
   - an authenticated peer is required;
   - `replay_key()` — the header `msg_id` is the content's SHA-256 *or*
     BLAKE2b id, or reject (anti-amplification);
   - `_is_seen(replay_key)` → already seen → reject (bounded deduplication,
     `_MSG_DEDUP_MAX = 10 000`, generational eviction — see `seen.py` and the
     note below);
   - `_learn_reverse_path`: the ingress link is remembered as the return path
     towards `src_id` (bounded/dated, see `routing.md`);
   - if `dst_id` is neither us nor broadcast → `_forward_packet`, then return.
5. Otherwise, dispatch to the type's handler.

## Forwarding (`_forward_packet`) — greedy routing

For a packet we are not the destination of (TTL > 1):
1. A **direct peer** towards `dst` (authenticated, with a session) → send
   (TTL-1).
2. Otherwise the **observed return path** towards `dst` (`_route_hints`), if it
   is fresh and its link alive — proof beats an XOR guess.
3. Otherwise the **nearest neighbour** by XOR distance
   (`min(distance(dst, peer))`).
4. No candidate → `_defer_route`: a Kademlia lookup plus an on-demand route in a
   **bounded background task**, never inside the receive loop of the incoming
   link (it used to sit there frozen for several seconds, and the `FOUND_NODE`
   it waited for often had to come back over that very link — see `routing.md`
   and `gotchas.md`).

`with_decremented_ttl()` at every hop; TTL ≤ 1 → we do not relay (anti-loop, on
top of `msg_id` deduplication).

## The body of a `FOUND_NODE` (certificate pool)

```
query_id(8) ‖ pool_count(H) ‖ pool_item*pool_count
            ‖ entry_count(B) ‖ entry*entry_count ‖ [hints_ok(B)]
pool_item = cert_len(H) ‖ cert          — the certificate itself
          | 0(H) ‖ fingerprint(16)      — one the querier said it holds
entry = node_id(20) ‖ addr_count(B) ‖ chain_len(B)
        ‖ [addr_len(H) ‖ addr]*addr_count ‖ index(H)*chain_len
```

Chains reference the pool by index instead of repeating post-quantum
certificates of ~7.3 kB. Decoding bounds (reject by default):
`pool_count ≤ _ENTRY_POOL_MAX`, `entry_count ≤ _ENTRY_COUNT_MAX` (= k),
`chain_len ≤ _ENTRY_CHAIN_MAX`, indices inside the pool. An unreadable
certificate voids the entry's chain (never a partial chain). On the sending
side, the reply is **budgeted in bytes** — see `routing.md`, it is an invariant:
without the budget the reply exceeded the packet ceiling and was never sent. The
sender **includes itself** among the candidates (ranked by distance): a routed
`FIND_NODE` may come from a seeker who only reaches it through a relay and who
would otherwise never learn its entry (see `routing.md`).

## The PING trailer (the keepalive accord)

```
PING = addresses ‖ [ next_ms(I) ‖ token(Q) ]
PONG = "" | token(Q)
```

`next_ms` is when this link's next probe is due; `token` is echoed by the PONG
so a probe can be matched to **its own** answer — indispensable once a cadence
can be faster than a round trip, and meaningless before that. Full rules and
the two behaviour findings this feeds in
[`transports.md`](transports.md#the-keepalive-accord-mloaccord-ka_propose--ka_request).

Two things make it safe to add to a message every node has always sent:

- **It is a trailer, and `_decode_addresses` has always stopped at the last
  address.** A build without this reads a tailed PING as the PING it always
  read. Same trick as the `_HINTS_OK` byte below, for the same reason: there is
  no version to bump and nothing to negotiate for the *reader*.
- **It is only ever sent to a peer that announced `keepalive`.** That is the
  other side of the question, and it is not symmetric with the first: a peer
  that cannot echo the token would leave every probe unmatched, and
  `LinkQuality.expire` would then charge every one of them as a loss on a link
  that is answering perfectly. A trailer nobody breaks on is not the same as a
  trailer anybody can be *sent*.

A trailer that is neither absent nor exactly this one is **ignored, never
charged**: a longer tail is what a build newer than this one looks like, and
reading that as misbehaviour is precisely what the negotiation exists to
prevent. A PONG body that is neither empty nor a token is charged, because
there is no third thing it could be.

The **addresses in front of it are usually absent**, and that is not a second
format either: a node with nothing announceable has always sent a PING whose
address count is zero, so `addresses` is a list that is often empty rather than
a field that comes and goes. A probe carries them when the peer might not have
them and is otherwise 92 bytes instead of 312 — see
[`transports.md`](transports.md#what-a-probe-weighs) for what that is worth and
why the recency it used to prove is proved anyway.

### Naming a certificate instead of sending it

A `FIND_NODE` may carry a tail of **certificate fingerprints** — 16 bytes each,
at most `_CERT_HINT_MAX`, `sha256` of the certificate's signature (the thing the
store already treats as a certificate's identity):

```
FIND_NODE = target(20) ‖ query_id(8) ‖ fingerprint(16)*n     (n ≤ 32, may be 0)
```

Any certificate the responder would have sent whose fingerprint is in that list
travels as `0(H) ‖ fingerprint` — 18 bytes instead of ~7 300. The receiver
resolves it through `CertStore.by_fingerprint`, which can only ever find one it
already verified and stored, so **a reference adds no authority**: naming one we
do not hold voids that chain exactly as an unparseable certificate does, and
`verify_chain` still runs over whatever comes out.

`n = 0` (no tail at all) is the classic question and stays valid for ever.

**How the two ends find out about each other.** A lookup is *routed* — the node
that answers may be several hops away — so the features two links negotiated say
nothing about it. Instead the answer carries a one-byte `_HINTS_OK` trailer:
trailing bytes are exactly what a build without this reads it as, since
`_decode_entries` has always stopped at the last entry. A querier sends
fingerprints only to a node whose answer carried that byte, because a build
without it checks the `FIND_NODE` payload length **exactly** and drops anything
longer — a tail sent there is not a few wasted bytes, it is a lookup that never
happens.

### The replay window (`seen.py`)

`_is_seen` is asked once per routable packet, so what it costs is paid on the
hot path and how much it holds is how far back the window reaches. It was an
`OrderedDict[int, None]` — exact, and about a hundred bytes an entry to store
eight, almost all of it CPython boxing. That overhead is what capped
`_MSG_DEDUP_MAX` at ten thousand.

A replay key is already 64 bits, so it fits a flat table with no boxing: one
`bytearray` of 8-byte slots, open addressing, linear probing, sixteen bytes an
entry at half load. Eviction is generational rather than FIFO — everything new
goes into the young table, a lookup asks both, and a full young table becomes
the old one — so an id survives between `capacity` and `2 × capacity` further
insertions, which is the same "roughly the last N" the FIFO gave without paying
to order them.

Two properties are deliberate:

- **Exact.** A Bloom filter would be six times smaller again, and this is not
  where to spend a false positive — not because a dropped packet would hurt, but
  because this is the structure anything else bounded by identity gets modelled
  on, and a false positive on anything punitive is an innocent node cut off with
  no way to find out. See also `gotchas.md`.
- **The bucket is seeded.** The obvious index is the id's own low bits, and they
  are uniform — it is a BLAKE2b digest. But the attacker chooses the payload
  the digest covers, so they can grind ids into one bucket for a few thousand
  hashes each and turn every lookup into a walk. The index goes through a
  per-process random seed instead. The stored value is still the whole id, so
  exactness is untouched; only *where* it lands is unpredictable.

## Invariants (reminder, see AGENTS.md)

- The header is in the clear but **authenticated** (AAD). The application
  payload is E2E encrypted.
- `msg_id` binds the content, and is **verified on receipt** — under either
  hash; the replay window keys on the node's own BLAKE2b id, never the header.
- TTL decremented per hop, outside the AAD and outside `msg_id`. The `msg_id`
  itself is per link, outside the AAD too.
- Bounded deduplication. Reject by default for any malformed/unauthorised
  packet.
