# Scale: what grows with the mesh, and what must not

NMesh is meant to run on thousands of machines and more. A cost that grows with
the number of nodes in the mesh — per node, in CPU, memory, storage or traffic —
is a cost every node pays more of as the mesh succeeds, and the mesh stops
before it gets big. This document is the audit of that, one point at a time:
what each point costs as a function of the mesh, what bounds it, and what was
found wrong.

**Method.** For each point: the cost written as a function of `N` (nodes in the
mesh), `P` (links one node holds, ≤ `_MAX_PEERS`) and `D` (generations of
invitation between a member and its root); every table it fills and the bound
on it; a measurement on real nodes where the arithmetic is not enough
(a probe script first, then a test in `tests/integration`); a fix with a
test for anything that grows.

| # | Point | State |
|---|---|---|
| 1 | Membership chains and the routing answers that carry them | **fixed** in version 2 (a membership is one document); lookup end fixed |
| 2 | Links per node, and what probing them costs a relay | **fixed** (probe budget; links spread over distance and no link bought by a lookup, BUGSVULNS 108; every node linked to its nearest neighbours, BUGSVULNS 109) |
| 3 | Gossip planes (addresses, revocations, abuse, releases) | open |
| 4 | Distributed storage (DHT, names, package directory) | open |
| 5 | Per-remote-node tables | partly reviewed (below) |
| 6 | Relaying and routed paths | open |
| 7 | CPU of post-quantum verification | open |
| 8 | Persistence | open |
| 9 | Apps, console, metrics | open |

## 1. Membership chains

**Version 2: nothing grows.** A member shows an AUTHORITY and one MEMBER, or a GRANT
and an ADMIT, whoever let it in and however old the network is
([`network.md`](network.md)). A `FOUND_NODE` entry for a member needs no chain: the
receiver keeps it when its own list says that id is a member
(`_handle_found_node`), and the link proves the rest.

**Version 1, while it is accepted.** A certificate is signed by whoever let the
machine in, and that one's by whoever let it in: the chain to the root is `D + 1`
certificates of 7 275 bytes (ML-DSA-65: two keys and a signature).

| `D` | chain | bytes | what breaks |
|---|---|---|---|
| 1 | 2 | 14 550 | — |
| 2 | 3 | 21 825 | one entry per `FOUND_NODE` |
| 3 | 4 | 29 100 | one entry, at the edge of `_FOUND_NODE_MAX_BYTES` (32 000) |
| 4 | 5 | 36 375 | **no longer fits a routing answer** |
| 6 | 7 | 50 925 | **refused by every version-1 handshake** (`_ENTRY_CHAIN_MAX` = 6) |

Roots used to shorten these chains on request. That exchange was removed with
version 2; what was recorded for it is still read, so that a revocation reaches the
members below (`lineage.py`, [`security.md`](security.md)). Two things keep `D` from
growing: only the root, designated nodes and members ticked as hosts let machines
in, and a network closes version 1 once every machine is upgraded.

**What version 2 grows by instead.** Every node holds every member's document (about
3.4 kB each, 4 096 at most), every ban (4 608) and every COMMIT (4 096), and compares
a list of their names with each sealed neighbour every ten minutes. Past
`V2_MEMBERS` the table makes room by dropping documents; a member that shows its own
is still let in, but no node has the whole list any more. The tables are
bounded per signer as well (`src/mesh/constants.py`, `V2_*`).

`_FOUND_NODE_MAX_BYTES` was **not** raised for the chains: a simulated Kademlia mesh
(1 000 to 100 000 ids) finds its targets equally well with 3, 5, 8 or 20 entries per
answer — answer size is not what limits a lookup, and a bigger one only buys an
attacker more reflection.

What did limit it was the **lookup's end**. With tables as sparse as NMesh's
(it never refreshes a bucket) and a share of nodes offline:

| mesh | per bucket | offline | old rule, 4 rounds | Kademlia's rule, 10 rounds |
|---|---|---|---|---|
| 10 000 | 2 | 30 % | 64 % | 98 % |
| 50 000 | 2 | 30 % | 30 % | 96 % |
| 50 000 | 3 | 30 % | 62 % | 96 % |
| 50 000 | 2 | 50 % | 18 % | 66 % |

The old rule stopped when the closest id it *knew of* stopped changing — what a
round whose candidates were all offline does. `kad_lookup` now stops when the
closest node that *answered* did not improve and nothing left to ask is closer,
under `_KAD_LOOKUP_MAX_ROUNDS` = 10 (was 4); it costs 6–7 rounds on average in
the hard case, and ends as early as before in the easy one.
`tests/test_lookup_termination.py` runs the real loop against such a mesh
(70 % found under the old rule, ≥ 90 % now). Keeping buckets populated is the
other lever, left to point 3.

**Not a scale problem, recorded so it is not re-audited:** `_QUERY_RATE_MAX`
(512 per 10 s per ingress identity) is a flood valve, measured against a
legitimate peak of ~66 that does not grow with `N`. What it still allows a
hostile peer is ~1.6 MB/s of answers from one link — a matter for point 3 and
for the early-drop work, not for growth.

## 2. Links per node, and what probing them costs a relay

A node holds at most `_MAX_PEERS` = 128 **links** (not nodes). That is the
capacity a public relay gives the members behind NAT that depend on it, and
the ratio of public nodes to NAT'd ones has to respect it: a member that finds
its relay full is refused at the handshake and looks for another through its
neighbourhood.

Per link, measured on one relay with twenty leaves each holding a TCP and a UDP
link to it:

| state | relay, packets/s | relay, kB/s |
|---|---|---|
| leaves idle (slow cadence, 15–20 s) | 8 | 0.8 |
| leaves awake, before | 810 | 80 |
| leaves awake, after | 400 | 35 |

Idle costs nothing. Awake — somebody's console or app open on a leaf — every
link it bundles is probed ten times a second, and the relay answers each: its
cost grew with how many *other* nodes were being looked at, with nothing on its
side to bound it. At 128 links that was ~2 600 packets a second of probes.

**Fixed — a probe budget.** The fast floor a node offers rises with the links
probing it fast, so their answers stay under `mlo.FAST_PROBE_BUDGET` (200 a
second); `accord` takes the higher floor, so every peer follows without being
asked, and the floor never closes the fast range. A relay's probe load is now
~400 packets a second at most, whatever the mesh, and every bundle measured
stays active (`transports.md`, *A busy node offers a higher fast floor*).

Per-link memory is bounded by the media: a UDP link caps its reorder buffer at
`_MAX_REORDER_BYTES` (2 MiB) and its decoded queue at `_MAX_DECODED_BYTES`
(2 MiB), so 128 links are bounded at ~512 MiB in the worst case and far less in
practice. These are ceilings, not a baseline: the reorder buffer holds only
frames that arrived out of order, and the decoded queue only packets the
receive loop has not taken yet.

## 5. Per-remote-node tables (first pass)

`MeshNode.__init__` holds 89 containers. Every one keyed by something the network
chooses is bounded: the rate tables share `_gossip_allowed` (≤ `_MAX_PEERS`
keys), the E2E tables `_MAX_PENDING_TARGETS`, `_MAX_PENDING_PER_TARGET` and
`_MAX_E2E_SESSIONS`, the rest by their own `_…_TRACKED`/`_…_MAX`. Two costs to
come back to: `_gossip_allowed` and `_query_allowed` sweep their whole table on
every packet (≤ `_MAX_PEERS`, so bounded, but per packet), and `_MAX_PEERS` = 128
links is what a public relay can give the members behind NAT that depend on it.
