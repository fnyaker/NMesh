"""
The node's own sentences, each with an identifier a page can translate from.

The node speaks English: to `nmeshctl`, to an MCP client, in its log. A page
speaks the reader's language, and used to print whatever sentence came with an
answer, in the middle of its own. Translating here is not an option — two
readers of one node may read two languages, and the page may be driving a node
of another version — so what travels is the sentence **and** what it is:
``{"cause": id, "with": {...}}``. A page that knows the id says it in its own
words (``cause.<id>`` in the catalogue); one that does not shows the English,
which is what an older or newer node, or somebody else's app, gives it.

Sentences are recognised at the door they leave by (:func:`of`) rather than
tagged where they are written: they are written in a hundred places, most of
them outside the control plane, and a table is something a test can hold
complete. ``tests/test_said.py`` reads the source and fails on a sentence that
is neither here nor on its list of those left in English.

What is recognised is **our** wording, matched whole. The words of a peer or of
an app match nothing and are shown as they came; a value caught by a
placeholder is a value, escaped by the page like any other.
"""
from __future__ import annotations

import os
import re

from .causes import SENTENCES, _BY_ERRNO
from .errors import _FALLBACK

# Longer than anything this node says; past it nothing is looked for.
MAX_TEXT = 600
# A sentence may hold another one ("not started again — why"), which may hold
# one more ("handshake refused: why"). Three is the deepest this node goes.
_DEPTH = 3
# The placeholders whose value may be a sentence of ours too.
_NESTED = frozenset({"why", "more", "reason"})

