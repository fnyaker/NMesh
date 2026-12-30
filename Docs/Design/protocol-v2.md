# Protocol v2: invitations, encrypted links, the right to invite

**Status: implemented** in `src/proto2/` and four mixins of the node
(`src/mesh/{sealing,sessions,network,invites}.py`). How the code does it is in
[`../Architecture/links-and-sessions.md`](../Architecture/links-and-sessions.md) and
[`../Architecture/network.md`](../Architecture/network.md). This page is the format and
the reasons, corrected where the implementation settled something else; what it asks and
the code does not do yet is listed in §12.

It covers steps 2.1, 2.3 and 2.5 of the action plan and the invitation formats
of 2.2. Reference vectors and the code that made them are in
`tests/vectors/v2/`; an implementation, Python or Rust, is right when it
reproduces them. MUST, SHOULD and MAY have their usual meaning.

## 1. What it fixes

| Version 1 | Here |
|---|---|
| A code is proved to nobody in particular: a machine in the middle relays the proof, joins the real network and gives the joiner a false one | Both sides prove the code inside a key exchange bound to both identities (§5, §8) |
| The answer to a handshake can be replayed; the certificate chain and the issued certificate are not signed over | Everything each side sends is under one transcript, signed and sealed (§5) |
| The session key negotiated on a link encrypts nothing | Every frame is encrypted and numbered, and refused the second time (§6) |
| A session lost by one end is never repaired; a saved one can be replayed after a restart | Sessions live in memory only and are renegotiated on demand (§7) |
| Every member is a certificate authority | Only designated nodes invite and ban (§4) |
| Three wrong codes from a stranger lock every invitation | No lock at all: a guess is worth nothing (§8.5) |

### Adversary

Controls the network between any two nodes: reads, drops, reorders, injects,
replays, redirects. Records everything for a later quantum computer. May own
relays and some member nodes. May know an invitation after it was used or
expired.

Out of scope: hiding who talks to whom, when and how much; an adversary who
reads an invitation before its user redeems it (it is a bearer secret); a
compromised root key.

## 2. Notation and primitives

| | |
|---|---|
| `a ‖ b` | concatenation |
| `u8 u16 u32 u64` | unsigned, big-endian |
| `lp(x)` | `u32(len(x)) ‖ x` |
| `H(x)` | SHA-256 |
| `Extract(salt, ikm)`, `Expand(prk, info, n)` | HKDF-SHA256 (RFC 5869) |
| `Seal(k, n, aad, pt)` | AES-256-GCM; output is ciphertext ‖ 16-byte tag |
| `Sign(sk, ctx, m)` | ML-DSA-65 (FIPS 204) with the **context string** `ctx` |
| KEM | ML-KEM-768 (FIPS 203) |
| `KH(pub)` | `H(pub)`, 32 bytes: a key's full name |
| `ID(pub)` | first 20 bytes of `KH(pub)`: the NodeID, as in v1 |

Quoted labels are ASCII without terminator. v1 signs with the empty context, so
no v1 signature can be taken for a v2 one, nor the reverse.

Every parser MUST refuse trailing bytes, a length past the end of the buffer, a
fixed-size field of the wrong size and an unknown version, before any
cryptography. It MUST also refuse an enumerated value this document does not list
(only a `BAN` reason may be unknown), a repeated entry in a list, a
`member_days` outside 1..400, a root listed as a designated node, and text that
is not UTF-8. Fixed sizes: ML-DSA public key 1952, signature 3309; ML-KEM
encapsulation key 1184, ciphertext 1088. An encapsulation key MUST pass the
FIPS 203 modulus check.

`NET = KH(root public key)` names a network. A node belongs to one network.

Dates are Unix seconds. A document is expired when `now ≥ expires_at`; every
other limit given here is inclusive.

## 3. Finding out that the other end speaks v2

A server greets every accepted link with a v1 `CHALLENGE`, whose payload is 32
bytes of its choosing. A v2 server builds it as:

```
C = random(24) ‖ "NMESH2" ‖ u16 versions        versions bit 0 = this document
```

- A v1 client signs `C` like any challenge and notices nothing.
- A v2 client that reads `"NMESH2"` with a version it knows MUST use §5 on this
  link and MUST NOT send a v1 `HANDSHAKE` or `INVITE`.
- A v2 client that does not read it is facing v1 (§9).

**Why there and not in `CAPABILITIES`.** That record is unsigned: a machine in
the middle can strip a name from it. `C` is covered by both v1 signatures, so
removing the marker makes the v1 handshake fail instead of succeeding in the
old mode. A random v1 challenge carries the marker with probability 2⁻⁴⁸.

What remains is getting a valid v1 signature by other means, and there are two:
one recorded before the server was updated, and one obtained live, because the v1
`E2E_HANDSHAKE_ACK` signs `nonce ‖ ct ‖ pub` with a nonce the asker chooses, which
is the very format of `HANDSHAKE_ACK`. So during the mixed period the marker alone
does not stop an active attacker; `COMMIT` (§9.3) does. The name `link2` also goes
in `CAPABILITIES`, for display only: no decision may rest on it.

## 4. Who may invite and ban

### 4.1 Signed documents

Each is `body ‖ signature(3309)`, where the signature is
`Sign(sk, ctx, H(body))`. A document's name is `H(body)`: ML-DSA signatures are
randomised, so the signature is not part of the name.

| Document | `ctx` | Signed by |
|---|---|---|
| `AUTHORITY` | `nmesh2 authority` | the root |
| `MEMBER` | `nmesh2 member` | the root or a designated node |
| `GRANT` | `nmesh2 grant` | the root or a designated node |
| `ADMIT` | `nmesh2 admit` | the host that let the joiner in |
| `BAN` | `nmesh2 ban` | the root or a designated node |
| `LIFT` | `nmesh2 lift` | the root |
| `COMMIT` | `nmesh2 commit` | the node it speaks of (§9.3) |

