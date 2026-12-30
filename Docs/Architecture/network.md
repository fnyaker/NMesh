# The network: members, decisions and invitations

Who belongs to a network, who may let somebody in, and how a new machine enters.
The formats and the reasons are in
[`Docs/Design/protocol-v2.md`](../Design/protocol-v2.md); how the link that carries
all this is sealed is in [`links-and-sessions.md`](links-and-sessions.md).

| Code | What it holds |
|---|---|
| `src/proto2/documents.py` | The signed documents and the messages that carry them. |
| `src/proto2/registry.py` | What a node holds of them, and who is a member (`judge`). |
| `src/proto2/codes.py` | The two texts of an invitation. |
| `src/proto2/invitations.py` | Books: those a node issued, those it answers for. |
| `src/proto2/cpace.py` | Proving a short code without showing it. |
| `src/mesh/network.py` | `NetworkMixin`: spreading, adopting, banning, designating. |
| `src/mesh/invites.py` | `InvitesMixin`: making an invitation, letting a machine in, joining. |
| `src/network_store.py` | One encrypted file holding all of it. |

## One root, some designated nodes, members

A network is named by the hash of one key: its **root**, the node that created it
(`create_network`). The root signs one document, the AUTHORITY, which lists the
**designated** nodes and the rules. Only the root and the designated nodes invite,
ban and renew memberships. A member decides nothing about others.

| Document | Signed by | Says |
|---|---|---|
| AUTHORITY | root | name, epoch, designated nodes, membership length, whether version 1 is still accepted |
| MEMBER | root or designated | this key is a member until that date |
| GRANT | root or designated | an invitation: one place, these hosts, until that date |
| ADMIT | a host named in the GRANT | this key used this invitation |
| BAN | root or designated | a ban, or the end of the signer's own |
| LIFT | root | the end of the bans of the others |
| COMMIT | a member, about itself | refuse version 1 with this key |

**The higher epoch wins.** Two different AUTHORITY of the same epoch mean the root's
key signed twice — a restored backup or a theft — so an alert is raised, and every
node keeps the one whose hash is greater, so all agree. Two different documents of
one subject and one date are settled the same way.

**Who is a member** (`Registry.judge`): the root; a designated node in office; the
holder of a valid MEMBER, or of a GRANT and its ADMIT; and, while version 1 is
allowed, a version-1 chain to a root this node trusts. A banned key is none of
them. A credential shown for another network is refused, except that a node in no
network yet may adopt the first one it meets (below).

- A MEMBER lasts 365 days unless the root chose otherwise, 400 at most. Past
  half of it a member asks any inviting node for another, inside a session, every
  ten minutes until it has it.
- A GRANT lasts 30 days at most, and one longer is void. Admission by a GRANT and an
  ADMIT ends 30 days after the GRANT, which is the time somebody has to turn it into
  a MEMBER. Two keys per invitation are kept, and the second raises an alert.
- **The root cannot be banned.** A designated node cannot be banned while in office,
  by anybody: the root takes it off the list first. `remove` in a new AUTHORITY does
  both, with the reason *stolen*. Whoever signed a ban ends it with a newer BAN of
  state 0; the root ends those of the others with a LIFT.
- **What a removed node signed falls with it**: its members and its bans. Before it
  is done, `members falls_with` lists them, and the root can keep the ones it names
  (it signs them again). *Retiring* a node only ends its office: what it signed
  stays, and it stays a member. *Dropping* a retired node then takes it off the
  list, and what only it signed falls; `nmeshctl members drop` names those machines
  before it asks.

### How they spread

`GOV` (0x36) crosses one sealed link at a time and is never forwarded. Two
neighbours compare their lists when a link comes up, every ten minutes, after an
adoption, and three seconds after something new came. What starts it is a SUM, a
digest of 16 bytes for each kind of document; equal, it ends there. Otherwise a HAVE
names what is held, only in the parts of the list that differ, and each end is sent
what it lacks, at most 64 documents at a time (`proto2/compare.py`, pure). Each node
passes on what was new to it. The names are cut up once for each change of the
registry (`_names_of`), so an answer costs no walk of the tables. Each document is verified before it is kept; a neighbour can cost 32
verifications a second.

Every table has a ceiling and a share per signer (`constants.py`, `V2_BANS_*`,
`V2_MEMBERS_*`, `V2_ADMITS_*`), so one designated node that goes bad cannot fill it
for the others. When a decision takes a neighbour out of the network its links and
sessions are closed.

### Dates

Signatures are judged by this machine's clock. Ten minutes of difference are
accepted for an invitation. A document dated ahead of the clock is taken up to
`V2_AHEAD_MAX` (400 days): a machine whose clock is late must still connect, and a
limit on the length of a document limits nothing if its start is free. A refusal is
not remembered, so a clock put right is enough.

## Inviting

There are two forms, and nothing else lets a machine in.

