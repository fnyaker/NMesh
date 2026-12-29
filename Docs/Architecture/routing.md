# Routing, DHT & address propagation

Source: `routing.py`, `dht.py`, and inside `node.py`: `_ensure_route_to`,
`_connect_routing`, `_kademlia_lookup`, `_forward_packet`, `ping`/`_handle_ping`,
`_handle_found_node`, keepalive.

## Routing table (`routing.py`)

Kademlia with 160 buckets. `NodeEntry` = `node_id`, `addresses`, `dsa_pub`,
`cert_chain`, **`last_seen`** (monotonic, set on every `add`).

- `KBucket.K = 20`. A node that is `add`ed or `touch`ed again moves to the end of
  the bucket. **A full bucket makes room by what each side rests on**
  (`_make_room`); it used to refuse every newcomer, so twenty ids that no longer
  existed held it for ever:
  - an entry with `SILENT_AFTER` lookups unanswered and no sign of its own
    (`last_sign`: it answered, spoke to us, or proved itself at an address) for
    `SILENT_RETRY` goes, the one silent the longest first;
  - failing that, a newcomer that spoke to us itself replaces an entry we were
    only told about and that never answered;
  - a newcomer we were only told about never replaces a node we once met, dead or
    not. Naming ids costs nothing, and must not empty a bucket.
- `RoutingTable.add(id, addresses, dsa_pub)`: **merges** the addresses
  and the DSA key; creates a fresh `NodeEntry` → `last_seen` refreshed. Ignores
  adding ourselves.
- **Eight addresses, given out by what each one rests on** (`verified=`,
  `source=`). Freshest-first alone let one member name eight false addresses for
  somebody else and push out every true one:
  - `verified` — we dialled it and that very node proved itself there. First in
    the list, at most `_ADDRESSES_VERIFIED_MAX = 4`, replaced only by newer proof.
    A punched endpoint never counts: it is a mapping in a NAT;
  - what the node says of itself (its own PING, its own entry in its own answer);
  - `heard` — hearsay, filed under the **link** it arrived on, the one name
    nobody can forge. It fills what is left; `_ADDRESSES_HEARD_RESERVE = 2` slots
    are its own, because a node that moved is often heard of before it is met,
    and sources take turns in it (`_fair_share`).

  `export_entries` writes the marks as two extra keys, `verified` and `heard`,
  naming addresses that are also in `addresses`: an older build reads the file as
  it always did, and an older file restores with no mark.
  `address_version` moves when what would be written changes, and is what
  `_save_addresses_soon` goes by: an address learnt on a PING or a `FOUND_NODE`
  is written at once, then at most once per `_ADDRESS_SAVE_INTERVAL = 10 s`.
- `RoutingTable.drop_address(id, address)`: forgets **one** address, keeping the
  node. Edits the entry in place rather than re-adding it, precisely because
  `add` refreshes `last_seen`: re-adding would report a node we have just failed
  to reach as the most recently seen one.
- `RoutingTable.note_wrong_address(id, address, answered_as)`: drops it **and
  remembers**. Dropping alone was a treadmill — `add` merges `new + existing`,
  so the next answer from anybody put it back at the head of the list and the
  next pass paid another post-quantum handshake to learn the same thing
  (`gotchas.md`, "…and neither of those was the fix"). `add` filters merged
  addresses through `wrong_address(id, address)`; records expire after
  `WRONG_ADDRESS_TTL` (an address is a lease), **doubled each time the same
  pair answers as the same node again**, up to `WRONG_ADDRESS_TTL_MAX` — the
  strikes outlive the record by that long, since the record expiring is
  exactly when the gossip brings the address back — and the table is bounded
  by `MAX_WRONG_ADDRESSES`. Keyed on the **pair**: the address usually belongs to
  somebody, just not to the node it was filed under. Only ever called on
  something we established ourselves — our own address list, or an identity
  proved by a signature over our own challenge.
  **An address that belongs to one network is suspended, not dropped**
  (`ip_utils.is_network_bound`: a literal that is not globally routable). Two
  homes use the same private range, so somebody else answering there says which
  network *we* are on. It stays in the entry, `_known_addresses` leaves it out
  while the record holds, and `forget_local_wrong` lifts those records when this
  machine changes network. Global addresses and names keep theirs.
- `RoutingTable.note_answered(id)` / `note_unanswered(id)`: whether an id
  answered a **lookup of ours**. Being mentioned by a peer is not an answer —
  that is what put it in the table. `is_silent(entry)` is true for an entry that
  has **never once** answered and has failed `SILENT_AFTER` times; such an entry
  is left out of `get_closest` — so out of what we ask, what we dial and what we
  tell others — and tried again every `SILENT_RETRY`.
  Never *once*, not lately: an id that has answered before is a node having a
  bad minute, and the answer to that is patience. The counters live on the entry
  and are **carried across `add`**, which is the whole point — everyone on the
  mesh re-teaches a dead id, and an entry rebuilt with a clean sheet on every
  answer never reaches any threshold. Nothing is held against the node and no
  standing moves; we stop *naming* an id that answers nobody, which is how a
  dead one leaves the network instead of being handed round it for ever, and
  anyone who can still reach it goes on naming it.
- `all_entries()`, `get_closest(target, k)` (sorted by XOR distance, silent
  entries omitted),
  `export_entries`/`import_entries` (persistence). An entry with no key — a
  version-2 member somebody told us of; the link proves the key — is written with
  an empty `dsa_pub`, which older builds skip, and restored as hearsay whatever the
  file says of its addresses: nothing ties the id to a node. A key we hold is never
  lost to an entry that comes without one.
- `last_seen` feeds the console ("Known nodes", the N most recent) and **must**
  feed targeted address propagation (see below).

## Kademlia "improved" (on-demand routing)

The base concept is Kademlia, but routing is **medium-agnostic** and **on
demand** rather than a blind XOR hop:

- `_forward_packet` (see `protocol.md`): a direct peer > a **measured** first hop >
  with none measured, the **observed return path** (`_route_hints`, see below) > the
  nearest XOR neighbour > acquiring the
  route **in a background task**. We prefer a route that is actually reachable
  to a theoretical XOR hop — crucial across network boundaries where only some
  nodes have reachability.
- `_ensure_route_to(target)`: returns an authenticated peer towards `target`,
  establishing one if needed. Order: an existing peer → if absent from the
  table, `_kademlia_lookup` → `_connect_routing` (tries the known addresses, best
  score first, see `transports.md`) → if no address is reachable, `_meet` (both ends look for a way
  through their boxes, see `transports.md`).