```
AUTHORITY = u8 1 ‖ root_pub(1952) ‖ u64 epoch ‖ u64 issued_at
            ‖ u8 flags ‖ u16 member_days ‖ u8 name_len ‖ name (UTF-8, ≤ 64)
            ‖ u8 count (≤ 16) ‖ count × [ pub(1952) ‖ u8 status ‖ u64 retired_at ]
              flags bit 0: legacy_allowed (§9). Other bits MUST be 0.
              status 1 active (retired_at = 0), 2 retired

MEMBER    = u8 1 ‖ NET(32) ‖ issuer KH(32) ‖ subject KH(32) ‖ invite_id(16)
            ‖ u64 issued_at ‖ u64 expires_at
              invite_id is zero when no invitation is involved

GRANT     = u8 1 ‖ NET(32) ‖ issuer KH(32) ‖ invite_id(16)
            ‖ u64 issued_at ‖ u64 expires_at
            ‖ u8 count (1..16) ‖ count × host KH(32)

ADMIT     = u8 1 ‖ NET(32) ‖ H(GRANT body)(32) ‖ host_pub(1952)
            ‖ subject KH(32) ‖ u64 admitted_at ‖ joiner_mac(32)          (§8.5)

BAN       = u8 1 ‖ NET(32) ‖ issuer KH(32) ‖ subject KH(32)
            ‖ u64 seq ‖ u8 state (1 banned, 0 lifted) ‖ u8 reason ‖ u64 at
              reason, for display: 0 unspecified, 1 stolen, 2 replaced, 3 left

LIFT      = u8 1 ‖ NET(32) ‖ subject KH(32) ‖ u64 seq
            ‖ u8 count (1..16) ‖ count × [ issuer KH(32) ‖ u64 seq ]

COMMIT    = u8 1 ‖ NET(32) ‖ node_pub(1952) ‖ u64 seq ‖ u8 state (1 on, 0 withdrawn)
```

Every document held is kept on disk and reloaded, bans included.

### 4.2 Designated nodes

The root designates them by listing their keys in `AUTHORITY`. They invite,
renew and ban. The root always has the same rights without being listed. A
network SHOULD have at least two nodes able to invite, the root included; the
console MUST warn below two and MUST refuse the closing of §9.4 below two.

- **Order.** A node keeps the `AUTHORITY` with the highest `epoch`, on disk,
  and never goes back. Same epoch, different body: keep the greater
  `H(body)` and raise an alert, because the root key signed twice (a restored
  backup, or a theft). Every tie this section leaves open between two documents about
  one thing is settled the same way, by the greater `H(body)`, so that all nodes keep
  the same one.
- Before signing anything that carries an `epoch` or a `seq`, a node asks its peers
  for the highest one they hold and uses that plus one. Restored from a backup, it
  would otherwise sign what everybody ignores, while its own console shows a
  stolen machine as banned.
- **Retired**: what it signed with `issued_at ≤ retired_at` stays valid until it
  expires; it can sign nothing new. For a machine that leaves its office on good
  terms: it has no other privilege left, needs a `MEMBER` like anybody, signed
  when it retires, and can be banned. A retired key that turns bad can backdate,
  so the root drops it from the list as soon as its signatures are renewed.
- **Absent from the list**: everything it signed is void at once, bans included.
  For a stolen machine. Then, in this order: the console shows the members and
  bans that would fall and the operator picks the ones to keep; the root signs
  those again and spreads them; it waits for its peers to confirm; it publishes
  the `AUTHORITY`, **with a root `BAN` on the removed key**, which would otherwise
  remain an ordinary member.
- `AUTHORITY` does not expire: a root switched off for a year must not stop the
  network.

### 4.3 When a node is a member

`credential = u8 kind ‖ fields`, each field as `lp`:

| kind | Fields | The bearer is a member when |
|---|---|---|
| 0 legacy | v1 certificate chain | §9 only |
| 1 direct | `AUTHORITY`, `MEMBER` | `MEMBER.subject` is the bearer's key and it is signed by an authorised issuer, not expired |
| 2 provisional | `AUTHORITY`, `GRANT`, `ADMIT` | see below |
| 3 office | `AUTHORITY` | the bearer's key is the root or an **active** designated node |
| 255 joining | none | never; join mode only, sent by the client only (§8) |

*Authorised issuer* means the root, an active designated node, or a retired one
within its date. **The bearer's key is the one that signed the handshake**: a
credential proves nothing about whoever merely holds a copy of it.

**Order of judgement**, the same for a client and a server:

1. The bearer's signature over the transcript.
2. If the credential carries a valid `AUTHORITY` of this `NET` with a higher
   epoch, adopt it and pass it on, **even if the bearer is banned or its
   credential void**. A machine cut off by a thief's bans is thus freed by the
   first one that brings the root's decision. Never judge by an older one.
3. Recompute the bans that hold under it. A banned bearer is refused.
4. The credential, by the table. Failing that, **any valid `MEMBER` for the
   bearer's key that the verifier itself stores**: it is then accepted, and the
   verifier hands that `MEMBER` over, in `WELCOME` if it is the server, by `GOV`
   if it is the client. A machine whose certificate was signed by a node since
   removed, or that comes back after months, repairs itself this way.

A member keeps every valid `MEMBER` it receives from different issuers and
presents the one that lasts longest.

**Judgement is not made once.** Every link and session is judged again when an
`AUTHORITY`, `BAN` or `LIFT` changes something and when a credential expires; one that
fails is closed. One exception: a link that fails only because its issuer was
removed, the bearer not being banned, gets 60 s and an exchange of `HAVE` first,
since it may be the path by which the new `MEMBER` arrives. For the same reason a
node sends `MEMBER` before `AUTHORITY`.

Provisional: `GRANT` by an authorised issuer; `ADMIT` names that grant, is
signed by a host whose `KH` is in it, and that host is not banned;
`ADMIT.subject` is the bearer; `admitted_at` within `GRANT` dates, ten minutes
of tolerance either side; now before `GRANT.expires_at` + 30 days; a `GRANT` lasting more than 30 days is void, whoever
signed it; no `MEMBER`
known with this `invite_id` for another subject.

A provisional member has full use of the network. Its durable form is a `MEMBER`,
which **the issuer of the `GRANT` alone** signs by itself: it holds the key that
checks `joiner_mac` (§8.5), so it knows the person who had the code asked for this
very key, and it signs for one subject per `invite_id`, ever. A second one raises
an alert. It checks the MAC before any cap, so invented `ADMIT`s cannot crowd out
the honest one; it keeps `K_admit` until `GRANT.expires_at` + 30 days; the joiner
also presents its `ADMIT` to it directly. For a short code it also requires that
the host still be the root or an active designated node. That is where single use
is enforced for an invitation several hosts could accept. If the issuer is gone,
another inviting node signs only when its operator says so.

