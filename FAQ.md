# FAQ — the failures people actually hit

The exact symptoms, what they mean, and the command that fixes them. Every
entry starts from the message you have in front of you.

For everything else: [`Docs/Setup/guide`](Docs/Setup/guide) (installation),
[`Docs/WebConsole/guide`](Docs/WebConsole/guide) (console),
[`Docs/Apps/fleet`](Docs/Apps/fleet) (remote management),
[`Docs/Architecture/gotchas.md`](Docs/Architecture/gotchas.md) (internal traps).

---

## I cannot get a machine into the network

There are two ways in, and no others. The old ones (ticket, code with an address,
relay, blocks to exchange, finding each other on the local network) are gone.

| | Short code | Long invitation |
|---|---|---|
| Looks like | 21 letters and digits, in groups of four | a text starting with `nmesh2:`, or a `.nmesh` file |
| Leads to | one machine, checked from outside just before | all the machines that may answer, up to 16 |
| Lasts | 15 minutes | 24 hours, up to 30 days |
| Use it | to read out or type | whenever you can copy, scan or send a file |

**If in doubt, make a long one.** It keeps working when one of the machines is off.

### The way that works

1. On your **first** machine, once: **Home → Create your network** (or
   `nmeshctl network create Home`). Copy its key file to a USB key: only this machine
   can name the ones that may invite.
2. On it, or on a machine it has allowed: **Machines → Add a machine → Invite a machine** (or `nmeshctl invite`,
   `nmeshctl invite --long --file laptop.nmesh`).
3. On the new machine: **Home → Use an invitation**, type, paste or open the file (or
   `nmeshctl join laptop.nmesh`).
4. Compare the **mark** shown on both. If they differ, you are in somebody else's
   network: leave it.

The new machine must reach a machine that answers: one with a public address and its
port open (9000 unless you changed it), or one on the same local network. **Nothing
goes round that**: two machines that are both behind a box with no open port cannot let
each other in, however good the invitation. Open a port on one of them, or use a small
public server as a member.

### Making the invitation: what the console says, and what to do

| It says | Do this |
|---|---|
| *This machine is in no network yet* | Create your network, on the machine that will be the main one. Do not create a second one on the newcomer. |
| *This machine may not invite* | Make it on the main machine, or give this one the right: **Members → Let it invite**. |
| *No machine of your network can be reached from the Internet* | Open port 9000 on the router towards one of them. If the new machine is close by: *For this local network only* (`nmeshctl invite --lan`). If you did open the port and know the address: *Advanced: give the address yourself*. |
| *No other machine of your network could check that the address works* | Normal when this machine is alone: nobody can try its address from outside. Make a long invitation, or one for the local network, or give the address yourself. |
| *A short code needs an address of the older kind (IPv4)* | Make a long invitation. |
| *This machine listens on no address of a local network* | Connect it to the network, then add a listener under **Reachability**. |
| *… did not reply* | The machine that should answer is off or cut off. Switch it on, then try again. |
| *… refused this invitation* | It has not heard yet that this machine may invite. Wait a minute. |
| *Too many invitations are waiting* | Withdraw those you no longer need. |
| *The clocks … differ by more than ten minutes* | Set the date and time on both machines. |

### Joining: what the console says, and what to do

| It says | What happened | Do this |
|---|---|---|
| *No machine answers there* | Nothing at that address: the machine is off, its port is closed, or this machine has no way out. | Under *What was tried* each address has its own result. Check the port is open **from outside**. An invitation for a local network works only on it. |
| *Something is at that address, but it does not answer like an NMesh machine* | Another program has the port, or NMesh there is older than version 2. | Update NMesh there, check it is running. |
| *This invitation is not known there* | It ran out, was withdrawn, or the machine that knew it lost its data. | Ask for a new one. |
| *Another machine has already used this invitation* | One invitation lets one machine in. | Ask for a new one. If nobody else should have had it, tell whoever made it: they can ban the machine that came in. |
| *This code does not match the machine that answered* | A wrong character that still made a valid code, or a different machine there now. | Compare the code, or ask for a new one. |
| *Another machine answers at that address now* | The address changed hands: two machines behind one public address, or an address given to somebody else. | Ask for a new invitation. |
| *The code was corrected* | One or two wrong characters were found and repaired. | Compare, then confirm. |
| *One end of the invitation is missing* | The text was cut by the application you sent it through. | Copy it again from `nmesh2:` to the last `;`, or send the file. |
| *made by an old version of NMesh* | A ticket or a code of version 1. | Update the machine that made it, then ask for a new one. |
| *This machine already belongs to a network* | It is in one, perhaps a test one of its own. | **Members → Leave this network**, then join. |
| *This machine is banned from that network* | | Somebody who may invite lifts the ban. A new invitation does not. |

