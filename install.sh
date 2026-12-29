#!/usr/bin/env bash
#
# NMesh — installer.
#
# Puts NMesh somewhere durable, makes it start with the machine, and launches
# it. The *recommended* way to run NMesh is still `start.sh`: this script does
# not reimplement any of its work, it installs a copy of the tree and points a
# service at `start.sh` inside it. Dependencies, distro quirks, liboqs — all of
# that stays in one place, and a node that boots re-verifies its own install.
#
#   ./install.sh                        # install, enable at boot, start
#   ./install.sh --fleet                # …and enable the fleet app
#   ./install.sh --prefix /srv/nmesh    # choose where it lives
#   ./install.sh --no-start             # install and enable, don't start now
#   ./install.sh --no-allow-update      # keep the node out of system updates
#   ./install.sh --docker               # let the node manage this machine's docker
#   ./install.sh --no-docker            # …or not (a root install does by default)
#   ./install.sh --reset-password       # set a new console password, print it
#   ./install.sh --uninstall            # remove the service and the program;
#                                       # identity, state and nmesh.conf stay
#   ./install.sh --uninstall --purge    # …and the node's identity + state
#
# Any other argument is passed to the node, exactly like `start.sh`.
#
# Where things go, unless overridden:
#
#   as root          /opt/nmesh          state in /var/lib/nmesh
#   as a user        ~/.local/share/nmesh  state in ~/.local/share/nmesh/data
#
# As root the node gets its own locked-down system account (`nmesh`, no login,
# no password): it owns the install and the state, both mode 700, so nothing on
# the machine but that account and root can read the node's identity keys.
# `--run-as root` opts out; `--run-as somebody` uses an existing account.
#
# Re-running it upgrades in place: the tree is replaced, **state is never
# touched**, and the service is restarted. Where this service was installed
# (--prefix, --data, --run-as) is read back from its last install, also after an
# uninstall that kept the state; a flag given now wins.
#
# Environment switches:
#   NMESH_PREFIX=path    install directory
#   NMESH_DATA=path      node state directory
#   NMESH_SERVICE=name   service name (default nmesh)
#   NMESH_USER=name      account the service runs as (root install: nmesh)
#   NMESH_DOCKER=1|0     same as --docker / --no-docker
#   NMESH_CLI=path       where the nmeshctl command goes
#   NMESH_LIBOQS_CACHE   where a built liboqs is kept for the next install
#
# Everything above the "MAIN" banner is definitions only: the test-suite sources
# this file with NMESH_INSTALL_LIB=1 to exercise them without installing.
set -euo pipefail

# ── colours ──────────────────────────────────────────────────────────────────
if [ -t 1 ]; then
    G='\033[1;32m'; R='\033[1;31m'; Y='\033[1;33m'; B='\033[1;34m'; N='\033[0m'
else
    G=''; R=''; Y=''; B=''; N=''
fi

ok()   { echo -e "${G}[ ok ]${N} $*"; }
fail() { echo -e "${R}[fail]${N} $*"; exit 1; }
info() { echo -e "${B}[ .. ]${N} $*"; }
warn() { echo -e "${Y}[warn]${N} $*"; }

# ── privileges ───────────────────────────────────────────────────────────────
# Same reasoning as start.sh: containers run as root and have no sudo, Termux
# has neither. Resolve once, and never block on a password prompt we cannot
# answer.
detect_sudo() {
    SUDO=""
    if [ "$(id -u)" -eq 0 ]; then return; fi
    # Android has no root to reach. Termux ships a `sudo` anyway — a wrapper
    # around a `su` binary that only exists on a rooted phone — so finding it on
    # PATH proves nothing, and every escalation through it dies on "No 'su'
    # binary found". Nothing on a phone needs escalating: one app, one uid.
    if is_termux; then return; fi
    if command -v sudo >/dev/null 2>&1; then
        SUDO="sudo"
        if ! sudo -n true 2>/dev/null && [ ! -t 0 ]; then SUDO="none"; fi
        return
    fi
    if command -v doas >/dev/null 2>&1; then SUDO="doas"; return; fi
    SUDO="none"
}

is_root() { [ "$(id -u)" -eq 0 ]; }

# ── where things live ────────────────────────────────────────────────────────
# A user install must not need root, so it goes under the XDG data directory. A
# root install goes to /opt with state in /var/lib, where an administrator
# expects to find it.
# Same reasoning as start.sh's node_home: never dereference HOME bare under
# `set -u`. The installer is normally run by a person, but it is also run from
# scripts and CI where the environment is bare.
caller_home() {
    if [ -n "${HOME:-}" ] && [ -d "${HOME:-}" ]; then echo "$HOME"; return; fi
    local entry=""
    if command -v getent >/dev/null 2>&1; then
        entry="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)" || entry=""
    fi
    if [ -n "$entry" ] && [ -d "$entry" ]; then echo "$entry"; return; fi
    pwd
}

default_prefix() {
    if is_root; then
        echo "/opt/nmesh"
    else
        echo "${XDG_DATA_HOME:-$(caller_home)/.local/share}/nmesh"
    fi
}

default_data() {
    if is_root; then
        echo "/var/lib/nmesh"
    else
        echo "$1/data"
    fi
}

# ── init system ──────────────────────────────────────────────────────────────
# Probed in the order that decides how the service is written. "systemd-user"
# is what a non-root install gets: a unit under ~/.config/systemd/user, which
# needs lingering enabled to start without a login session.
# Android. The environment's PREFIX, which this script is careful never to take
# over (see INSTALL_DIR), is what says so.
is_termux() {
    [ -n "${PREFIX:-}" ] && [ -x "${PREFIX}/bin/pkg" ]
}

detect_init() {
    # `systemctl` on PATH proves nothing: plenty of container images ship it
    # with no systemd behind it, and every call then fails with "Failed to
    # connect to bus". /run/systemd/system is the documented test for a booted
    # systemd, so use that.
    if command -v systemctl >/dev/null 2>&1 && [ -d "${NMESH_SYSTEMD_RUN_DIR:-/run/systemd/system}" ]; then
        if is_root || [ "${NMESH_FORCE_SYSTEM:-}" = 1 ]; then
            echo "systemd-system"
        elif systemctl --user show-environment >/dev/null 2>&1; then
            echo "systemd-user"
        else
            echo "none"
        fi
        return
    fi
    if command -v rc-update >/dev/null 2>&1 && is_root; then echo "openrc"; return; fi
    if command -v launchctl >/dev/null 2>&1; then echo "launchd"; return; fi
    # Android has no init a package can reach, but termux-services runs runit
    # inside the app and is the supported way to keep something alive there.
    if is_termux && command -v sv-enable >/dev/null 2>&1; then echo "runit"; return; fi
    echo "none"
}

# A phone with no service manager is a node that only runs while a terminal is
# open — the one thing install.sh exists to avoid. termux-services is one small
# package away, so ask for it rather than shrugging.
ensure_termux_services() {
    is_termux || return 1
    command -v sv-enable >/dev/null 2>&1 && return 0
    info "Installing termux-services (Android's way of keeping a node alive)…"
    pkg install -y termux-services >/dev/null 2>&1 || return 1
    hash -r
    command -v sv-enable >/dev/null 2>&1
}

# ── copying the tree ─────────────────────────────────────────────────────────
# What a running node needs, and nothing else: no .git, no virtualenv, no state
# directory, no test suite. `tar` is used rather than `cp -r` so modes and
# symlinks survive and the exclusion list is honoured on every platform.
TREE_INCLUDE=(src scripts start.sh install.sh requirements.txt pyproject.toml
              README.md AGENTS.md CLAUDE.md LICENSE Docs docker)
TREE_EXCLUDE=(--exclude=__pycache__ --exclude=.git --exclude=.venv
              --exclude=data --exclude='*.pyc')

copy_tree() {
    local src="$1" dst="$2" entry present=()
    for entry in "${TREE_INCLUDE[@]}"; do
        [ -e "$src/$entry" ] && present+=("$entry")
    done
    [ "${#present[@]}" -gt 0 ] || return 1
    as_account mkdir -p "$dst" || return 1
    # Read as whoever runs this, written as the node's account: a symlink it
    # planted in its own tree then leads nowhere that account cannot already go.
    ( cd "$src" && tar -cf - "${TREE_EXCLUDE[@]}" "${present[@]}" ) \
        | as_account tar -C "$dst" -xf -
}

# What an uninstall removes from the install directory: the program, what was
# built for it, and nothing else. A list of what may go rather than of what must
# stay — the state of a user install lives in this very directory, and so may
# files nobody thought of. `src` is last: it is what says "NMesh was here", so an
# uninstall cut short can be run again.
BUILT_ENTRIES=(.venv .venv.old _oqs _oqs.next _oqs.unproven _oqs_build .cache
               __pycache__ .nmesh-previous .nmesh-failed .nmesh-trial.json
               .nmesh-rolledback.json)
PROGRAM_ENTRIES=(start.sh install.sh scripts requirements.txt pyproject.toml
                 README.md AGENTS.md CLAUDE.md LICENSE Docs docker src)

# Is there a node's identity anywhere in there?
holds_identity() {
    [ -n "$(find "$1/." -name 'node.key*' -print 2>/dev/null | head -n 1)" ]
}

# Would deleting this directory only delete a node's state? (or nothing at all)
looks_like_state() {
    local found
    [ -z "$(ls -A "$1" 2>/dev/null)" ] && return 0
    for found in "$1"/node.* "$1"/console.*; do [ -e "$found" ] && return 0; done
    return 1
}