- `_kademlia_lookup(target)`: a bounded iterative `FIND_NODE`
  (`_KAD_LOOKUP_TIMEOUT`, `_KAD_LOOKUP_MAX_ROUNDS` = 10), aggregating
  `FOUND_NODE`. `kad_lookup` ends on **Kademlia's own rule**: the target
  answered, or the closest node that *answered* did not improve and nothing
  left to ask is closer. It used to end when the closest *name* stopped
  changing, which a round of offline candidates does — see
  [`scale.md`](scale.md#1-membership-chains) for what that cost.

### Acquiring a route **never** blocks a receive loop

`_ensure_route_to` takes seconds (lookup, dial, punch). Calling it from a
handler — therefore from `_Peer._loop` — freezes the incoming link for that
whole budget, **and cannot succeed** when the `FOUND_NODE` it waits for has to
come back over that very link (the case of a node with a single peer: a
guaranteed deadlock).

→ `_route_outbound(packet, blocking=False)` and `_forward_packet` only do the
fast path (send to a live candidate); with no candidate, the packet goes into
`_defer_route`: a **bounded background task** (`_MAX_DEFERRED_ROUTES`, tracked
and cancelled by `stop()`) that acquires the route and re-sends. Every handler
called from the receive loop (`_handle_find_node`, `_handle_find_value`,
`_handle_dir_find`, `_handle_echo_request`, both E2E handlers) uses
`blocking=False`. `_maybe_upgrade_path` goes through the same task pool.
**Never await `_ensure_route_to` from a packet handler.**

### Reaching an id **remotely** (multi-hop) — not only a direct peer

**Everything addressed to a `node id` is routable** and relayed hop by hop
(`_forward_packet`, greedily towards the target while excluding the peer the
packet came from — on a chain this degenerates into "pass it to the other
neighbour") up to the recipient, over **any medium**: application data and its
handshake, and the whole Kademlia/DHT control plane. Which types are routable and
which stay direct (one authenticated hop) is listed once, under *Groupings* in
[`protocol.md`](protocol.md#type-table-srcmeshmessagespy).

### A copy that comes back round a cycle is sent another way (`_reroute_looped`)

Excluding only the link a packet arrived on does not stop a cycle: relay A sends
to B, B to C, and C — whose nearest neighbour other than B is A — back to A. The
replay table used to drop that second visit, and with it the only copy alive.

`_forward_packet` now notes, per packet (`_fwd_book`, keyed by the replay key,
`_FWD_BOOK_MAX` entries, oldest out), the identities the packet arrived from and
the ones it left to. A duplicate that arrives over an identity **not yet seen
for that packet** is forwarded once more, to the XOR-nearest neighbour that is
neither in the arrived set nor in the tried set. Three bounds keep this from
being an amplifier: a duplicate over an identity already seen is a replay and is
dropped as before; a packet leaves a node by at most `_ROUTE_SEND_FANOUT`
distinct neighbours; and each duplicate buys at most one forward, which is what
sending the packet fresh would have cost. Packets addressed to this node, TTL 1
packets and packets this node never forwarded are dropped exactly as before.

This is not a progress rule. "Forward only to a node closer than this one" would
break chains, where the next hop is farther by definition; what a node adds is
memory of where it already sent a packet.

### What a routed packet costs at each hop

`_authenticated_peers` (one live link per identity, the best of them) runs for
every routed packet. A link's score decides only between two links to the **same**
identity, so the score is computed only when a second link to an identity shows
up; scoring every link on every call was most of the CPU forwarding used. On 120
nodes over eight processes the profile of one worker went from 32 s to 2.4 s in
that function, and the workers' CPU fell by about 16 % (three alternating runs,
noisy), measured while the mesh was still settling, 30 to 70 s after it was
built.

What a node costs once the mesh has settled is a different, much smaller figure.
At 30 nodes with about 20 links each, two minutes after the last join, an idle
node sends about two packets a second, all of them keepalives (0.2 KiB/s). The
first minutes cost far more: 29 KiB/s per node, of which about 19 are `FOUND_NODE`
answers (26 kB each, a post-quantum certificate chain per entry) and about 10 are
handshakes. A figure called "at rest" has to say how long after the last join it
was taken.

### A first handshake leaves by two neighbours (`_initiate_e2e_handshake`)

A first contact crosses relays this node has never measured, and a relay that
takes packets and drops them looks like any other until it has failed. So the
E2E handshake, and only it, is sent to a second neighbour as well, whenever the
first is not the target. Both copies carry the same `msg_id`; whichever arrives
second is dropped as a replay by the far end (`_is_seen`), and the relays on the
way see two independent walks. A direct link to the target gets the one copy.
Measured on 100 nodes with 20 % relays dropping everything: 209 of 240 first
contacts within 8 s against 192, and 16 retries against 64 (BUGSVULNS 102). It
makes a bad relay cost a copy instead of `_E2E_RETRY_INTERVAL`; it does not find
the relay.

### A return path learned from traffic (`_route_hints`)

XOR proximity is only a **hypothesis** about an overlay we have not finished
learning; the link a packet just arrived on is **proof** that it carries traffic
from that source. Routing a reply by a fresh greedy guess, while the request's
own path is right there, used to send `FOUND_NODE`/`ECHO_REPLY`/E2E ACKs into a
dead end.

- `_learn_reverse_path(peer, packet)`: after the validation gates (`msg_id`
  verified, not a duplicate, link authenticated), we note
  `packet.src_id → ingress peer`. A peer reachable **directly** gets no entry
  (the direct link is already the shortest).
- `_route_candidates` puts that first hop **at the front**, unless a direct link
  to the target exists or a first hop has been measured towards it — those win. The
  rest of the list (neighbours
  sorted by XOR) follows, so a send that fails keeps walking down the list.
- Bounded (`_ROUTE_HINT_MAX = 256`, FIFO eviction) and dated
  (`_ROUTE_HINT_TTL`).
- **Self-repair**: `_forget_route_hint(target)` as soon as a routed request goes
  unanswered (`_kad_query_node`, `_dht_find_value_at`, `_dir_find_at`,
  `_routed_ping`); `_forget_hints_via(peer)` when a link dies. A first hop that
  stops carrying — or that lies to attract traffic — costs one request timing
  out, and then disappears.

An accepted attack surface: an authenticated peer can forge `src_id` to attract
our traffic towards a target and drop it. They gain nothing they did not already
have: the hint only **reorders peers that are already authenticated** (never an
unauthenticated hop), it does not override a direct link, it is bounded, dated,
and erased at the first silence. A relay chosen by XOR could already drop
traffic the same way.

Consequence: `A → X across the whole alphabet` works for **everything** —
messages, ping, content-addressed DHT, pseudo directory — even if A and X cannot
connect directly (remote / NAT). Requests (`_kad_query_node`,
`_dht_store_at`/`_dht_find_value_at`, `_dir_store_at`/`_dir_find_at`) address the
packet to the target `node id` and go through `_route_outbound` (direct if
adjacent, multi-hop otherwise); replies (`FOUND_*`) are routed back to the
seeker. For **liveness**, `console_ping_node` sends a routed `ECHO_REQUEST` and
measures the RTT (`_routed_ping`); the `via` field is `direct` or `route`. E2E
additionally requires a **shared trust root** between the ends (routing reaches
the target, authentication wants a shared anchor).

## Content-addressed DHT (`dht.py`)

- `ContentStore.put(key, value)` **refuses** if `key != sha256(value)[:20]`
  (`content_key`). → a peer can never store arbitrary data under a chosen key:
  classic DHT poisoning is closed by construction.
- Bounded: `_MAX_ENTRIES = 8192`, `_MAX_BYTES = 32 MiB` (`dht_max_mb`). Full, it
  evicts from **the source holding the most** (of bytes or of entries, whichever
  bound it is nearer), its oldest first. What has no source is this node's own,
  and competes only past half of the store: a flood of STOREs pushes out itself.
- `put(..., keep=True)` with a `keep_dir` writes the value to
  `<keep_dir>/<key>` at the next `flush()` (it ends in `fsync`: a writer thread's
  business). Read back, it is checked against its key like any value; one that
  does not match is no answer and is removed. 64 MiB, oldest first.
- Replication: `_DHT_K = 6` nearest nodes (STORE/FIND_VALUE).
- Use: sharing applications (`app_package.py`, see the raw-DHT appendix of
  [`Docs/AppStore/guide`](../AppStore/guide#appendix--raw-dht-package-exchange-advanced-unsigned)).

## Public/private per-app DHT (`app_dht.py`)

An application overlay above the content-addressed store, without weakening its
anti-poisoning (it is still the *framed* value that is hashed and stored). Every
value is `app_id(8) ‖ flag(1) ‖ body`:

- **A namespace per app.** The `app_id` is the one the node holds for the
  authenticated session — **the app does not declare it**. A reader only accepts
  a value whose framed `app_id` matches its own: two apps never read each other,
  even knowing the other's content key.
- **Public** (`flag=0`): `body = content` in the clear → any instance of the
  *same* app, on any node, reads it ("all the nodes").
- **Private** (`flag=1`): `body = nonce(12) ‖ AES-256-GCM(content)`, encrypted by
  the **node** under a key supplied by **the app** (16/24/32 bytes; AAD =
  `app_id ‖ flag`). Only instances that also hold the key can read. The node does
  the DHT crypto; the app owns the content, the key, and its distribution
  between nodes. Symmetric AES-GCM = post-quantum.

Node API: `app_dht_put(app_id, content, enc_key?) -> key` /
`app_dht_get(app_id, key, dec_key?) -> content | None`. From an external app,
the same operations through the connector (`ConnectorClient.dht_put/dht_get`,
with the `app_id` coming from the session — see `Docs/DataConnector/guide`).
Content bounded by `MAX_CONTENT` (≈ one DHT value). The app keeps its own index
of content keys.

## Pseudos: the directory and the gossip (`pseudo.py`, `pseudo_dir.py`)

A node's identity is its `NodeID`. A **pseudo** is the changeable label beside
it: freely chosen, freely changed, and **not unique** — several nodes may wear
"alice". Nothing the network decides ever depends on one; wherever a pseudo is
shown, the id is shown with it.

### The form is part of the protocol (`pseudo.py`)

`canonical()` defines the one accepted spelling: NFC, no character in a `C*`
category (control, format, surrogate, private-use, unassigned — this is what
removes zero-width and right-to-left characters), only `U+0020` between words,
single-spaced, no edges, at most **50 characters**. A receiver re-derives it and
**refuses anything else**: the gap between what was sent and what renders is
exactly where impersonation lives, so a non-canonical pseudo is treated as
hostile rather than tidied up (see `security.md`).

`fold()` derives the search key — case- and accent-insensitive, so `jose` finds
`José`. It is only ever a key; it never replaces what is displayed.

### The claim (`pseudo_dir.py`)

```
claim = version ‖ ts ‖ pubkey ‖ pseudo ‖ ML-DSA signature
signed over  "nmesh-pseudo-v2" ‖ node_id ‖ ts ‖ pseudo
key   = sha256("nmesh-pseudo-v2" : term)[:20]   for each term the name is filed under
```

- The **node id is derived from the claim's own `pubkey`**
  (`NodeID.from_public_key`), and the signature is verified under that pubkey. A
  claim can therefore only bind a pseudo to **its author's own** id — mapping
  "alice" onto a victim's id is impossible, the same closure of
  poisoning/impersonation as the content-addressed store.
- The receiver **recomputes the keys** from the claim's pseudo → filing it under
  an unrelated key is impossible. There are several of them, because a hash of a
  whole name cannot answer half of one: a claim is filed under the whole folded
  pseudo **and under each word's prefixes** (`pseudo.key_terms`, `dir_keys`), so
  a lookup for `ali` lands on a key `Alice Ada` was stored under. Those are
  exactly the matches `rank_folded` calls EXACT, PREFIX and WORD; CONTAINS has
  no key, because you cannot hash the middle of a word, and the local book still
  finds it.
- `ts` only moves **forward** per node id, so a relay replaying an old claim
  cannot roll a name back to one its owner abandoned. A rename inside the same
  second still advances it (`set_pseudo` uses `max(now, previous + 1)`).

### Two planes, one book

`PseudoBook` holds every verified claim, indexed by node id (what is this node
called?) and by directory key (who is called this?). Bounded **in entries and in
bytes** — a claim is ~5.3 kB of ML-DSA, so a count-only bound would still be a
memory-exhaustion vector.

- **Gossip** (`PSEUDO_ANNOUNCE`, a direct type re-stamped at each hop) spreads a
  claim to everyone reachable, and a freshly authenticated peer is caught up
  once ([below](#catching-a-new-neighbour-up-meshcatchuppy)), ours first.
  Re-gossiped **only when the view
  changed**, so the epidemic terminates on its own. It is what makes a search
  instant: ranking names you already hold costs nothing and answers as somebody
  types.
- **The keyed directory** (`DIR_STORE` / `DIR_FIND` / `DIR_FOUND`, replicated to
  and queried from the `_DIR_K` nodes nearest each key plus our direct peers)
  covers the rest: a name — whole **or partial** — whose owner sits beyond the
  gossip horizon.

Both planes are bounded and rate-limited per ingress link, and both charge a bad
claim to the peer that sent it (`security.md`).

**Filing happens on its own.** `_directory_loop` publishes this node's claim
`_DIR_FIRST_PUBLISH` after start, again whenever the name changes or a peer
comes up, and then on a slow `_DIR_REPUBLISH` sweep. The sweep is not
belt-and-braces: the `_DIR_K` nodes closest to a key move as the mesh does, a
holder restarts, and a node that published before it had a single peer published
to nobody. One publish reaches at most `_DIR_PUBLISH_MAX` nodes across every key
the name has — a node that receives the claim re-derives all of them, so
reaching a node once is reaching it for every term.

**A lookup is bounded** (`_DIR_LOOKUP_BUDGET`, and `_DIR_LOOKUP_ROUNDS` of
Kademlia rather than the full ten): it is asked while somebody watches a search
field, and it returns what it has rather than timing out. A partial answer is an
answer; a timeout reaches the caller as "the node is unavailable", which is how
a slow directory used to read as a broken one.

Node API: `set_pseudo` / `pseudo` / `pseudo_of(id)`, `find_pseudo(query)` (local,
ranked, instant), `search_pseudo(query)` (the same, widened by one directory
lookup), `publish_pseudo()` (file our claim under every one of its keys),
`lookup_pseudo(pseudo)` (network-wide, whole or partial). From an app:
`ConnectorClient.my_pseudo` / `lookup_pseudo` / `pseudos_of` / `refresh_names` —
all **read-only**, because the node's name belongs to whoever runs the node, not
to an app holding a connector token.

### Who is kept, and who is answered with (`dht.SignedBook`)

Identities are free, so a signature says who speaks and nothing about how many
of them there are. Both books share one policy, and it takes two arguments: the
**source** of a record (whose link, or whose answer, brought it) and a **rank**
the node gives (`CHOSEN`: ours, linked, or picked by the operator; `KNOWN`: a
member; `ASKED`: came in answer to a question of ours, so whoever answered chose
it; `STRANGER`). Without them a book is a plain LRU of strangers.

- **Full**, a book evicts the lowest rank first, then from the source that
  brought most of it, then what has been quiet longest. A record heard again
  counts as still standing, and one brought by its author's own link is charged
  to its author.
- **Coming in**, one source may bring `_ADMIT_BURST` new records about strangers
  and then one per `_ADMIT_EVERY`. What is refused is not passed on either. Its
  author files it again, and a lookup (`asked=True`) is never refused. A record
  already held may be replaced by a newer one once per `_ADMIT_EVERY` whatever
  its source has spent: a crowd on one link must not freeze the others' names.
- **Going out**, at most eight records answer one key. All those held are
  considered, at the time of asking: by rank, the whole name before a prefix, one
  source after the other, one release once. The last `_OPEN_SEATS` are drawn at
  random among all the rest, so no crowd hides a record for ever. A local search
  cuts its list the same way.
- One node holds at most `_MAX_PER_NODE = 32` package records, which is all it
  re-files itself.

The rank never asks for a certificate chain: a version 2 member has none.

What a node published or installed is kept on disk and served (`ContentStore`,
`keep=True`). It stops being kept when nothing here points at it any more: an app
removed, or a version replaced (`MeshNode._let_go`), minus the parts another app
is made of too. An app this node published itself stays on offer when its
installed copy is removed.

### Asking (`dht.ask_all`, `dht.Merge`)

A question goes to several nodes at once and **each answer is taken as it
comes**. It ends when all have answered, one second after a majority has (three
at least), or when the budget is spent; a node that never answers delays nobody
for longer than that and takes no other answer with it. The Kademlia lookup for
closer nodes runs beside the questions to those already known, never before
them, and the one second only starts once it is done and its nodes are asked:
otherwise three quick empty answers hide what the nearest nodes hold. Among the
answers the newest record about each thing wins, whatever order they came in,
and one older than what our own book holds about the same node is left out.

## The package directory (who publishes what)

Same shape again, different subject, and deliberately so: a **signed record** in
which a node says one thing about itself — *I hold this release of an app and I serve it*
— filed under keys derived from what it signed. `src/pkg_dir.py`, `PKG_STORE` /
`PKG_FIND` / `PKG_FOUND` / `PKG_ANNOUNCE`, feature name `pkgdir`.

```
record = version ‖ kind ‖ flags ‖ ts ‖ node_pub ‖ name ‖ pkg_version
         ‖ notes ‖ release_key ‖ src ‖ node_sig
         [‖ signer_pub ‖ signer_sig]                    when FLAG_PUBLISHED
node   signs  "…-v2:hold:" ‖ node_id ‖ kind ‖ flags ‖ ts ‖ name
              ‖ pkg_version ‖ notes ‖ release_key ‖ src
signer signs  "…-v2:sign:" ‖ node_id ‖ signer_id ‖ release_key
keys   = sha256(domain : "node:" ‖ node_id)[:20]            — what this machine offers
         sha256(domain : "rel:"  ‖ release_key)[:20]        — who can serve this release
         sha256(domain : "name:" ‖ term)[:20]  per term     — who offers this name
```

- `release_key` is a **DHT content key**: the signed descriptor the record points
  at (`app_package.py`). The record is
  small enough to travel in a directory reply; the descriptor and the package
  itself move on the paths that already existed. The `rel:` key is derived from
  it, so **who can serve a release is a routed lookup** — which is what makes a
  fetch work with no publisher to fall back on.
- `src` is a digest over the package's **code with its documentation left out**
  (`pkg_dir.source_digest`), so "do these publishers agree on the code?" is
  answerable before anything is downloaded. It never replaces the content hash:
  an install still verifies every byte against the descriptor the operator chose.
- `kind` is `app`. `core` was the node's own program in version 1: parsed, never
  kept ([`updates.md`](updates.md#the-messages)). `FLAG_PUBLISHED` says the node
  also holds the key that signed the release, and carries the proof: a second
  signature naming **this node**, so it cannot be lifted onto anybody else's
  record. Without it the record still means the bytes can be had from here —
  which is all a fetch needs, and no claim about them.
- **Recommending is holding.** A node files a record only for a release it
  actually has, so the set of records under a release is the set of machines
  that can serve it. Installing files one too, which is how a release stays
  reachable once nobody in particular is serving it.
- A node id is `sha256(pubkey)[:20]`, so a details page asks "what does this
  machine offer?" with nothing but the id already on the screen.

The book (`PackageBook`) keeps the highest `ts` per (node, kind, folded name),
bounded in entries and in bytes, and keeps the equivocation proof when one node
offers two different releases of one package at one instant. Filed and
re-filed by the same `_directory_loop` as the pseudo claim.

### Watching an app

`src/subscriptions.py` names apps to watch; `src/app_publishers.py` holds the signing
keys the operator pinned, each taken from a record it proved it signed
(`trust_package_signer`), never from a packet. A pinned key's records come first, and
its signature counts. `_app_watch_loop`, every `update_check_minutes` and whenever a
subscription changes:

- asks the directory by name for each watched app and notes a new version;
- installs those allowed to install on their own, when enough keys the operator
  **chose** signed the same `src` (`_package_agreement`: endorsed keys, plus the pinned
  signer of this record). With a quorum above one, `src` is computed again from the
  bytes that arrived;
- never installs on its own what a node signed after contradicting itself, nor a release
  no newer than the one installed: this book is in memory, and an old record is still
  validly signed after a restart.

A pinned key is believed for **every** watched name, not only the app it was pinned from.
What installs is the record that was checked, not the one filed over it meanwhile, and a
person can name the release they were shown (`packages.install`, `release`). A record
whose name, version or signer is not its descriptor's is not followed. A node's own
record always moves by a second at least, so that two versions published at once are not
a contradiction.

The node's own program is not watched here ([`updates.md`](updates.md)). What an operator
does with this: [`../AppStore/guide`](../AppStore/guide).

## Target-neighbourhood maintenance and recovery at startup

A node does not survive a sparse neighbourhood: it actively maintains a **group
of neighbours** chosen by XOR distance (the only criterion for keeping the
table), and can reach any node-id by relaying through its neighbours and the DHT
even with no common direct peer.

### The two regimes (`_maintain_neighbors`)

The cycle runs every `_NEIGHBOR_REFRESH = 30 s` (at startup through `start()`,
then in a loop); one that turns up nothing new doubles the wait, up to
`_NEIGHBOR_IDLE_MAX = 300 s`, and an event may shorten it to no less than
`_NEIGHBOR_MIN_INTERVAL = 5 s`. What it does depends on what we already hold:

- **Searching** — while the node holds **fewer than `_NEIGHBOR_FLOOR = 3` live
  authenticated links**: a `kad_lookup` on its own id to refresh its
  neighbourhood, then a directed dial of the `_NEIGHBOR_TARGET = 5` XOR-nearest
  entries it has no session with (`_connect_routing`). It is a
  directed dial, not a broadcast.
- **Quiet** — as soon as `_NEIGHBOR_FLOOR` links are held *and the leaf set is
  linked and unchanged* (below): no lookup, no dial, bar promotions and fingers. A
  node searching for its own id forever is nothing but traffic, and a mesh that
  never settles is a mesh an adversary can keep busy. Losing one of the three
  links (`_drop_failed_peer`, keepalive) restarts the search immediately.
- `force=True` (join/`bootstrap`) imposes a full searching cycle whatever we
  already hold: a fresh table has to fill up.

### The leaf set: a node is linked to its nearest neighbours (`_LEAF_SIZE`)

Greedy forwarding ends at the node nearest the target, and a lookup finds a node
through the nodes near it. Both rely on every node being linked to the nodes
nearest it in id space and known to them. The maintained set used to be three
links of whatever kind (`_NEIGHBOR_FLOOR`), which the join gave by luck, and
measured on 1000 nodes the true nearest neighbour was linked 54 % of the time
(BUGSVULNS 109).

Each cycle takes the `_LEAF_SIZE` nearest nodes in the routing table. If they
are not all linked, or are not the ones of the last cycle, the cycle is a
searching one (a lookup of our own id, then a dial of whatever is missing); if
they are, the node is quiet. An entry that refused `_LEAF_GIVE_UP` dials is not
waited for, nor is one that is never dialled. The cycle interval stretches while
nothing changes, as before.

### Links are spread over distance, and a lookup does not buy one (`_finger_candidates`, `_UPGRADE_LINK_SOFT`)

Greedy forwarding picks the neighbour nearest the target, and only makes
progress when every distance band that has nodes in it holds a link; otherwise a
packet reaches the node nearest the target *among our neighbours* and stops. A
band is the bit length of the XOR distance to us.

* **Spread.** In the quiet regime too, each cycle dials the most recently seen
  identity of up to `_FINGER_DIALS` bands that hold fewer than `_FINGER_LINKS`
  links, farthest band first. An identity in its retry back-off
  (`NEAR`), or that is never dialled, is skipped, or a band with one unwilling
  node in it is never filled. A hostile routing table costs one bounded cycle.
* **No link by lookup.** `_maybe_upgrade_path` used to run for every routed
  packet sent through a relay, so every lookup ended in a handshake with the
  node it asked about and the mesh became a full mesh (BUGSVULNS 108). Past
  `_UPGRADE_LINK_SOFT` links, a packet that is not a conversation only buys a
  direct link to a node nearer than the least near of the maintained
  neighbours.

At rest on 240 nodes: about 3 packets per second per node and 25 to 30 links,
against 20 packets per second and a full mesh before.

### Links nobody needs are closed (`_prune_idle_links`, `LINK_RELEASE`)

An open link costs a probe each way every twenty seconds, and nothing used to
close one. On 1000 nodes the idle traffic of a node was 36 links and 3.6 packets
per second, all `PING` and `PONG` (BUGSVULNS 110). What a node holds for good is
its structure: the leaf set (`leaf_size`, the nearest nodes) and `finger_links`
links in each band of distance, the oldest. The others are closed after
`link_idle_minutes` without a conversation on them (`peer.last_used`, touched by
`DATA` and the E2E handshake, sent, received or relayed; keepalives and lookups
do not count), two per keepalive sweep.

Left alone: a node we hold several links to (a bundle), relay-only and probe
links, the last `max(_NEIGHBOR_FLOOR, leaf_size)` links, a node whose leaf set
we probably belong to (fewer than `leaf_size` nodes in our table nearer to it
than we are), and a node that redialled after we closed (`peer.peer_wants`,
remembered `_PEER_WANTS_TTL` in `_idle_closed`, bounded). A closed link is not
chased by the side that closed it, and a peer that announced `linkrelease` is
sent `LINK_RELEASE` first so that it does not chase it either. Without that
message the far end saw a loss, redialled, and the pair cycled: measured as
0.05 handshakes per second per node, 5 KiB/s against 0.4 before pruning.

The three numbers are on the energy and performance bar (`power.py`): from four
near neighbours, one link per band and two idle minutes at the frugal end, to
twelve, three and never closing at the other. Measured at rest on 1000 nodes,
after the settling time: 15 links per node and 1.7 packets per second (0.22
KiB/s), against 28 to 36 and 3.6 (0.38 KiB/s).

### Promoting a node seen in transit

The maintained set (`_neighbor_slots`) = the `_NEIGHBOR_FLOOR` nearest live
links; its **interest bound** (`_neighbor_cutoff`) is the distance of the worst
of the three.

- `_learn_reverse_path` sees every routable packet go by: if its `src_id` is not
  already a peer and it is **strictly nearer** than the bound, it enters
  `_neighbor_watch` (`_note_neighbor_candidate`).
- The next cycle dials those candidates **even in the quiet regime**: once the
  session is up, the new one enters the set and the least interesting leaves it.
  The evicted link is **never cut by force** (it may carry application traffic or
  relay for others): it simply stops being guaranteed.
- Bounds and safety: `_neighbor_watch` is capped
  (`_NEIGHBOR_WATCH_TRACKED = 64`, oldest evicted), entries that became live or
  were passed are purged on every cycle (`_neighbor_promotions`, at most
  `_NEIGHBOR_TARGET` per cycle), and **observing never wakes the loop**: the
  `src_id` of a routed packet is not authenticated, so it must not drive our dial
  cadence. At worst it costs one backed-off attempt towards an identity that will
  then have to prove its key at the handshake (`NodeID` = hash of the DSA key).
- Back-off per identity: a node that did not answer waits longer before its next
  dial (`NEAR` in the book of wanted links, below).
- Networks with no direct peers: if we have no reachable neighbour entry, we fall
  back on `_kademlia_lookup` and then an ordered multi-peer send to up to
  `_ROUTE_SEND_FANOUT = 5` candidates chosen by XOR distance, with a shared
  deadline. A peer that fails does not bring the message down: we try the next.
  Total failure is picked up by background route acquisition (`_defer_route`),
  never by blocking the incoming link.
- A lookup **does not inherit another's verdict**. `_kademlia_lookup`
  deduplicates by target (`_pending_lookups`): if one is in flight it waits for
  it — but if the target is still not in the table at the end, it **starts its
  own** with the remaining budget. That other lookup began from a different
  shortlist at a different moment; returning its failure as ours means giving up
  on an id we never asked about. One retry only: if the slot has been taken in
  the meantime we return `False` — two nodes cannot chain each other forever.
- Last resort: a bounded iterative `_kademlia_lookup(target)`
  (`_KAD_LOOKUP_MAX_ROUNDS = 10`, `_KAD_LOOKUP_TIMEOUT = 3.0 s`) aggregates
  `FOUND_NODE` until it stabilises; the results feed `_connect_routing` and the
  routing table.

### One owner per node: the book of wanted links (`mesh/links.py`, `mesh/keeping.py`)

Everything the node dials in the background goes through one book and one loop.
There used to be five loops, each with its own list and back-off, and one node
could be dialled by several of them at once. `LinkBook` is pure: no socket, times
passed in. `LinksMixin` has the loop and the dials.

A node is wanted for any of five reasons, most urgent first:

| reason | who names it | attempts | nodes held | dials at once | what a dial is |
|---|---|---|---|---|---|
| `LOST` | a link died under us (`_note_node_lost`) | 0.5 s, doubling to 15 s for 2 min, then every 300 s | 16 | 8 | `_ensure_route_to` |
| `NEAR` | neighbour maintenance (`_dial_near`) | one per naming; 2 s doubling to 60 s between two | 128 | 16 | `_ensure_route_to` |
| `RESCUE` | the sweep: every link to it loses too much | 60 s doubling to 900 s | 16 | 1, then 5 s of rest | `_rescue_link` |
| `SECOND` | the bundle sweep: one link short | 10 s doubling to 900 s | 64 | 1, then 5 s of rest | `_open_second_link` |
| `MEDIUM` | `_look_at_media`: an address's `retry_interval` has passed | the medium's own cadence | 64 | 4, then 5 s of rest | that one address |

- **One dial per node**, whatever its reasons. `due` gives the most urgent reason
  of each node, and within a reason the fewest failures first. Each reason has
  its own places, so eight nodes that are switched off hold up nobody else;
  `_LINKS_MAX_IN_FLIGHT = 24` bounds them all together.
- **One attempt answers `LOST` and `NEAR` both**: they ask for the same thing.
- **The loop waits for no dial.** It sleeps until the next due time
  (`_links_wait`: never under `_RECONNECT_MIN_TICK`, never over
  `_LINKS_IDLE_MAX = 300 s`) or until something wakes it: a loss, a sweep, a dial
  that ended. Maintenance does wait for the dials it asked for, including one
  already under way for another reason, since its callers rely on it.
- **Who is never dialled** is one test, `_never_dialled`, asked when a node is
  named and again when it falls due: ourselves, a node banned from the network,
  one whose issuer took the membership back, one our own evidence calls suspect,
  one the operator told us to forget. The last holds until a link with that node
  comes up (it came to us, or an app of ours asked for it), and in memory only.
- **What was true when it was named is read again when it falls due**
  (`_no_longer_wanted`): the link recovered, a second one came by itself, nobody
  is using this node any more.
- **What outlives the want.** A link that comes up clears `NEAR` and `MEDIUM`, and
  ends the chase of `LOST` but keeps what it cost: lost again within `_LINK_LASTED`
  (30 s), it counts as one more failure, or a peer that answers and hangs up would be
  dialled twice a second for ever. While a node is chased, `NEAR` brings nothing
  forward. `RESCUE` and `SECOND` keep their back-off when they are dropped, or a
  link flapping round the threshold would buy a dial each time it crosses it; only
  a dial that worked clears it.

Locked down by `tests/test_links.py`, and by each reason's own tests.

### Getting back a node whose link just died (`LOST`)

Maintenance answers a different question from "the node I was talking to has
gone". It dials to *hold three links* and to promote an XOR-nearer identity —
the node carrying a conversation is usually neither, so its link going away
produced **no dial at all**. The media's own retries are off by default
(`retry_interval` is 0) and on-demand routing only wakes when an app sends again.
A conversation therefore stayed dead until somebody typed into it.

So an **established link lost involuntarily** puts its node in the book, to be
chased hard and then patiently:

- **What is chased is the node, not the link.** A node reached over two media
  has lost nothing while one of them stands (`_link_to(node_id, exclude=peer)`),
  and one entry covers every way back there is: `_ensure_route_to` works down
  every address we hold and then tries a hole punch.
- **The cadence: a ladder, then a heartbeat** (`LinkBook.ended`).
  Inside `_RECONNECT_WINDOW = 120 s` the first attempt is
  `_RECONNECT_FIRST_DELAY = 0.5 s` after the loss (a socket still closing is
  not dialled) and the gap doubles per failure to
  `_RECONNECT_BACKOFF_MAX = 15 s` — the shape of "it might be back any second
  now". Past the window it is one flat `_RECONNECT_PATIENT_MAX = 300 s`: two
  minutes of failed attempts have already established that this node is not
  coming back in a hurry, and what it is owed after that is persistence, not
  urgency. Flat, and deliberately **not the same ladder continued**: an attempt
  count stands in for elapsed time only while attempts are cheap, and a dial on
  `_RECOVERY_TIMEOUT` is not, so the count at the end of the window says how
  expensive the dials were rather than how long we have been trying.
  The delay is counted from **after** the dial returns, not before it: a dial
  takes seconds, and a delay counted from before would already have expired on
  arrival — a backoff that exists on paper only.
- **The budget is the recovery one, not the on-demand one**
  (`_RECOVERY_TIMEOUT`, see
  [`transports.md`](transports.md#a-recovery-dial-is-not-an-on-demand-dial)).
  This is the difference the console's button had over every automatic path,
  and it was never a better idea about which address to try.
- **Where a loss is noticed.** `_reap_peer` (the receive loop exited),
  `_drop_failed_peer` (a send failed) and `_reap_silent_links` (probes stopped
  coming back) all call `_note_node_lost`. The silent-link sweep removes every
  dead link from `_peers` *before* judging any of them: two dead links to one
  node would otherwise each see the other still listed and call the node
  reached.
- **What is never chased.** A link we cut ourselves — tarpitted
  (`peer.tarpit_until`) or cut for noise (`_malformed > _MAX_MALFORMED`) —
  because dialling it back undoes the cut *and* tells it what we noticed, which
  is the one thing worth taking away from it (see
  [`security.md`](security.md)). Nor any node `_never_dialled` refuses: enforcing
  a revocation tears its links down through the same reaper a dead socket uses,
  so without that test revoking a node would have dialled it straight back. What
  the crowd says is deliberately not asked, since accusations that could stop us
  reconnecting would let anybody able to speak keep two nodes apart. Nor a
  `probation` link: it is not this node's link to that node.
- **Bounds.** A peer disconnecting is what starts this, so on top of the book's
  own bounds an identity **already in it keeps its schedule**: a fresh loss
  extends the window but never re-arms the backoff, or a peer that connects and
  drops would buy a dial per drop (gotchas §12: no loop driven by what a peer
  does may run flat out). The wait for a hole punch is capped at
  `_PUNCH_WAIT = 10 s`.
- **When it ends — and it is not when the window does.** A link comes up, by our
  dial, by theirs or by any other path (`_link_came_up`); or there is no longer a
  reason to want the node (`_stop_wanting`): the operator forgot it, or a
  revocation or a ban is being enforced, which drops the entry *before* tearing
  the links down. `_stop_wanting` ends a dial under way too.
  The **end of the window used to be a way out too, and was a hole**: the
  identity left the book into the care of retries no stock node makes
  (`retry_interval` is `0` on every transport), so a peer that came back four
  minutes later stayed unreached until somebody pressed the console's "retry
  every address" by hand. That is an operator standing in for self-repair. The
  chase now slows down instead of stopping — sixteen identities at one dial per
  five minutes is a cost that does not grow, and it is the whole price of being
  ready for a node that vanished for an afternoon.

### This machine changed network (`_network_moved`)

The ladder is for the far end's silence. When **we** are what moved it is the
wrong clock: the entry may be five minutes from its next attempt, on addresses
that would answer now. So a change on our own side — our interface addresses or
their order (the default route's comes first), the public address in front of
them, or a wake from a sleep long enough to end the links — does four things:

1. **Ends the links that ran from an address we no longer hold**
   (`ip_utils.link_stranded`), which would otherwise look alive for over a
   minute. Each link records its address as it comes up (`_Peer.local_source`);
   a socket bound to every address is judged on where its packets to that peer
   leave from. The question is asked by *binding* to the address, and only a
   plain "no such address" ends a link: one that may still work is left alone.
2. **Lifts the suspension of private addresses** (`forget_local_wrong`).
3. **Makes every lost or near node due now, at the bottom of the ladder**
   (`_links_moved`), and restarts the dials that set out from the old network.
   Only a change on our side does this: a loss a peer can cause still keeps its
   schedule.
4. For `_NETWORK_SETTLE = 15 s`, dials **in the order that makes sense from
   here**: a private address on no network of ours comes last, and no address
   holds up the next for more than `_NETWORK_SETTLE_DIAL = 3 s`.

Two changes the machine cannot see this way: moving between two networks that
give it the same address and the same public address, and a restarted far end
behind a link that still looks fine from here. Both wait for the probes.

Locked down by `tests/test_network_move.py` and, with real sockets and another
node switched off, `tests/integration/test_network_move.py`.

### Several nodes lost at once is evidence about *us*

Losing one node says that node went away. Losing `_LOSS_BURST_NODES = 3`
distinct identities inside `_LOSS_BURST_WINDOW = 20 s` says something none of
the three says alone: they cannot all have gone down together, so what moved is
**this machine** — a lease renewed, a VPN dropped, a resume on another network,
an interface that changed under the process. Every address we advertise is then
wrong and the ladder above is patiently dialling out of a hole.

`_note_loss_burst` counts it, and only over the population `_note_node_lost`
has already filtered down to genuine involuntary losses: a tarpit expiring and
a revocation enforced are this node cutting links **on purpose**, and counting
those would have a node re-probing STUN every time it cut an abuser. On a burst
it pokes the net monitor **urgently** (see
[`transports.md`](transports.md#address-discovery--reachability)).
Bounded twice, because a peer flapping its link is what can trigger it: `_LOSS_BURST_COOLDOWN = 60 s` here, and a floor of its own inside
the monitor.

Locked down by `tests/test_reconnect.py`.

## Routed paths: measured, not assumed (`routed.py`)

A direct link is probed, scored and replaced when it stops working. A **routed**
path — the same packet, addressed to the same id, handed to a different
neighbour — had none of that. `_route_candidates` picked a first hop by
`_route_hints` (whichever peer traffic from that id last happened to arrive
through), then by XOR distance. Both are guesses about topology, and neither
can see the failure that matters: a relay that accepts a packet and drops it is
indistinguishable from one that delivers it, because `peer.send()` returns
either way. Nothing noticed and nothing retried, so a node that had been
reachable a minute ago simply stopped answering — and the fix in the field was
to make a direct link by hand.

So a path is an object (`routed.Path`), and the same three questions are asked
of it as of a link: does it answer, how fast, how much does it lose.

- **How it is probed.** An `ECHO_REQUEST` addressed to the target and *forced*
  down one chosen first hop (`_probe_path` sends on that peer rather than
  through `_route_outbound`, which would pick a hop for itself and then the
  measurement would be about whatever it picked). The reply comes back by
  whatever route the far end chooses, so the number is "reach this id through
  this neighbour and hear back" — which is the question that decides whether to
  send down it, and the same bargain a PONG strikes for a link.
- **What gives up on one.** A **run** of `routed.DEAD_PROBES = 3` unanswered
  probes, never a share: the lifetime share of a path that worked for an hour
  and then broke cannot rise fast enough to notice, which is the whole of what
  this has to notice. `LinkQuality.expire` charges the unanswered ones, exactly
  as the keepalive does for links — without it the window only ever grows by
  answers and a broken path reads as a quiet one.
- **Giving up is remembered.** `SHUN_MIN = 60 s`, doubling to `SHUN_MAX`, per
  (identity, first hop). Otherwise the pass that drops a dead path re-opens it
  on the next one: what chose that hop has not changed and cannot, so giving up
  has to be remembered or it is a loop rather than a decision. A probe that
  answers forgives it.
- **What the send path does with it.** A direct link to the target still leads.
  Failing that, a first hop we have **measured** leads over one we guessed —
  and the guesses stay in the list behind it, as fallbacks.
- **What a routed packet buys.** Measured paths to its destination only when
  it is a conversation — DATA or an end-to-end handshake
  (`_CONVERSATION_TYPES`); a lookup addressed to a node only to ask it about
  somebody else is not one. A direct link (`_maybe_upgrade_path`: a dial on
  every known address, then a hole punch) for any routed packet — a lookup
  answered through a relay is how two nodes that only share that relay come to
  hold a link — **except towards an id known to be gone** (`is_silent`). And a
  lookup no longer asks such an id because a peer still names it in an answer.
  Before both, every lookup that named a node gone for hours bought a dial on
  all its addresses, a punch and three path probes, every few minutes.
- **One relay per conversation, held** (`_route_lead`, `route_hold_minutes`,
  default 10). The measured paths are standbys; one of them carries the
  traffic for the hold, then the node moves to another healthy one — a relay
  that keeps a conversation for ever sees all of it. A relay that stops
  delivering (dead, or losing past `_LOSS_RESCUE_SHARE`) is left at once,
  whatever the hold says, and with nowhere else to go the hold is renewed. Each
  move is a line in the log and the activity feed ("rotated", "failover"), and
  the map draws the relay held, not the one the last packet *from* there came
  by — that is the far end's choice, and drawn as ours it changed with every
  packet. The hold is one of the settings the energy bar moves: an hour at the
  frugal end, ten minutes by default, zero at *Maximum*.
- **Bounds.** The book is bounded on both axes (`MAX_TARGETS = 16`,
  `MAX_PER_TARGET = 3`) and follows what the node is actually *talking to*
  (`note_interest`, `INTEREST_TTL = 300 s`) rather than what it has heard of. A
  pass costs `_PATH_PROBES_PER_PASS = 4` probes with a `_PATH_FLOOR` between
  passes, and the loop waits on there being a warm identity at all.

### MRLO and HMLO

`mlo.Bundle` is written over opaque keys, and a path is as opaque as a link. So
a bundle member is simply *a way to reach an identity*, of which there are two
kinds, and the bundle never learns which is which: it reads `recent_ms`,
`recent_loss` and `recent_probes` off both, and `node._member_peer` turns
whichever it picked back into a link to send down.

- **MRLO** — several measured routed paths to one identity carrying its traffic
  together, with no direct link at all. Only with `route_hold_minutes` at 0:
  spreading over relays changes the way there with every packet, so by default
  one relay is held instead (above).
- **HMLO** — the hybrid: a direct link and a routed path measured at the same
  time. If they are within one skew of each other the bundle spreads traffic
  over both; if they are not — usually, since a routed path crosses more hops —
  the routed one stays measured and ready, and **losing the direct link costs a
  turn of the send order rather than a reconnect**. That is the part that does
  not need MLO enabled at all: `_route_candidates` already orders direct first,
  then measured first hops, and `_send_to_candidates` walks the list.
- **What a healthy direct link is owed** is exactly one warm standby, probed on
  its own slower clock (`_PATH_STANDBY_INTERVAL = 60 s`) because nothing is
  riding on it. A direct link that is *failing* (`_link_is_failing`) is on its
  way out, and then the identity wants as many measured ways there as it can
  have, at `_PATH_PROBE_INTERVAL`.
- `_stripe` is keyed by the **target**. It used to read
  `peers[0].authenticated_id`, which is the target only while the head is a
  direct link to it — true of every bundle that could exist then, false of
  every routed one.

Locked down by `tests/test_routed_paths.py`.

## The size of a `FOUND_NODE` (a post-quantum constraint)

An ML-DSA-65 certificate weighs **~7.3 kB** (subject key + issuer key +
signature), so a chain up to a root is ~**14.6 kB**. Answering a `FIND_NODE`
with Kademlia's `k = 20` entries would be ~292 kB: far beyond a packet's 60 000
byte ceiling. `Packet.create` raised, the exception was swallowed by the receive
loop, and **no** `FOUND_NODE` ever left — from the fifth known certified node
onwards, every lookup on the network timed out silently.

The reply is therefore **budgeted**:

- `_EntryPacker(budget, known)` stacks the nearest entries while they fit inside
  `_FOUND_NODE_MAX_BYTES = 32 000`, and **shares certificates** through an
  indexed pool (every chain ends on the same network root: sending it once per
  entry doubled the packet). In practice ≈ 3 entries per reply instead of
  nothing at all.
- The pool stopped *one* answer repeating a certificate. Nothing stopped the
  **next** answer repeating all of them, and that was the largest single thing
  on an idle node's wire: 29% of every byte, the same 22 kB from the same peer
  at 8 s, 19 s and 105 s. A `FIND_NODE` now carries the fingerprints of the
  certificates the querier already holds, and the pool sends 18 bytes instead of
  ~7 300 for each of them (see `protocol.md`, "Naming a certificate instead of
  sending it"). Measured on a table of 8 certified nodes: **29 238 → 592 bytes**,
  and 9 entries where the budget used to fit 3 — so the lookup converges in
  fewer rounds as well.
- Entries **with no chain** are sent only for a node our own lists know as a member
  (`_may_be_v2_member`), and the receiver keeps one only if *its* lists know it too
  (`_handle_found_node`): in version 2 a membership is a document both hold, not a
  chain in the answer. Any other entry without a chain is skipped, since the receiver
  drops it. Chains are built as we go, so the budget also caps the
  CPU cost of a `FIND_NODE`.
- We **scan wider than k** (`_FIND_NODE_SCAN = 64`) to fill that budget: `k`
  bounds what we **return**, not what we **look at**. Usable entries are
  scattered through the table (a table learned by gossip holds many with no
  chain); limiting ourselves to the k nearest returned an **empty** reply as soon
  as those k had no chain.
- **The responder puts itself in the reply**, ranked by distance like any other
  entry. Kademlia classically excludes the responder (the seeker already knows
  it, they just talked) — false here: a `FIND_NODE` is **routed**, so the seeker
  may only reach the responder through a relay and never learn its entry. A
  lookup routed all the way to the **exact id being sought** then came back with
  that node's neighbours, the shortlist stopped progressing, and the lookup gave
  up one hop from an id it had in fact reached (`_kademlia_lookup` returns
  `routing.contains(target)`). The receiver still verifies the chain, when there is one, **and** that
  the subject of the first certificate *is* the entry's node_id: a relay cannot
  forge that entry.
- Fewer entries per reply = a few more rounds, never a dead lookup.
- `_query_allowed` limits `FIND_NODE`/`FIND_VALUE` per incoming link
  (`_QUERY_RATE_MAX` per `_QUERY_RATE_WINDOW`): these are the only tiny requests
  whose reply is enormous **and** routed towards an unverified `src_id` (a
  reflection lever). It is an **anti-flood valve, not shaping**: a peer's
  legitimate peak is around 66 per window (α × a lookup's rounds, flat as the
  network grows), and the bound is well above that. A bound close to normal
  traffic kills real lookups.

## Address propagation — a central invariant

**The goal**: *knowing a node ⟹ knowing the whole set of addresses it
announces*, so that routing can pick the best medium ("if A↔B is Bluetooth and
B↔C is Wi-Fi…").

### What exists today

- `advertised_uris()` = every listening URI expanded over the `_local_ips` of the
  families it listens on, over a discovered address **only while a live proof
  covers that address on that port**, and over what the operator declared
  (`public_address`) — see
  [`transports.md`](transports.md#which-addresses-are-ours-own_addressespy).
  **Link-local addresses are never expanded** (`fe80::/10`, `169.254/16`): one
  means something only with this machine's zone id, so a peer handed it could
  only fail to dial — once per address, and a host running containers has one
  per virtual interface. A concrete link-local listen URI is the operator's
  word and is kept. The rule is `ip_utils.advertisable_ips`, and the
  reachability descriptors (`ip_reachability`, which an invitation for
  the local network reads) apply the same one: two places that publish an
  address, one rule.
- **The order is the order peers dial in.** `local_ip_addresses()` puts the
  addresses the default routes leave from first and sorts the rest after them.
  Sorted alone, a host on `192.168.x` with Docker advertised eleven `172.x`
  bridges ahead of the one address its neighbours could reach, and every list
  that keeps eight dropped that one entirely.
- **What leaves is cut, and cut by medium.** A PING or a FOUND_NODE entry
  holds eight addresses (`_MAX_ADDRESSES`), while `advertised_uris()` expands every wildcard
  listener over every interface, one listener after another. `announced_uris()`
  (`ip_utils.announcement_order`) is what those bounded lists carry: the
  media take turns, in listener order, and within one medium a globally
  routable address or a configured name goes before a private one, the host's
  own order kept otherwise. Cut by position instead, a host with container
  bridges announced eight TCP addresses and no UDP one at all (`gotchas.md`, *Eight addresses,
  all TCP*). The console still shows the full `advertised_uris()`.
- The **PING carries `announced_uris`**; `_handle_ping` does
  `_routing.add(src, valid_uris, dsa_pub)` (a merge) and answers PONG.
  `_validate_uri` filters before adding ("reject by default").
- PINGs are sent: at `bootstrap()`, by the **keepalive loop** (~20 s,
  `_link_keepalive_loop`), **and on an address change** (targeted gossip, see
  below). `FOUND_NODE` also propagates known addresses. The PING doubles as an
  **RTT** measurement (see `_handle_pong`, surfaced in the console).
- Address discovery: `OBSERVED_ADDR` (a peer tells us the IP it sees us from),
  STUN, the public IP over HTTP → they feed `own_addresses.OwnAddresses`, one
  slot per source, then `_poke_net`.

### Address gossip on change (implemented)

When the announced set changes, we announce it **immediately** to recent peers
rather than waiting for the periodic keepalive:

- `_announce_addresses(reason)`: recomputes `announced_uris()`, **skips if
  unchanged** (`_last_announced` → no storm), otherwise sends a PING (which
  already carries `announced_uris`) to the **≤ `_ANNOUNCE_FANOUT` = 5**
  authenticated peers sorted by descending `last_seen`
  (`_recent_authed_peers`). Targeted Kademlia gossip: little traffic, fast
  convergence. It never raises.
- Triggers (`_announce_addresses_soon`, fire-and-forget from a sync context):
  `_on_network_change` (public/local IP), `_handle_observed_addr` (a new observed
  address), a public address configured, confirmed or withdrawn, and `add_listen` /
  `remove_listen` (which await it).
- The receiving peer, through `_handle_ping`, does
  `_routing.add(src, advertised_uris)` → it knows the new address. More distant
  nodes learn it lazily through a Kademlia lookup (`FIND_NODE`) — the normal
  Kademlia model.

An accepted limit: we push to our most recent **direct peers** (a PING is a
direct message). Wide diffusion stays lazy through Kademlia. A freshly
authenticated peer therefore does not *instantly* have all our addresses; they
arrive with the first gossip or keepalive. Do not write a hard dependency on
"an authenticated peer ⟹ all its addresses known at instant T".


## Gossip fan-out is bounded

The epidemic planes (`PSEUDO_ANNOUNCE`, `CATALOG_ANNOUNCE`, `PKG_ANNOUNCE`…) re-send to a **bounded random sample** of peers
(`_GOSSIP_FANOUT`), not to all of them. The terminating rule — re-gossip only
when our view actually changed — stops an announce circulating for ever, but it
does not bound the *width*: an adversary mints node ids offline, so every claim
it sends is genuinely new, and sending to every peer turned one accepted claim
into (peers − 1) transmissions of ~5.3 kB. An epidemic still covers a connected
mesh at this width; that is what an epidemic does.

The fan-out (`_fan_out`) waits for no link: each copy is left on its way out, and one
that has no room there is dropped and logged.

## Catching a new neighbour up (`mesh/catchup.py`)

Gossip reaches who is linked when it passes. A new link is told the rest: apps,
names, packages, revocations. Releases of the program are announced apart
([`updates.md`](updates.md#who-has-what)).

- **Each end first says what it holds**: HAVE (0x37), for each kind of record the
  first 8 bytes of the BLAKE2b of each, `_HAVE_NAMES` (1024) at most. The other sends
  what is not named, in the order worth sending: ours first, then the newest. Of names and of packages, at
  most `_CATCH_UP_BATCH` (48) go at once: a receiver reads 64 per ten seconds and
  drops the rest. What is left arrives by gossip, by a lookup or on a later link. A link
  that comes back costs a few hundred bytes; it used to cost some 360 kB each way.
- **Once per link.** The answer is a burst, so a second HAVE is dropped. One that does
  not parse is charged. The short names prove nothing and need not: records are
  verified on arrival as ever, and one made to resemble another hides only itself.
- **Negotiated** as `have`. A neighbour that did not announce it is sent everything,
  under the same cap.
- **Filing in the directory again** (`_links_grew`) waits until there are twice as many
  links as at the last filing. It used to run at each new link, and asks many nodes.