A machine cut off half-way may try the same invitation again: it is kept for that
machine and refused to any other.

### It joined, then disappeared

Look at **Machines → See this network** on the new machine.

- *Its membership has run out*, or *no valid membership*: it was off for longer than a
  membership lasts (a year unless you changed it). Invite it again.
- Listed as a member but not connected: it is a network problem, not a membership one.
  See [below](#network--reachability). If none of the addresses it knew works any more,
  a new **long** invitation of the same network gives it fresh ones.

### A machine of the old network does not follow

Since version 2 a network has a main machine, and the others must be updated. Order
and reasons: [`Docs/Setup/guide`](Docs/Setup/guide), *Moving a network to version 2*. A
machine that is not in the network yet cannot use a version-1 invitation any more once
the machine that would have made it is updated.

---

## Updates

### `sudo: The "no new privileges" flag is set, which prevents sudo from running as root`

**When:** you click **Update** on a managed node (the `update` capability).

**What is happening.** The systemd unit `install.sh` writes is hardened, and one
of its directives is `NoNewPrivileges=yes`. The kernel then refuses **every
setuid binary** for that process and all its children, permanently — and `sudo`
is one of them. The right to update does exist (the root wrapper, the sudoers
rule); it is simply unusable from that process. Two hardening decisions in the
same project were contradicting each other.

**The fix.** On the machine concerned:

```bash
sudo ./install.sh --allow-update        # from a checkout of your own
```

The unit is rewritten with confinement compatible with the right that was
granted, and the service restarts. Check it:

```bash
systemctl cat nmesh | grep -E 'NoNewPrivileges|ProtectSystem'
#   NoNewPrivileges=no
#   ProtectSystem=no
```

Since that fix, confinement **follows the grant**, and the grant is now the
default: a plain `./install.sh` gives the node its one root command and writes
the unit that lets it use it. `./install.sh --no-allow-update` removes the
sudoers rule *and* re-hardens the unit — the two choices can no longer be made
separately, whichever way round you want them.

So the entry above is now a symptom of an **older install**, or of one someone
deliberately locked down: re-running `./install.sh` at all is the fix.

**Why three directives and not one.** `NoNewPrivileges=yes` blocks `sudo`;
`ProtectSystem=full` mounts `/usr` read-only, so a package manager could write
nothing even if `sudo` worked; `PrivateDevices=yes` hides devices some
post-install scripts need. `PrivateTmp=yes` stays — it gets in nobody's way.

**Without restarting right now?** There is no workaround: the flag is set when
the process starts and the kernel never removes it. An update run by hand on the
machine (`sudo apt update && sudo apt dist-upgrade`) still works — that is your
shell, not the node's process.

**In a container.** The same message appears with
`--security-opt no-new-privileges` (sometimes set by default). Remove it, or
update the image rather than the container: a node running from an image updates
by pulling a newer image, and the console says so.

### "cannot self-update" on a node's card

The node answered that it cannot update itself. The exact reason is in the
refusal shown when you click Update. The three cases:

| Message | Cause | Fix |
|---|---|---|
| `no package manager this node knows how to drive` | unrecognised distribution (or a minimal image with no `apt`/`dnf`/`apk`…) | update the machine some other way; NMesh does not guess a package manager |
| `no sudo or doas on this machine, and the node is not root` | the node runs under an unprivileged account and nothing allows escalation | `sudo ./install.sh` on the machine (the grant is the default; `--allow-update` names it explicitly) |
| `NoNewPrivileges` | see the entry above | `sudo ./install.sh` |

### The node updates, then does not come back

After an update **of NMesh** the node restarts on the new version. If that one dies
three times, or does not find the mesh again within half an hour, the next start goes back
to the version before; `nmeshctl updates status` says which runs and why. To go back by
hand, or when the console does not answer:
[`Docs/Updates/guide`](Docs/Updates/guide#going-back).

---

## Installation & startup

### `PermissionError: [Errno 13] … '/…/node.key'`

The state directory belongs to root while the node runs under another account —
typically an installation done with `sudo` before the node had its own service
account. Run `./install.sh` again: it repairs ownership as it goes.

### `NMesh needs Python 3.11 or newer`

Install one beside the system's own — it does not replace it — with its venv
package, then run the script again; it takes the newest one it finds:

```bash
sudo apt install python3.11 python3.11-venv      # Ubuntu 22.04
sudo dnf install python3.12                      # RHEL, Rocky, Alma 8 and 9
```

A node **already installed** on Python 3.10 keeps starting, with a warning. Once
a newer Python is there its next start rebuilds the virtualenv on it, and keeps
the old one if that fails.

### I uninstalled: is my node gone?

Not without `--purge`. `./install.sh --uninstall` prints where the identity was
kept; run `./install.sh` again and the same node is back. Versions up to
0.4.123, uninstalled **without root**, did delete it.

### I lost the console password

On the machine:

```bash
sudo ./install.sh --reset-password      # from a checkout of your own
```

A new password is generated and printed **once**. This is deliberately the only
route: it requires access to the state directory, which is exactly the level of
privilege such a power deserves.

### I never had it — how do I reach a node I provisioned?

You do not need it. A machine deployed from *Fleet → Install on a new machine*
generates its own password on first start and prints it to a log nobody reads,
so the deploy form grants `manage` **and** `passwordless` by default: pick that
node in the console's context selector and it lets you straight in, on the
strength of the grant. Set a password of your own from
**Settings → Console password** once you are there, and untick `passwordless`
on that node if you would rather be asked for it. Deployed before this existed? Reset it on the machine as
above, or grant `passwordless` from that node's own *Fleet* page.

---

## Network & reachability

### Two nodes cannot see each other although the addresses look right

Open the peer's details (**Machines → the machine's name**): the **Addresses** table
says what each address did — `in-use`, `timeout`, `refused`, `untried` — with
the reason and the duration. That is nearly always enough to tell "firewall"
from "wrong address" from "never tried".

### A link has good latency but the traffic is bad

Look at **jitter** and **loss** in the same view, and the transport's own
counters below them: on UDP, *retransmits* climbing while the RTT looks fine is
the signature of a path losing packets. The expanded map (click the map on
Home) turns those links amber.

### The console says "Offline" although the machine has internet

`internet` comes from a bounded outbound probe. On a network that filters
probes it fails with the mesh entirely unaffected. **Re-check network** runs it
again; actual reachability is the business of the **Reachability** line just
above it.

---

## Console

### The context picker does not appear

It appears only if the **fleet** app is running **and** at least one node has
granted you the `manage` capability. Otherwise there is nothing to pick. See
[`Docs/Apps/fleet`](Docs/Apps/fleet).

### "no session on that node — connect to it again"

The remote session expired (an hour of inactivity), the remote node restarted,
its console password changed, or it took the `passwordless` right back. Select
it again: it will ask for the password, or let you in on the grant alone if that
right is still there. That is deliberate — the grant opens the channel, and the
password (or `passwordless`) opens the session.

### The browser refuses the console's certificate

It is self-signed, which is expected. Its SHA-256 fingerprint is printed when
the node starts: compare it, then accept it. Over loopback, `--no-tls` is a
reasonable option.

---

## Fleet & deployment

### `dependency setup failed` when deploying to a machine

Remote deployment installs nothing itself: it delivers the tree and calls its
`install.sh`. On failure the console keeps the **last lines of output from the
target machine** — the real cause is nearly always in there (a missing package,
a full disk, no compiler for liboqs).

### A deployed machine does not appear in the list

It joins after installing its dependencies, which can take several minutes on a
small machine (building liboqs). Its invitation lasts three hours, precisely for that,
and a machine that cannot reach the mesh keeps trying until it runs out. The **Activity** tab shows where the
deployment has got to.

---

## Miscellaneous

### Where are the files?

| What | Where (system installation) |
|---|---|
| the tree | `/opt/nmesh` |
| the state (identity, sessions, certificates) | `/var/lib/nmesh`, mode 700 |
| the configuration | `<data>/nmesh.conf`, with a link in `/opt/nmesh` |
| the update wrapper | `/usr/local/lib/nmesh/nmesh-update` (root) |
| the sudoers rule | `/etc/sudoers.d/nmesh` |