Until then the host's word is all the others have. A node accepts at most two
subjects per `invite_id`, first seen. So a host gone bad can bring in false
members, at most two in the eyes of any one node, until 30 days after the grant
ends; it cannot make them durable. That is why hosts are chosen (§8.4).

Whatever the credential, a bearer under an active ban is not a member.

`MEMBER` lasts `member_days` (365 by default, 1 to 400); one lasting more than 400
days is refused. From half its life the member asks any inviting node for a new
one (`RENEW`, §4.5); it is given if the present one is still valid and the subject
is not banned. An expired membership is not renewed: the way back is an
invitation. An issue date up to 400 days ahead of the judge's clock is accepted,
because a machine with a late clock must still connect; one further ahead makes the
document void there, and the refusal is not remembered. The price: a bad issuer can
post-date by that much the 400 days, and the 30 of a `GRANT`.

### 4.4 Bans

For each pair (issuer, subject) the highest `seq` counts; same `seq`, `banned`
wins. A subject is banned while **any** authorised issuer holds it banned. An
issuer lifts only its own ban. The root can lift any: `LIFT` names the (issuer,
`seq`) pairs it cancels, and cancels those and lower ones, never a later ban.
Per subject the `LIFT` with the highest `seq` counts, so it repeats the pairs of
the previous one that still matter. The root's own ban is not named there: it lifts
that one like any issuer, with a `BAN` of state 0, which leaves the `LIFT` room for the
sixteen others. For a retired issuer, `at` is the date compared
with `retired_at`; otherwise it is for display.

A ban on the root is refused. One on an **active** designated node is kept without
effect, and applies if it stops being one: only the root
removes a designated node, by a new `AUTHORITY`. So one stolen designated node
cannot take the network from the others. It can still ban every ordinary member
until the root removes it, and nobody else can stop it: hence few designated
nodes, and a root that can be started within hours.

On learning a ban a node closes its links and sessions with the subject,
refuses its handshakes, drops packets from or to its NodeID, forgets its
addresses, withdraws grants naming it as host, and if it issued the subject's
v1 certificate also sends the v1 revocation. The ban follows the key. A person
who makes a new identity needs a new invitation, which is a human decision.

### 4.5 Spreading them

Message `GOV` = packet type 0x36, on a sealed link (§6) or inside a session
(§7, content type 4). `u8 op ‖ body`:

| op | Body | |
|---|---|---|
| 1 `HAVE` | `u8 kind ‖ u8 answer ‖ u8 b ‖ ⌈2^b / 8⌉ bytes of marks ‖ u16 n ‖ n × 8 bytes` | the first 8 bytes of the names held of one kind, in the marked parts of its list; `answer` is 1 in answer to a `HAVE` |
| 2 `PUT` | `u8 kind ‖ lp(document)` | kinds 1 `AUTHORITY`, 2 `MEMBER`, 3 `BAN`, 4 `ADMIT` (two `lp`: `GRANT`, `ADMIT`; named by the `ADMIT`), 5 `LIFT`, 6 `COMMIT` |
| 3 `RENEW` | empty | session only |
| 4 `SUM` | `u8 kind ‖ u8 b ‖ 2^b × 16 bytes` | one digest for each part of a list |

Lists are compared when a link comes up, after a change of `AUTHORITY`, 3 s after
something new came, and every 10 minutes. A list is cut into `2^b` parts (`b` ≤ 10) by
the first `b` bits of its names; the first part is the highest bit of the marks. The
digest of a part is `BLAKE2b-128` of its names, sorted and joined. The one that starts
sends `SUM` with `b = 0`, or `HAVE` when it is no longer: two names at most.

- To a `SUM` that equals its own at the same `b`, a node says nothing. If its own list
  calls for a finer cut (more than 32 names a part), it answers with its own `SUM`, so
  finer; else with a `HAVE` of the parts that differ.
- To a `HAVE` it answers with a `PUT` of each document it holds in the marked parts
  that is not named, 64 at most, and, if it lacks one that is, with its own `HAVE` of
  the same parts, `answer` set. An `answer` gets `PUT`s only, so two lists that never
  agree end there too.
- Before signing a number (§4.2), the names are sent at once: the answer is then one
  round trip away.

A node passes on a document that was new to it. The issuer is looked up before the signature is verified, and a
peer may cost at most 32 verifications a second.

| Table | At most | Of which | When full |
|---|---|---|---|
| `BAN` | 4608 | 256 per designated node, the rest for the root | refuse and alert, never evict |
| `LIFT` | 1024 | | refuse and alert |
| `MEMBER` | 4096 | 1024 per designated node | drop the first to expire, never one's own nor a connected peer's |
| `ADMIT` | 1024 | 2 per `invite_id`, 128 per host | drop the first to expire |
| `COMMIT` | 4096 | once an `AUTHORITY` exists: the root, designated nodes and keys with a stored `MEMBER` | refuse |

## 5. The key exchange

One exchange serves links (this section) and end-to-end sessions (§7), with or
without an invitation (§8). Client = who dialled.

```
S → C   CHALLENGE  C                                     (v1 packet, §3)
C → S   INIT       ephemeral KEM key          [+ code reference, Ya]
S → C   RESP       ciphertext [+ Yb], sealed{ identity, credential, signature }
C → S   FIN        sealed{ identity, credential, signature }
S → C   WELCOME    first record of the sealed link
```

These travel in packets of type `LINK2` = 0x35, TTL 1, zero source and
destination: the identities are inside. The first payload byte is the step.

```
INIT  = u8 1 ‖ u8 2 (version) ‖ u8 context (1 link, 2 session)
        ‖ u8 mode (0 member, 1 join) ‖ echo(32) ‖ client_random(32)
        ‖ expected(20) ‖ ek(1184)
        ‖ if join: u8 ref_len (1 or 16) ‖ ref ‖ Ya(32)
RESP  = u8 2 ‖ server_random(32) ‖ ct(1088) ‖ if join: Yb(32)     ← RESP_clear
        ‖ box_s
FIN   = u8 3 ‖ box_c
REFUSE= u8 5 ‖ u8 code                                             (§8.6)
```

`echo` is `C`; the server MUST refuse any other value before doing any work.
That proves the client receives at its address, so a forged UDP source cannot
make the server send its long answer elsewhere. `expected` is the NodeID the
client wants, or zeros; a server that is somebody else answers `REFUSE` 2. It travels
**in the clear**: there is no key yet, and the server must know before it does any
work.