# (id, sentence). Several sentences may share an id where the difference between
# them is of no use to the person reading.
SAID = (
    # -- refusals: general -------------------------------------------------
    ("starting", "the node did not answer: it is starting or stopping"),
    ("too_slow", "the node did not answer in time — it may still be going on: "
                 "look at the result before trying again"),
    ("no_answer", "the node did not answer"),
    ("no_answer", "this node's console did not answer"),
    ("not_reached", "that node could not be reached"),
    ("not_reached", "the relay answered with nothing"),
    ("not_reached", "that node did not answer in time"),
    ("confirm", "confirmation required"),
    ("no_operation", "no such operation"),
    ("no_operation", "operation is unavailable"),
    ("broke", "the operation could not be answered"),
    ("not_from_here", "{what} cannot be driven from this console"),
    ("not_from_here", "{what} cannot be driven from a remote console"),
    ("not_from_here", "{what} cannot be moved from a remote console"),
    ("needs_govern", "{what} needs the govern capability"),
    ("needs_govern", "this needs the govern capability on that node"),
    ("needs_full", "reaching on through that node needs the full capability"),
    ("no_fleet", "the fleet app is not running"),
    ("jobs_full", "this node is already running as many jobs as it will run at "
                  "once"),
    ("jobs_full", "this node is already running as many jobs for a console at a "
                  "distance as it will: {jobs}. Try again when one finishes"),
    ("jobs_full", "too many jobs are remembered"),
    ("no_job", "no such job"),
    ("too_big", "that is too big: {size}, where at most {limit} are taken"),
    ("query_long", "a query is at most {limit} characters"),
    # -- the console's own password ------------------------------------------
    ("password_wrong", "the current password is wrong"),
    ("password_text", "the password must be text"),
    ("password_short", "at least {count} characters, please"),
    ("password_long", "at most {count} characters"),
    ("password_spaces", "no leading or trailing whitespace"),
    ("password_not_saved", "could not save the new password, the old one still "
                           "works: {why}"),
    # -- apps ----------------------------------------------------------------
    ("no_app", "no app called {app}"),
    ("no_app", "no app called {app}, or no such grant"),
    ("no_app", "no such app is installed"),
    ("no_apps_here", "this node hosts no apps"),
    ("no_apps_here", "this node hosts no built-in apps"),
    ("no_apps_here", "this node keeps no app permissions"),
    ("app_silent", "the app is unavailable"),
    ("no_permission", "no permission called {permission}"),
    ("not_asked", "that app did not ask for {permission}"),
    ("no_connector", "this node has no data connector"),
    ("nothing_to_do", "there is nothing to {what}"),
    ("app_required", "an app is required"),
    ("builtin_kept", "a built-in app is not forgotten"),
    # -- joining ---------------------------------------------------------------
    ("join_needs", "an address and a code are required"),
    ("not_a_block", "that is not an invitation block"),
    ("join_unreachable", "that address could not be reached"),
    ("join_refused", "the invitation was refused"),
    ("join_closed", "the other node closed the link"),
    ("join_not_ours", "this node refused the answer"),
    ("join_unfinished", "the handshake was never finished"),
    ("join_failed", "the join failed"),
    ("join_running", "the join is still running"),
    ("join_running", "a join is already in progress"),
    ("join_no_address", "no address worked"),
    ("join_relay_silent", "the relay in that invitation did not answer"),
    ("join_relay_closed", "the relay closed the link"),
    ("join_inviter_away", "the relay could not reach the node that invited you"),
    ("join_no_relay", "no relay was found"),
    ("ticket_bad", "not a ticket"),
    ("ticket_bad", "empty ticket"),
    ("ticket_bad", "too long to be a ticket"),
    ("ticket_bad", "this does not look like a ticket"),
    ("ticket_bad", "this ticket is truncated"),
    ("ticket_bad", "this ticket is mistyped or damaged"),
    ("ticket_bad", "this ticket is the wrong length"),
    ("ticket_bad", "this ticket points nowhere"),
    ("ticket_bad", "that ticket points nowhere"),
    ("ticket_bad", "that ticket names no inviter"),
    ("ticket_newer", "ticket version {version} is not supported"),
    ("ticket_ours", "that is our own invitation"),
    # -- keys --------------------------------------------------------------------
    ("passphrase", "a passphrase is required"),
    ("passphrase", "choose a passphrase to keep the key under"),
    ("key_path", "a path and a passphrase are required"),
    ("no_key", "no such publisher key"),
    ("no_key", "this node holds no such key"),
    ("no_offer", "no such offer"),
    ("no_offer", "no such offer — it may have expired"),
    ("key_self", "that is this node"),
    ("not_a_key", "that is not a public key"),
    ("not_pinned", "this node has not pinned that key"),
    ("not_pinned", "no key pinned for this node's own program"),
    # -- the network ---------------------------------------------------------------
    ("discovery_closed", "the discovery port could not be opened"),
    ("port_required", "a port is required to start"),
    ("udp_running", "this node already listens on UDP port {port} — stop it first"),
    ("udp_closed", "that UDP port could not be opened"),
    ("not_listened", "this node does not listen on that"),
    ("uri_bad", "invalid URI"),
    ("uri_scheme", "unsupported scheme: {scheme}"),
    ("cannot_listen", "cannot listen on {address}: {why}"),
    ("port_taken", "the port is already in use"),
    ("not_permitted", "this port needs privileges this node does not have"),
    ("address_not_here", "that is not an address of this machine"),
    ("address_not_here", "this machine has no such address family"),
    ("cannot_open", "{address} cannot be opened on this machine ({why})"),
    ("cannot_open", "{address} cannot be opened ({why})"),
    ("address_unusable", "not a usable address"),
    ("port_ours", "{port} is the port the node listens on"),
    ("tls_needed", "without TLS the console password would cross the network in "
                   "the clear — keep TLS, or set console_host to 127.0.0.1"),
    ("node_unknown", "this node is not known here"),
    ("nothing_to_dial", "nothing to dial"),
    # -- restarting and updating -----------------------------------------------------
    ("no_restart", "nothing would start this node again — {why}"),
    ("restart_no_program", "this process has no interpreter to start again"),
    ("restart_no_memory", "this process does not know how it was started"),
    ("restart_no_script", "the script this node was started from is gone ({path})"),
    ("restart_no_folder", "the directory this node was started in is gone"),
    ("no_update_tree", "the running tree has no src/ directory"),
    ("no_update_rights", "{path} is not writable by this process"),
    ("no_update_image", "this node runs from a container image — update it by "
                        "pulling a newer image, not from here"),
    ("version_required", "a version is required"),
    ("version_moved", "the latest version is now {latest}, not {version} — check "
                      "again and re-confirm"),
    ("version_moved", "the branch now carries {latest}, not {version} — check "
                      "again and re-confirm"),
    ("up_to_date", "already up to date"),
    ("github_slow", "timed out {what}"),
    ("github_status", "GitHub answered {status}"),
    ("github_status", "could not download {what}: GitHub answered {status}"),
    ("github_unreached", "could not reach GitHub: {reason}"),
    ("github_unreached", "could not download {what}: {reason}"),
    ("github_odd", "GitHub returned something unreadable"),
    ("github_odd", "the response from GitHub was implausibly large"),
    ("github_odd", "the latest release has no tag"),
    ("github_none", "no published release in {repo} yet"),
    ("branch_none", "no version is declared in src/version.py on {branch}"),
    ("branch_none", "{branch} declares a version that cannot be read"),
    ("branch_none", "{repo} has no src/version.py on {branch}"),
    ("archive_bad", "the archive does not look like a source release"),
    ("archive_bad", "the downloaded release is missing {files}"),
    ("archive_bad", "the downloaded tree declares no version"),
    ("archive_bad", "the downloaded archive is unusable: {reason}"),
    ("archive_bad", "the archive contains an absolute path"),
    ("archive_bad", "the archive contains a link out of the tree"),
    ("archive_bad", "the archive contains a special file"),
    ("archive_bad", "the archive tries to write outside its directory"),
    ("archive_bad", "the release contains an unusable path: {path}"),
    ("archive_bad", "the release is empty"),
    ("update_running", "another installation is still running"),
    ("update_not_written", "could not lock the installation: {reason}"),
    ("update_not_written", "could not write the new version: {reason}"),
    ("update_not_written", "could not prepare the installation: {reason}"),
    ("update_not_written", "could not replace the tree: {reason}"),
    # -- a new version of the program (`src/update_service.py`, `src/boot.py`) ------------
    ("up_no_service", "nothing installs versions on this node"),
    ("no_update_image", "this node runs from a container image: replace the image"),
    ("up_checkout", "this node runs from a git checkout: update it with git, or "
                    "run ./install.sh to make an installation of it"),
    ("up_loose", "this copy was not installed: run its install.sh"),
    ("up_old_layout", "this installation has the older layout: one restart "
                      "converts it"),
    ("up_no_data", "this node keeps no state (--data), so it cannot ask for an "
                   "update"),
    ("up_data_elsewhere", "start.sh looks for requests in another directory: "
                          "start this node with NMESH_DATA instead of --data"),
    ("up_by_hand", "root installs versions when the service starts, and this "
                   "node was started by hand"),
    ("up_no_key", "no key this node accepts has signed this release"),
    ("up_no_key", "no key this node accepts has signed this package"),
    ("up_unsigned", "nobody this node could check has signed this release: only "
                    "a person installs it, and says so (unsigned)"),
    ("up_unsigned_system", "where root owns the program, only a signed release is "
                           "installed"),
    ("up_unsigned_system", "where root owns the program, only a signed package is "
                           "installed"),
    ("up_two_signatures", "installing without a person takes two accepted "
                          "signatures"),
    ("up_platform", "this release has nothing for this kind of machine"),
    ("up_platform", "this release has nothing for {platform}"),
    ("up_python", "this release needs a newer Python than this machine has"),
    ("up_failed_before", "this version already failed here"),
    ("up_failed_before", "{version} already failed here"),
    ("up_to_date", "there is no newer version to install"),
    ("release_older", "{version} is not newer than {current}"),
    ("up_changed", "that is not the version on offer: look again"),
    ("update_running", "an update is already under way"),
    ("github_odd", "GitHub's latest release has no usable version"),
    # One source did not answer, or both: `UpdateService._look`.
    ("up_source_github", "github: {why}"),
    ("up_source_mesh", "mesh: {why}"),
    ("up_source_both", "github: {why}; mesh: {more}"),
    ("up_source_both", "mesh: {more}; github: {why}"),
    ("up_download", "the package could not be downloaded: {why}"),
    ("up_cut", "the connection ended early"),
    # Between nodes: `src/release_transfer.py`.
    ("up_no_holder", "no linked node has this package"),
    ("up_no_holder", "the nodes that have this package stopped sending it"),
    ("update_running", "another download is under way"),
    ("package_bad", "this artifact is not of this release"),
    ("package_bad", "the pieces are the signed ones and the whole is not"),
    ("update_not_written", "the package could not be written ({reason})"),
    ("up_server", "the server answered {status}"),
    ("up_slow", "it did not answer in time"),
    ("package_unread", "the package's file cannot be read"),
    ("package_bad", "what was downloaded is not the package that was signed"),
    ("package_bad", "these are not the bytes that were signed"),
    ("package_bad", "the package has no readable {name}"),
    ("package_bad", "the package has no usable version"),
    ("package_bad", "this is not a whole NMesh {version} ({files})"),
    ("package_bad", "this tree is too deep to be a program"),
    ("package_bad", "this tree has too many files to be a program"),
    ("package_bad", "this is not a release envelope"),
    ("package_bad", "this is not a release of NMesh"),
    ("package_bad", "the artifact {odd}"),
    ("package_bad", "the artifact's {odd}"),
    ("package_bad", "the envelope {odd}"),
    ("package_bad", "the envelope's {odd}"),
    ("package_bad", "the manifest {odd}"),
    ("package_bad", "a signature does not verify"),
    ("package_unchecked", "the package could not be checked: {detail}"),
    ("package_unchecked", "signatures cannot be checked here ({detail})"),
    ("package_unchecked", "a signature cannot be checked ({detail})"),
    ("package_unchecked", "the version in place cannot check a package: install "
                          "this one with its install.sh"),
    ("package_newer", "a release format this version does not know"),
    ("up_does_not_start", "this version does not start here: {detail}"),
    ("up_dependencies", "its Python packages could not be installed: {detail}"),
    ("up_not_asked", "the request could not be written"),
    ("up_not_asked", "the request cannot be removed, so it is not served"),
    ("up_is_previous", "this is the version to go back to: roll back instead"),
    ("up_no_previous", "there is no version to go back to"),
    ("up_by_a_person", "a person went back"),
    ("up_gave_up", "it gave up"),
    ("up_no_network", "it never got back on the mesh"),
    ("up_boots", "it did not stay up, {count} starts in a row"),
    ("up_replaced", "replaced before it had proved itself"),
    ("up_interrupted", "it was interrupted"),
    ("up_restart_it", "{version} is ready, and nothing here can start this node "
                      "again: restart it"),
    ("key_shipped", "that key comes with the program itself: only another version "
                    "changes it"),
    ("key_root", "these keys say what root runs, so root writes them. On that "
                 "machine: sudo nmeshctl keys {command}"),
    ("not_a_key", "this is not an ML-DSA-65 public key in hex"),
    ("key_file_bad", "{path} cannot be read: repair it or move it away"),
    ("key_file_unwritten", "{path} could not be written ({reason})"),
    ("keys_full", "there are {count} keys here already"),
    ("no_key", "no key with that id was added here"),
    ("alert_up_broke", "updates: an unexpected failure"),
    ("alert_up_failed", "the last update could not be installed"),
    ("alert_up_failed", "the update was not installed"),
    ("alert_up_back", "version {version} was taken back"),
    ("alert_up_given_up", "this version is given up on"),
    # -- packages and releases from the network -----------------------------------------
    ("release_required", "a release is required"),
    ("release_gone", "no such release"),
    ("release_gone", "no such package"),
    ("release_gone", "this node holds no such record"),
    ("release_untrusted", "that publisher is not trusted here"),
    ("release_older", "version {version} is not newer than {current}"),
    ("release_trial", "the last update has not proved itself yet"),
    ("release_signers", "not enough chosen publishers signed this code"),
    ("release_not_fetched", "the release content could not be fetched"),
    ("release_not_fetched", "the package could not be fetched"),
    ("release_not_fetched", "none of the nodes holding this package sent it"),
    ("release_differs", "this is not the code the publishers agreed on"),
    ("release_not_kept", "could not keep the package to serve it"),
    ("app_not_installed", "the app could not be installed"),
    ("not_the_signer", "this node holds that release, it did not sign it — open "
                       "the release to see who did"),
    ("not_watched", "this node watches no such thing"),
    ("name_or_node", "ask by name or about one node, not both"),
    ("name_required", "a name is required"),
    # -- settings ---------------------------------------------------------------------------
    ("no_file", "this node was not started from a configuration file"),
    ("no_file", "not stored — this node has no configuration file"),
    ("not_in_file", "not in the configuration file — a restart may listen on it "
                    "again"),
    ("settings_busy", "another change to the settings is still being applied — "
                      "try again"),
    ("settings_refused", "some settings were refused"),
    ("settings_fixed", "some settings are fixed by the command line that starts "
                       "this node, and can only be changed there"),
    ("settings_moved", "some settings were changed since this page read them — "
                       "reload it to see them, then make the change again"),
    ("setting_fixed", "fixed at launch: the command line that starts this node "
                      "sets it"),
    ("setting_moved", "changed since this page read it"),
    ("not_stored", "could not write the configuration: {why}"),
    ("not_stored", "not stored — {why}"),
    ("line_no_value", "line {line}: no '=' — ignored"),
    ("line_control", "line {line}: {setting} — control characters in the value, "
                     "ignored"),
    ("line_long", "line {line}: value too long — ignored"),
    ("line_unknown", "line {line}: unknown setting '{setting}' — ignored"),
    ("line_value", "line {line}: {setting} — {why}"),
    ("file_unread", "could not read {path}: {reason}"),
    # What one value was refused for: `src/config.py`, `src/pseudo.py`,
    # `src/transports/contract.py`.
    ("want_bool", "expected true or false"),
    ("want_bool", "expected yes or no"),
    ("want_number", "expected a number"),
    ("want_port", "expected a port number"),
    ("want_port", "port must be between 1 and 65535"),
    ("want_between", "expected a whole number between {low} and {high}"),
    ("want_between", "balance must be between {low} and {high}"),
    ("want_between", "must be between {low} and {high}"),
    ("want_ms", "expected a number of milliseconds"),
    ("want_ms_between", "must be between {low} and {high} milliseconds"),
    ("want_mb_between", "between {low} and {high} megabytes"),
    ("want_between", "between {low} and {high}"),
    ("want_seconds", "between 60 seconds and 30 days"),
    ("want_publishers", "between {low} and {high} publishers"),
    ("want_check", "0, or between 1 minute and a week (10080 minutes)"),
    ("want_minutes", "between 0 and 1440 minutes (a day)"),
    ("want_minutes", "between 0 and 1440 minutes (0 = never close one)"),
    ("want_nodes", "between {low} and {high} nodes"),
    ("want_links", "between {low} and {high} links"),
    ("want_least", "must be at least {low}"),
    ("want_most", "must be at most {high}"),
    ("want_host_port", "expected host:port"),
    ("want_bracket_port", "'{value}': expected [address]:port"),
    ("want_address", "'{value}' is not an address or a host name"),
    ("want_address", "not a valid host name or address"),
    ("nobody_reaches", "{value}: no other node can reach that"),
    ("want_uris", "expected addresses like tcp://host:port"),
    ("too_many_addresses", "at most {count} addresses"),
    ("too_many", "more than {count} entries"),
    ("want_language", "not a shipped language ({languages})"),
    ("want_branch", "not a usable branch name"),
    ("want_path", "not a usable path"),
    ("want_offered", "not one of the offered values"),
    ("want_offered", "expected one of: {values}"),
    ("want_offered", "expected a list"),
    ("too_long", "value too long"),
    ("too_long", "longer than {limit} characters"),
    ("one_line", "a value cannot carry control characters"),
    ("one_line", "a value cannot span two lines or carry control characters"),
    ("one_line", "must be a single line"),
    ("no_setting", "unknown setting"),
    ("no_setting", "unsupported setting"),
    ("setting_file_only", "this setting is not editable from the console"),
    ("name_text", "a pseudo is text"),
    ("name_empty", "a pseudo cannot be empty"),
    ("name_long", "a pseudo is at most {count} characters"),
    ("name_invisible", "a pseudo cannot contain invisible or control characters"),
    ("name_space", "a pseudo separates words with a plain space"),
    # -- handshakes this node turned away ----------------------------------------------------
    ("hs_ourselves", "the challenge presents our own identity"),
    ("hs_ourselves", "the identity presented is our own"),
    ("hs_unasked", "no challenge was pending"),
    ("hs_unasked", "no challenge of ours was answered"),
    ("hs_id", "the id claimed is not the hash of the key presented"),
    ("hs_id", "the answering id is not the hash of the key presented"),
    ("hs_hostile", "this node is held as hostile here"),
    ("hs_hostile_invited", "an invited node is held as hostile here; its "
                           "invitation was not used up"),
    ("hs_tries", "this link had used its tries"),
    ("hs_signature", "the signature did not match our challenge"),
    ("hs_signature", "the answer's signature did not match our challenge"),
    ("hs_other_node", "the address answered as another node than the one dialled"),
    ("hs_malformed", "handshake was malformed"),
    ("hs_malformed", "the answer was malformed"),
    ("hs_malformed", "the certificate chain was malformed"),
    ("hs_invite_used", "its invitation was already used by another node"),
    ("hs_no_chain", "no certificate chain was presented"),
    ("hs_no_chain", "the answer presented no certificate chain"),
    ("hs_no_root", "the certificate chain reaches no root we trust"),
    ("hs_no_root", "the answer's chain reaches no root we trust"),
    ("hs_chain_other", "the certificate chain belongs to another node"),
    ("hs_chain_other", "the answer's chain belongs to another node"),
    ("hs_session", "the session key in the answer could not be opened"),
    ("hs_issued_other", "the certificate we were issued names another issuer"),
    ("hs_issued_other", "the certificate we were issued names another subject"),
    ("hs_clock", "the certificate we were issued is not valid here; check this "
                 "machine's clock"),
    ("hs_inviter", "the inviter's own certificate chain does not hold"),
    ("hs_we_expired", "an invitation was presented, but this node's own "
                      "membership has expired"),
    # -- what an address answered --------------------------------------------------------------
    ("dial_self", "this address is this node itself"),
    ("dial_self", "answered claiming our own identity"),
    ("dial_unproven", "connected but never authenticated"),
    ("dial_unproven", "the address answered but proved nothing"),
    ("dial_same_router", "it answers as {node} — both nodes are behind {host}, "
                         "and one port can only reach one of them"),
    ("dial_other", "answered as {node}"),
    # -- what just happened ----------------------------------------------------------------------
    ("did_link_up", "link up with {node}"),
    ("did_link_lost", "link lost with {node}"),
    ("did_links_lost", "lost {count} nodes at once — re-checking our own addresses"),
    ("did_link_replaced", "replaced a failing link to {node}"),
    ("did_route", "route to {node} now through {via} ({reason})"),
    ("did_route_gone", "gave up on reaching {node} through {via}"),
    ("did_address_dropped", "dropped an address of {node} — {why}"),
    ("did_reachable", "reachable from the internet on {scheme}"),
    ("did_unreachable", "no longer reachable from the internet on {scheme}"),
    ("did_not_filed", "could not file {name} in the package directory"),
    ("did_contradiction", "{what} {node} signed two contradictory records"),
    ("did_not_published", "could not publish this node's code as {version}"),
    ("did_published", "published this node's code as {version}"),
    ("did_key_offered", "a node offers this one its publisher key {key} — accept "
                        "it in Settings, Updates"),
    ("did_key_given", "handed publisher key {key} to {node}"),
    ("did_key_not_kept", "a publisher key arrived but could not be kept: {reason}"),
    ("did_key_taken", "accepted publisher key {key} from {node}"),
    ("did_not_served", "could not offer to serve {name}"),
    ("did_offered", "{name} {version} is offered"),
    ("did_serving", "serving the version this node runs ({version})"),
    ("did_refused", "handshake refused: {why}"),
    # -- what wants attention ------------------------------------------------------------------------
    ("alert_not_listening", "not listening on {address}"),
    ("alert_rolled_back", "the update to {version} was rolled back"),
    ("alert_not_rolled_back", "the update to {version} is failing and could not "
                              "be undone"),
    ("rolled_back_to", "{why} — back on {version}"),
    ("rolled_back_not", "{why} — nothing to go back to"),
    ("not_stayed_up", "it did not stay up"),
    ("alert_suspect", "a peer is suspect"),
    ("alert_hostile", "a peer is hostile"),
    ("alert_app_token", "an app was refused: its id needs its own connector token"),
    ("alert_app_token_what", "app {app} used the shared token; its own is on the "
                             "Apps page, or from: nmeshctl call apps.token"),
    ("alert_failed", "{what} failed"),
    # -- why a node is held against -------------------------------------------------------------------
    ("abuse_protocol", "protocol violations"),
    ("abuse_relaying", "kept relaying a node it was asked to stop relaying"),
    ("rule_c1", "used a plane it announced it does not speak"),
    ("rule_d2", "sends far less than it is sent, against its peer group"),
    ("rule_e1", "answers routing queries mostly with itself"),
    ("rule_e2", "answers routing queries with a view nobody else shares"),
    ("rule_k1", "announced a keepalive cadence outside the window we agreed"),
    ("rule_k2", "ignored a cadence it was asked for, without announcing the "
                "floor that cancels the request"),
    ("rule_k3", "proposed a keepalive window whose floor is above its ceiling"),
    ("rule_d5", "an established peer's habits changed abruptly"),
    ("rule_a1", "admitted far more members at once than it ever has"),
)
# The reputation book keeps a broken rule as "C1: used a plane…".
_RULED = re.compile(r"^[A-Z][0-9]{1,2}: (?=[a-z])")