# Directories that hold other people's files. Handing one to the node's account,
# or deleting it, is never what a mistyped option meant.
shared_dir() {
    case "$1" in
        /|/bin|/boot|/dev|/etc|/home|/lib|/lib64|/mnt|/media|/opt|/proc|/root|/run|\
        /sbin|/srv|/sys|/tmp|/usr|/usr/local|/usr/bin|/usr/lib|/var|/var/lib|\
        /var/cache|/var/tmp|/Users|/Applications|/Library|/System) return 0;;
    esac
    [ "$1" = "$(caller_home)" ]
}

remove_path() {
    if [ -w "$(dirname "$1")" ]; then rm -rf "$1"; else run_priv rm -rf "$1"; fi
}

remove_program() {
    local entry path entries=("${BUILT_ENTRIES[@]}")
    if [ -e "$INSTALL_DIR/.git" ]; then
        info "$INSTALL_DIR is a git checkout — its sources are left alone"
    else
        entries+=("${PROGRAM_ENTRIES[@]}")
    fi
    for entry in "${entries[@]}"; do
        path="$INSTALL_DIR/$entry"
        [ -e "$path" ] || [ -L "$path" ] || continue
        if [ -d "$path" ] && [ ! -L "$path" ] && holds_identity "$path"; then
            warn "Kept $path: a node's identity is in it"
            continue
        fi
        remove_path "$path"
    done
}

# Follows a link to the state somebody keeps elsewhere — with the rights of the
# node's account wherever that account could have placed the link itself.
purge_state() {
    local path="$1" real
    # shellcheck disable=SC2016  # expanded by the inner shell
    if account_can_redirect "$path"; then
        as_account sh -c 'real="$(cd "$1" && pwd -P)" && rm -rf "$real"; rm -rf "$1"' sh "$path"
        return
    fi
    real="$(cd "$path" && pwd -P)" || return 1
    remove_path "$real"
    [ ! -L "$path" ] || remove_path "$path"
}

# ── the command line ─────────────────────────────────────────────────────────
# `nmeshctl`, put where an operator's shell finds it. The file itself, not a
# wrapper pointing into the install: that directory is mode 700 to the node's
# own account, so an administrator signed in over SSH could not read a script
# left there. It needs nothing but python3's standard library, which is why it
# can live on its own.
cli_path() {
    if [ -n "${NMESH_CLI:-}" ]; then echo "$NMESH_CLI"; return; fi
    if is_termux; then echo "${PREFIX}/bin/nmeshctl"; return; fi
    if is_root; then echo "/usr/local/bin/nmeshctl"; return; fi
    echo "$(caller_home)/.local/bin/nmeshctl"
}

install_cli() {
    local src="$1/scripts/nmeshctl.py" dest
    dest="$(cli_path)"
    [ -f "$src" ] || return 1
    mkdir -p "$(dirname "$dest")" 2>/dev/null || return 1
    cp "$src" "$dest.tmp" && chmod 0755 "$dest.tmp" && mv -f "$dest.tmp" "$dest" \
        || { rm -f "$dest.tmp"; return 1; }
    echo "$dest"
}

# ── directories ──────────────────────────────────────────────────────────────
# Escalating to create a directory hands it to root. `sudo mkdir -p
# ~/.local/share/nmesh/data` did exactly that on a user install: the node runs
# as the user and died on its very first write with
# "Permission denied: .../data/node.key.tmp". So: create it ourselves whenever
# we can, escalate only when the parent really is out of reach, and always make
# sure whoever will run the node ends up owning it. Re-running the installer
# therefore also repairs a directory a previous run got wrong.
ensure_dir() {
    local path="$1" owner="${2:-}"
    if [ ! -d "$path" ]; then
        mkdir -p "$path" 2>/dev/null || run_priv mkdir -p "$path" || return 1
    fi
    [ -n "$owner" ] || return 0
    # Ours, and everything in it: nothing to repair.
    if owner_is_me "$owner" \
       && [ -z "$(find "$path" ! -user "$(id -u)" -print 2>/dev/null | head -n 1)" ]; then
        return 0
    fi
    if is_root; then
        chown -hR "$owner" "$path" 2>/dev/null || true
    elif [ -z "$SUDO" ] || [ "$SUDO" = none ] || ! run_priv chown -hR "$owner" "$path" 2>/dev/null; then
        warn "Could not give all of $path to $owner — the node may not be able to write there"
    fi
}

# `run_priv` is a no-op as root and refuses loudly when there is no way up.
run_priv() {
    if [ -z "$SUDO" ]; then "$@"; return; fi
    if [ "$SUDO" = none ]; then
        fail "This step needs root and neither sudo nor doas is available: $*"
    fi
    $SUDO "$@"
}

# ── root never runs what the node can rewrite ────────────────────────────────
# The install directory belongs to the node's account: it has to, for the node
# to repair and update itself. So nothing in it may be *executed* by root, and
# nothing in it written by root through a path that account can redirect — or a
# compromised node is root at the next upgrade. Root does what only root can
# (packages, the account, the service, the sudoers rule), from the copy this
# script was launched from. Everything inside the tree is done as the account.
SYSTEM_PATH="${NMESH_SYSTEM_PATH:-/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin}"
# What the account's commands keep of our environment: how to reach the network.
# Whatever else root has in there is not the node's to read.
PASSED_ENV=(LANG LC_ALL TERM TMPDIR http_proxy https_proxy no_proxy HTTP_PROXY
            HTTPS_PROXY NO_PROXY ALL_PROXY all_proxy SSL_CERT_FILE SSL_CERT_DIR
            REQUESTS_CA_BUNDLE CURL_CA_BUNDLE PIP_CERT PIP_INDEX_URL
            PIP_EXTRA_INDEX_URL)

shell_quote() {
    local arg
    for arg in "$@"; do
        printf "'%s' " "$(printf '%s' "$arg" | sed "s/'/'\\\\''/g")"
    done
}

# In a session of its own, where there is a setsid: a process that shares root's
# terminal can type into it on kernels before 6.2.
detached() {
    local child status=0
    if ! command -v setsid >/dev/null 2>&1; then "$@"; return; fi
    setsid "$@" <&0 &
    child=$!
    trap 'kill -TERM -- "-$child" 2>/dev/null; exit 130' INT TERM HUP
    wait "$child" || status=$?
    trap - INT TERM HUP
    return "$status"
}

# Alpine's busybox has no runuser, the BSDs' su has no -s.
run_as() {
    local user="$1"; shift
    if command -v runuser >/dev/null 2>&1; then
        detached runuser -u "$user" -- "$@"
    elif su -s /bin/sh root -c true >/dev/null 2>&1; then
        detached su -s /bin/sh "$user" -c "exec $(shell_quote "$@")"
    elif command -v sudo >/dev/null 2>&1; then
        detached sudo -n -u "$user" -- "$@"
    else
        warn "none of runuser, su -s and sudo can run a command as $user"
        return 1
    fi
}

# Is the node's account somebody else than whoever runs this?
other_account() {
    is_root && [ -n "${RUN_USER:-}" ] && ! owner_is_me "$RUN_USER"
}

# Run something as the account the node runs under, which on a user install is
# the one already here.
as_account() {
    if ! other_account; then "$@"; return; fi
    local name env=(env -i "PATH=$SYSTEM_PATH" "HOME=$INSTALL_DIR"
                    "USER=$RUN_USER" "LOGNAME=$RUN_USER")
    for name in "${PASSED_ENV[@]}"; do
        [ -n "${!name:-}" ] && env+=("$name=${!name}")
    done
    ( cd / && run_as "$RUN_USER" "${env[@]}" "$@" )
}

owned_by() {
    [ -n "$(find "$1/." -prune -user "$2" -print 2>/dev/null)" ]
}

# Can the node's account make this path lead somewhere else? True when any
# directory above it, as written or as resolved, belongs to that account.
account_can_redirect() {
    local start dir
    other_account || return 1
    user_exists "$RUN_USER" || return 1
    start="$(dirname "$1")"
    for dir in "$start" "$(cd "$start" 2>/dev/null && pwd -P || echo /)"; do
        while :; do
            owned_by "$dir" "$RUN_USER" && return 0
            case "$dir" in /|.) break;; esac
            dir="$(dirname "$dir")"
        done
    done
    return 1
}

# A directory that exists, belongs to the node's account with all that is in it,
# and is open to nobody else.
own_dir() {
    local path="$1"
    if ! other_account; then
        ensure_dir "$path" "$OWNER" || return 1
        chmod 700 "$path" 2>/dev/null \
            || warn "Could not close $path to other accounts (chmod 700)"
        return 0
    fi
    if account_can_redirect "$path"; then
        as_account mkdir -p "$path" && as_account chmod 700 "$path"
        return
    fi
    mkdir -p "$path" || return 1
    # -h: a link is handed over, never what it points at.
    if [ -n "$(find "$path/." ! -user "$RUN_USER" -print 2>/dev/null | head -n 1)" ]; then
        chown -hR "$OWNER" "$path/." || return 1
    fi
    as_account chmod 700 "$path"
}