Transcript, `L = "nmesh2 "`:

```
th1 = H(L‖"th1" ‖ u8 context ‖ lp(C) ‖ lp(INIT))
th2 = H(L‖"th2" ‖ th1 ‖ lp(RESP_clear))
PRK = Extract(salt = th2, ikm = lp(ss_kem) ‖ lp(isk))      isk = "" outside a join
k_s = Expand(PRK, L‖"hs server", 32)      k_c = Expand(PRK, L‖"hs client", 32)

body  = pub(1952) ‖ lp(credential) ‖ lp(params) ‖ signature(3309)
box_s = Seal(k_s, 0¹², th2, body_s)
        signature = Sign(sk_s, "nmesh2 server", H(th2 ‖ pub ‖ lp(credential) ‖ lp(params)))
th3 = H(L‖"th3" ‖ th2 ‖ lp(box_s))
box_c = Seal(k_c, 0¹², th3, body_c)
        signature = Sign(sk_c, "nmesh2 client", H(th3 ‖ pub ‖ lp(credential) ‖ lp(params)))
th4 = H(L‖"th4" ‖ th3 ‖ lp(box_c))
RK₀ = Expand(PRK, L‖"root" ‖ th4, 32)
```

Each `k_s`, `k_c` seals one message, so the zero nonce is used once. A session
uses the contexts `"nmesh2 e2e server"` and `"nmesh2 e2e client"` instead.

The receiver, in this order: open the box; check `ID(pub)` is not its own and,
if it wanted somebody, is that one; verify the signature; judge (§4.3). `mode`
1 is valid only with context 1, and `context` only with its own carrier. The
first failure ends the link; on a datagram medium and in a session, a message
whose box does not open is dropped instead and the exchange goes on waiting,
otherwise one forged packet would abort it. The same goes for a step out of
order. The client answers with `FIN` only
after the server passed, so an unknown server never learns who called.

`params` is a list of `u8 type ‖ u16 length ‖ value`, unknown types ignored: 1
features (mandatory; the record of `src/features.py`: `u8 1 ‖ u16 count ‖ count ×
(u8 length ‖ name)`), 3 address the other end is seen at (text), 4 `joiner_mac`
(32, §8.5), 5 version (`u8 n ‖ first n bytes of the release's id ‖ version`, n 0 or 16, the
version 1 to 64 of `[0-9A-Za-z.+-]`). A repeated type, or a known one of the wrong length, is refused. They
are signed, and replace `CAPABILITIES` and `OBSERVED_ADDR` on a v2 link: a
receiver treats 1 as the peer's announcement, without which bundles, the keepalive
accord and BLAKE2b ids stay off.

`RESP` carries a feature record with no name in it and nothing more: it goes to whoever
dialled. The server's own `params` are in `WELCOME`.

`WELCOME` = `u8 4 ‖ lp(params) ‖ lp(credential update or "") ‖ if join: lp(join bundle)`,
sent as the first sealed record. The link is up for the server when `FIN`
passes, for the client when `WELCOME` opens. The server MUST send `WELCOME`
before it collapses duplicate links: v1 once closed the link the answer was on. A link
on which a machine is joining is not collapsed before its `JOINED` (§8.5) either.

Bounds: 10 s from `INIT` to `WELCOME`; 64 exchanges in progress per node; 10
`INIT` per source per 10 s, a source being an IPv4 address or an IPv6 /64; 16 of
the 64 places are kept for addresses of known members, so strangers share 48; at the
ceiling, the oldest link of the source holding most of them is dropped, silent ones
first.

**What it gives.** Confidentiality against a later quantum computer, from the
ephemeral KEM, even if identity keys leak afterwards. Mutual authentication
from ML-DSA over the transcript. No identity misbinding: each signature covers
the other side's fresh material and is sealed under a key only the two hold.
Passive observers do not see the client's identity. They see the server's whenever the
client named it in `expected`, and in the v1 `CHALLENGE` until §9.4, after which its
source field is zero.

## 6. Sealed links

After `FIN` both ends hold `RK₀`. For each epoch `e`:

```
key_d = Expand(RK_e, L‖"key " ‖ d, 32)      iv_d = Expand(RK_e, L‖"iv " ‖ d, 12)
        d = "c2s" or "s2c"
frame = u8 0x02 ‖ u8 (e mod 256) ‖ u64 seq ‖ Seal(key_d, iv_d xor (0⁴ ‖ u64 seq),
                                                   first 10 bytes, packed v1 packet)
```

A frame takes the place of a packed packet in any medium. The first byte tells
them apart, and MUST be tested before anything is parsed: a v1 packet starts with
0x01, but `Packet.unpack` does not check it today. So the transport contract
becomes bytes in, bytes out. Overhead is 26 bytes and a medium MUST carry 60 105
(60 079 + 26): TCP, veil and spool do (65 535); UDP stopped at 60 079
and was raised to the same `MAX_FRAME`.

- `seq` starts at 0 per direction and epoch and never repeats. The receiver
  keeps a window of 1024 and refuses what it has seen or what is older. The
  window moves only after the tag verifies.
- Once the link is up, an unsealed packet on it is dropped.
- `seq` is taken when the frame is handed to the medium, after any wait for room:
  a send refused as busy MUST NOT leave a gap.
- On an ordered stream (TCP, veil), a frame that fails or a `seq` that is not the
  next one ends the link: nothing honest causes it. On any other medium (UDP,
  spool) it is dropped and counted, never charged to the peer: anybody
  can throw bytes at a port.
- Only a frame that verifies counts as a sign of life. A UDP `FIN`, which is
  not authenticated, makes the node probe the link and close after 3 s without
  a sealed answer. A voluntary close is announced by a sealed `LINK_RELEASE`.
- Everything above stays as it is: the packet inside goes through the same
  gates.

**New keys.** The client starts one after an hour, 2²⁴ frames or 64 GiB in
either direction, whichever is first, with fresh KEM material inside the link:

```
REKEY     (LINK2 step 6) = u8 6 ‖ u8 new_epoch ‖ ek(1184)
REKEY_ACK (LINK2 step 7) = u8 7 ‖ u8 new_epoch ‖ ct(1088)
RK_(e+1) = Extract(salt = RK_e, ikm = lp(ss) ‖ H(lp(REKEY) ‖ lp(REKEY_ACK)))
```

1. The server answers `REKEY_ACK` under the old keys and accepts both from then
   on. It sends under the new ones once it has received a frame under them.
