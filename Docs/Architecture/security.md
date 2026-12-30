# Identity, crypto & trust

Source: `crypto.py`, `node_id.py`, `cert.py`, `cert_store.py`, and the handshake
handlers in `node.py`.

> **Two versions live in the code.** Version 2 seals links and sessions, and signs
> who belongs to a network: [`links-and-sessions.md`](links-and-sessions.md) and
> [`network.md`](network.md). What this page says of certificate chains, their
> renewal and revocation, and of the version-1 handshakes, holds with nodes that are
> not upgraded, and only while the network still accepts version 1. The rest of the
> page holds for both.

## Identity

- `CryptoIdentity` (`crypto.py`) holds an **ML-DSA-65** pair (signature). The
  private key stays in memory; `save/load` persists it as raw binary under the
  state directory (`node.key`), **created 0600 at open time** (not a `chmod`
  afterwards, which would leave a window in which it could be read) and
  tightened again if a more permissive file is left over from an earlier
  version. The state directory itself is 700 and belongs to the node's
  dedicated account when `install.sh` put it there (see
  [`../Setup/guide`](../Setup/guide)).
- **A file that is there and unreadable raises**; only a missing one means
  "generate". `load` used to answer any failure with a fresh key pair, and the
  caller writes back what it gets — so one truncated write, one bad sector, one
  half-restored backup destroyed the identity permanently, and the symptom
  looked like a network fault. `load` also **checks the pair against itself**:
  nothing verified that the stored public half belonged to the stored secret,
  and a mismatched file produced a node whose signatures nobody could verify.
- `NodeID = sha256(DSA_public_key)[:20]` (`NodeID.from_public_key`). So **the ID
  is derivable from the key**: a `NodeID` that does not match the key presented
  is a lie → reject (`claimed_id != NodeID(packet.src_id)`).
- ML-KEM-768 is used **only** to negotiate a secret during the handshake;
  throughput after that is AES-256-GCM.

## Session keys (`SessionKey`)

- `SessionKey(shared_secret)` derives an AES-256 key with **HKDF-SHA256**
  (`info = b"nmesh-session-key"`).
- `from_key` rebuilds a session from the already-derived 32-byte key
  (persistence — we store the key, never the raw ML-KEM secret).
- `derive_secret` (HKDF over the DSA key) produces at-rest subkeys under the
  same trust boundary as the identity (encrypting the session store).

## Certificates and chains (version 1)

