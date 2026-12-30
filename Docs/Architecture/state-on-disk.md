# State on disk — what a node keeps, and how it does not lose it

Source: `safe_file.py`, `state_file.py`, and the stores below. No power cut,
full disk, passing read error, wrong clock or damaged file may cost a node its
identity, its membership, an app's data or a setting.

## The two halves

**Writing** is `safe_file.write_atomic`: a unique temporary name in the same
directory, every byte or an error (`os.write` may legally write fewer), `fsync`,
rename, `fsync` of the directory, `0600` from the first byte. The file is the old
one or the new one. No store has its own copy of this dance.

**Reading** is `state_file.StateFile`, which remembers what the read said until
the write comes. Three answers, never confused:

| What is there | The store starts with | Writes |
|---|---|---|
| Nothing | an empty state | go ahead |
| A file that cannot be **read** (no descriptors, a disk error; asked three times) | an empty state, for this run | **refused**, until a read succeeds |
| A file that reads and is **damaged** (not ours, truncated, too large) | an empty state | go ahead: the file was moved to `<name>.damaged-<time>`, three kept |

If a damaged file cannot be moved it is treated as unreadable. Each case is
written once to the log by file name. A write that could not be read back
(larger than the store's own reading ceiling) is refused as well. To give up on
an unreadable file, move it aside and restart.

## The stores

| File | Store | Beyond the common rule |
|---|---|---|
| `node.key` | `CryptoIdentity` | Never replaced by a new identity: unreadable, damaged, mismatched, or a link to something absent raises `CryptoError` and the node does not start. Only a file that does not exist makes one. Not rewritten when unchanged, so a full disk does not stop a start. |
| `node.certs`, `node.certs.bak` | `CertStore` | See below. |
| the session file | `SessionStore` | Version-1 sessions, peers and queued data; version-2 session keys are never written. Over 16 MiB, the oldest goes first: queued data, then peers, then handshakes, then sessions. |
| `node.network` | `NetworkStore` | The signed documents of the network, the invitations this node made and those it answers for. Encrypted under a key of the identity. Written before anything that depends on it leaves the node: an invitation is on disk before its text is shown, a reservation before the newcomer is told. See [`network.md`](network.md#on-disk). |
| the names file | `PseudoStore` | The 256 worth most: whom the node knows, then the latest heard. |
| `node.packages` | `PackageStore` | Signed package records, this node's own among them; one of its own is taken up again only for an app whose descriptor is still held. |
| `node.content/<key>` | `ContentStore` | What this node published or installed, one file per value, checked against its name when read; 64 MiB, oldest first. An altered file is removed: it is no longer that value. |
| `<app_id>.drawer` | `AppStorage` | See below. |
| `apps.json`, the permission book | `AppRegistry`, `PermissionBook` | Over its ceiling, the permission book drops what apps say about themselves, never a grant. |
| `publishers.json`, `subscriptions.json`, `appstore/installed.json` | `AppPublishers`, `Subscriptions`, `InstalledApps` | The app signers pinned here, the apps watched, the apps installed. An entry whose id does not follow from its key is dropped. |
| `update/` | `UpdateService`, read by `boot.py` | Requests, notes and the package this node serves; the program and `state.json` are elsewhere. See [`updates.md`](updates.md#on-disk). |
| `nmesh.conf` | `config` | See below. |

The formats are unchanged: a node on an older version reads what this one
writes, and ignores the backup. `autoinstall.json` and
`publisher-keys/`, which 0.4.x kept there, are neither read nor deleted.

## The certificate store

- **Loading never raises.** A damaged `node.certs` is set aside; what could be
  read of it and the backup are merged and written back at once. One entry that
  does not verify makes the file damaged — the entry may be our own membership.
- **`node.certs.bak`** follows a write only when something no peer could give
  back has changed (our membership chains, the anchors, the revocations, the
  lineage), not whenever a stranger's certificate arrives.
- **A missing `node.certs` beside a backup is a lost file.** To start fresh on
  purpose, remove both.
- **A date alone never deletes our membership.** The date is this machine's
  opinion. `prune_expired` leaves the longest-lived certificate each issuer gave
  us and the chains above it, `load` takes them in, and the bounds do not evict
  them. They verify for nobody while the clock says they are expired; when it is
  set right the chain is back, the cached one from that "future" included. At
  most `MAX_PER_SUBJECT` chains. A renewal or a revocation does remove them.

## An app's drawer

`get` and `list_keys` raise `OSError` while the drawer cannot be read; `put` and
`delete` return `False`; the next call tries the disk again. An app that caught
the error and started empty would then save that over the real thing, so **a key
whose `get` failed is not written until a later `get` of it has been
answered**. On the connector the failed `get` ends the connection: there is no
frame for "I do not know", and "absent" would be a lie. A `put` the disk refuses
changes nothing in memory either.

## The configuration file

`config.update(path, changes)` changes those settings and nothing else:
comments, settings of a newer version, lines that do not parse and bytes that
are not text stay as typed. `config.save` is the same with the difference to the
file worked out first; only a file that is absent or blank is rendered whole.

- The read, the change and the write happen under one lock, `config.locked`:
  between the threads of this process and between processes
  (`nmesh.conf.lock`, waited for five seconds, never deleted).
- A file that cannot be read, or is over the parser's bounds, is refused, never
  replaced by the defaults.
- It is always written `0600`. When root writes it (`install.sh`), the file and
  its lock keep the configuration's owner, or the node could no longer read it.
- `config.save` on the plane writes only what the form changed, after applying
  it: whatever another tab stored meanwhile stays. Settings of a transport this
  build does not have are kept.

## Writing beside the loop

The state writer calls `save` on a worker thread while the loop goes on changing
the same tables. Each store copies a table in one step (`list(d.items())`)
before walking it: walking the live one raises "dictionary changed size", and
nothing was written.