2. On `REKEY_ACK` the client switches and MUST send a frame at once, an empty
   `LINK2` step 9 if it has nothing else.
3. Each side erases its old receive keys 30 s after the first new-epoch frame it
   **received**; on an ordered medium at once, since nothing older can still come.
   `RK_e` is erased earlier, as soon as `RK_(e+1)` is derived.
4. The client repeats the *same* `REKEY` every 5 s until answered; the server
   answers a repeated one with the same `REKEY_ACK`. A different `REKEY`, or an
   epoch that is not the next one, ends the link; a repeated `REKEY_ACK` for the
   current epoch is ignored.

At four times a limit either end closes the link.

## 7. End-to-end sessions

Same exchange, `context` 2, routed. The v1 relays must carry it, and they drop
types they do not know, so it travels in packets they already route.

**Handshake**, in `E2E_HANDSHAKE` (0x0D) for every step:

```
payload = "NMESH2E2" ‖ 0²⁴ ‖ FF⁶ ‖ session message
```

A v1 destination reads the three `FFFF` as lengths past the end and drops it
without charge. The session message is `INIT`, `RESP` or `FIN` of §5 with
`expected` = destination, prefixed by `sid of the receiver(4) ‖ sid of the
sender(4)`; in `INIT` the first is zero, in `RETRY` the second. A sid is random,
never zero, unique among the sender's sessions. The transcript takes `C = client
NodeID ‖ server NodeID ‖ client sid` (44 bytes) and `th2 = H(L‖"th2" ‖ th1 ‖
lp(RESP_clear ‖ server sid))`; client is the one that sent `INIT`, here and in
`c2s`. Each side checks `ID(pub)` against the packet's source. There is no
`WELCOME`: the client may send data right after `FIN`; the server after receiving
it.

A copied `INIT` installs nothing (v1 installed a dead session from it): the
server creates a session on a valid `FIN`, which signs its fresh ciphertext.

**Cookie.** The source of a routed packet is only a claim. Unless the packet came
over a direct sealed link with that very source, the server does no work and keeps
nothing until its `INIT` carries a cookie; it answers

```
RETRY = u8 10 ‖ cookie(32)      cookie = HMAC-SHA256(key, client NodeID ‖ client sid ‖ client_random ‖ u64 (time / 30 s))
```

with a key of its own, renewed at every start. The client repeats the same `INIT`,
sid and `client_random` included, with the cookie as `echo` (otherwise zero); the
server accepts the current and the previous period. Transcripts use the `INIT`
finally accepted.

Waiting exchanges: 1024 in all, 4 per source, 60 s. A minute: 8 `INIT` per source
and 64 per ingress link, **both counted after the cookie**; a `RETRY` is smaller
than what caused it. The 60 s is a setting, for networks that travel by USB stick;
the cookie period (half of it) and the spacing of echoes (a sixth of it, never
below twice the measured round trip) follow it. The 30 s and 10 s given here are
those of the default.

**Data**, in `DATA` (0x00):

```
header nonce = sid of the receiver(4) ‖ u64 seq        header tag = GCM tag
plaintext    = u8 content ‖ data
keys as in §6; AEAD nonce = iv xor (0⁴ ‖ u64 seq); AAD = u8 1 ‖ u8 0 ‖ source(20) ‖ destination(20) ‖ header nonce(12), as in v1
content: 0 application, 1 echo request, 2 echo reply, 3 close, 4 GOV, 5 invitation (§8.4), 6 meeting
         (NAT traversal: Docs/Architecture/transports.md)
```

It costs one byte more than v1. The receiver looks up (source, sid); without a
match it tries its v1 session if §9 still allows one. Window: 4096, because
paths differ. The application limit becomes 59 999 bytes.

- **In memory only.** v2 sessions are never written to disk; the messages
  waiting for one still are. This closes the replay after a restart and gives
  back forward secrecy. The price is one more exchange after a restart, and
  whatever was in flight, which v1 already did not promise.
- **Loss.** The client repeats `INIT` six times over the wait, and `FIN` with its echoes
  until something is heard on the session; the server repeats the same `RESP`.
- **Repair.** Data for an unknown sid means the other end has a session this
  one lost. The node starts a new exchange towards that source if it is a member
  it knows, at most once per 30 s per source, 8 a minute per ingress link and 32 in
  all. In each of the two limits half is kept for peers it had a session with; that
  list of NodeIDs, without keys, is kept on disk. Nothing unauthenticated is ever sent
  to say "I lost it", since that would be a lever for anybody.
- **Several at once.** Sessions have numbers, so a new one never overwrites a
  live one. A node sends on the one it last *received* on; completing an exchange
  counts as receiving, and the client sends an echo request right after `FIN`. At
  most 4 per peer. Two simultaneous exchanges both succeed. Echoes are asked only while
  something sent has had no answer at all: a quiet session sends nothing. A session on
  which three in a row, 10 s apart, go unanswered is dropped.
- **Renewal**: a full new exchange after 24 h, 2²⁴ messages or 64 GiB. The
  client of the old session starts it, the server only if that did not come one wait
  later. Sending on the old one stops as soon as something was heard on a newer one; it
  is erased 5 minutes later, or one wait if that is longer. At four times a limit a
  session is dropped.
- **Eviction** is by last reception: beyond 4 per peer among its own, beyond 4096 in all
  the one heard longest ago. A full table of exchanges drops the oldest *answer* of the
  link holding most, never a call of ours.
- **Liveness** of a routed path is the echo inside the session. A relay can no
  longer answer for the destination.

## 8. Invitations

### 8.1 The two forms

|  | Short code | Long invitation |
|---|---|---|
| Hosts | one, IPv4, TCP | 1 to 16, any address |
| Secret | 50 bits | 256 bits |
| Length | 21 characters, 25 when the port is not 9000 | about 750 for 16 IPv4 hosts |
| Lifetime | 15 min, at most 1 h | 24 h, at most 30 days |
| Names the network | no | yes |

### 8.2 Short code

```
bits   = slot(3) ‖ IPv4(32) ‖ secret(50)                          → 17 symbols
         with a port: slot(3) ‖ IPv4(32) ‖ port(16) ‖ secret(50) ‖ 0000  → 21