| | Short code | Long invitation |
|---|---|---|
| Looks like | 21 letters and digits, in groups of four | `nmesh2:` and a long text, or a `.nmesh` file |
| Names | **one** address, chosen by the node and just tried from outside | up to 16 machines, four addresses each |
| Lasts | 15 minutes, one hour at most | 24 hours, 30 days at most |
| For | reading out, typing | copying, scanning, sending a file |
| Protected by | a password-authenticated exchange (CPace): listening to a join gives no way to try codes | a 256-bit secret |

**A short code** carries an IPv4 address and 50 random bits, with four check symbols:
one or two wrong symbols are found and repaired. A repaired code is shown and waits
for a yes (`why` = `confirm`). It has 25 symbols when the port is not 9000. No name
is in it, so the newcomer learns whom it joined from the documents it receives.
`create_invitation` tries the inviting nodes, those online the longest first, and
keeps a TCP address that **another node just reached** (a *witness*: PROBE, PROBED).
With none it refuses (`no_witness`, `no_host`) and gives no code.

**Where nobody can check.** With `lan` the local address is used as it is, and works
only on the same network. With `addresses` the operator says where this very machine
answers: it is then the only host, and nothing is checked. That is how the first
machine of a network, which has nobody to ask, invites the second.

**A long invitation** names the hosts it could get: the root and the designated
nodes, and the members ticked by an operator for this (`set_invitation_hosts`).
Addresses nobody checked are named too, and the console says so.

### The hosts

A machine that is named **reserves a place before the text exists**: PLACE, then
PLACED with a status (0 kept, 1 clocks differ, 2 full, 3 refused). It writes the
invitation to disk first. A host keeps 64 places in all, at most 7 of them for short codes. An
inviter other than the host itself gets 48 of the first and 6 of the second at most,
so that none can take every place.
The one who invites need not stay on: any host of the invitation lets the machine
in by itself. An invitation can be withdrawn while it is unused; the hosts that are
off learn it when they come back, from the inviter's queue of messages, which lives
in memory for three days.

An address in a code is refused when it can only be a mistake: unspecified,
loopback, multicast, reserved, or port 0.

### Entering

1. The new machine dials the hosts, eight addresses at a time, three rounds, and
   **proves the code or the secret inside the key exchange**. A host that answers but
   does not know the secret cannot finish it.
2. The host reserves the invitation for that key **on disk**, then sends WELCOME: the
   AUTHORITY, the GRANT, the ADMIT it just signed, and a version-1 certificate too
   while the network still accepts version 1.
3. The machine writes them down, says JOINED, and is a member. The host marks the
   invitation used and tells the one who issued it, which signs the MEMBER. If the
   machine is cut off before JOINED it may try again with the same key; another key
   is refused.

One host at a time may receive the new machine's identity, so that two hosts cannot
both spend the invitation.

`join_network` takes the text as it was given. Its progress and its failures are one
status (`why`), and each has its sentence in the catalogues
(`join.why.*`). They are explained in [`FAQ.md`](../../FAQ.md#i-cannot-get-a-machine-into-the-network).

### Coming back

A member that comes back after its addresses changed uses, in this order, the links
and addresses it remembers, then the addresses of `entry_points` in its
configuration (`_try_entry_points`, while no link is authenticated). These are only
addresses: whoever answers must still prove it is a member.

They are tried from the once-a-second pass of `sealing.py`, which rests when there is
nothing to look after: `_invites_busy` keeps it awake while entry points are set and
no link is authenticated, or messages wait for an absent node.

## Version 1 and the move

A network made before version 2 has no AUTHORITY. `create_network` makes one with the
root's key and starts with version 1 **allowed**, when machines are known here by
their version-1 certificates; a network that starts empty starts closed.

- Machines already in it adopt the AUTHORITY from a neighbour when its root is the
  root they already trust, or when a person says which network is theirs
  (`members adopt`).
- `members commit` signs a COMMIT: whoever holds it refuses version 1 with that
  machine, so nobody can pass for it by the old way. The machine itself still
  answers in version 1 those that have not confirmed.
- The root closes version 1 with a new AUTHORITY (`legacy_allowed false`). It is
  refused while a machine on the list `not_ready` has not confirmed, unless that
  machine is given up by name; and while nobody but the root may invite.
- **`not_ready` lists the holders of version-2 documents only.** A machine known by
  its version-1 certificate alone is in `known` and is cut off by the closing, so the
  closing is refused (`cuts_off`) unless `given_up` names it too. The console shows
  the names, then sends them: one that appeared since is not in the list, and refuses.

- A machine in on one host's word is listed as `provisional`, with that host: a host
  can make one up, and what nobody sees nobody bans.
- `unrecognised` lists a proved key only if its version-1 chain, or a MEMBER of a
  listed issuer, was once of this network. Anybody can make keys.

## On disk

`network_store.py` keeps the documents, the places reserved, the invitations issued
and the nodes known, in one AES-GCM file whose key comes from the identity. No
session key is ever in it. Each copy has a number (`_network_rev`): an older one never
replaces a newer one, and `_keep_network` answers for its own copy, not for what
changed since. A damaged file is set
aside whole, and a file whose registry cannot be read too. See
[`state-on-disk.md`](state-on-disk.md).