# A python for what root runs itself, out of the source tree: the system's own.
root_python() {
    local name found
    for name in python3.14 python3.13 python3.12 python3.11 python3 python3.10; do
        found="$(PATH="$SYSTEM_PATH" command -v "$name" 2>/dev/null)" || continue
        "$found" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
            >/dev/null 2>&1 || continue
        echo "$found"; return 0
    done
    # On an install that is all one account's, the virtualenv is no worse.
    if ! other_account && [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
        echo "$INSTALL_DIR/.venv/bin/python"; return 0
    fi
    return 1
}

# ── the node's own account ───────────────────────────────────────────────────
# A node's data directory holds its identity key, its session store and the
# console password hash. Running it under the account of whoever happened to
# install it means every process that user runs can read all of that. So a root
# install gives the node an account of its own: no login shell, no password,
# nothing else on the machine belongs to it — and its files are mode 700.
#
# Nothing here is fatal: an account that cannot be created falls back to the
# invoking user, which is exactly what the previous behaviour was.
nologin_path() {
    local candidate
    for candidate in /usr/sbin/nologin /sbin/nologin /usr/bin/nologin; do
        [ -x "$candidate" ] && { echo "$candidate"; return; }
    done
    echo /bin/false
}

user_exists() {
    id -u "$1" >/dev/null 2>&1
}

# Every distro spells "create a system account" differently and most of them
# reject the others' flags, so this tries them in turn rather than guessing from
# the distro name — the account either exists at the end or it does not.
create_service_user() {
    local name="$1" home="$2" shell
    user_exists "$name" && return 0
    shell="$(nologin_path)"
    if command -v useradd >/dev/null 2>&1; then
        run_priv useradd --system --no-create-home --home-dir "$home" \
                 --shell "$shell" "$name" 2>/dev/null && return 0
        run_priv useradd -r -M -d "$home" -s "$shell" "$name" 2>/dev/null && return 0
    fi
    if command -v adduser >/dev/null 2>&1; then
        run_priv adduser --system --group --no-create-home --home "$home" \
                 --shell "$shell" "$name" 2>/dev/null && return 0
        # busybox / Alpine: the group has to be made first.
        run_priv addgroup -S "$name" 2>/dev/null || true
        run_priv adduser -S -D -H -h "$home" -s "$shell" -G "$name" "$name" \
                 2>/dev/null && return 0
    fi
    if command -v pw >/dev/null 2>&1; then          # FreeBSD
        run_priv pw useradd "$name" -d "$home" -s "$shell" -w no 2>/dev/null \
            && return 0
    fi
    return 1
}

group_exists() {
    if command -v getent >/dev/null 2>&1; then
        getent group "$1" >/dev/null 2>&1 && return 0
        return 1
    fi
    grep -q "^$1:" /etc/group 2>/dev/null
}

# Every distro spells this differently too, and most reject the others' flags.
add_to_group() {
    local name="$1" group="$2"
    command -v usermod  >/dev/null 2>&1 && run_priv usermod  -aG "$group" "$name" 2>/dev/null && return 0
    command -v gpasswd  >/dev/null 2>&1 && run_priv gpasswd  -a  "$name" "$group" 2>/dev/null && return 0
    command -v adduser  >/dev/null 2>&1 && run_priv adduser      "$name" "$group" 2>/dev/null && return 0
    command -v pw       >/dev/null 2>&1 && run_priv pw groupmod "$group" -m "$name" 2>/dev/null && return 0
    return 1
}

remove_from_group() {
    local name="$1" group="$2"
    command -v gpasswd  >/dev/null 2>&1 && run_priv gpasswd -d "$name" "$group" 2>/dev/null && return 0
    command -v deluser  >/dev/null 2>&1 && run_priv deluser     "$name" "$group" 2>/dev/null && return 0
    command -v pw       >/dev/null 2>&1 && run_priv pw groupmod "$group" -d "$name" 2>/dev/null && return 0
    return 1
}

# ── choices that outlive one run ─────────────────────────────────────────────
# Re-running the installer is how a node is upgraded, so a default must never
# undo what an operator refused on an earlier run. A refusal is written down
# here — root's file, outside the tree the node's account owns, because a node
# able to edit it could grant itself what was taken away.
#
# The same file remembers where this service was installed, so that a reinstall
# finds the node it left: an identity in a directory nobody looks in is as lost
# as a deleted one. A user install keeps its own under ~/.config.
choices_file() {
    if [ -n "${NMESH_CHOICES:-}" ]; then echo "$NMESH_CHOICES"; return; fi
    if is_root; then echo "/etc/nmesh/$SERVICE.choices"; return; fi
    echo "${XDG_CONFIG_HOME:-$(caller_home)/.config}/nmesh/$SERVICE.choices"
}

remembered() {
    local file
    file="$(choices_file)"
    [ -f "$file" ] || return 0
    sed -n "s/^$1=//p" "$file" 2>/dev/null | tail -n 1
}

remember() {
    local file dir tmp
    file="$(choices_file)"
    dir="$(dirname "$file")"
    [ -d "$dir" ] || mkdir -p "$dir" 2>/dev/null || return 1
    tmp="$(mktemp)" || return 1
    { if [ -f "$file" ]; then grep -v "^$1=" "$file" 2>/dev/null || true; fi
      echo "$1=$2"; } > "$tmp"
    install -m 644 "$tmp" "$file" 2>/dev/null || { rm -f "$tmp"; return 1; }
    rm -f "$tmp"
}

remember_install() {
    remember prefix "$INSTALL_DIR" && remember data "$DATA" \
        && remember run_as "${RUN_USER:-$(id -un)}"
}

# What the service definition in place says: prefix, data or run_as. This is how
# an install older than the record above is recognised.
unit_value() {
    local file="$2"
    [ -d "$file" ] && file="$file/run"
    [ -f "$file" ] || return 0
    case "$1:$INIT" in
        prefix:systemd-*) sed -n 's/^WorkingDirectory=//p' "$file";;
        data:systemd-*)   sed -n 's/^Environment=NMESH_DATA=//p' "$file";;
        run_as:systemd-system)
            # A unit with no User= is a node that runs as root.
            grep '^User=' "$file" 2>/dev/null | sed 's/^User=//' | grep . || echo root;;
        prefix:openrc)    sed -n 's/^directory="\(.*\)"$/\1/p' "$file";;
        data:openrc|data:runit) sed -n 's/^export NMESH_DATA="\(.*\)"$/\1/p' "$file";;
        run_as:openrc)    sed -n 's/^command_user="\(.*\)"$/\1/p' "$file";;
        prefix:runit)     sed -n 's/^cd "\(.*\)" || exit 1$/\1/p' "$file";;
        prefix:launchd)   sed -n 's/^ *<key>WorkingDirectory<\/key><string>\(.*\)<\/string>$/\1/p' "$file";;
        data:launchd)     sed -n 's/^ *<key>NMESH_DATA<\/key><string>\(.*\)<\/string>$/\1/p' "$file";;
    esac | head -n 1
}

recorded() {
    local value=""
    [ -z "$UNIT_PATH" ] || value="$(unit_value "$1" "$UNIT_PATH")" || value=""
    [ -n "$value" ] || value="$(remembered "$1")"
    echo "$value"
}