_HOLE = re.compile(r"\{([a-z]+)\}")


def _compiled():
    exact, shaped = {}, []
    for ident, text in (*SENTENCES.items(),
                        *(("code_" + code, words) for code, words in _FALLBACK.items()),
                        *SAID):
        if not _HOLE.search(text):
            exact.setdefault(text, ident)
            continue
        parts = _HOLE.split(text)      # words, hole, words, hole, … words
        pattern = "".join(
            f"(?P<{part}>.+?)" if at % 2 else re.escape(part)
            for at, part in enumerate(parts))
        shaped.append((ident, parts[0], parts[-1], re.compile(pattern, re.S)))
    # What the system itself calls an error, where a listener kept its words.
    for number, ident in _BY_ERRNO.items():
        exact.setdefault(os.strerror(number), ident)
    # The most of our own words first: "{what} failed" must not answer for a
    # sentence that says more.
    shaped.sort(key=lambda row: -len(re.sub(r"\(\?P<[a-z]+>\.\+\?\)", "",
                                            row[3].pattern)))
    return exact, shaped


_EXACT, _SHAPED = _compiled()
IDS = tuple(dict.fromkeys((*SENTENCES, *("code_" + code for code in _FALLBACK),
                           *(ident for ident, _ in SAID))))


def of(text, depth: int = _DEPTH) -> dict | None:
    """``{"cause": id, "with": {...}}`` for one of our sentences, else ``None``.

    Never raises, and costs a comparison for a text that starts or ends like
    nothing we say: some of what comes through here was written by an app."""
    if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
        return None
    text = _RULED.sub("", text)
    ident = _EXACT.get(text)
    if ident is not None:
        return {"cause": ident, "with": {}}
    for ident, head, tail, pattern in _SHAPED:
        if not (text.startswith(head) and text.endswith(tail)):
            continue
        found = pattern.fullmatch(text)
        if found is None:
            continue
        # `{app!r}` in a sentence is a quoted value; the quotes are not its own.
        values = {name: value[1:-1] if len(value) > 2
                  and value[0] == value[-1] == "'" else value
                  for name, value in found.groupdict().items()}
        for name in _NESTED & values.keys():
            inner = of(values[name], depth - 1) if depth > 1 else None
            if inner is not None:
                values[name] = inner
        return {"cause": ident, "with": values}
    return None