symbol = 5 bits, most significant first, alphabet 0123456789ABCDEFGHJKMNPQRSTVWXYZ
code   = symbols ‖ 4 check symbols
```

Check symbols: systematic Reed-Solomon over GF(32) with polynomial
`x⁵+x²+1`, α = 2, generator `(x-α)(x-α²)(x-α³)(x-α⁴)`; first symbol is the
highest power. It corrects two wrong symbols.

Reading: upper-case, drop spaces and hyphens, `O`→`0`, `I`/`L`→`1`; `U` or any
other character is refused; length must be 21 or 25; correct; refuse slot 7
("made by a newer version"), non-zero padding, port 0 and an address that is
unspecified, loopback, multicast or 240/4; refuse 25 characters whose port is 9000, so
that one code has one spelling. Three wrong symbols can be
"corrected" into a valid-looking code: when anything was corrected, the reader
MUST show the corrected code and the address and wait for confirmation. A
private address (10/8, 100.64/10, 169.254/16, 172.16/12, 192.168/16, a list and not a
library's idea of it) is announced as "local network only". Written in groups of four.

`slot` tells the host which of its live short invitations is meant (0 to 6; so
at most seven at once per host). It is not secret. Nothing derived from the
secret may ever be sent as a reference: it would let anybody test guesses at
leisure.

```
secret7 = the 50 bits as a 7-byte big-endian integer
K_inv ‖ K_admit = scrypt(secret7, salt = H(L‖"short salt" ‖ IPv4(4) ‖ u16 port)[:16],
                         N = 65536, r = 8, p = 1, 64 bytes)      port 9000 when the code has none
```

### 8.3 Long invitation

```
text = "nmesh2:" ‖ base64(blob) ‖ ";"          base64 with "+" and "-", no padding
blob = u8 1 ‖ secret(32) ‖ NET(32) ‖ u32 expires_at (Unix minutes)
       ‖ u8 count (1..16) ‖ count × host ‖ H(all before)[:4]
host = NodeID(20) ‖ u8 n (1..4) ‖ n × address
address = u8 0 ‖ u8 len ‖ URI | u8 1 ‖ IPv4 ‖ u16 port | u8 2 ‖ IPv6 ‖ u16 port   (tcp)
                              | u8 3 ‖ IPv4 ‖ u16 port | u8 4 ‖ IPv6 ‖ u16 port   (udp)
invite_id = Expand(secret, L‖"invite id", 16)
K_inv(h)  = Expand(secret, L‖"invite host" ‖ NodeID of h, 32)
K_admit   = Expand(secret, L‖"admit", 32)
```

The reader takes what lies between `nmesh2:` and the next `;`, wherever it is in
the pasted text, and drops white space and `>`. The first `nmesh2:`, in any case,
is the one; between the two marks at most 8192 characters; any `=` or non-zero
spare bit is refused.
`_` and `/` are avoided because messaging applications eat or link them.
An address of kind 0 that has a compact form (1 to 4) is refused, so one host list has
one encoding. A `.nmesh` file is this text after a few lines saying what it is.

Each host has its own `K_inv`, so a host cannot redeem the invitation at another
one. In both forms `K_admit` stays with the inviting node and MUST NOT be sent to
a host: it is what a host cannot forge. `expires_at` in the text is a hint; the
host's clock decides.

### 8.4 Choosing and preparing the hosts

The inviting node, before showing anything:

1. Lists candidates, itself included, with their addresses. **A short code is
   hosted only by the root or a designated node**: it does not name the network,
   so its host could present a false one. A long invitation is hosted by those,
   plus the members the operator ticked for it; the choice is remembered. A host
   can let false members in for a time (§4.3), and the console says so.
2. Asks a **witness**, another member seen behind a different public address, to
   dial each exact address with §5, `expected` set to the candidate, and to
   report. Any other answer than that identity is a failure. A witness only
   dials public addresses, 10 a minute, for an inviting node.
3. Keeps those proved within the last minute, longest online first, port 9000
   first for a short code. The witness MUST NOT be the candidate.
4. Signs a `GRANT` and sends `PLACE` to each host over its session. The host
   stores it on disk and answers `PLACED` with, for a short code, a free slot.
5. Shows the code only once the chosen host (short) or at least one (long)
   confirmed; hosts that did not confirm are left out of a long invitation.

No witness: a short code is refused with the reason. A long invitation marks the
host unverified. "Local network only" is a choice the operator can make at any
time for either form; it uses private addresses and no witness. So is giving the
addresses of the inviting machine by hand: it is then the only host, unchecked, and the
console says that nobody checked. The first machine of a network has no other way.

At least one host has to be reachable from the joiner. v1 could also invite
through a relay or by opening two boxes at once; v2 does not. A network with no
public node opens a port, or invites on the local network, until step 2.4 brings
a new way through.

```
PLACE    = u8 1 ‖ lp(GRANT) ‖ u8 form (1 short, 2 long) ‖ K_inv(32)
PLACED   = u8 2 ‖ invite_id(16) ‖ u8 status ‖ u8 slot
WITHDRAW = u8 3 ‖ invite_id(16)
USED     = u8 4 ‖ lp(GRANT) ‖ lp(ADMIT)         host → inviter and other hosts
PROBE    = u8 5 ‖ token(8) ‖ NodeID(20) ‖ lp(URI)
PROBED   = u8 6 ‖ token(8) ‖ u8 result
```

`PLACED` status: 0 kept, 1 clock, 2 full, 3 refused; the slot is 255 when there is none.
`PROBED` result: 0 that identity answered, 1 nobody did, 2 somebody else did, 3 not
tried (not a public address, too many, or not an inviting node).

`PLACE` is honoured only when the session peer is the `GRANT`'s issuer and is
authorised, the receiver is in it, for a short code the receiver is the root or an
active designated node (it could otherwise search the 50 bits for `K_admit`), its
lifetime is within §8.1's limit for the form, and the host's clock is within 10
minutes of `issued_at` (status 1 otherwise, shown to the operator).
`WITHDRAW` only from the issuer. A host keeps at most 64 invitations, 48 of them and 6
short codes for any one issuer but itself. The inviting node
keeps 1024 of its own, 30 days past their end. One it withdrew never gets a `MEMBER`,
even when an `ADMIT` for it is valid (a host that was off may still have let somebody
in): that machine stays provisional and ends with it.

A short invitation's `invite_id` is random and never appears in the code.

### 8.5 Redeeming

The exchange of §5 in mode `join`, with `ref` = slot (1 byte) or `invite_id`
(16), plus a password-authenticated exchange, **CPace** on X25519 with SHA-512
(draft-irtf-cfrg-cpace-21, initiator-responder), whose result is mixed into the
keys:

```
PRS = K_inv     CI = "nmesh2-join"     ADa = ADb = ""
sid = H(L‖"pake sid" ‖ C ‖ client_random)[:16]
g   = generator from (PRS, CI, sid)
Ya  = X25519(ya, g)     Yb = X25519(yb, g)     K = X25519(ya, Yb) = X25519(yb, Ya)
isk = SHA-512(lv("CPace255_ISK") ‖ lv(sid) ‖ lv(K) ‖ lv(Ya) ‖ lv("") ‖ lv(Yb) ‖ lv(""))
```

`g` is the draft's `calculate_generator` for X25519: Elligator 2 of the first 32
bytes, little-endian, top bit cleared, of `SHA-512(lv("CPace255") ‖ lv(PRS) ‖
lv(0^z) ‖ lv(CI) ‖ lv(sid))`, with `z = max(0, 127 - len(lv(PRS)) -
len(lv("CPace255")))`. `lv(x)` is the length of `x` in LEB128, then `x`. `isk` is
all 64 bytes. `ya`, `yb` are fresh for every attempt; an all-zero `K` ends the
link. The joiner's credential is kind 255.

`box_s` opens only if the host knew the code: that is the host's proof, and the
joiner says nothing about itself before it. `box_c` opens only if the joiner
knew it. Both signatures cover the same transcript, so a relay in the middle has
nothing to relay.

The joiner also checks that the host's credential is valid under the
`AUTHORITY` it carries and, for a long invitation, that its root is `NET` and
the host is the one expected. Its `FIN` carries, for the inviting node,

```
joiner_mac = HMAC-SHA256(K_admit, L‖"admit" ‖ NET ‖ KH(joiner))
```

A machine that already belongs to a network refuses to join another until its
operator has it leave the first.

Then, on the host, in this order:

1. The grant is still valid and its issuer still authorised; the joiner's key is
   not banned.
2. The invitation is free, or already reserved **to this same key**. Otherwise
   `used`.
3. Sign `ADMIT` (or take the one already signed for this key, unless its date no
   longer fits the grant), write the
   reservation to disk, and only then send `WELCOME` with the bundle:

```
bundle = lp(GRANT) ‖ lp(ADMIT) ‖ lp(network entry points: u8 n (≤ 16) ‖ hosts as §8.3)
         ‖ lp(v1 certificate) ‖ lp(v1 chain of the host)        both "" once §9.4 is done