Every node is its own self-signed root, and trust propagates through certificate
chains: whoever holds a certificate could sign one for another. Version 2 replaced
that by one root per network and a short list of nodes that may invite
([`network.md`](network.md#one-root-some-designated-nodes-members)). While
version 1 is accepted, a host still certifies the machine it lets in, under its own
chain, so that nodes not upgraded recognise it.

- `Certificate` (`cert.py`): `subject_id/pub`, `issuer_id/pub`, `issued_at`,
  `expires_at`, `signature`. `signed_body()` covers everything but the
  signature. `_build()` **re-validates three invariants** on every
  (de)serialisation: `subject_id` derives from `subject_pub`, `issuer_id` from
  `issuer_pub`, and the issuer's signature is valid. → a malformed certificate
  raises before it ever reaches RAM.
- `issue_cert`: when a host lets a machine in while version 1 is accepted, it also
  signs it a certificate, sent in the sealed `WELCOME`, valid **one year**. `self_signed_cert`: the root, which
  never expires (`expires_at == 0`).
- `Certificate.is_expired(now)` is the **one** definition of expired in the
  tree: the chain walk, the pruning and `verify_chain` all ask it rather than
  each comparing the field themselves.
- `CertStore` (`cert_store.py`): `subject_id → [certs]` plus a set of roots
  (`_roots`, containing at least ourselves).
  - `get_chain_to_root(target)`: a **BFS** through the issuance graph up to a
    root. **Prefers an external root** (the network): presenting our own
    self-signed root authenticates nothing to a peer; the network chain (through
    the issuer who invited us) is the only one anybody else can verify.
    **Expired certificates are not walked** — a chain carrying one is refused by
    every `verify_chain` on the network, so returning it is not a degraded
    answer but a wrong one. Among the live ones the **longest-lived wins**, or a
    renewal would sit unused beside the certificate it replaces until the day
    that one died. `now=` asks what we *would* present at another moment
    (the renewal sweep, the console) and bypasses the cache rather than
    poisoning it.
  - `chain_expires_at(target)` / `prune_expired(now)`: when the chain we present
    stops verifying, and dropping the certificates that already have. `add`
    refuses an expired certificate outright — it proves nothing and never will
    again, but it still costs a slot in a bounded list, so replaying old ones
    could crowd out the live certificate for a subject an attacker picked.
    **Our own memberships are the exception**: pruning on the date alone let a
    clock that was ahead delete them for good. They are kept, and still verify
    for nobody ([`state-on-disk.md`](state-on-disk.md#the-certificate-store)).
  - `verify_chain(chain)`: continuous issuance links + a self-signed last cert +
    the last `subject_id ∈ roots` + nothing expired → returns the anchor,
    otherwise None. **It says the chain is good, not whose it is.** Chains are
    public: everybody we ever authenticated to holds ours.
  - `verify_chain_of(holder, chain)`: the same, and the first certificate is
    `holder`'s. This is what admits somebody, on all four handshakes (link and
    end to end, both directions). Without the first test, any key with somebody
    else's chain beside it was a member. A certificate's subject id is the hash
    of its subject key, checked at parsing, so comparing ids compares keys.
  - **Bounded** (`MAX_SUBJECTS`, `MAX_PER_SUBJECT`, LRU), with the roots and
    **every subject our own chain runs through** pinned (`_pinned`) — a bound
    that can leave us unable to authenticate is an outage, not a bound. Pinning
    the roots and ourselves is not enough: the intermediates are what join the
    two, and evicting one leaves `get_chain_to_root(own_id)` falling back to our
    self-signed chain, which nobody trusts. We would go on authenticating
    everyone else while nobody could authenticate us, and nothing would error
    anywhere. The per-subject trim never drops the certificate the chain is
    using either. `get_chain_to_root` is **memoised per subject** and the cache
    is dropped on any change — before the bounds run, since the bounds ask what
    the chain is made of. It is a BFS, `_handle_find_node` runs it once per
    candidate it considers, and an unbounded store made a 28-byte packet buy an
    unbounded graph walk. The cache entry also **expires with the earliest
    certificate in it**: that is the one way a memoised chain rots with nothing
    changing, and nothing cleared the cache for it.
  - **The root set is persisted state too.** Pinning one goes through
    `MeshNode._trust_root`, never `CertStore.add_root` directly: only `add` used
    to be paired with a "write me" mark, by convention, and `console_add_root`
    marked *before* pinning — so on the path that writes inline, the file went
    out without the root and the dirty flag was already cleared. The operator
    was told the certificate was trusted; the next start had never heard of it.

## Renewal of a version-1 membership: one that runs out is an outage nobody sees coming

A membership certificate lasts a year and **nothing renewed it**. On the day it
expired the node went on presenting a chain every peer refuses: it dropped out
of the mesh, no test failed, no counter moved, and the symptom looked exactly
like a network fault. Every deployment carried a dated outage.

`CERT_RENEW` / `CERT_RENEWED` (`node.py`, routable — the issuer is rarely still
a neighbour a year on) close it:

- `_cert_renewal_loop` sweeps every 6 h, first pass 30 s after start. It prunes
  what has expired and, when our own chain has less than `_CERT_RENEW_WINDOW`
  (30 days) left, sends the certificate back to its issuer.
- **Every** membership is renewed, each by its own issuer: a member that also holds
  one a root signed directly (below) keeps both alive, so losing the root costs it
  the short chain, never the membership.
- The issuer (`_handle_cert_renew`) can only ever re-sign a binding **it already
  made**: the subject, its key and the issuer are all fixed by the certificate
  presented, and `Certificate.deserialize` refuses one whose ids do not derive
  from its keys or whose signature does not check — so `issuer_id == our id` is
  proof we signed it. `packet.src_id` must be the subject. It costs one ML-DSA
  signature, so it is rate limited **per subject** (`_CERT_RENEW_MIN_GAP`, 1 h),
  never per link: reconnecting must not buy a fresh allowance.
- The two windows differ on purpose. A node asks a month out; the issuer serves
  anything within `_CERT_RENEW_ACCEPT` (3 months), so clock skew, a slow relayed
  path and a few missed sweeps can never turn a request made in time into a
  refusal.
- **An expired membership is never renewed.** Expiry is how a node that left
  stops being a member; re-signing one would be a readmission with no human in
  it. The way back is an invitation. This is also why the window is generous and
  the sweep frequent: the asking must happen while the chain still verifies,
  because a node that cannot authenticate has no link left to ask on.
- `_handle_cert_renewed` takes the answer only if it renews the binding we had —
  us as subject, our own key, and an issuer that has certified us before. A
  certificate from a stranger authenticates nothing anyway (it anchors on a root
  we do not trust), but absorbing one would let any node fill our own bounded
  slot list.
- `node.trust_status()` puts it on the console (Advanced → Trust): standing,
  countdown, issuer, anchor, chain length. A deadline an operator can act on
  rather than a fault they diagnose afterwards.
- **`standing` is one word for the whole answer**, computed there so nothing
  downstream re-derives it. With a network of version 2 it is read off the signed
  documents: `root`, `member`, or `expired`. Without one it comes from the chain:
  `member` (a chain to a root somebody else signed), `root` (our own root, and we
  have vouched for others), `expired` (our own root only, but we trust an anchor we
  did not sign), `none` (nothing on the network will authenticate us). A node whose
  standing is `expired` or `none` is refused in silence by every version-1 peer,
  which from the inside looks exactly like a broken network, so the console says it
  across the top of every page.

## Lineages recorded by earlier versions (`lineage.py`)

Chains used to grow by one certificate per generation of invitations, and a root
shortened them by signing members directly. That request is gone: in version 2 a
membership is one document, whatever the network's history. What stays is the record
of **who a shortened chain had run through**, read from `node.certs`: when a root
accepts a revocation, `_cascade_revocation` still revokes its own certificates for
the members below the revoked one. Nothing adds to this record any more.

## Revocation: taking a membership back (`revocation.py`)

This is the version-1 way. In a version-2 network the root and the designated nodes
**ban** ([`network.md`](network.md)), and a banned node is refused in version 1 too.

Expiry is the slow way out of a network. It is far too slow for the case this
exists for — a key that leaked this morning — and until it existed there was no
fast way at all: once a certificate was signed nothing in the tree could undo
it, and a compromised node stayed a full member until the following year.

A revocation is one signed sentence: **"I, the issuer, no longer vouch for this
subject, as of this moment."** Domain `nmesh-revocation-v1`.

- **Only the issuer may say it.** That is not a new authority, it is the one it
  already exercised by signing; and it needs no arbiter, because the signature
  *is* the claim and the issuer id derives from the key that made it. Nobody can
  revoke anybody else's members — which is exactly what stops this being a
  primitive for cutting nodes off the network. A revocation signed by a stranger
  names a pair we hold nothing for and voids nothing.
- **A good signature is not a say.** Anybody can sign "I no longer vouch for X",
  so `CertStore.revoke` answers two more things. `reaches`: the issuer had
  vouched for this subject, by a certificate we hold or by a lineage. `known`:
  the issuer is a member of our network. `_act_on_revocation` cuts the node off
  only when the statement reaches something **and** leaves it no other chain to
  a root. A member two issuers admitted loses one of them and stays. A link goes
  if a certificate it was opened on (`peer.admitted_by`) is void, even when the
  node itself stays: it can come back on the chain that still holds.
- **Nor can a revoked issuer re-grant.** A renewal is refused for
  a member whose certificate was taken back, or it would be a way round the
  revocation by whoever had not heard of it yet.
- **It names a moment, not a certificate.** Everything that issuer signed for
  that subject at or before its timestamp is void. Naming one certificate would
  leave whichever copy the attacker kept quiet about, and a subject may hold
  several from one issuer. A certificate issued *after* stands: an issuer that
  changes its mind signs again, so readmission stays a deliberate act.
- **A root cannot be revoked this way.** A root's certificate is self-signed, so
  the only node entitled to revoke it is itself — no use when the point is that
  it has gone bad, and `parse` refuses a record whose issuer and subject are the
  same node. Distrusting an anchor is `CertStore.remove_root`, a local decision
  by whoever runs the node, because there is nobody above a root to appeal to.
  Our own id is not removable: a node that is not its own root can present
  nothing at all.
- **`_usable(cert, now)` is the single predicate** — not expired *and* not
  revoked — asked by the chain walk, by `verify_chain` and by `add`. One
  revoked link voids the whole chain, not just its own hop: everything below it
  was vouched for *through* the node just disowned.
- **Bounded, pinned, persisted.** Revocations are kept for pairs whose
  certificates we may never have seen — forgetting one means accepting the
  certificate it voided next time somebody presents it — so `MAX_REVOCATIONS` is
  its own bound, and records signed by a **root we trust are pinned** against
  eviction: otherwise anyone able to mint revocations of their own members could
  flush the table and bring a revoked node back. Issuers we cannot place share
  `MAX_STRANGER_REVOCATIONS` slots of their own, and past the main bound it is
  the member with the most records that loses its oldest, never simply the
  oldest record. They are saved with the store
  and **re-verified at load**, before the certificates, so `add` refuses what the
  same file says is void. A revocation that only held while the process happened
  to be running would be undone by a restart — the one moment a compromised
  member most wants.
- **Gossiped like a pseudo claim** (`CERT_REVOKE`, a direct type re-stamped at
  each hop, rate limited per link, bounded fan-out): passed on only when it told
  us something new, and only when its issuer is a member we can place, so the
  epidemic dies out and a stranger's never starts. A record that does not verify is
  charged to the peer that sent it (an honest relay verifies before re-sending);
  one we already knew costs it nothing, because that is the ordinary end of an
  epidemic. `_catch_up` (`mesh/catchup.py`) tells a new neighbour the ones it lacks,
  so a node that was offline for the compromise learns of it on reconnecting
  rather than from the next handshake it wrongly accepts.
- **Enforced, not merely recorded.** `_enforce_revocation` drops the E2E
  session, the routing entry and every live link to that node. A revocation that
  only changed what future handshakes decide has revoked nothing an attacker is
  currently using — the same judgement as the Fleet app tearing down the shells
  a withdrawn capability had opened.
- **Announce before you enforce.** `_announce_revocation` picks the fan-out
  *synchronously*, then sends in the background. Enforcing tears down every link
  to the node named, so a list computed when the background task finally ran
  could be empty: on a node whose only link was that node, the revocation died
  where it was issued and nobody else ever heard.

## Capability negotiation: two nodes build the protocol they share

Source: `features.py`, `CAPABILITIES` in `node.py`.

A version number was the obvious answer and the wrong one. It puts every build
on one line and forces a comparison — *newer* or *older* — which answers the
wrong question twice: it has nothing to say about a node implementing half the
protocol plus one thing of its own, and it turns "I do not know this message"
into "you are ahead of me", one short step from treating an unfamiliar peer as a
broken one.

So a node announces **a set of names for what it can speak**, and two nodes work
in the intersection (`features.agree`). A build with an extra plane and a build
without it agree on everything they share; a node with something entirely of its
own is not mis-versioned, it is a node whose set contains a name we do not
recognise, and that costs nobody anything.

**This is what makes behavioural judgement possible at all.** Without it, "a
message I do not understand" and "a message I should not have been sent" are the
same event, and anything judging behaviour has to guess which one it is looking
at. Guess one way and a node running tomorrow's build is reported by every node
running today's; guess the other and the judgement is worthless, because
everything unrecognised is excused.

Three rules, and they are load-bearing:

1. **The envelope never changes.** `BASE_VERSION` exists so a node can refuse a
   negotiation it cannot parse, and for nothing else. Everything that evolves
   evolves as a name in the set — a second version of this format would be the
   very problem it removes.
2. **Silence means the classic set.** `peer_speaks` returns True for a peer that
   has announced nothing: that is a node from before this existed, not one with
   no features. Read the other way, the negotiation would be an upgrade that
   cuts off everyone who has not taken it.

   The rule is "it must keep working **exactly as it did**", and that sentence
   points both ways. Every name in the classic set predates the announcement, so
   a silent peer must go on receiving all of them. A name added *after* the
   negotiation is the opposite case: silence there is a peer that has never
   heard of it, and sending it the new thing is not what it received before — it
   is a message it drops and an answer we then wait for. Those names are listed
   in `features.SINCE_NEGOTIATION` and asked through **`peer_announces`**, which
   requires the name to have actually been said. The first plane to need it was
   the keepalive accord, where the cost of getting it wrong is not a lost
   feature but a **healthy link measured as losing every probe** (see
   `gotchas.md`).
3. **Negotiation may only ever add.** No name switches off a check, weakens a
   cipher, skips a verification or widens an authorisation. The announcement
   happens *before* anybody has proved anything, so a name that could weaken
   something would be the way in. What is negotiated is only which **optional
   messages** are worth sending — the gossip planes, the directory, renewal,
   revocation, the keepalive accord, multi-link operation,
   releases — and which of two equally strong hashes a link's
   `msg_id` is sent under (below). A test asserts no feature name reads like a
   check.

   That test is blunt on purpose: it refuses any name containing "key", among
   others. A plane that trips it is renamed, never exempted.

   The accord is worth a second look against this rule, because it is the first
   negotiated thing that changes what a node *does* rather than what it sends.
   It still only ever adds, and the whole plane is built around one property:
   **nothing a peer sends lowers this node's own probe interval.** Each node
   declares a range per mode — four numbers, not two — and both agreed cadences
   come out as a `max` over something each of them declared, so there is no
   expression a peer's number enters where being smaller helps it. Not a
   constant bolted on afterwards: the shape of the arithmetic (see
   `transports.md`, and `gotchas.md` for the two-number model it replaced, where
   the ceiling was a `min` and therefore a lever). A `KA_REQUEST` may only ever
   ask for *less*, and lapses rather than sticking. A peer that announces
   nothing keeps the twenty-second interval it always had. That property is what
   would have to hold for the plane to be safe, so it is the one the tests
   state — `test_no_declaration_at_all_can_lower_either_cadence` sweeps every
   corner of the hard range rather than arguing it.

   `msgid_b2b` is the second, and the first to touch something every relay
   *verifies*: the hash a link's `msg_id` is computed with (`protocol.md`). It
   passes the rule on three properties, each tested in `test_msg_id_hash.py`.
   **It chooses between two equally strong hashes**: both are 64-bit
   truncations, so stripping the name costs speed and never a check. **It only
   decides what this node sends**: a receiver accepts either id whatever was
   agreed, so no record — forged, stripped or late — can make it accept a packet
   it would otherwise refuse. **The replay window keys on the node's own
   BLAKE2b id**, never on the header, so the choice of hash cannot be used to
   get one packet through dedup twice. What a forged record *can* do is what a
   forged record could always do with any name in `SINCE_NEGOTIATION`: make this
   node send a silent old peer something it drops — here, ids it cannot verify.
   That needs a frame injected into the link, by which point dropping the
   traffic was already on offer.

Mechanics: **on a version-2 link** the names travel inside the signed exchange, so
nobody can strip or add one. **On a version-1 link** the announcement rides the round trip that was happening anyway (the
server sends it with its `CHALLENGE`, the client answers it on receiving one), so
it costs no extra exchange and no latency. It is reachable **pre-authentication**
on purpose — the point is knowing what to send *during* a join — and carries no
secret and grants nothing. It is re-sent once the link is authenticated, and
that record is the one that counts: until then the claim is unsigned, so a
machine in the middle could strip names from it. Stripping can only ever take
away an optional plane, which is exactly why rule 3 is not optional.

**A fixed-size body is not an exemption.** Every message on a negotiated plane
reads *too short* as malformed and *longer than we understand* as a newer build
— including the ones whose body is a fixed struct today. An exact length check
reads like rigour and is the same bug as reading silence as refusal: it reports
every node running tomorrow's code. See `gotchas.md`.

## A session token is a secret, and it is compared like one

The charter states it without an exception — *secrets compared in constant time
(`hmac.compare_digest`)* — and the console had one nobody had written down. A
live session lived in `dict[token] -> deadline`, so the comparison on **every
request** was a dictionary lookup, which compares strings and stops at the first
difference.

The table is keyed by a **handle** now — the SHA-256 of the token — and the
token itself is then compared with `hmac.compare_digest`. The digest is what
indexes the table, so what an attacker could time is a lookup on a value they
cannot invert into a session; the acceptance is the constant-time comparison
after it. Same O(1), same sliding expiry, same revocation.

Honest about the size of it: the token is 32 bytes from `secrets`, and the
timing signal from a hash-table lookup is very weak. This is not a hole that was
being walked through. It is an absolute that was not absolute, which is the kind
of thing that stays wrong until something else leans on it.

### A session that outlives the process (`console_sessions.py`)

`nmeshctl login --for 8h` asks for a session that survives the node's restarts
— an update is a restart, and an operator at a terminal must not be signed out
by one. What changes from a tab's session, and why each is the way it is:

- **Written down, as a hash only** (`console.sessions`, 0600 from its first
  byte, replaced atomically). The token is 32 bytes from `secrets`, so the
  SHA-256 indexing it is not invertible into a way in, and a reader of the file
  learns that sessions exist and until when, never one they could use.
- **An absolute end, never sliding**, chosen at login and capped at 24 h. A
  credential sitting in a file on another machine ends on a date somebody
  chose, not whenever its holder stops using it. A deadline further than any
  login could have asked for is dropped on load rather than believed.
- **Bounded** (16, the oldest pushed out) and **ended by everything that ends
  the others**: sign-out, a password change through the console (the caller's
  own spared, as for a tab), and `install.sh --reset-password`, which changes
  the credential without the console and so removes the file itself — a reset
  is what somebody does who thinks a way in was stolen.
- **No cookie.** A browser never asks for one, and a cookie would hand a tab a
  session that outlives the tab.

### `full`: the grant that is every grant

Every grant in the fleet ledger names one thing, and one never implies another
— except `full`, whose meaning is "all of them", plus the two things none of
them gives: the console answering as if the operator sat at the machine
(`Origin.FULL`, which reaches the local-only operations), and the node acting as
a **jump host** towards the nodes it manages. It is asked for and given like
the others, by a human on the machine that bears it, and taken back the same
way. Holding it is checked through one function (`fleet_state.effective_caps`)
wherever a grant is checked, so "holds `full`" and "holds everything" cannot be
two answers. The question to ask before granting it is the charter's: *what
would they do with this?* — everything this node can do, to it and through it.

## Being in the network is not being trusted (`conduct.py`)

A membership says an issuer vouched for an identity **once**. It says nothing
about how that identity behaves afterwards, and an authenticated peer is exactly
the adversary the threat model names. What a node does about it is two things,
both its own, both in memory, and neither of them said to anybody else.

### A budget: how often we work for one node

`Budget` counts one kind of message per node and per window (`_within_budget`,
one table for every kind, `_BUDGET_TRACKED` entries). Past the ceiling the message
is dropped, the log says so once a minute, and **nothing is held against anybody**:
an honest node can be busy, and a hub is. The key is the authenticated identity
where there is one, the remote address before that (`_rate_key`), so a fresh link
does not give a fresh budget. The ceilings stay per kind (`_*_RATE_MAX`): the kinds
are not comparable, and one shared count would let the cheapest spend what the
others need.

### A count: what a correct node never does

`Conduct` keeps one number per identity, of things a correct node never does, seen on a
sealed link:

| What is counted | Why it is certain | Where |
|---|---|---|
| a frame that opens under the link's own key and holds no packet | only the far end has that key | `_Peer._loop` |
| a message too short or in a form its kind does not allow | longer is a newer build, and is read | handlers, `_charge_abuse` |
| a signed record that does not verify, on a plane re-sent in one's own name | an honest relay verifies before passing on | `_charge_author`, `_on_gov` |
| a piece of a release that is not what was asked for | it answers our own question | `mesh/releases.py` |
| what an app reports, up to half the limit | the app's word, see below | `report_abuse` |

One fault is forgotten every `DRAIN` = 60 s. At `LIMIT` = 32 the identity is
**refused for `HOLD` = 30 minutes**, and then starts again from nothing:

- every link with it is cut (`_Peer.cut`: what still arrives on one is not read,
  and it is never chased, `_never_dialled`);
- no new link is made with it, from either side and in either protocol version,
  checked as soon as the exchange proves who it is and before anything else is
  spent on it. It is told so in a sealed `REFUSE` (code 8): the person who runs that
  machine reads why, in case it is only broken;
- a routed packet *to us* from it is dropped on its header, whichever relay carried
  it (`_refuse_routed`). What we hold against a node never decides what we relay to
  somebody else.

The console shows each count, the reason of the last fault and how long a refusal
lasts, under Advanced, Trust, and `trust.forgive` clears it. The alert board says
when a machine is refused. A restart forgets everything here: a refusal is shorter
than most of the reasons to restart, and a file of them would outlive the fault.

### What is not counted, and why

Every false alarm cuts a working machine off, so what is not certain is left out:

- **What anybody on the path can write.** A frame that does not open under the
  link's key is dropped and counted nowhere. One the medium cannot read is counted on
  the link (`_Peer.note_abuse`, `_MAX_MALFORMED`), which is closed and dialled again;
  the identity owes nothing. The same count is all there is for a
  link with no identity, and bounds what a stranger can hold open.
- **What a relay carried.** A routed packet is passed on without being read, and its
  `src_id` is only a claim. Nine bad records from a third party used to get an honest
  relay cut off.
- **Speed.** That is the budget's.
- **What a newer version may mean.** A longer message, an unknown type, a signed
  record of another version, kind or flag (`is_later`, `wire.Later`), and a name with a
  character this machine's Unicode does not know (`from_a_later_unicode`: the tables
  come with Python, and a recent emoji had an honest neighbour punished). None is kept.
  A neighbour updated before this node hands over every record it holds when the link
  comes up: charged one by one, that alone would refuse it.
- **What is said on a version-1 link.** Its frames are in the clear, so a message in a
  machine's name may have been written on the way. The link is counted and closed, the
  identity is not refused (`_Peer.charge`); a hostile member of a version-1 network can
  therefore come back, which ends with version 1.
- **What another node says.** There are no accusations: nothing is announced about a
  third node and nothing heard about one is listened to. If hearsay could get a node
  cut off, anybody able to speak could cut anybody off.

### An app reports, the node decides

Only chat knows what too many messages is. Each app holds its senders to its own
limits, **per kind**, drops what goes past them, and reports the sender once per spent
window: `app_guard.AppGuard` is that loop written once, and the report reaches
`MeshNode.report_abuse` through the connector's `_ABUSE` frame, where the app id comes
from the session and never from the frame. What reports add up to is the node's:

- on their own they fill at most half the count (`FROM_APPS`), so an app that is
  wrong, or that lies, turns nobody away. The app has already dropped the messages;
- nothing is answered: an app that could read the count back would have a probe for
  how much it can get away with;
- nothing is ever held against ourselves.

### What was here before

Up to 0.5.0 this section held a reputation: signed accusations passed between nodes,
witnesses, families of voices, eight behavioural rules, a silent hold on a link
before it was let go, and signed requests asking relays to stop carrying a node. On
a network of a few machines none of the rules could fire usefully, an accusation could
decide nothing alone, and an honest node caught by the hold saw a dead link that
nothing explained. The numbers 0x25 and 0x33 and the names `abuse` and `stoprelay`
are never reused, and a node that still sends them is ignored and not charged. Settings
of the old thresholds are ignored with a line that says so.

**Closing a link is outside the budget of detached tasks** (`_spawn_closing`) and is
never refused: a link taken out of the table whose close was dropped lived on as a
ghost. What bounds it is `_LINK_CLOSE_TIMEOUT = 10 s` per close, and no link is
accepted while `_MAX_PEERS` closes are pending.

### Equivocation: the one report that needs no trusted messenger
(`equivocation.py`)

What one node says about another is one node's word, and is not listened to.
One shape of report escapes this today. An **equivocation proof** is two records *signed by
the same key* that cannot both have been meant:

| Kind | The contradiction | Where it is caught |
|---|---|---|
| `KIND_PACKAGE` | one node, one instant, two different packages under one name | `PackageBook.offer` |
| `KIND_PSEUDO` | one node, one instant, two different names | `PseudoBook.offer` |

Forging either half needs the private key of the node it accuses. So the
messenger contributes nothing but transport, and there is nothing to trust them
about — a receiver checks the pair itself, exactly as it checks any other
signature, and reaches the same verdict whoever handed it over. This is what
lets a proof travel: it is *self-authenticating* in the same sense a name claim
is, which is why both are safe to accept from strangers and re-serve.

Three properties keep it that way:

- **Nothing here signs anything.** The proof carries two records that were
  already signed, on paths that already existed, for their own reasons. No new
  signing domain, no new key material, nothing on any hot path.
- **The subject is derived from the records**, never carried beside them. A
  proof cannot name a victim: whoever it accuses is whoever signed both halves.
- **Order is not meaningful.** Which half arrived first is a fact about the
  network, never about the signer, and a proof that depended on it would be a
  proof somebody could argue with.

Both detections run **before** their anti-rollback check, deliberately. A
book that dropped the older descriptor first would never see the pair, and
showing the older half second is precisely how an attacker would arrange that.

What it costs the accused, today, is narrow and deliberate: a watched app is no longer
installed **unattended** from the record of a node caught contradicting itself, its card
says so, and the node's activity feed notes it. A human may still install by hand.
Nothing is cut off and no count moves: the proof is about one key having lied once,
not about how the node behaves on the wire. Both tables are bounded like everything else
an outsider can grow (`_MAX_EQUIVOCATIONS`). The two directory
books make room by the rank the node gives (`SignedBook._note_equivocation`): eight free
identities contradicting themselves used to fill the table for good.

**It does not travel yet.** Both proofs are built and kept locally, and the
consequence is local. Passing one to a neighbour is the obvious next step and is
deliberately not taken here: a 20 kB record re-broadcast on the say-so of one
arrival is an amplifier, and the gossip needs the same bounding, deduplication
and rate limiting every other flood on this mesh has before it is worth having.
The format is the part that had to exist first, because it is what makes the
report checkable at all.

What this is **not** is two publishers disagreeing: honest publishers fork by accident,
and a quorum already counts only those who signed the same code. Equivocation is one key
contradicting *itself*, which no accident produces.

### Contracts and proofs of a breach
(`proto2/contract.py`, `proto2/proofs.py`)

**Built and tested as pure code; no node signs a contract or refuses anybody by it
yet.** What follows is what the two modules do.

**A proof is the last resort, not the defence.** Each fault proved here first has no
effect on who receives it: a message that breaks the contract is never read, a second
announcement under one place replaces nothing. Refusing its author comes after, and
nothing may rely on it.

A sealed link convinces its two ends and nobody else: both hold the key, so either
could have written the frame it shows. Three things make a breach provable to all:

- **The contract** (`Terms`) lists the kinds of message two ends accept from each
  other, how long each may be, the most each end accepts to receive a second, and one
  Ed25519 key per end made for it alone. Going over that rate proves nothing: a crowded
  path delivers late and all at once. Each end
  signs it with its ML-DSA identity. It lasts a day at most; to speak otherwise, they
  sign another.
- **The label** is that light key's signature over the contract, the side, the kind,
  the length and the hash of a control message. `hear` checks it before anything reads the
  message: without a good label it is dropped unread, with one its author has signed
  the breach.
- **The proof** is the contract, its subject's signature, and that label. The message
  is **not** in it: it may be an exploit, and a proof goes to every node. So only two
  things can be proved this way, a kind the contract does not list and a length over
  its limit. Both are comparisons, so every version of the program answers the same.

| An attacker who… | gets |
|---|---|
| shows a message it received | nothing: the label holds only for that kind, length, content and contract |
| changes the contract afterwards | nothing: the subject's identity did not sign that one |
| proposes a contract that forbids something ordinary | nothing: `Speaker` refuses to label a breach, so an honest node has none to its name |
| breaks a contract every hour to flood the network with proofs | one news a day (`Book.absorb`) |
| proves things against identities made for it | nothing: only members count |
| forges a light key later, with a quantum computer | nothing: a proof not known within two days of its date is not taken |

What a person writes is not labelled, on purpose: the one they wrote to could show it to
anybody. Its length is checked between the two ends and proves nothing.

`Book` keeps who is refused: 30 days from the date **in** the proof, so everywhere until
the same moment. `lift` forgives every fault up to a date, never one to come. `cuts`
answers whether to refuse links, and holds back when the same fault struck a quarter of
the neighbours, two at least, within a day: that is a bug of ours. The price is that
somebody who already holds a quarter of our neighbours can stay linked; `fault` still
names them.

**Not done**: the exchange of contracts on a link, the labels on the wire, spreading the
proofs, keeping the book on disk, two announcements under one place as a second kind of
proof, and malformed content, which needs somebody to read it.

### No table of keys seen first

There is **no TOFU table**. There used to be one (`trust.py`, `NodeID → DSA
key`), wired to nothing and imported only by
its own tests. It could not have helped anywhere it was offered: every identity
in this tree — a certificate subject, an app-auth assertion, a pseudo claim, an
app's signer — has its id *derived* from the key presented, so there is no
id that can disagree with its key and nothing for a first-use table to catch.
The check that matters is the derivation itself, and it is made at every gate.

## Invitations

How a machine is let in, what the two forms of an invitation protect, and what a host
checks: [`network.md`](network.md#inviting).

## Admission: a link that never proves itself does not keep its place

`_MAX_PEERS` bounds open links, and `_MAX_UNAUTH_PEERS` bounds how many of them
may still be unauthenticated. Past `_HANDSHAKE_DEADLINE` an unauthenticated link
is swept (`_reap_stale_unauthenticated`, a bounded pass run when the pressure is
felt, not a timer per peer).

The transport read timeout is no defence on its own: any packet resets it,
including one the gates drop at the first test, so a byte every thirty seconds
held a slot indefinitely. And a full `_peers` also stops `_dial_uri` dialling —
so 128 idle sockets did not merely block new peers, they left the node unable to
re-join the mesh they had pushed it out of.

**A full waiting room makes room; it does not close.** Turning the newcomer away
at the ceiling handed the door to the first sockets that said nothing.
`_make_room_for_stranger` ends the oldest link, silent ones first, of the address
that holds the most. Of the 64 places, `_UNAUTH_FOR_MEMBERS` (16) are only for
addresses known to be a member's, so a flood of strangers cannot keep a member out.
One address (one IPv6 /64) holds at most `_MAX_UNAUTH_PER_SOURCE` (16). A medium
without addresses has only the global ceiling. Links we dialled are never the ones
that go.

A link both ends accepted is ended without waiting for the sweep: a `CHALLENGE`
arriving on a link this node accepted and challenged itself means neither end
will dial (`_end_double_accept`, `gotchas.md` "Both ends accepted the link").
Ending it costs a FIN; answering it with a handshake would be a ~21 kB reply to
one datagram from any source address, so this node never takes the dialler's
part on a link it accepted.
For `_DOUBLE_ACCEPT_HOLD` afterwards, a link accepted from the very same address
is closed before this node says anything on it — bounded to
`_DOUBLE_ACCEPT_TRACKED` addresses. A far end dialling normally does so from a
fresh source port, and a punched link is adopted rather than accepted, so
neither waits on the hold.

A link this node accepted that has delivered **not one packet** by
`_HANDSHAKE_DEADLINE` is ended on every keepalive sweep, pressure or not
(`_reap_mute_accepted`). Seen live: a UDP far end that never sent a challenge
kept one up for 991 s on transport keepalives alone, out of reach of the guard
above (which needs a challenge) and of the sweep (which needs the ceiling).

## The version-1 handshake

Between two direct neighbours, one of which is not upgraded. The version-2 exchange
is in [`links-and-sessions.md`](links-and-sessions.md#the-link-exchange).

Flow (see `_on_new_transport`, `_handle_challenge`, `initiate_handshake`,
`_handle_handshake`, `_handle_handshake_ack`):

1. The server accepting a connection sends a **CHALLENGE** (random, and marks
   `pending_challenge`).
2. The client answers through `initiate_handshake`: **HANDSHAKE** = ML-KEM
   public key + ML-DSA public key + certificate chain +
   `sign(challenge‖kem_pub‖dsa_pub)`.
3. The server (`_handle_handshake`) verifies `claimed_id`, verifies the
   signature, verifies that the chain is **the sender's own** and reaches a root
   (`verify_chain_of`), encapsulates ML-KEM → `HANDSHAKE_ACK` = ML-KEM ciphertext +
   its DSA key + its chain + an empty field where a new certificate used to be + a
   signature. `peer.session =
   SessionKey(shared_secret)`.

   **In that order, and it matters.** This handler is reachable on an
   unauthenticated link, and a failed attempt clears neither of its guards, so
   the same connection may try again. `claimed_id != NodeID(src_id)` is two
   SHA-256s and rules the packet out; the handshake signature is one ML-DSA
   verification; parsing the chain is one *per certificate* in it. So the
   payload is sliced without parsing the chain (`_split_handshake`), the cheap
   test runs first, and `_decode_chain` — which verifies as it builds — runs
   only once the packet has earned it. `_MAX_HANDSHAKE_ATTEMPTS` bounds how
   many tries one link gets at all, and `_decode_chain` refuses a chain longer
   than `_ENTRY_CHAIN_MAX`.
   **The ACK leaves before anything else.** Once `peer.session` is set, the
   peer has proved who it is and is owed its answer, so the ACK is built and
   sent immediately; the bookkeeping that follows (duplicate-link collapse,
   change notices, the catalog/release/pseudo syncs) all happens after it. It
   used to run first, and one of those lines closed the very link the answer
   was about to go down — see `gotchas.md` and `transports.md`.
4. The client (`_handle_handshake_ack`) verifies and decapsulates → the same
   `SessionKey`. Everything that can refuse the answer runs before anything is
   kept from it: identity (`expected_id`), signature, the chain, decapsulation.
   **No answer can plant a root**: a chain has to reach one this node already trusts.
   A new root is only ever taken from the invitation a person entered, once its host
   has proved the invitation's secret (`InvitesMixin`, `src/mesh/invites.py`), or
   pinned by the operator.

### Refusing out loud

Every test above drops the packet with no side effect, which is the rule. What
neither handler used to do is **say so**, and a node that refuses in silence
cannot be debugged: the far end retries for ever, each attempt dies at one of a
dozen tests, and nothing anywhere names the test.

Both handlers now call `_refuse_handshake(packet, reason)`. It changes nothing
on the wire — no reply, no side effect, the packet is still dropped — and
records the reason for the operator (`node.handshake_refusals()`, shown in the
console under Advanced → Trust, *Refused connections*). Counted **per reason, never per peer**:
the reasons are this file's own words, so nothing a peer sends can grow the
store, and `_REFUSALS_KEPT` bounds it regardless. The most recent id refused
under each reason is kept, which is a fixed 20 bytes.

Telling an operator why *their own node* refused is not telling an attacker
anything: the console is authenticated, and the refusing node sends nothing
back.

From then on `peer.authenticated_id` is set on both sides. Both sides sign, but only
the side that accepted the link sends a challenge: the answer signs that same challenge
back, so the side that dialled gets **no proof that the answer is fresh** beyond the key
exchange it carries. Version 2 makes both sides contribute.
**The frames of a version-1 link are not encrypted**: a
key is agreed and seals nothing (`BUGSVULNS.MD`, finding 173). Application data is
end-to-end encrypted all the same.

> **Address invariant note**: the handshake does **not** yet carry the peer's
> full set of announced addresses. After authentication we only know the address
> that was dialled (client) or none at all (server: `_routing.add(id, [],
> pub)`). The full set arrives by **gossip** (a PING carrying
> `announced_uris`, FOUND_NODE). See `routing.md` §address propagation for the
> intended invariant and its mechanism.

## Version-1 sessions

End-to-end sessions with nodes that are not upgraded. Those of version 2 are in
[`links-and-sessions.md`](links-and-sessions.md#end-to-end-sessions).

`_initiate_e2e_handshake` / `_handle_e2e_handshake(_ack)`: ML-KEM + signature +
chain, but **routed** across the mesh (`_ROUTABLE_TYPES`) to the final
destination. Result: `_e2e_sessions[peer]`. DATA is encrypted under that E2E
session (`create_encrypted`): **relays never decrypt** — they see only the
routing header.

The chain must be the sender's own here too (`verify_chain_of`), on the request
and on the answer. The checks run cheapest first: the fields are split without
parsing the chain (`_split_e2e`), then the id against the key, then our own
state, then an allowance (`_e2e_handshake_allowed`: `_E2E_RATE_MAX` a window per
link, `_E2E_RATE_PER_SENDER` of them for one claimed sender), then one signature,
and only then the chain, which costs a verification per certificate.

> **Open (`BUGSVULNS.MD` 160).** The answer signs `nonce ‖ ciphertext ‖ key`, a
> format it shares with `HANDSHAKE_ACK`, over a nonce the asker chose. It takes a
> change of the wire format: version 2 has it, and this path stays open while the
> network accepts version 1.

### Re-keying on the responder's side: a probed candidate, never a blind overwrite

A valid version-1 handshake is **always** taken as a candidate. Nothing in it says
when it was made: with no session live, a recording would become one that nobody can
read, and swallow what we send. One arriving while a session is live may also be a late
duplicate (a retry every 5 s, a slow relayed path) or a genuine re-key (the peer
lost its session). Overwriting the session blindly poisons the link in the
duplicate case (the initiator ignores the ACK, keeps the old key → a permanent
key disagreement → every DATA silently dropped at the GCM). The responder
therefore derives a **candidate** session (`_e2e_rekey`, bounded by
`_E2E_REKEY_MAX`, TTL `_E2E_REKEY_TTL`), ACKs normally, and **promotes** the
candidate only when a DATA **decrypts** under it (`_handle_data`) — proof that
the peer really holds the new key. What we had waiting for that peer leaves then, and
not before.

Why this is safe: planting a candidate requires the peer's ML-DSA identity (a
fresh signature + an anchored chain, as for a normal establishment); promoting
it requires decapsulating the KEM (only the holder of the KEM secret produces a
valid DATA). A **replayed** handshake produces a candidate the attacker can
never promote (they cannot decapsulate our fresh ciphertext) → it expires. A
legitimate duplicate breaks nothing: the live session is kept.

## Application identity (on top of the E2E session)

Source: `app_auth.py`, exposed by `node.app_auth(app_id)` and by the connector's
`AUTH_*` frames. Full detail: [`Docs/AppAuth/guide`](../AppAuth/guide).

The E2E session authenticates the **transport**: when a DATA payload reaches an
app, its `src_id` is proven. But that proof is confined to a live session —
unrecoverable after a restart, untransferable, and silent about **intent**.
`app_auth` adds an **assertion**: an ML-DSA-signed statement that "node S
asserts, in app A, to B, for purpose P, over context C, at time T", portable,
scoped, fresh and single-use.

Two security invariants, not to be broken:

- **This is not a signing oracle.** The same ML-DSA key signs certificates,
  handshakes, releases and directory claims. Nothing in `app_auth` signs bytes
  supplied by the app: the signed input is always
  `b"nmesh-app-auth-v1" ‖ <bounded structured fields>`, and free-form context
  only enters through a 32-byte hash. The domain is distinct from every other in
  the repository. An app therefore cannot get a certificate body signed.
- **The `app_id` comes from the session, never from the frame** — as for the
  drawer and the per-app DHT. An app cannot issue for another's section.

The signer's identity is not a separate field: `NodeID` derives from the key
presented, so there is no id to lie about (the same invariant as the handshake).

**The signing domains, in one place.** One identity key signs everything, so
each use gets its own domain and none of them can be replayed as another:
`nmesh-app-auth-v1` (assertions), `nmesh-app-release-v1` (app packages),
`nmesh-pseudo-v2` (a node's claim to a name — see below), `nmesh-revocation-v1`,
the two halves of a package
record (`nmesh-package-dir-v2`, [`routing.md`](routing.md#the-package-directory-who-publishes-what)),
the `nmesh2 …` contexts of version 2, one per document and one per side of an exchange
(`src/proto2/documents.py`, `exchange.py`), plus the two inputs of version 1 that carry
no domain: the certificate body and the handshake. A new use means a new domain, not reusing the
nearest one. A release of the program is signed by other keys altogether, under
`nmesh-release-v2` ([`updates.md`](updates.md#the-package)).

`verify_assertion` orders its checks from cheapest to most expensive, and burns
the anti-replay nonce **after the signature**, not before it. Everything ahead of
the signature is structural — an attacker copies the app id, the audience, the
purpose and the ctx off a legitimate assertion and picks a fresh timestamp — so
claiming the nonce there let unsigned rubbish evict live entries from the
bounded cache, which reopens the replay window the cache exists to close. A
claim is a mutation, and mutations go after the last gate.

**Authentication is not authorisation.** An assertion proves "who, for what";
deciding whether that "who" is allowed remains the app's job. The Fleet app
(`Docs/Apps/fleet`) keeps a local, persistent capability ledger for that, and
requires **all three** gates: an authenticated mesh peer, enrolled with the
capability, and a fresh signature over the exact bytes of the command.

The `manage` capability adds a second key rather than widening the first: the
mesh grant opens the channel, the **target's console password** opens the
session, and the two are held by different people. The relayed call is
**replayed against the target's own console** (loopback, pinned certificate), so
session checking, ceilings and the slowing of guesses are the console's own
— a relay that answered by itself would be a second front door with its own bugs.

`passwordless` is the one case where that second key is **given rather than
typed**, and it exists because of a machine where nobody can type it: a node an
operator provisioned generated its own console password on first start and
printed it to a log on a box with no screen. The grant then *is* the second key,
and it is granted the way every other right is — by a human on the target, or by
the pre-authorisation that stands in for one on a machine they just installed.
It skips the password and nothing else: the mesh session, the ledger entry and a
fresh signature are all still required, the session it mints is an ordinary
console session with the console's own expiry, `manage` is still needed to carry
a call, and taking either right back **ends the sessions already open** rather
than only stopping the next one.

That ledger is never widened by the network. A right is only ever added by a
local decision on the machine that bears it; the one message that touches
capabilities without a human (`ENROL_NARROW`) is **intersected** with what its
sender already holds, so it can only take some away. Without that asymmetry the
weakest capability would be enough to reach all the others.

## Apps on this node: what each one may do (`app_perms.py`)

The data connector is a door on this machine, and everything that comes through
it is a local process — still not a trusted one. What an app may do is a
**permission**, named in a tree (`readstate.*` to look, `control.*` to act,
`modding` to replace what the node does), asked for in the app's manifest and
granted by a person on the Apps page. Three properties carry the weight:

* **a grant is held by an identity, and the identity is proved.** Each app has its
  own connector token (an HMAC of its app id under a secret the node keeps); the
  shared token says "a local process", is never answered anything above what
  every app always had, and does not open the section of an app that is known — a
  built-in, an installed package, one that ever used its own token or holds a grant
  (`DataConnector._needs_own_token`);
* **permissions never move themselves.** The operations that grant, forget or
  hand out a token are refused to every app origin, whatever it holds;
* **a mod is survived, not trusted.** A hook that fails, stalls or answers garbage
  is the native answer; what it hands on is validated again; and the operations
  that say what the node is and who may do what cannot be modded.

Details: [`../AppPermissions/guide`](../AppPermissions/guide).

## Pseudos (a name is a label, never an identity)

A node's identity is its `NodeID`, the hash of its ML-DSA public key. A pseudo
is the changeable name shown beside it. It never decides anything — not routing,
not authentication, not trust — so an attacker who registers a lookalike gains
nothing they did not already have.

What keeps it usable anyway is that a name never travels bare. It travels as a
**claim signed by the very identity it names**, and the id inside that claim is
derived from the key that signed it, so a claim can only ever bind a name to its
author's own node. That is why a claim from a stranger can be accepted, cached
and re-served without a second thought — see
[`routing.md`](routing.md) for the format.

**The form is checked, not repaired.** `src/pseudo.py` defines one canonical
spelling (NFC, no `C*`-category character, plain spaces only, single-spaced, at
most 50 characters), and a receiver re-derives it from what arrived. A pseudo
that is not already canonical is **refused, however well it is signed** — a
trailing space, a zero-width joiner or a right-to-left override is not sloppy
input, it is a name engineered to render as somebody else's. Refusing before
verifying also means a hostile name costs no signature check.

**A peer that sends one is charged for it.** A claim that is oversized,
unparseable, badly signed or non-canonical is a fault of the identity whose link
brought it ([above](#a-count-what-a-correct-node-never-does)): an honest relay
verifies before re-sending, so whoever hands us a bad claim either forged it or
forwarded without checking. The exception is a character a later Unicode than ours
may allow: that name is not kept, and nobody is charged.

**A name only moves forward.** Claims carry a timestamp that must strictly
increase per node id, so a relay replaying an old claim cannot roll somebody
back to a name they abandoned.

**No app can rename the node unless a person let it.** The connector exposes reading and
searching pseudos and nothing else. The node's name is shown in its console and used by
every app, so choosing it belongs to whoever runs the node — not to any app that
happens to hold a connector token. The one way in is the permission `control.node`
("Restart, rename, reconnect", marked dangerous): an app granted it can call
`pseudo.save`.