def beside(row, *fields: str):
    """``row`` with ``said``: what each of its ``fields`` is, for those known.

    A copy: what the node holds is not ours to add to."""
    if not isinstance(row, dict):
        return row
    said = {name: known for name in fields
            if (known := of(row.get(name))) is not None}
    return dict(row, said=said) if said else row


def rows(entries, *fields: str) -> list:
    return [beside(entry, *fields) for entry in entries or []]


def refusal(message: str, detail) -> dict:
    """The structured half of a refusal, with its cause where there is one.

    A cause given by whoever refused is kept: they knew what was raised."""
    detail = dict(detail) if isinstance(detail, dict) else {}
    if "cause" not in detail:
        known = of(message)
        if known is not None:
            detail.update(known if known["with"] else {"cause": known["cause"]})
    more = of(detail.get("detail"))
    if more is not None:
        detail["detail_said"] = more
    return lists(detail)


def lists(document: dict) -> dict:
    """``document`` with ``rejected_said`` and ``problems_said`` beside its lists
    of refused values, entry for entry — ``None`` where one is not known."""
    out = dict(document)
    for key in ("rejected", "problems"):
        listed = out.get(key)
        if isinstance(listed, list):
            entries = [_per_setting(line) for line in listed]
        elif isinstance(listed, dict):              # a transport's: field -> why
            entries = {name: known for name, why in listed.items()
                       if (known := of(why)) is not None}
        else:
            continue
        if any(entries):
            out[key + "_said"] = entries
    return out


def _per_setting(line) -> dict | None:
    """``"console_port: port must be…"`` as ``{"setting", "cause", "with"}``;
    a line that is one of ours as it stands, as that."""
    if not isinstance(line, str):
        return None
    name, colon, why = line.partition(": ")
    if colon and re.fullmatch(r"[a-z0-9_.]{1,64}", name):
        known = of(why)
        if known is not None:
            return dict(known, setting=name)
    return of(line)