```

4. The joiner checks that the bundle makes it a provisional member under that
   `AUTHORITY`, writes it, adopts `NET`, trusts the v1 root if there is a v1
   chain, shows the network's name and mark, and answers `JOINED` (`LINK2` step 8, one
   byte, sealed). The host then marks the invitation used and sends `USED`.

A cut at any point costs nothing: the same machine tries again with the same
code until it expires and gets the same `ADMIT`. The joiner tries all addresses
of a long invitation at once, but sends `FIN` to one host at a time. If it changes
host after a cut, two `ADMIT` exist for the same key, which is harmless.

A network's mark is `NET`'s first 40 bits as 8 characters of the §8.2 alphabet.
The inviting console shows it beside a short code, the joiner's after joining: the
name alone proves nothing, since whoever makes a network chooses it.

**No lock.** A failed attempt teaches an attacker that one guess out of 2⁵⁰ was
wrong, and costs them a connection. There is no counter to exhaust, so nobody
can shut an invitation for its owner. Only the per-source limits of §5 apply.

**Why both CPace and scrypt.** With a proof computed from the code, whoever
answers at the address gets something to test guesses against offline, and since
the short code has no room for a salt, tables for one host can be computed years
ahead. CPace leaves nothing to test offline. If CPace broke, by a quantum
computer or a bug, scrypt and the 50 bits remain: 2⁵⁰ × 64 MiB × 0.15 s inside
one hour. The secrecy of the link rests on ML-KEM, never on X25519 alone.

### 8.6 Reasons

`REFUSE` codes: 1 busy, 2 not the node expected, 3 no such invitation (never
existed, expired or withdrawn), 4 already used, 5 banned, 6 not a member, 7 too
old, 8 refused for a while because of its faults, which a receiver may treat as 6. 1 to 3 may be sent unsealed and are only a hint for the display: anyone on
the path can forge them, so they never erase anything. On an ordered medium they end
that attempt; on a datagram one they are ignored. 4 to 8
are sent only sealed, in place of `WELCOME`, to somebody who proved the code or
an identity. A `box_s` that does not open is shown as: "this code does not match
this node; check it, or ask for a new one".

## 9. Living with v1, then closing it

### 9.1 While `legacy_allowed` is set, or no `AUTHORITY` exists yet

- v2 nodes use §5 to §7 between them from the first link, with credential kind 0
  until they have a v2 one, and towards a peer that answers with a `NET` they do
  not hold.
- A node that has adopted no `AUTHORITY` yet, because its operator has not chosen,
  accepts for the link alone a credential whose `ID(root_pub)` is a v1 root it
  trusts.
- Kind 0 passes when the v1 chain verifies to a v1 root this node trusts **and its
  first certificate is the bearer's own key**, and no key in it is banned, unless
  §4.3's fourth step accepts the bearer. The same rule applies to every v1
  `HANDSHAKE`, `HANDSHAKE_ACK`, `E2E_HANDSHAKE` and its answer: v1 as audited
  does not check it, and accepts whoever copied a chain (fixed in step 1.4).
- Until the closing any v1 member can still make identities that v1 accepts.
- Towards v1 nodes everything stays v1, clear text included. The console says so
  for each link and each session.
- End to end: try v2; without `RESP` in 5 s use v1, unless a `COMMIT` is held for
  that node; try v2 again hourly. A relay can force this fallback by dropping
  packets; v1 sessions are still encrypted.
- **v1 sessions** stay loaded and saved in the v1 format. A valid v1 handshake from
  a node without `COMMIT` opens a candidate only, since it can be a replay; the v2
  sessions with that node are retired when a `DATA` opens under the candidate.
  After a v1 handshake it started, a v2 node sends one echo at once, since a v1
  peer switches keys only on receiving data under the new ones.
- In a `FOUND_NODE`, an entry without a chain is accepted when its NodeID is one the
  receiver's own documents (or v1 certificates) know and is not banned: the link proves
  the rest.
- A v2 node neither creates nor accepts v1 invitations, in any role, from the
  day it is updated. Reading one, it says to make a new one. This closes the
  invitation theft at once rather than at the end.
- Automatic chain compaction is gone: it would hand an intruder a certificate signed by
  the root. v1 renewal stays on. A v1 chain is at
  most six certificates, as today; the join bundle leaves it out when it does not
  fit, and the joiner then reaches v1 nodes through v2 ones.

**Order of updating.** Root first, then `AUTHORITY` (§9.2), then the public node,
which is designated, then the others one by one. A machine to invite meanwhile is
invited in v1 before the first update or in v2 after the second. Any other order
works for the machines already in, but nobody can be invited until the root is
updated and has signed.

### 9.2 Creating the authority

On the root node, once it is updated: the console lists every known member with
its name, its last contact and who let it in, except those already revoked. The
operator ticks the ones that are theirs. The root then signs `AUTHORITY` epoch 1
with `legacy_allowed`, and a `MEMBER` for each ticked machine, those switched off
included. Unticked ones are offered for a ban. v2 invitations exist from this
point, not before.

Creation is refused on a machine whose own v1 chain leads to another root, and
names the machine to use instead: every v1 node is technically its own root, and
an authority made on the wrong one would split the network. Machines that do not
chain to this root are listed; they will have to be invited again.

A node adopts its first `AUTHORITY` only if `ID(root_pub)` is a v1 root it trusts
other than itself, or its own key. If it trusts **several other roots it always
asks**, even when a single `AUTHORITY` has arrived. `nmeshctl network leave` undoes an
adoption, **in both versions**: it drops the v1 anchors too, and coming back takes an
invitation.

A root that knows no v1 member when it creates its network signs it closed at once.

If the root is lost, nothing replaces it: the network runs until memberships
expire, but a new one has to be founded and every machine invited into it. The
console asks for a backup of the root key before creating the authority.

`MEMBER` documents travel by `GOV`, so any node can hand one to a machine that
comes back late (§4.3, fourth step), before and after the closing. For that
hand-over the v1 chain is not examined, expired or not: the key proved by the
signature and the stored `MEMBER` are enough. A v1 revocation received later
raises an offer to ban.

A proved key that has neither is refused. If its v1 chain, expired or not, reaches
this root, or if it shows a `MEMBER` of a listed issuer that has expired, it is listed on the inviting nodes, 64 at most, by the mark of its key
and its address, where the operator can approve it.

### 9.3 Remembering who speaks v2

A node publishes `COMMIT` once its operator has confirmed version 2 there (a
button and a command; never a timer, and never while an update is on trial).
Whoever holds it refuses v1 with that node, on links and end to end, **before any
first contact**. That is what stops the downgrades §3 leaves open. The highest
`seq` counts; same `seq`, withdrawn wins; it matters only while the node is a
member.

To go back to version 1, the command of the machine first withdraws the `COMMIT`,
waits for its peers to have it, and names those it could not reach. If it was
skipped, `nmeshctl link forget-v2 NODE` on the others does it by hand; the next
v2 exchange with the node, or a higher `seq`, puts things right again.

### 9.4 Closing

The operator closes on the root node. The console lists each machine and requires
that it hold a `MEMBER` and be committed, or that the operator give it up by name.
For one still in v1 it says: "to be updated by hand before it can return", since
once refused it cannot fetch the update through the network. Two nodes able to
invite are required.

The root then signs the next `AUTHORITY` without `legacy_allowed`. Each node that
receives it stops at once: v1 handshakes, kind 0 (except the hand-over of §9.2),
v1 sessions, v1 invitations, relayed invitations (`INVITE*`, `RELAY_CARRY`), and
drops its v1 links. It is one signed document, so it reaches everybody, and a
machine already in v2 that was away applies it on return. A later epoch may set
the flag again: that is the way back.

## 10. What stays open, knowingly

- A node surrounded only by hostile ones never learns a ban, a new `AUTHORITY` or
  the closing. The console shows the epoch and when an inviting node last
  confirmed it.
- Until the closing, first contact with a node that has not committed can be
  downgraded to v1 by an active attacker.
- Provisional membership rests on the host's word until 30 days after the grant
  ends, so 60 days at most.
- If no inviting node is reachable for months, memberships run out. A clock far
  ahead makes everybody look expired; the console compares it with its peers'.
- Anybody who can dial a node obtains its identity and credential.
- `WITHDRAW` binds only an honest host; banning the subject binds everybody.
- Sizes, times and addresses of the traffic are visible.
- On UDP the acknowledgements are not authenticated: a forger can lose frames,
  neither read nor alter them. Step 2.4 may move sealing to the datagram.
- The exchange has no machine-checked proof. A symbolic model (ProVerif or
  Tamarin) of §5 with `join` and of §7 is advised before version 4 freezes it.

## 11. For the implementation

- Order of work: documents and credentials (§4), exchange (§5), sealed links
  (§6), sessions (§7), invitations (§8), closing (§9).
- Keep these as pure functions over bytes, with no socket and no clock of their
  own, so that Rust replaces them one for one.
- Every parser here takes a fuzz target in the same commit
  (`INIT`, `RESP`, `FIN`, `WELCOME`, bundle, each document, `GOV`, `PLACE`…, the
  sealed frame, both invitation texts), and the target checks refusal, not only
  the absence of a crash.
- Randomness comes from the system generator. Secrets are erased as far as the
  language allows, and compared in constant time.
- scrypt runs off the event loop: once at creation, once per code typed.
- No new dependency: X25519 is in `cryptography`, scrypt in the standard
  library; the generator map of CPace is about thirty lines, checked against the
  draft's vectors.

## 12. Asked here, not done yet

- §4.2, §9.3: before the `AUTHORITY` that removes a node, and when a `COMMIT` is
  withdrawn, nobody waits for the peers to confirm. The documents leave in the right
  order and that is all; the machines not reached are not named.
- §8.6: `REFUSE` 7 is defined and shown, and never sent.
- §9.2: a v1 revocation received later does not raise an offer to ban.
- §10: the console does not show the epoch, nor when an inviting node last confirmed it,
  and does not compare this machine's clock with its peers'.
- What waits for a host or for the inviting node (`WITHDRAW`, `USED`) is kept in memory for
  three days: a restart loses it. The joiner also presents its `ADMIT` itself, so a
  membership does not depend on it; a withdrawal does.