# As typed, made absolute: a service has no idea which directory that was.
absolute() {
    local path="$1"
    case "$path" in /*) ;; *) path="$PWD/${path#./}";; esac
    while [ "$path" != / ] && [ "${path%/}" != "$path" ]; do path="${path%/}"; done
    echo "$path"
}

# ── the update grant, taken back ─────────────────────────────────────────────
UPDATE_WRAPPER=/usr/local/lib/nmesh/nmesh-update     # scripts/nmesh_sudoers.py
UPDATE_RULE=/etc/sudoers.d/nmesh

remove_update_grant() {
    local account="${RUN_USER:-${SERVICE_ACCOUNT:-nmesh}}"
    if ! is_root; then
        # The rule itself may be in a directory only root reads; the script it
        # allows is not. No script, nothing granted, nobody asked a password.
        [ -e "$UPDATE_WRAPPER" ] || return 1
        if [ -z "$SUDO" ] || [ "$SUDO" = none ]; then
            warn "The update grant needs root to remove: rm $UPDATE_RULE $UPDATE_WRAPPER"
            return 1
        fi
    fi
    if run_priv test -f "$UPDATE_RULE"; then
        # One rule per machine: another node's is not ours to remove.
        run_priv grep -q "^$account ALL=" "$UPDATE_RULE" || return 1
    elif [ ! -e "$UPDATE_WRAPPER" ]; then
        return 1
    fi
    run_priv rm -f "$UPDATE_RULE" "$UPDATE_WRAPPER"
    run_priv rmdir "$(dirname "$UPDATE_WRAPPER")" 2>/dev/null || true
}

# Whether this run grants docker. A word on the command line wins and is
# remembered; otherwise a root install of a machine that has docker grants it,
# unless an earlier run refused it. Sets WANT_DOCKER and DOCKER_DEFAULTED.
settle_docker() {
    is_root || return 0
    if [ "$DOCKER_ASKED" = true ]; then
        remember docker "$([ "$WANT_DOCKER" = true ] && echo yes || echo no)" \
            || warn "Could not record the docker choice in $(choices_file)"
    elif [ "$(remembered docker)" = no ]; then
        info "Docker stays off: it was refused on an earlier run (--docker grants it)"
    elif group_exists docker; then
        WANT_DOCKER=true
        DOCKER_DEFAULTED=true
    fi
}

delete_service_user() {
    local name="$1"
    user_exists "$name" || return 0
    command -v userdel  >/dev/null 2>&1 && run_priv userdel  "$name" 2>/dev/null && return 0
    command -v deluser  >/dev/null 2>&1 && run_priv deluser  "$name" 2>/dev/null && return 0
    command -v pw       >/dev/null 2>&1 && run_priv pw userdel "$name" 2>/dev/null && return 0
    return 1
}

# `chown user:group` when the account has a group of its own, `chown user`
# otherwise — a `chown x:x` against a system that put the account in `nogroup`
# fails outright and would leave the tree unreadable to the node.
# Is that owner the account already running this script? A user install always
# names itself, and comparing the strings never noticed: owner_spec produces
# "name:group" while `id -u`/`id -g` produce numbers. So every user install
# asked to chown its own files to itself — a silent no-op on Linux, a warning on
# Android, where nothing may chown anything and nothing needs to.
owner_is_me() {
    local spec="$1" user group=""
    [ -n "$spec" ] || return 1
    user="${spec%%:*}"
    case "$spec" in *:*) group="${spec#*:}";; esac
    [ "$(id -u "$user" 2>/dev/null)" = "$(id -u)" ] || return 1
    [ -z "$group" ] || [ "$group" = "$(id -gn 2>/dev/null)" ] || [ "$group" = "$(id -g)" ]
}

owner_spec() {
    local name="$1" group
    group="$(id -gn "$name" 2>/dev/null || true)"
    if [ -n "$group" ]; then echo "$name:$group"; else echo "$name"; fi
}

# ── service definitions ──────────────────────────────────────────────────────
# Every unit points at start.sh, not at python directly. That is deliberate: a
# node that boots then re-verifies its own dependencies heals itself after a
# partial upgrade or a distro package change, and there is exactly one place
# that knows how to install anything.
systemd_unit() {
    local prefix="$1" data="$2" user="$3" args="$4" target="$5" updates="${6:-false}" docker="${7:-false}"
    # A node that was granted the right to run system updates cannot be confined
    # the same way as one that was not, and this is not a matter of taste:
    #
    #   NoNewPrivileges=yes makes the kernel refuse *any* setuid binary for this
    #   process and every child of it, for ever. `sudo` then fails with a
    #   message about a kernel flag, which is exactly the confusing failure an
    #   operator meets after asking for the update grant.
    #   ProtectSystem=full mounts /usr read-only, so a package manager could not
    #   write even if sudo worked, and PrivateDevices hides the devices some
    #   post-install scripts need.
    #
    # So the confinement follows the grant, whichever way round the default is:
    # a node holding the grant gets the three directives relaxed, and
    # `--no-allow-update` gets the fully hardened unit back along with the
    # sudoers rule removed. The two must never be chosen independently, or one
    # silently defeats the other.
    local confinement
    if [ "$updates" = true ]; then
        confinement="# Relaxed because this node holds the update grant (the
# default; install.sh --no-allow-update removes it): sudo cannot elevate under
# NoNewPrivileges, and a package manager cannot write under ProtectSystem=full.
# Re-run install.sh --no-allow-update to get the hardened unit back.
NoNewPrivileges=no
PrivateTmp=yes
ProtectSystem=no"
    else
        confinement="# The node needs no new privileges and no private state outside its data dir.
NoNewPrivileges=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectSystem=full"
    fi
    cat <<EOF
[Unit]
Description=NMesh node
Documentation=https://github.com/fnyaker/NMesh
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
${user:+User=$user}
$(if [ "$docker" = true ] && [ -n "$user" ]; then echo "# The node may manage this machine's docker (a root install's default, or
# --docker). An account that can reach the docker socket can start a privileged
# container bind-mounting /, so this is root on this machine — re-run
# install.sh --no-docker to take it back.
SupplementaryGroups=docker"; fi)
WorkingDirectory=$prefix
Environment=NMESH_DATA=$data
# The whole install is self-contained under $prefix — including liboqs, which
# start.sh looks for under \$HOME. A system account has no usable home, so
# pointing HOME at the install directory is what keeps the node able to find
# its crypto library and to repair itself on boot.
Environment=HOME=$prefix
Environment=OQS_INSTALL_PATH=$prefix/_oqs
# Tells the updater it may restart the node through the service manager rather
# than leaving the operator with a stopped node after an update.
Environment=NMESH_SERVICE_MANAGED=1
ExecStart=$prefix/start.sh $args
Restart=always
RestartSec=5
$confinement

[Install]
WantedBy=$target
EOF
}

openrc_service() {
    local prefix="$1" data="$2" user="$3" args="$4" name="$5"
    cat <<EOF
#!/sbin/openrc-run
name="$name"
description="NMesh node"
command="$prefix/start.sh"
command_args="$args"
command_user="${user:-root}"
directory="$prefix"
# Supervised, not backgrounded: start-stop-daemon starts a process and forgets
# it, so a node that exited to come back on an update — which is what the line
# below tells it it may do — simply stayed down. supervise-daemon starts it
# again, as systemd's Restart=always does.
supervisor=supervise-daemon
respawn_delay=5
respawn_max=0
export NMESH_DATA="$data"
export HOME="$prefix"
export OQS_INSTALL_PATH="$prefix/_oqs"
export NMESH_SERVICE_MANAGED=1
pidfile="/run/\$RC_SVCNAME.pid"
output_log="/var/log/\$RC_SVCNAME.log"
error_log="/var/log/\$RC_SVCNAME.log"

depend() {
    need net
}
EOF
}

# One runit service, the way termux-services expects it: an executable `run`
# that execs the node in the foreground (runsv owns the restarting), and a `log`
# service so the console's first-run output ends up somewhere readable instead
# of on a terminal that has since been closed.
runit_service() {
    local dir="$1" data="$2" args="$3"
    cat <<EOF
#!$PREFIX/bin/sh
exec 2>&1
cd "$dir" || exit 1
export HOME="$dir"
export OQS_INSTALL_PATH="$dir/_oqs"
export NMESH_DATA="$data"
# runsv restarts this script whenever it exits, which is exactly what the node
# needs after installing an update. Without this the node cannot tell, refuses
# to leave, and a phone is left running yesterday's code until somebody reopens
# Termux by hand — the one thing this service exists to avoid.
export NMESH_SERVICE_MANAGED=1
exec ./start.sh $args
EOF
}

runit_log_service() {
    cat <<EOF
#!$PREFIX/bin/sh
exec svlogger
EOF
}

launchd_plist() {
    local prefix="$1" data="$2" label="$3" args="$4"
    {
        echo '<?xml version="1.0" encoding="UTF-8"?>'
        echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
        echo '<plist version="1.0"><dict>'
        echo "  <key>Label</key><string>$label</string>"
        echo '  <key>ProgramArguments</key><array>'
        echo "    <string>$prefix/start.sh</string>"
        local arg
        for arg in $args; do echo "    <string>$arg</string>"; done
        echo '  </array>'
        echo '  <key>EnvironmentVariables</key><dict>'
        echo "    <key>NMESH_DATA</key><string>$data</string>"
        echo "    <key>HOME</key><string>$prefix</string>"
        echo "    <key>OQS_INSTALL_PATH</key><string>$prefix/_oqs</string>"
        echo "    <key>NMESH_SERVICE_MANAGED</key><string>1</string>"
        echo '  </dict>'
        echo "  <key>WorkingDirectory</key><string>$prefix</string>"
        echo '  <key>RunAtLoad</key><true/>'
        echo '  <key>KeepAlive</key><true/>'
        echo '</dict></plist>'
    }
}

# start.sh caches a built liboqs so the next install reuses it. Because this
# script pins HOME to the install directory, start.sh would otherwise put that
# cache *inside* the prefix — one cache per install, which caches nothing. Name
# a machine-wide location instead. The node's account has its own shelf there:
# what it built is its word, and no other account takes it.
liboqs_cache_root() {
    local shared="${NMESH_LIBOQS_CACHE:-/var/cache/nmesh}"
    if other_account; then
        echo "$shared/$RUN_USER"
    elif is_root || [ -n "${NMESH_LIBOQS_CACHE:-}" ]; then
        echo "$shared"
    else
        echo "${XDG_CACHE_HOME:-$(caller_home)/.cache}/nmesh"
    fi
}

# ── printing ─────────────────────────────────────────────────────────────────
service_hint() {
    case "$1" in
        systemd-system) echo "sudo systemctl status $2 · sudo journalctl -u $2 -f";;
        systemd-user)   echo "systemctl --user status $2 · journalctl --user -u $2 -f";;
        openrc)         echo "rc-service $2 status · tail -f /var/log/$2.log";;
        launchd)        echo "launchctl list | grep $2";;
        runit)          echo "sv status $2 · tail -f ${PREFIX:-}/var/log/sv/$2/current";;
        *)              echo "(no service installed)";;
    esac
}

# The test-suite sources everything above and stops here.
if [ -n "${NMESH_INSTALL_LIB:-}" ]; then return 0 2>/dev/null || exit 0; fi

# ─────────────────────────────── MAIN ────────────────────────────────────────

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="${NMESH_SERVICE:-nmesh}"
# Where NMesh is installed. Called INSTALL_DIR, never PREFIX, on purpose:
# Termux *exports* PREFIX (its own /data/data/com.termux/files/usr), and
# assigning to an inherited exported variable keeps it exported. This script
# used to call its install directory PREFIX, so every child process — start.sh
# above all — was handed the install directory as Termux's prefix. start.sh
# recognises Android by $PREFIX/bin/pkg, found nothing there, and set up a phone
# as if it were Debian: apt package names, a search for sudo, the lot.
INSTALL_DIR="${NMESH_PREFIX:-}"
DATA="${NMESH_DATA:-}"
RUN_USER="${NMESH_USER:-}"
DO_START=true
UNINSTALL=false
PURGE=false
RESET_PASSWORD=false
# The node may run system updates unless told otherwise. It is one root command
# — a fixed script, no arguments, which the node cannot rewrite (see the grant
# below) — and a node that cannot take a security update is a worse outcome than
# a node that can. `--no-allow-update` is the way to say no, and re-running with
# it takes the grant back.
ALLOW_UPDATE=true
# …and whether a human said either word. The messages about a grant that could
# not be made are worth printing to somebody who asked for it, and are noise on
# every install that merely took the default.
ALLOW_UPDATE_ASKED=false
UPDATE_GRANTED=false
# Docker is **on for a root install** of a machine that has it, unless refused:
# whoever installs with sudo is the machine's administrator, and a node that
# cannot manage the containers it was installed beside is a fleet `docker` right
# that does nothing. It is still root — an account in the `docker` group can
# start a privileged container bind-mounting `/` — so it is said where it is
# granted, `--no-docker` refuses it, and a refusal is remembered (`remember`).
# A user install never gets it by default: that account cannot be put in a
# group without root, and should not be.
WANT_DOCKER=false
DOCKER_ASKED=false
DOCKER_GRANTED=false
DOCKER_DEFAULTED=false
NODE_ARGS=()

while [ $# -gt 0 ]; do
    case "$1" in
        --prefix)     INSTALL_DIR="${2:-}"; shift 2;;
        --data)       DATA="${2:-}"; shift 2;;
        --service)    SERVICE="${2:-}"; shift 2;;
        --run-as)     RUN_USER="${2:-}"; shift 2;;
        --no-start)   DO_START=false; shift;;
        --uninstall)  UNINSTALL=true; shift;;
        --reset-password) RESET_PASSWORD=true; shift;;
        --allow-update)   ALLOW_UPDATE=true;  ALLOW_UPDATE_ASKED=true; shift;;
        --no-allow-update) ALLOW_UPDATE=false; ALLOW_UPDATE_ASKED=true; shift;;
        --docker)     WANT_DOCKER=true;  DOCKER_ASKED=true; shift;;
        --no-docker)  WANT_DOCKER=false; DOCKER_ASKED=true; shift;;
        --purge)      PURGE=true; shift;;
        -h|--help)    sed -n '2,/^# Everything above/p' "${BASH_SOURCE[0]}" | sed -e '$d' -e 's/^# \{0,1\}//'; exit 0;;
        *)            NODE_ARGS+=("$1"); shift;;
    esac
done

case "$INSTALL_DIR$DATA$SERVICE" in *$'\n'*) fail "A path cannot span two lines";; esac

detect_sudo
INIT="$(detect_init)"
# Only when we are actually installing: --uninstall and --reset-password have no
# business putting a package on someone's phone.
if [ "$INIT" = none ] && [ "$UNINSTALL" != true ] && [ "$RESET_PASSWORD" != true ] \
   && ensure_termux_services; then
    INIT="$(detect_init)"
fi
UNIT_PATH=""
case "$INIT" in
    systemd-system) UNIT_PATH="/etc/systemd/system/$SERVICE.service";;
    systemd-user)   UNIT_PATH="${XDG_CONFIG_HOME:-$(caller_home)/.config}/systemd/user/$SERVICE.service";;
    openrc)         UNIT_PATH="/etc/init.d/$SERVICE";;
    launchd)        UNIT_PATH="$(caller_home)/Library/LaunchAgents/org.nmesh.$SERVICE.plist";;
    runit)          UNIT_PATH="$PREFIX/var/service/$SERVICE";;
esac

# What the command line does not say, the last install of this service does; the
# defaults are for a machine that never had one. Falling back on a default here
# would start a brand new node beside the one being upgraded.
WAS_IN="$(recorded prefix)"
PREFIX_ASKED=false
[ -z "$INSTALL_DIR" ] || PREFIX_ASKED=true
[ -n "$INSTALL_DIR" ] || INSTALL_DIR="$WAS_IN"
[ -n "$INSTALL_DIR" ] || INSTALL_DIR="$(default_prefix)"
INSTALL_DIR="$(absolute "$INSTALL_DIR")"
# Removing a node somewhere else says nothing about this one's state.
if [ -z "$DATA" ] && { [ "$UNINSTALL" != true ] || [ "$INSTALL_DIR" = "$WAS_IN" ]; }; then
    DATA="$(recorded data)"
    if [ -n "$DATA" ] && [ "$PREFIX_ASKED" = true ] && [ "$INSTALL_DIR" != "$WAS_IN" ]; then
        info "This service's node keeps its state in $DATA (--data chooses another)"
    fi
fi
[ -n "$DATA" ] || DATA="$(default_data "$INSTALL_DIR")"
DATA="$(absolute "$DATA")"
if shared_dir "$INSTALL_DIR"; then fail "--prefix $INSTALL_DIR: name a directory of NMesh's own"; fi
if shared_dir "$DATA"; then fail "--data $DATA: name a directory of NMesh's own"; fi

# As root the node gets a dedicated account (created further down); otherwise it
# can only run as whoever is installing it. `--run-as root` is the way out.
SERVICE_ACCOUNT="${NMESH_ACCOUNT:-nmesh}"
if [ "${NMESH_DOCKER:-}" = "1" ]; then WANT_DOCKER=true; DOCKER_ASKED=true; fi
if [ "${NMESH_DOCKER:-}" = "0" ]; then WANT_DOCKER=false; DOCKER_ASKED=true; fi
if [ -z "$RUN_USER" ]; then
    if is_root; then
        [ -n "${NMESH_ACCOUNT:-}" ] || RUN_USER="$(recorded run_as)"
        if [ -z "$RUN_USER" ] || ! user_exists "$RUN_USER"; then RUN_USER="$SERVICE_ACCOUNT"; fi
    else
        RUN_USER="$(id -un)"
    fi
fi
[ "$RUN_USER" = root ] && RUN_USER=""

# ── reset the console password ───────────────────────────────────────────────
# Stands alone: it touches only the credential file, and must work on a node
# that is already installed and running without reinstalling anything. The
# hashing is the node's own code (scripts/nmesh_password.py) rather than a
# second implementation here — a credential format that drifted between two
# writers would be a silent authentication bug. It runs as the account the files
# belong to: that code is in a directory the node can write to.
if [ "$RESET_PASSWORD" = true ]; then
    [ -d "$DATA" ] || fail "No state directory at $DATA — is this node installed?"
    if is_root; then
        # A record that names nobody on this machine: ask the files instead.
        if [ -z "$RUN_USER" ] || ! user_exists "$RUN_USER"; then
            RUN_USER="$(find "$INSTALL_DIR/." -prune -exec ls -ld {} \; 2>/dev/null | awk '{print $3}')"
            [ "$RUN_USER" = root ] && RUN_USER=""
        fi
    elif [ ! -w "$DATA" ]; then
        fail "$DATA does not belong to $(id -un) — run: sudo ./install.sh --reset-password"
    fi
    PYTHON_BIN="$INSTALL_DIR/.venv/bin/python"
    [ -x "$PYTHON_BIN" ] || PYTHON_BIN="$(command -v python3 || true)"
    [ -n "$PYTHON_BIN" ] || fail "No python available to rewrite the credential"
    SCRIPT="$INSTALL_DIR/scripts/nmesh_password.py"
    [ -f "$SCRIPT" ] || other_account || SCRIPT="$SOURCE_DIR/scripts/nmesh_password.py"
    [ -f "$SCRIPT" ] || fail "nmesh_password.py not found — update this install first"

    NEW_PASSWORD="$(as_account "$PYTHON_BIN" "$SCRIPT" "$DATA" </dev/null)" \
        || fail "Could not write a new console password"
    ok "New console password: $NEW_PASSWORD"
    warn "Shown once — save it now."

    # The node reads its credential at startup, so this only takes effect on a
    # restart. Do it here rather than leave an operator wondering why the new
    # password does not work yet.
    case "$INIT" in
        systemd-system) run_priv systemctl restart "$SERVICE" >/dev/null 2>&1 \
                            && ok "Node restarted" \
                            || warn "Restart the node for it to take effect";;
        systemd-user)   systemctl --user restart "$SERVICE" >/dev/null 2>&1 \
                            && ok "Node restarted" \
                            || warn "Restart the node for it to take effect";;
        openrc)         run_priv rc-service "$SERVICE" restart >/dev/null 2>&1 \
                            && ok "Node restarted" \
                            || warn "Restart the node for it to take effect";;
        launchd)        launchctl unload "$UNIT_PATH" >/dev/null 2>&1 || true
                        launchctl load "$UNIT_PATH" >/dev/null 2>&1 \
                            && ok "Node restarted" \
                            || warn "Restart the node for it to take effect";;
        runit)          sv restart "$SERVICE" >/dev/null 2>&1 \
                            && ok "Node restarted" \
                            || warn "Restart the node for it to take effect";;
        *)              warn "Restart the node for it to take effect";;
    esac
    exit 0
fi

# ── uninstall ────────────────────────────────────────────────────────────────
if [ "$UNINSTALL" = true ]; then
    if [ -d "$INSTALL_DIR" ] && [ ! -r "$INSTALL_DIR" ]; then
        fail "$INSTALL_DIR belongs to another account — run: sudo ./install.sh --uninstall"
    fi
    info "Removing the NMesh service and files"
    case "$INIT" in
        systemd-system)
            run_priv systemctl disable --now "$SERVICE" >/dev/null 2>&1 || true
            run_priv rm -f "$UNIT_PATH"
            run_priv systemctl daemon-reload || true;;
        systemd-user)
            systemctl --user disable --now "$SERVICE" >/dev/null 2>&1 || true
            rm -f "$UNIT_PATH"
            systemctl --user daemon-reload || true;;
        openrc)
            run_priv rc-service "$SERVICE" stop >/dev/null 2>&1 || true
            run_priv rc-update del "$SERVICE" default >/dev/null 2>&1 || true
            run_priv rm -f "$UNIT_PATH";;
        launchd)
            launchctl unload "$UNIT_PATH" >/dev/null 2>&1 || true
            rm -f "$UNIT_PATH";;
        runit)
            sv-disable "$SERVICE" >/dev/null 2>&1 || true
            sv down "$SERVICE" >/dev/null 2>&1 || true
            rm -rf "$UNIT_PATH";;
        *) warn "No service to remove (none was installed)";;
    esac
    ok "Service removed"

    HAD_PROGRAM=false
    if [ -f "$INSTALL_DIR/src/node.py" ] || [ -f "$INSTALL_DIR/src/version.py" ]; then
        HAD_PROGRAM=true
        remove_program
        ok "Removed the program from $INSTALL_DIR"
    elif [ -d "$INSTALL_DIR" ]; then
        info "No NMesh program in $INSTALL_DIR"
    fi
    if [ -f "$(cli_path)" ]; then
        rm -f "$(cli_path)" && ok "Removed $(cli_path)"
    fi
    if remove_update_grant; then ok "Removed the update grant (sudoers rule and script)"; fi

    if [ "$PURGE" = true ]; then
        # The identity is what makes this node *this* node on the mesh: deleting
        # it is irreversible, and every peer that trusted it now trusts nothing.
        if [ -d "$DATA" ]; then
            if shared_dir "$(cd "$DATA" && pwd -P)" || ! looks_like_state "$DATA"; then
                warn "$DATA does not look like a node's state — not deleted"
            else
                purge_state "$DATA" \
                    && warn "Purged $DATA — this node's identity is gone for good" \
                    || warn "Could not delete all of $DATA"
            fi
        fi
        if [ -d "$INSTALL_DIR" ]; then
            if holds_identity "$INSTALL_DIR"; then
                warn "Kept $INSTALL_DIR: it holds the identity of another node (--data names the one to purge)"
            elif [ "$HAD_PROGRAM" = true ] && [ ! -e "$INSTALL_DIR/.git" ]; then
                remove_path "$INSTALL_DIR"
            else
                remove_path "$INSTALL_DIR/${NMESH_CONFIG_NAME:-nmesh.conf}"
                rmdir "$INSTALL_DIR" 2>/dev/null || true
            fi
        fi
        if other_account; then rm -rf "$(liboqs_cache_root)"; fi
        # What was refused for that node goes with it: a fresh install is a
        # fresh set of defaults.
        rm -f "$(choices_file)" 2>/dev/null || true
    else
        # Where to find it again, for the install that comes back to it.
        if holds_identity "$DATA"; then
            remember_install || warn "Could not record where the state is — reinstall with --prefix $INSTALL_DIR --data $DATA"
        fi
        rmdir "$INSTALL_DIR" 2>/dev/null || true
        if [ -d "$DATA" ]; then
            info "State kept in $DATA (use --purge to delete the node's identity too)"
            info "Reinstalling finds this node again"
        fi
        if [ -f "$INSTALL_DIR/${NMESH_CONFIG_NAME:-nmesh.conf}" ]; then
            info "Settings kept in $INSTALL_DIR/${NMESH_CONFIG_NAME:-nmesh.conf}"
        fi
    fi
    # The account only ever existed to own files that are now gone. Without
    # --purge it is left in place: it still owns the state we just kept.
    if [ "$PURGE" = true ] && is_root && [ "$RUN_USER" = "$SERVICE_ACCOUNT" ] \
       && user_exists "$SERVICE_ACCOUNT"; then
        delete_service_user "$SERVICE_ACCOUNT" \
            && ok "Removed the $SERVICE_ACCOUNT account" \
            || warn "Could not remove the $SERVICE_ACCOUNT account"
    fi
    exit 0
fi

# ── install ──────────────────────────────────────────────────────────────────
echo ""
echo "═══════════════════════════════════════════════════════════════"
echo "  NMesh installer"
echo "═══════════════════════════════════════════════════════════════"
echo ""

[ -f "$SOURCE_DIR/start.sh" ] || fail "start.sh not found next to install.sh — run this from an NMesh checkout"

SOURCE_REAL="$(cd "$SOURCE_DIR" && pwd -P)"
DEST_REAL="$(cd "$INSTALL_DIR" 2>/dev/null && pwd -P || echo "$INSTALL_DIR")"
UPGRADE=false
[ -d "$INSTALL_DIR/src" ] && UPGRADE=true

# ── the account the node runs under ──────────────────────────────────────────
# Before a single file is placed: they are written by that account, not given to
# it afterwards.
if is_root && [ "$RUN_USER" = "$SERVICE_ACCOUNT" ] && ! user_exists "$RUN_USER"; then
    if create_service_user "$RUN_USER" "$INSTALL_DIR"; then
        ok "Created the $RUN_USER system account (no login, no password)"
    else
        warn "Could not create a $RUN_USER account — the node will run as root"
        RUN_USER=""
    fi
fi
if [ -n "$RUN_USER" ] && ! user_exists "$RUN_USER"; then
    fail "No such user: $RUN_USER"
fi
if other_account && ! as_account true; then
    fail "Cannot run a command as $RUN_USER, and root must not run the node's own files (--run-as root opts out)"
fi

if [ -n "$RUN_USER" ]; then
    OWNER="$(owner_spec "$RUN_USER")"
elif is_root; then
    OWNER="root"
else
    OWNER="$(id -u):$(id -g)"
fi

if other_account && [ -d "$SOURCE_REAL" ] && owned_by "$SOURCE_REAL" "$RUN_USER"; then
    warn "Root is running a copy of install.sh that the node's account ($RUN_USER) can rewrite."
    warn "Next time, run it from a checkout of your own."
fi
# A node that is to run as root must not keep what another account built or left.
if is_root && [ -z "$RUN_USER" ] && [ "$UPGRADE" = true ] \
   && [ "$SOURCE_REAL" != "$DEST_REAL" ] && ! owned_by "$INSTALL_DIR" "$(id -un)"; then
    warn "$INSTALL_DIR belonged to another account — rebuilding the program for root"
    chown -hR root "$INSTALL_DIR/." || fail "Could not take over $INSTALL_DIR"
    remove_program
fi

own_dir "$INSTALL_DIR" || fail "Could not create $INSTALL_DIR"
if [ "$SOURCE_REAL" = "$DEST_REAL" ]; then
    # Running the installer from inside the install directory is how an upgrade
    # in place looks. Copying a tree onto itself would be a no-op at best.
    info "Already installed here — configuring the service only"
else
    if [ "$UPGRADE" = true ]; then
        info "Upgrading the existing install in $INSTALL_DIR (state is left alone)"
    else
        info "Installing to $INSTALL_DIR"
    fi
    copy_tree "$SOURCE_REAL" "$INSTALL_DIR" || fail "Could not copy the NMesh tree"
    as_account chmod +x "$INSTALL_DIR/start.sh" "$INSTALL_DIR/install.sh" 2>/dev/null || true
    # The tree an update left on trial is not this one: its count must not put
    # the previous version back over what was just installed by hand.
    as_account rm -f "$INSTALL_DIR/.nmesh-trial.json" 2>/dev/null || true
    ok "Files installed in $INSTALL_DIR"
fi
# From the source, not from the copy: administrators run this one.
if CLI_AT="$(install_cli "$SOURCE_REAL")"; then
    ok "Command line: $CLI_AT (nmeshctl login)"
else
    CLI_AT=""
    warn "Could not install nmeshctl — run it as: python3 $INSTALL_DIR/scripts/nmeshctl.py"
fi

own_dir "$DATA" || fail "Could not create $DATA"
ok "State directory $DATA"
if holds_identity "$DATA"; then
    ok "This machine's node is here already — it keeps its identity"
else
    # A default that changed, a flag forgotten: say so before a second node
    # appears beside the one somebody is looking for.
    for candidate in "$INSTALL_DIR/data" "${WAS_IN:+$WAS_IN/data}" /var/lib/nmesh \
                     "${XDG_DATA_HOME:-$(caller_home)/.local/share}/nmesh/data"; do
        if [ -n "$candidate" ] && [ "$candidate" != "$DATA" ] && holds_identity "$candidate"; then
            warn "A NEW identity will be created in $DATA — another node's is in $candidate."
            warn "To keep that one:  ./install.sh --data $candidate"
            break
        fi
    done
fi
remember_install || true

# ── dependencies: delegated to start.sh, never duplicated ────────────────────
# Compiling liboqs takes minutes and produces the same library every time. Point
# start.sh at the places this machine may already have one — the invoking user's
# home (a plain ./start.sh leaves a build there), their previous user install,
# and the standard root install. It verifies each candidate by actually loading
# it before reusing it; anything unusable is rebuilt as before.
reuse_prefixes() {
    local home="" list=""
    if [ -n "${SUDO_USER:-}" ] && command -v getent >/dev/null 2>&1; then
        home="$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)" || home=""
    fi
    [ -n "$home" ] || home="$(caller_home)"
    for candidate in "$home/_oqs" \
                     "${XDG_DATA_HOME:-$home/.local/share}/nmesh/_oqs" \
                     "$SOURCE_REAL/_oqs" "/opt/nmesh/_oqs" \
                     /var/cache/nmesh/liboqs-* "$(liboqs_cache_root)"/liboqs-*; do
        [ -d "$candidate" ] || continue
        list="${list:+$list:}$candidate"
    done
    echo "$list"
}

# HOME is pinned to the install directory so liboqs is built *inside* it: the
# node must find the same library at boot as the one built here, and a system
# account has no home of its own to find it in.
info "Installing dependencies (this is start.sh doing its usual work)…"
SETUP=(env "HOME=$INSTALL_DIR" "OQS_INSTALL_PATH=$INSTALL_DIR/_oqs"
       "OQS_REUSE_FROM=$(reuse_prefixes)"
       "NMESH_LIBOQS_CACHE=$(liboqs_cache_root)")
# Two halves, when the node has an account of its own: what needs root is
# installed by root from the copy this script came with, then the account builds
# its environment itself. If that falls short, root installs everything a build
# from source could want, and it gets one more try.
system_half() {
    ( cd / && "${SETUP[@]}" "PATH=$SYSTEM_PATH" "NMESH_VENV=$INSTALL_DIR/.venv" \
        NMESH_SYSTEM_ONLY="$1" bash "$SOURCE_REAL/start.sh" </dev/null )
}
account_half() {
    as_account "${SETUP[@]}" NMESH_SETUP_ONLY=1 "$INSTALL_DIR/start.sh" </dev/null
}
install_dependencies() {
    if ! other_account; then
        ( cd "$INSTALL_DIR" && "${SETUP[@]}" NMESH_SETUP_ONLY=1 ./start.sh )
        return
    fi
    if install -d -m 755 "$(dirname "$(liboqs_cache_root)")" 2>/dev/null; then
        install -d -o "$RUN_USER" -m 755 "$(liboqs_cache_root)" 2>/dev/null || true
    fi
    system_half 1 || return 1
    account_half && return 0
    warn "$RUN_USER could not finish on its own — installing the full build tooling and retrying"
    system_half all && account_half
}
if ! install_dependencies; then
    fail "Dependency setup failed — fix the errors above and re-run ./install.sh"
fi
ok "Dependencies ready"
# start.sh builds liboqs under $HOME, which we just pinned to the install
# directory: the built library stays, its build tree has no reason to.
as_account rm -rf "$INSTALL_DIR/_oqs_build" 2>/dev/null || true

# ── bytecode ─────────────────────────────────────────────────────────────────
# Write the bytecode now rather than on the first start. `__pycache__` is
# excluded from the copy on purpose — a .pyc from another interpreter is worse
# than none — so without this the first run compiles the whole of src/ before it
# can listen: about a hundred millisecond, roughly the entire startup cost paid
# twice, on the one start somebody is actually watching. Done with the venv's
# own python so the cache carries the right magic tag, and never fatal: a tree
# that cannot be compiled here is compiled on the way up, exactly as before.
if [ -x "$INSTALL_DIR/.venv/bin/python" ]; then
    if as_account "$INSTALL_DIR/.venv/bin/python" -m compileall -q "$INSTALL_DIR/src" \
            >/dev/null 2>&1; then
        ok "Bytecode precompiled — the first start does not pay for it"
    else
        warn "Could not precompile the bytecode — the first start will be slower"
    fi
fi

# ── configuration file ───────────────────────────────────────────────────────
# Node options belong in a file the operator (and the console) can edit, not
# baked into a service unit. Anything the file cannot express stays on the
# command line, so nothing is silently dropped. The merge is done by the node's
# own code rather than reimplemented here in shell: one parser, one validator.
#
# Written by the node's account, which has to read it back. What it prints is
# not used beyond "did it work": those words end up in a service definition root
# executes, so they are worked out again by root, from its own copy.
CONFIG_FILE="$INSTALL_DIR/${NMESH_CONFIG_NAME:-nmesh.conf}"
LEFTOVER=()
ROOT_PYTHON="$(root_python)" || ROOT_PYTHON=""
if [ -x "$INSTALL_DIR/.venv/bin/python" ] && [ -n "$ROOT_PYTHON" ]; then
    info "Writing $CONFIG_FILE"
    SCRATCH="$(mktemp -d)"
    while IFS= read -r leftover; do
        [ -n "$leftover" ] && LEFTOVER+=("$leftover")
    done < <( "$ROOT_PYTHON" -I -B "$SOURCE_REAL/scripts/nmesh_config.py" "$SCRATCH/nmesh.conf" \
              ${NODE_ARGS[@]+"${NODE_ARGS[@]}"} 2>/dev/null || true )
    rm -rf "$SCRATCH"
    WROTE="$(as_account "$INSTALL_DIR/.venv/bin/python" "$INSTALL_DIR/scripts/nmesh_config.py" \
             "$CONFIG_FILE" ${NODE_ARGS[@]+"${NODE_ARGS[@]}"} </dev/null || echo failed)"
    if [ "$WROTE" = "$(printf '%s\n' ${LEFTOVER[@]+"${LEFTOVER[@]}"})" ] && [ -f "$CONFIG_FILE" ]; then
        ok "Options stored in $CONFIG_FILE"
    else
        warn "Could not write $CONFIG_FILE — options stay on the command line"
        LEFTOVER=(${NODE_ARGS[@]+"${NODE_ARGS[@]}"})
    fi
else
    LEFTOVER=(${NODE_ARGS[@]+"${NODE_ARGS[@]}"})
fi

# ── the one root command the node may run ────────────────────────────────────
# The fleet app's `update` capability runs the system package manager, which
# needs root with no human present. A general sudo rule for the node's account
# would mean any bug in the node process is root — the same bug that otherwise
# reaches an unprivileged account and stops there. So the grant is one wrapper
# script, taking no arguments, running a fixed sequence.
#
# It lives under /usr/local/lib, **not** in the install prefix: the prefix
# belongs to the node's own account, which could then rewrite the very thing it
# is allowed to run as root.
if [ "$ALLOW_UPDATE" = true ]; then
    if [ -z "$RUN_USER" ]; then
        if [ "$ALLOW_UPDATE_ASKED" = true ]; then
            warn "--allow-update: the node already runs as root, nothing to grant"
        fi
    elif [ "$SUDO" = none ] && ! is_root; then
        if [ "$ALLOW_UPDATE_ASKED" = true ]; then
            warn "--allow-update needs root to write a sudoers rule — skipped"
        fi
    else
        info "Granting $RUN_USER one root command (system updates)"
        # Root installs and later runs what this prints: its own python, its own
        # copy of the script, never the node's.
        SUDOERS=("$ROOT_PYTHON" -I -B "$SOURCE_REAL/scripts/nmesh_sudoers.py")
        WRAPPER="$("${SUDOERS[@]}" --path 2>/dev/null)" || WRAPPER=""
        TMP_WRAP="$(mktemp)"; TMP_RULE="$(mktemp)"
        if [ -n "$WRAPPER" ] \
           && "${SUDOERS[@]}" --wrapper > "$TMP_WRAP" \
           && "${SUDOERS[@]}" --rule "$RUN_USER" > "$TMP_RULE"; then
            run_priv mkdir -p "$(dirname "$WRAPPER")"
            run_priv cp "$TMP_WRAP" "$WRAPPER"
            run_priv chown root:root "$WRAPPER" 2>/dev/null || true
            run_priv chmod 755 "$WRAPPER"
            # A sudoers file that does not parse can break `sudo` for everyone
            # on the machine. Never install one without asking visudo first.
            if command -v visudo >/dev/null 2>&1 && ! run_priv visudo -cqf "$TMP_RULE"; then
                warn "the generated sudoers rule did not validate — not installed"
            else
                run_priv cp "$TMP_RULE" "$UPDATE_RULE"
                run_priv chown root:root "$UPDATE_RULE" 2>/dev/null || true
                run_priv chmod 440 "$UPDATE_RULE"
                UPDATE_GRANTED=true
                ok "$RUN_USER may run $WRAPPER as root — and nothing else"
            fi
        else
            if [ "$ALLOW_UPDATE_ASKED" = true ]; then
                warn "no package manager this node knows how to drive — update not granted"
            fi
        fi
        rm -f "$TMP_WRAP" "$TMP_RULE"
    fi
else
    # `--no-allow-update` takes the grant away: the absence of a right has to be
    # expressible, or it can only ever be added. It is the flag and no longer
    # the *omission* of one, because the omission is now the grant.
    if remove_update_grant; then info "Removed the update grant (--no-allow-update)"; fi
fi

# ── docker ───────────────────────────────────────────────────────────────────
# Not like the update grant. That one is a single fixed command the node cannot
# rewrite; this is membership of a group whose socket starts containers, and a
# container can bind-mount `/`. So it is **root**, and it is said so wherever it
# is granted. A root install grants it when docker is here and nobody refused it
# — on this run (`--no-docker`) or on an earlier one (remembered).
settle_docker
if [ "$WANT_DOCKER" = true ]; then
    if ! group_exists docker; then
        warn "--docker: this machine has no docker group — install docker first"
    elif [ -z "$RUN_USER" ]; then
        DOCKER_GRANTED=true      # running as root: the socket is already reachable
    elif ! add_to_group "$RUN_USER" docker; then
        warn "--docker: could not add $RUN_USER to the docker group"
    else
        DOCKER_GRANTED=true
        ok "$RUN_USER may drive this machine's docker — which is root on it"
        if [ "$DOCKER_DEFAULTED" = true ]; then
            info "  (the default for a root install — ./install.sh --no-docker takes it back)"
        fi
    fi
elif [ "$DOCKER_ASKED" = true ] && [ -n "$RUN_USER" ] && group_exists docker; then
    # The absence of a right has to be expressible, exactly as above.
    if remove_from_group "$RUN_USER" docker; then
        info "Removed $RUN_USER from the docker group (--no-docker)"
    fi
fi

# ── who can read it ──────────────────────────────────────────────────────────
# Both trees were created by the node's account, mode 700 — nothing else on the
# machine can read its identity key, and the node can still repair and update
# itself.
if [ -n "$RUN_USER" ]; then
    ok "Install and state belong to $RUN_USER alone (mode 700)"
else
    warn "The node runs as $(id -un): every process of that user can read its identity key"
fi

# ── service ──────────────────────────────────────────────────────────────────
ARGS="${LEFTOVER[*]:-}"
case "$INIT" in
    systemd-system)
        info "Installing systemd unit $UNIT_PATH"
        TMP_UNIT="$(mktemp)"
        systemd_unit "$INSTALL_DIR" "$DATA" "$RUN_USER" "$ARGS" multi-user.target \
                     "$UPDATE_GRANTED" "$DOCKER_GRANTED" > "$TMP_UNIT"
        # The files are already in place: a service manager that refuses is a
        # degraded install, not a failed one. Say so and keep going.
        if run_priv cp "$TMP_UNIT" "$UNIT_PATH" \
           && run_priv systemctl daemon-reload; then
            run_priv systemctl enable "$SERVICE" >/dev/null 2>&1 \
                || warn "Could not enable $SERVICE at boot"
            ok "Service $SERVICE will start at boot"
        else
            warn "systemd refused the unit — NMesh is installed but will not autostart"
            INIT=none
        fi
        rm -f "$TMP_UNIT";;
    systemd-user)
        info "Installing user systemd unit $UNIT_PATH"
        mkdir -p "$(dirname "$UNIT_PATH")"
        systemd_unit "$INSTALL_DIR" "$DATA" "" "$ARGS" default.target \
                     "$UPDATE_GRANTED" "$DOCKER_GRANTED" > "$UNIT_PATH"
        systemctl --user daemon-reload || warn "systemctl --user daemon-reload failed"
        systemctl --user enable "$SERVICE" >/dev/null 2>&1 || warn "Could not enable $SERVICE at boot"
        # Without lingering a user service only runs while you are logged in —
        # which is not "starts with the machine".
        if command -v loginctl >/dev/null 2>&1; then
            if [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null || echo no)" != "yes" ]; then
                if [ "$SUDO" != none ]; then
                    run_priv loginctl enable-linger "$(id -un)" >/dev/null 2>&1 \
                        && ok "Lingering enabled — the node starts without a login session" \
                        || warn "Could not enable lingering: the node will only run while you are logged in (sudo loginctl enable-linger $(id -un))"
                else
                    warn "No lingering: the node runs only while you are logged in (sudo loginctl enable-linger $(id -un))"
                fi
            fi
        fi
        ok "Service $SERVICE will start at boot";;
    openrc)
        info "Installing OpenRC service $UNIT_PATH"
        TMP_RC="$(mktemp)"
        openrc_service "$INSTALL_DIR" "$DATA" "$RUN_USER" "$ARGS" "$SERVICE" > "$TMP_RC"
        if run_priv cp "$TMP_RC" "$UNIT_PATH" && run_priv chmod +x "$UNIT_PATH"; then
            run_priv rc-update add "$SERVICE" default >/dev/null 2>&1 \
                || warn "Could not enable $SERVICE at boot"
            ok "Service $SERVICE will start at boot"
        else
            warn "OpenRC refused the service — NMesh is installed but will not autostart"
            INIT=none
        fi
        rm -f "$TMP_RC";;
    launchd)
        info "Installing launchd agent $UNIT_PATH"
        mkdir -p "$(dirname "$UNIT_PATH")"
        launchd_plist "$INSTALL_DIR" "$DATA" "org.nmesh.$SERVICE" "$ARGS" > "$UNIT_PATH"
        ok "Agent org.nmesh.$SERVICE will start at login";;
    runit)
        info "Installing runit service $UNIT_PATH"
        if mkdir -p "$UNIT_PATH/log" \
           && runit_service "$INSTALL_DIR" "$DATA" "$ARGS" > "$UNIT_PATH/run" \
           && runit_log_service > "$UNIT_PATH/log/run" \
           && chmod +x "$UNIT_PATH/run" "$UNIT_PATH/log/run"; then
            sv-enable "$SERVICE" >/dev/null 2>&1 || rm -f "$UNIT_PATH/down"
            ok "Service $SERVICE will start with the Termux session"
        else
            warn "Could not write the runit service — NMesh is installed but will not autostart"
            INIT=none
        fi;;
    *)
        warn "No supported init system found — nothing will start automatically."
        # Never `sudo -u` at a name that is this very account: on Android that
        # prints Termux's sudo help, and everywhere else it asks for a password
        # to become who you already are.
        if [ -n "$RUN_USER" ] && ! owner_is_me "$RUN_USER"; then
            warn "Run it yourself with:  sudo -u $RUN_USER env HOME=$INSTALL_DIR OQS_INSTALL_PATH=$INSTALL_DIR/_oqs NMESH_DATA=$DATA $INSTALL_DIR/start.sh $ARGS"
        else
            warn "Run it yourself with:  cd $INSTALL_DIR && NMESH_DATA=$DATA ./start.sh $ARGS"
        fi;;
esac

# ── start ────────────────────────────────────────────────────────────────────
if [ "$DO_START" = true ]; then
    info "Starting NMesh…"
    STARTED=true
    case "$INIT" in
        systemd-system) run_priv systemctl restart "$SERVICE" || STARTED=false;;
        systemd-user)   systemctl --user restart "$SERVICE" || STARTED=false;;
        openrc)         run_priv rc-service "$SERVICE" restart \
                            || run_priv rc-service "$SERVICE" start || STARTED=false;;
        launchd)        launchctl unload "$UNIT_PATH" >/dev/null 2>&1 || true
                        launchctl load "$UNIT_PATH" || STARTED=false;;
        # runsvdir is started by the Termux session's own profile, so a freshly
        # installed termux-services has no supervisor running yet. Say exactly
        # that instead of "the service did not start".
        runit)          sv up "$SERVICE" >/dev/null 2>&1 \
                            || { STARTED=false
                                 warn "Not started: no runit supervisor yet — close and reopen Termux, then: sv up $SERVICE"; };;
        *)              STARTED=false
                        warn "Not starting: no service manager";;
    esac
    if [ "$STARTED" = true ] && [ "$INIT" != none ]; then
        ok "NMesh is running"
    elif [ "$INIT" != none ]; then
        warn "The service did not start — see: $(service_hint "$INIT" "$SERVICE")"
    fi
else
    info "Not starting now (--no-start)"
fi

echo ""
echo "═══════════════════════════════════════════════════════════════"
echo "  Installed in : $INSTALL_DIR"
echo "  State in     : $DATA"
echo "  Runs as      : ${RUN_USER:-root} (files mode 700)"
echo "  Service      : $SERVICE ($INIT)"
echo "  Follow it    : $(service_hint "$INIT" "$SERVICE")"
if [ "$DOCKER_GRANTED" = true ]; then
echo "  Docker       : ${RUN_USER:-root} can drive it — which is root on this machine"
echo "                 (--no-docker takes it back)"
fi
echo ""
if [ "$INIT" = runit ]; then
echo "  Starts with Termux. To start it when the phone boots,"
echo "  install the Termux:Boot app (F-Droid) — it runs the same"
echo "  services without a terminal open."
echo ""
fi
echo "  The console prints its URL in the service log above. Its first"
echo "  password is not logged: read it once from"
echo "    $DATA/console.first-password"
echo "  (as root or the node's account) — the file goes at the first login."
echo ""
echo "  Upgrade later : re-run ./install.sh from a newer checkout,"
echo "                  or use the console's Settings → Updates page."
if [ -n "${CLI_AT:-}" ]; then
echo "  Command line  : $CLI_AT — nmeshctl login --for 8h"
if [ -f "$DATA/console_cert.pem" ] && command -v openssl >/dev/null 2>&1; then
echo "  Console cert  : sha256 $(as_account openssl x509 -in "$DATA/console_cert.pem" -outform der 2>/dev/null | openssl dgst -sha256 -r 2>/dev/null | cut -d' ' -f1)"
fi
fi
echo "  Remove        : ./install.sh --uninstall   (keeps the identity)"
echo "═══════════════════════════════════════════════════════════════"
echo ""
