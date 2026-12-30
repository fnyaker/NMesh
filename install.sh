#!/usr/bin/env bash
#
# NMesh — installer.
#
# Puts NMesh somewhere durable, makes it start with the machine, and launches
# it. Versions sit side by side in `<prefix>/versions` and `src/boot.py` places
# and switches them (Docs/Architecture/updates.md); the packages and liboqs are
# `start.sh`'s work. This script does what only an installer can: the account,
# the directories, the service, the grants.
#
#   ./install.sh                        # install, enable at boot, start
#   ./install.sh --fleet                # …and enable the fleet app
#   ./install.sh --prefix /srv/nmesh    # choose where it lives
#   ./install.sh --no-start             # install and enable, don't start now
#   ./install.sh --no-allow-update      # keep the node out of system updates
#   ./install.sh --docker               # let the node manage this machine's docker
#   ./install.sh --no-docker            # …or not (a root install does by default)
#   ./install.sh --reset-password       # set a new console password, print it
#   ./install.sh --uninstall            # remove everything but the state
#                                       # (identity, settings)
#   ./install.sh --uninstall --purge    # …and the node's identity + state
#
# Any other argument is passed to the node, exactly like `start.sh`.
#
# Where things go, unless overridden:
#
#   as root          /opt/nmesh            state in /var/lib/nmesh
#   as a user        ~/.local/share/nmesh  state in ~/.local/state/nmesh
#
# The settings (nmesh.conf) are with the state.
#
# As root, the program belongs to root and the node cannot write it. The node
# runs as a system account of its own (`nmesh`, no login, no password), which
# owns the state alone, mode 700. Before each start root runs the one step that
# may change the version. `--run-as root` opts out of the account; `--run-as
# somebody` uses an existing one.
#
# Re-running it upgrades: the state stays, and the service is restarted. Where
# this service was installed (--prefix, --data, --run-as) is read back from its
# last install, also after an uninstall that kept the state; a flag given now
# wins. State an older install kept inside the program directory is moved out of
# it by a rename, or left where it is.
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
        local state="${XDG_STATE_HOME:-$(caller_home)/.local/state}/nmesh"
        [ "${SERVICE:-nmesh}" = nmesh ] || state="$state-$SERVICE"
        echo "$state"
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

# ── what the install directory holds ─────────────────────────────────────────
# Lists of what is NMesh's, not of what must stay: somebody's files, or the
# state, may be in there too. `OLD_ENTRIES` is the layout before versions/, and
# what was built for it. Whatever says "NMesh was here" is last in each, so an
# uninstall cut short can be run again.
CONFIG_NAME=nmesh.conf
OLD_ENTRIES=(start.sh install.sh scripts requirements.txt pyproject.toml
             README.md AGENTS.md CLAUDE.md LICENSE Docs docker src)
BUILT_ENTRIES=(.venv .venv.old _oqs _oqs.next _oqs.unproven _oqs_build .cache
               __pycache__ .nmesh-previous .nmesh-failed .nmesh-trial.json
               .nmesh-rolledback.json .nmesh-boot-guard.py)
VERSION_ENTRIES=(.room service state.json lock keys.json policy.json previous envs boot.py
                 current versions)

there() { [ -e "$1" ] || [ -L "$1" ]; }

old_layout() {
    [ ! -L "$1/current" ] && { [ -f "$1/src/node.py" ] || [ -f "$1/src/version.py" ]; }
}

# Is there a node's identity anywhere in there?
holds_identity() {
    [ -n "$(find "$1/." -name 'node.key*' -print 2>/dev/null | head -n 1)" ]
}

# Would deleting this directory only delete a node's state? (or nothing at all)
looks_like_state() {
    local found
    [ -z "$(ls -A "$1" 2>/dev/null)" ] && return 0
    for found in "$1"/node.key* "$1"/console.cred "$1/$CONFIG_NAME"; do [ -e "$found" ] && return 0; done
    return 1
}

# A directory with something in it, none of it ours: root would take it over.
somebody_elses() {
    local entry
    [ -n "$(ls -A "$1" 2>/dev/null | grep -vx 'lost+found')" ] || return 1
    for entry in versions envs boot.py src/version.py .venv _oqs data "$CONFIG_NAME" .git; do
        ! there "$1/$entry" || return 1
    done
}

# Directories that hold other people's files. Handing one to the node's account,
# or deleting it, is never what a mistyped option meant.
shared_dir() {
    local real
    real="$(cd "$1" 2>/dev/null && pwd -P)" || real="$1"
    [ "$real" = "$1" ] || ! shared_dir "$real" || return 0
    case "$1" in
        /|/bin|/boot|/dev|/etc|/home|/lib|/lib64|/mnt|/media|/opt|/proc|/root|/run|\
        /sbin|/srv|/sys|/tmp|/usr|/usr/local|/usr/bin|/usr/lib|/var|/var/lib|\
        /var/cache|/var/tmp|/var/log|/var/spool|/var/run|/Users|/Applications|/Library|/System) return 0;;
    esac
    [ "$1" = "$(caller_home)" ]
}

remove_path() {
    there "$1" || return 0
    if [ -w "$(dirname "$1")" ]; then rm -rf "$1"; else run_priv rm -rf "$1"; fi
}

remove_program() {
    local entry path entries=("${BUILT_ENTRIES[@]}" "${VERSION_ENTRIES[@]}")
    if [ -e "$INSTALL_DIR/.git" ]; then
        info "$INSTALL_DIR is a git checkout — its sources are left alone"
    else
        entries=("${BUILT_ENTRIES[@]}" "${OLD_ENTRIES[@]}" "${VERSION_ENTRIES[@]}")
    fi
    # Links to the state, left for whoever looks where it used to be.
    for path in "$INSTALL_DIR/data" "$INSTALL_DIR/$CONFIG_NAME"; do
        [ ! -L "$path" ] || [ "$path" = "$DATA" ] || remove_path "$path"
    done
    for entry in "${entries[@]}"; do
        path="$INSTALL_DIR/$entry"
        there "$path" || continue
        if [ -d "$path" ] && [ ! -L "$path" ] && holds_identity "$path"; then
            warn "Kept $path: a node's identity is in it"
            continue
        fi
        remove_path "$path"
    done
}

# What was built or logged outside the install directory.
remove_traces() {
    local cache
    cache="$(liboqs_cache_root)"
    ! is_root || remove_path "$cache/${RUN_USER:-nmesh}"    # an account's, before versions/
    for cache in "$cache"/liboqs-*; do [ ! -e "$cache" ] || remove_path "$cache"; done
    rmdir "$(liboqs_cache_root)" 2>/dev/null || true
    case "$INIT" in
        openrc) run_priv rm -f "/var/log/$SERVICE.log";;
        runit)  rm -rf "${PREFIX}/var/log/sv/$SERVICE";;
    esac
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
# `nmeshctl`, put where an operator's shell finds it: a few lines that run the one
# of the version in place, so it is never older or newer than the node.
cli_path() {
    if [ -n "${NMESH_CLI:-}" ]; then echo "$NMESH_CLI"; return; fi
    if is_termux; then echo "${PREFIX}/bin/nmeshctl"; return; fi
    if is_root; then echo "/usr/local/bin/nmeshctl"; return; fi
    echo "$(caller_home)/.local/bin/nmeshctl"
}

install_cli() {
    local tree="$1" dest
    dest="$(cli_path)"
    [ -f "$tree/scripts/nmeshctl.py" ] || return 1
    mkdir -p "$(dirname "$dest")" 2>/dev/null || return 1
    # Never written through what is there: it may be a link.
    rm -f "$dest.tmp"
    cat > "$dest.tmp" <<EOF || return 1
#!/bin/sh
# NMesh: the command line of the version that runs here. Written by install.sh.
tree=$(shell_quote "$tree")
for python in "\$tree/.env/venv/bin/python" "\$tree/.venv/bin/python" python3; do
    command -v "\$python" >/dev/null 2>&1 && exec "\$python" "\$tree/scripts/nmeshctl.py" "\$@"
done
echo "nmeshctl: no python3 on this machine" >&2
exit 1
EOF
    chmod 0755 "$dest.tmp" && mv -f "$dest.tmp" "$dest" || { rm -f "$dest.tmp"; return 1; }
    echo "$dest"
}

# ── directories ──────────────────────────────────────────────────────────────
# Create it ourselves whenever we can: a directory made through sudo is root's, and
# the node dies on its first write. Escalate only when the parent is out of reach,
# and leave whoever runs the node owning it, which also repairs an earlier run.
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
# In a root install the program is root's and the state is the node's. Whatever is
# done to the state is done as the node's account: that directory is its own to
# fill with links.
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
        detached sudo -n "--preserve-env=$(IFS=,; echo "${PASSED_ENV[*]}")" -u "$user" -- "$@"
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
    local name
    # Handed on through the environment, never as arguments: a proxy's password
    # in a command line is everybody's to read.
    ( cd / || exit 1
      # shellcheck disable=SC2046  # names, one a word
      export -nf $(compgen -A function)
      for name in $(compgen -e); do
          case " ${PASSED_ENV[*]} " in *" $name "*) ;; *) export -n "${name?}";; esac
      done
      export PATH
      run_as "$RUN_USER" env "PATH=$SYSTEM_PATH" "HOME=$DATA" "USER=$RUN_USER" "LOGNAME=$RUN_USER" "$@" )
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
    # A link of its own making, in a directory that has since become root's.
    [ -L "$1" ] && [ -n "$(find "$1" -prune -user "$RUN_USER" -print 2>/dev/null)" ] && return 0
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

# The program root runs before each start is in there: nobody else may be able to
# put another directory in its place. Names the one that lets somebody.
moved_by_others() {
    local start dir
    start="$(dirname "$1")"
    while [ ! -d "$start" ]; do start="$(dirname "$start")"; done
    for dir in "$start" "$(cd "$start" && pwd -P)"; do
        while :; do
            if [ -n "$(find "$dir/." -prune \( ! -user 0 -o \( ! -perm -1000 \
                       \( -perm -0002 -o \( -perm -0020 ! -group 0 \) \) \) \) -print)" ]; then
                echo "$dir"; return 0
            fi
            [ "$dir" != / ] || break
            dir="$(dirname "$dir")"
        done
    done
    return 1
}

# Make the install directory root's. What an older install left was the node's to
# write: its program is taken over with every link out of it dropped, and anything
# already bearing a name root is about to trust is somebody's trap.
take_program() {
    local entry path
    mkdir -p "$INSTALL_DIR" && chown -h 0:0 "$INSTALL_DIR" \
        && chmod 755 "$INSTALL_DIR" || return 1
    for entry in "${VERSION_ENTRIES[@]}"; do
        path="$INSTALL_DIR/$entry"
        [ -z "$(find "$path" -prune ! -user 0 -print 2>/dev/null)" ] || rm -rf "$path"
    done
    for entry in "${OLD_ENTRIES[@]}" "${BUILT_ENTRIES[@]}"; do
        path="$INSTALL_DIR/$entry"
        there "$path" || continue
        if [ -L "$path" ]; then rm -f "$path"; continue; fi
        find "$path" -path "$DATA" -prune -o -exec chown -h 0:0 {} + || return 1
        case "$entry" in
            .venv|.venv.old) ;;             # its links are how it finds Python
            # A link to a name beside it leads nowhere else, and is how a library
            # (liboqs.so -> liboqs.so.9) is found by the version to go back to.
            *) find "$path" -path "$DATA" -prune -o -type l -exec sh -c '
                   for link; do case "$(readlink "$link")" in
                       */*|.|..|"") rm -f "$link";;
                   esac; done' sh {} +;;
        esac
        find "$path" -path "$DATA" -prune -o ! -type l -exec chmod go-w,go+rX {} + || return 1
    done
}

# A python for what this script runs itself: the system's own, and the plain name
# first, since a service definition outlives the version number in the others.
system_python() {
    local name found where="$PATH"
    if is_root; then where="$SYSTEM_PATH"; fi
    for name in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
        found="$(PATH="$where" command -v "$name" 2>/dev/null)" || continue
        "$found" -I -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
            >/dev/null 2>&1 || continue
        echo "$found"; return 0
    done
    return 1
}

# ── the state, out of the program directory ──────────────────────────────────
# One rename, with a link left behind, and only while nothing holds the state's
# lock. Never a copy: a copy interrupted, or a node started on the one while the
# other is written, is two nodes with one identity.
move_state() {
    "$PYTHON" -I - "$1" "$2" <<'EOF'
import fcntl, os, sys, time
old, new = sys.argv[1:]
lock = os.open(os.path.join(old, ".nmesh-instance.lock"),
               os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
for left in range(20, -1, -1):
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        break
    except OSError:
        if not left:
            sys.exit("a node is running on it")
        time.sleep(0.5)
link = old + ".moved"
try:
    os.makedirs(os.path.dirname(new), mode=0o700, exist_ok=True)
    if os.path.lexists(link):
        os.unlink(link)
    os.symlink(new, link)
    try:
        os.rename(old, new)
    except OSError:
        os.unlink(link)
        raise
    os.rename(link, old)
except OSError as error:
    sys.exit(error.strerror or "error")
EOF
}

# nmesh.conf lives with the state: the console writes it, and in a root install
# the program directory is closed to the node. Before `take_program`, as whoever
# may write there.
move_config() {
    local old="$INSTALL_DIR/$CONFIG_NAME"
    [ -f "$old" ] && [ "$old" != "$CONFIG_FILE" ] && [ ! "$old" -ef "$CONFIG_FILE" ] || return 0
    # shellcheck disable=SC2016  # expanded by the inner shell
    if there "$CONFIG_FILE"; then
        warn "$old is not used: this node's settings are in $CONFIG_FILE"
    elif [ -L "$old" ]; then
        as_account sh -c 'umask 077; cat "$1" > "$2"' sh "$old" "$CONFIG_FILE"
    elif ! other_account || owned_by "$INSTALL_DIR" "$RUN_USER"; then
        as_account mv "$old" "$CONFIG_FILE"
    else
        as_account sh -c 'umask 077; cat > "$1"' sh "$CONFIG_FILE" < "$old" && rm -f "$old"
    fi
}

# ── the node's own account ───────────────────────────────────────────────────
# The state holds the identity key, the sessions and the console password's hash:
# under a person's account, every program that person runs could read them. So a
# root install gives the node an account of its own, with no login and nothing else
# on the machine. One that cannot be created is a warning, and the node runs as root.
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
    command -v gpasswd  >/dev/null 2>&1 && run_priv gpasswd -d "$name" "$group" >/dev/null 2>&1 && return 0
    command -v deluser  >/dev/null 2>&1 && run_priv deluser     "$name" "$group" >/dev/null 2>&1 && return 0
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
        data:systemd-*)   sed -n -e 's/^Environment="NMESH_DATA=\(.*\)"$/\1/p' -e 's/^Environment=NMESH_DATA=//p' "$file";;
        run_as:systemd-system)
            # A unit with no User= is a node that runs as root.
            grep '^User=' "$file" 2>/dev/null | sed 's/^User=//' | grep . || echo root;;
        prefix:openrc)    sed -n 's/^directory="\(.*\)"$/\1/p' "$file";;
        data:openrc|data:runit) sed -n 's/^export NMESH_DATA="\(.*\)"$/\1/p' "$file";;
        run_as:openrc)    sed -n -e 's/^command_user="\(.*\)"$/\1/p' -e 's/^nmesh_user="\(.*\)"$/\1/p' "$file";;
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

# The same for the update grant, which is the default: `--no-allow-update` holds
# until somebody says `--allow-update`.
settle_update() {
    if [ "$ALLOW_UPDATE_ASKED" = true ]; then
        remember allow_update "$([ "$ALLOW_UPDATE" = true ] && echo yes || echo no)" \
            || warn "Could not record the update choice in $(choices_file)"
    elif [ "$(remembered allow_update)" = no ]; then
        info "System updates stay refused, as on an earlier run (--allow-update grants them)"
        ALLOW_UPDATE=false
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

# Is that owner the account already running this script? By number: names and ids
# would never compare equal, and a user install would chown its files to itself,
# which Android refuses.
owner_is_me() {
    local spec="$1" user group=""
    [ -n "$spec" ] || return 1
    user="${spec%%:*}"
    case "$spec" in *:*) group="${spec#*:}";; esac
    [ "$(id -u "$user" 2>/dev/null)" = "$(id -u)" ] || return 1
    [ -z "$group" ] || [ "$group" = "$(id -gn 2>/dev/null)" ] || [ "$group" = "$(id -g)" ]
}

# `chown x:x` fails outright on a system that put the account in `nogroup`.
owner_spec() {
    local name="$1" group
    group="$(id -gn "$name" 2>/dev/null || true)"
    if [ -n "$group" ]; then echo "$name:$group"; else echo "$name"; fi
}

# ── service definitions ──────────────────────────────────────────────────────
# Every unit points at start.sh, not at python directly: one place knows which
# version runs and with which environment.
#
# The step that may change the version (boot.py) runs before every start. In a
# root install root runs it, and NMESH_STEP_DONE tells start.sh so; elsewhere
# start.sh runs it itself. As root it never sees the node's HOME: pip, git and
# cargo read settings from there, and that directory is the node's to write.
#
# The last argument is the python root runs the step with; empty, no step.
systemd_unit() {
    local prefix="$1" data="$2" user="$3" args="$4" target="$5" updates="${6:-false}" docker="${7:-false}" python="${8:-}"
    # A node that may run system updates needs sudo, which NoNewPrivileges refuses
    # to it for ever, and a writable /usr. So the confinement follows the grant,
    # and the two are never chosen apart: one would silently defeat the other.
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
Environment="NMESH_DATA=$data"
Environment="NMESH_CONFIG=$data/$CONFIG_NAME"
# Something starts the node again when it leaves to come back on another version.
Environment=NMESH_SERVICE_MANAGED=1
$(if [ -n "$python" ]; then cat <<STEP
Environment="HOME=$data"
Environment=NMESH_STEP_DONE=1
# As root, before the node: installs the version asked for, or puts the last one
# back. It never stops the node from starting. Two hours, because a small machine
# may take one to compile liboqs, and the step must be there to say it failed.
ExecStartPre=+-/usr/bin/env "HOME=$ROOT_HOME" $python -I -B "$prefix/boot.py" step --prefix "$prefix" --data "$data"${user:+ --user $user}
TimeoutStartSec=7200
STEP
fi)
ExecStart="$prefix/start.sh" $args
Restart=always
RestartSec=5
$confinement

[Install]
WantedBy=$target
EOF
}

# For the service managers that start a command again without its preparation:
# OpenRC's supervise-daemon does not go through start_pre, and launchd has no such
# thing. The step as root, then the node as its account. `args` is already quoted.
service_wrapper() {
    local prefix="$1" data="$2" user="$3" args="$4" python="$5"
    prefix="$(shell_quote "$prefix")"; data="$(shell_quote "$data")"
    cat <<EOF
#!/bin/sh
# NMesh: what the service runs, as root. Written by install.sh.
prefix=$prefix
data=$data
cd "\$prefix" || exit 1
HOME=$(shell_quote "$ROOT_HOME") $python -I -B "\$prefix/boot.py" step --prefix "\$prefix" --data "\$data"${user:+ --user $user} || true
export NMESH_DATA="\$data" NMESH_CONFIG="\$data/$CONFIG_NAME" HOME="\$data"
export NMESH_SERVICE_MANAGED=1 NMESH_STEP_DONE=1
EOF
    if [ -z "$user" ]; then
        echo "exec \"\$prefix/start.sh\" $args"
        return
    fi
    cat <<EOF
exec $python -I -c '
import os, pwd, sys
who = pwd.getpwnam(sys.argv[1])
os.initgroups(who.pw_name, who.pw_gid)
os.setgid(who.pw_gid)
os.setuid(who.pw_uid)
os.environ.update(USER=who.pw_name, LOGNAME=who.pw_name)
os.execv(sys.argv[2], sys.argv[2:])
' $user "\$prefix/start.sh" $args
EOF
}

openrc_service() {
    local prefix="$1" data="$2" user="$3" name="$4"
    cat <<EOF
#!/sbin/openrc-run
name="$name"
description="NMesh node"
command="$prefix/service"
nmesh_user="${user:-root}"
directory="$prefix"
# Supervised, not backgrounded: start-stop-daemon starts a process and forgets
# it, so a node that left to come back on another version simply stayed down.
supervisor=supervise-daemon
respawn_delay=5
respawn_max=0
export NMESH_DATA="$data"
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
export NMESH_DATA="$data"
export NMESH_CONFIG="$data/$CONFIG_NAME"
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
    local prefix="$1" data="$2" label="$3" args="$4" command="${5:-start.sh}"
    {
        echo '<?xml version="1.0" encoding="UTF-8"?>'
        echo '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">'
        echo '<plist version="1.0"><dict>'
        echo "  <key>Label</key><string>$label</string>"
        echo '  <key>ProgramArguments</key><array>'
        echo "    <string>$prefix/$command</string>"
        local arg
        for arg in $args; do echo "    <string>$arg</string>"; done
        echo '  </array>'
        echo '  <key>EnvironmentVariables</key><dict>'
        echo "    <key>NMESH_DATA</key><string>$data</string>"
        echo "    <key>NMESH_CONFIG</key><string>$data/$CONFIG_NAME</string>"
        echo "    <key>NMESH_SERVICE_MANAGED</key><string>1</string>"
        echo '  </dict>'
        echo "  <key>WorkingDirectory</key><string>$prefix</string>"
        echo '  <key>RunAtLoad</key><true/>'
        echo '  <key>KeepAlive</key><true/>'
        echo '</dict></plist>'
    }
}

# Where start.sh keeps a built liboqs for the next install.
liboqs_cache_root() {
    if [ -n "${NMESH_LIBOQS_CACHE:-}" ]; then echo "$NMESH_LIBOQS_CACHE"
    elif is_root; then echo /var/cache/nmesh
    else echo "${XDG_CACHE_HOME:-$(caller_home)/.cache}/nmesh"
    fi
}

# ── the service in place ─────────────────────────────────────────────────────
service() {     # start, stop or restart
    case "$INIT:$1" in
        systemd-system:*) run_priv systemctl "$1" "$SERVICE";;
        systemd-user:*)   systemctl --user "$1" "$SERVICE";;
        openrc:restart)   run_priv rc-service "$SERVICE" restart \
                              || run_priv rc-service "$SERVICE" start;;
        openrc:*)         run_priv rc-service "$SERVICE" "$1";;
        launchd:stop)     launchctl unload "$UNIT_PATH";;
        launchd:*)        launchctl unload "$UNIT_PATH" >/dev/null 2>&1 || true
                          launchctl load "$UNIT_PATH";;
        runit:stop)       sv -w 20 stop "$SERVICE";;
        runit:start)      sv up "$SERVICE";;
        runit:*)          sv restart "$SERVICE";;
        *)                return 1;;
    esac
}

# Stopped for as long as the files move; started again if this script gives up.
STOPPED=false
stop_node() {
    [ -n "$UNIT_PATH" ] && [ -e "$UNIT_PATH" ] && [ "$STOPPED" = false ] || return 0
    info "Stopping $SERVICE while its files move"
    service stop >/dev/null 2>&1 || return 0
    STOPPED=true
}

started_again() {
    local status=$?
    [ "$status" -eq 0 ] || [ "$STOPPED" != true ] || service start >/dev/null 2>&1 || true
    exit "$status"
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

# Where root's own settings are, whatever HOME sudo or su kept.
ROOT_HOME=~root
case "$ROOT_HOME" in /*) ;; *) ROOT_HOME=/;; esac

# The test-suite sources everything above and stops here.
if [ -n "${NMESH_INSTALL_LIB:-}" ]; then return 0 2>/dev/null || exit 0; fi

# ─────────────────────────────── MAIN ────────────────────────────────────────

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVICE="${NMESH_SERVICE:-nmesh}"
# INSTALL_DIR, never PREFIX: Termux exports PREFIX as its own prefix, assigning to
# it keeps it exported, and start.sh would then take a phone for a Debian machine.
INSTALL_DIR="${NMESH_PREFIX:-}"
DATA="${NMESH_DATA:-}"
RUN_USER="${NMESH_USER:-}"
DO_START=true
UNINSTALL=false
PURGE=false
RESET_PASSWORD=false
# One root command, a fixed script (see the grant below), unless refused: a node
# that cannot take a security update is worse than one that can.
ALLOW_UPDATE=true
# Whether a human said either word: a grant that could not be made is worth a
# message to them, and noise otherwise.
ALLOW_UPDATE_ASKED=false
UPDATE_GRANTED=false
# On for a root install of a machine that has it, unless refused. It is root by
# another name, so it is said where it is granted, and a refusal is remembered.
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

# These end up in files a shell, systemd or launchd reads.
case "$INSTALL_DIR$DATA" in
    *[$'\n"`$\\%<>&']*) fail "A path cannot hold a line break or any of: \" \` \$ \\ % < > &";;
esac
case "$SERVICE" in
    ""|[.-]*|*[!A-Za-z0-9_.@-]*) fail "--service '$SERVICE': letters, digits and _ . @ - only";;
esac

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
DATA_ASKED=false
[ -z "$DATA" ] || DATA_ASKED=true
[ -n "$INSTALL_DIR" ] || INSTALL_DIR="$WAS_IN"
[ -n "$INSTALL_DIR" ] || INSTALL_DIR="$(default_prefix)"
INSTALL_DIR="$(absolute "$INSTALL_DIR")"
# Removing a node somewhere else says nothing about this one's state, which is
# where the default would point.
if [ -z "$DATA" ] && [ "$UNINSTALL" = true ] && [ -n "$WAS_IN" ] && [ "$INSTALL_DIR" != "$WAS_IN" ]; then
    DATA="$INSTALL_DIR/data"
elif [ -z "$DATA" ]; then
    DATA="$(recorded data)"
    if [ -n "$DATA" ] && [ "$PREFIX_ASKED" = true ] && [ "$INSTALL_DIR" != "$WAS_IN" ]; then
        info "This service's node keeps its state in $DATA (--data chooses another)"
    fi
fi
[ -n "$DATA" ] || DATA="$(default_data)"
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
# Touches only the credential, on a node already installed. The hashing is the
# node's own code (scripts/nmesh_password.py), run as the account the files belong to.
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
    SCRIPT="$INSTALL_DIR/current/scripts/nmesh_password.py"
    [ -f "$SCRIPT" ] || SCRIPT="$INSTALL_DIR/scripts/nmesh_password.py"
    [ -f "$SCRIPT" ] || other_account || SCRIPT="$SOURCE_DIR/scripts/nmesh_password.py"
    [ -f "$SCRIPT" ] || fail "nmesh_password.py not found — update this install first"
    PYTHON="$(system_python)" || fail "No python3 available to rewrite the credential"

    NEW_PASSWORD="$(as_account "$PYTHON" "$SCRIPT" "$DATA" </dev/null)" \
        || fail "Could not write a new console password"
    ok "New console password: $NEW_PASSWORD"
    warn "Shown once — save it now."

    # The node reads its credential at startup, so this only takes effect on a
    # restart. Do it here rather than leave an operator wondering why the new
    # password does not work yet.
    service restart >/dev/null 2>&1 && ok "Node restarted" \
        || warn "Restart the node for it to take effect"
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
    if old_layout "$INSTALL_DIR" || [ -d "$INSTALL_DIR/versions" ]; then
        HAD_PROGRAM=true
        remove_program
        ok "Removed the program from $INSTALL_DIR"
    elif [ -d "$INSTALL_DIR" ]; then
        info "No NMesh program in $INSTALL_DIR"
    fi
    if there "$(cli_path)"; then
        rm -f "$(cli_path)" && ok "Removed $(cli_path)"
    fi
    remove_traces
    if remove_update_grant; then ok "Removed the update grant (sudoers rule and script)"; fi
    # A person's own account may have been in that group before NMesh.
    if is_root && [ "$RUN_USER" = "$SERVICE_ACCOUNT" ] && user_exists "$RUN_USER" \
       && remove_from_group "$RUN_USER" docker; then
        info "Took $RUN_USER out of the docker group"
    fi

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
            else
                # What is NMesh's went above; anything else there is somebody's.
                remove_path "$INSTALL_DIR/$CONFIG_NAME"
                [ "$HAD_PROGRAM" = false ] || rm -f "$INSTALL_DIR/$CONFIG_NAME".*
                rmdir "$INSTALL_DIR" 2>/dev/null || [ -e "$INSTALL_DIR/.git" ] \
                    || warn "Kept $INSTALL_DIR: something that is not NMesh's is in it"
            fi
        fi
        # What was refused for that node goes with it: a fresh install is a
        # fresh set of defaults.
        rm -f "$(choices_file)" 2>/dev/null || true
        rmdir "$(dirname "$(choices_file)")" 2>/dev/null || true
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
        if [ -f "$INSTALL_DIR/$CONFIG_NAME" ]; then
            info "Settings kept in $INSTALL_DIR/$CONFIG_NAME"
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

[ -f "$SOURCE_DIR/src/boot.py" ] || fail "src/boot.py not found — this NMesh tree is incomplete"
SOURCE_REAL="$(cd "$SOURCE_DIR" && pwd -P)"
DEST_REAL="$(cd "$INSTALL_DIR" 2>/dev/null && pwd -P || echo "$INSTALL_DIR")"
CONFIG_FILE="$DATA/$CONFIG_NAME"
# What this script writes is read by another account; what is secret says so.
umask 022

if is_root; then
    if WHO="$(moved_by_others "$INSTALL_DIR")"; then
        fail "Root runs the program in $INSTALL_DIR, and others than root can write in $WHO. Install elsewhere (--prefix /opt/nmesh), or without sudo."
    fi
    case "$INSTALL_DIR/" in "$DATA"/*) INSIDE=true;; *) INSIDE=false;; esac
    case "$DEST_REAL/" in "$(cd "$DATA" 2>/dev/null && pwd -P || echo "$DATA")"/*) INSIDE=true;; esac
    [ "$INSIDE" = false ] || fail "--data $DATA: the program is root's and the state the node's — name two directories, the program outside the state"
    ! somebody_elses "$INSTALL_DIR" || fail "--prefix $INSTALL_DIR: there are files in it that are not NMesh's — name a new directory"
fi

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

# ── what a node needs from the system ────────────────────────────────────────
# start.sh's work, before anything is touched: a machine without a Python to run
# this version on keeps the one it has. As root, from the copy this came with.
if is_root; then
    CLEAN=(env "HOME=$ROOT_HOME" "PATH=$SYSTEM_PATH")
else
    CLEAN=(env)
fi
# Compiling liboqs takes minutes and gives the same library every time: where this
# machine may already have one. start.sh takes only what it can prove.
reuse_prefixes() {
    local home="" list="" candidate
    if [ -n "${SUDO_USER:-}" ] && command -v getent >/dev/null 2>&1; then
        home="$(getent passwd "$SUDO_USER" 2>/dev/null | cut -d: -f6)" || home=""
    fi
    [ -n "$home" ] || home="$(caller_home)"
    for candidate in "$home/_oqs" "$SOURCE_REAL/_oqs" "$INSTALL_DIR/_oqs" \
                     "$INSTALL_DIR"/envs/*/oqs "$(liboqs_cache_root)"/liboqs-*; do
        [ -d "$candidate" ] || continue
        list="${list:+$list:}$candidate"
    done
    echo "$list"
}
CLEAN+=("OQS_REUSE_FROM=$(reuse_prefixes)" "NMESH_LIBOQS_CACHE=$(liboqs_cache_root)")

system_packages() {
    "${CLEAN[@]}" "NMESH_VENV=$INSTALL_DIR/envs/new/venv" \
        "OQS_INSTALL_PATH=$INSTALL_DIR/envs/new/oqs" NMESH_SYSTEM_ONLY="$1" \
        bash "$SOURCE_REAL/start.sh"
}
info "Checking what NMesh needs from this system…"
if is_root; then system_packages 1 </dev/null; else system_packages 1; fi \
    || fail "This system is missing something NMesh needs — see above, then re-run ./install.sh"
hash -r
PYTHON="$(system_python)" || fail "No python3 (3.10 or newer) in ${SYSTEM_PATH}"

boot() {        # boot.py's own commands: adopt, install-tree
    local action="$1"; shift
    [ -z "$RUN_USER" ] || ! is_root || set -- --user "$RUN_USER"
    ( cd / && "${CLEAN[@]}" "$PYTHON" -I -B "$SOURCE_REAL/src/boot.py" "$action" \
        --prefix "$INSTALL_DIR" --data "$DATA" "$@" </dev/null )
}

# ── the state ────────────────────────────────────────────────────────────────
# Before the program: while the install directory of an older version is still the
# node's, what is in it is only touched as the node's account.
trap started_again EXIT
OLD=false
KEEP_OLD=true
if old_layout "$INSTALL_DIR" && { is_root || [ ! -e "$INSTALL_DIR/.git" ]; }; then
    OLD=true
    # Nothing to go back to without its packages; and what an account could write
    # is not for a node that now runs as root.
    if [ ! -x "$INSTALL_DIR/.venv/bin/python" ] \
       || { is_root && [ -z "$RUN_USER" ] && ! owned_by "$INSTALL_DIR" 0; }; then
        KEEP_OLD=false
        [ "$SOURCE_REAL" != "$DEST_REAL" ] \
            || fail "What is installed in $INSTALL_DIR cannot be kept — run install.sh from a fresh copy of NMesh"
    fi
    stop_node
fi
if ! is_root; then ensure_dir "$INSTALL_DIR" "$OWNER" || fail "Could not create $INSTALL_DIR"; fi

if ! is_root && [ "$DATA_ASKED" = false ] && [ "$DATA" = "$INSTALL_DIR/data" ]; then
    APART="$(default_data)"
    if [ ! -d "$DATA" ] || [ "$DATA" -ef "$APART" ]; then
        DATA="$APART"
    elif [ ! -L "$DATA" ]; then
        stop_node
        if WHY="$(move_state "$DATA" "$APART" 2>&1)"; then
            ok "State moved from $DATA to $APART (a link stays behind)"
            DATA="$APART"
        else
            warn "State stays in $DATA — it could not be moved to $APART: $WHY"
        fi
    fi
    CONFIG_FILE="$DATA/$CONFIG_NAME"
fi

own_dir "$DATA" || fail "Could not create $DATA"
ok "State directory $DATA"
if holds_identity "$DATA"; then
    ok "This machine's node is here already — it keeps its identity"
else
    # A default that changed, a flag forgotten: say so before a second node
    # appears beside the one somebody is looking for.
    for candidate in "$INSTALL_DIR/data" "${WAS_IN:+$WAS_IN/data}" /var/lib/nmesh \
                     "${XDG_STATE_HOME:-$(caller_home)/.local/state}/nmesh" \
                     "${XDG_DATA_HOME:-$(caller_home)/.local/share}/nmesh/data"; do
        if [ -n "$candidate" ] && [ "$candidate" != "$DATA" ] && holds_identity "$candidate"; then
            warn "A NEW identity will be created in $DATA — another node's is in $candidate."
            warn "To keep that one:  ./install.sh --data $candidate"
            break
        fi
    done
fi
move_config || warn "Could not move $INSTALL_DIR/$CONFIG_NAME to $CONFIG_FILE"
# The node's home was its install directory; the keys Fleet deploys with are there.
if is_root && owned_by "$INSTALL_DIR" "${RUN_USER:-root}" && [ -d "$INSTALL_DIR/.ssh" ]; then
    as_account sh -c '[ -e "$2" ] || mv "$1" "$2"' sh "$INSTALL_DIR/.ssh" "$DATA/.ssh" || true
fi
remember_install || true

# ── the program ──────────────────────────────────────────────────────────────
if is_root; then
    take_program || fail "Could not take over $INSTALL_DIR"
fi
if [ "$OLD" = true ] && [ "$KEEP_OLD" = false ]; then
    info "Replacing the installed version, which cannot be gone back to"
    for entry in "${OLD_ENTRIES[@]}" "${BUILT_ENTRIES[@]}"; do rm -rf "${INSTALL_DIR:?}/$entry"; done
elif [ "$OLD" = true ]; then
    info "Keeping the installed version as the one to go back to"
    boot adopt || fail "Could not convert $INSTALL_DIR — see above"
fi
TREE="$INSTALL_DIR/current"
IN_PLACE=false
case "$SOURCE_REAL" in
    "$DEST_REAL"/versions/*) IN_PLACE=true;;
    # A checkout that was converted is updated from itself, like any other source.
    "$DEST_REAL") [ "$OLD" = false ] && [ -L "$INSTALL_DIR/current" ] || IN_PLACE=true;;
esac
if [ "$IN_PLACE" = true ]; then
    info "Already installed here — configuring the service only"
    if [ ! -L "$INSTALL_DIR/current" ]; then
        # A checkout run where it is: start.sh prepares it, no version switches.
        TREE="$INSTALL_DIR"
        NMESH_SETUP_ONLY=1 "$INSTALL_DIR/start.sh" \
            || fail "Dependency setup failed — fix the errors above and re-run ./install.sh"
    fi
else
    info "Installing in $INSTALL_DIR (this can take a few minutes)…"
    WHY="$(mktemp)"
    PLACED=true
    boot install-tree 2>"$WHY" || PLACED=false
    if [ "$PLACED" = false ] && grep -q 'packages could not be installed' "$WHY"; then
        warn "That did not work — installing the full build tooling and retrying"
        PLACED=true
        { system_packages all </dev/null && boot install-tree 2>"$WHY"; } || PLACED=false
    fi
    cat "$WHY" >&2; rm -f "$WHY"
    [ "$PLACED" = true ] || fail "The installation failed — fix the errors above and re-run ./install.sh"
fi
ok "Program in $INSTALL_DIR"
if [ "$OLD" = true ]; then
    # What the way of updating before this one left around.
    rm -rf "$INSTALL_DIR"/.nmesh-* "$INSTALL_DIR/.venv.old" "$INSTALL_DIR/_oqs_build" \
           "$INSTALL_DIR/_oqs.next" "$INSTALL_DIR/_oqs.unproven"
fi
# Somebody who runs <prefix>/start.sh by hand gets this node, not a new one.
if [ -L "$INSTALL_DIR/current" ] && [ "$INSTALL_DIR" != "$DATA" ]; then
    [ ! -L "$INSTALL_DIR/data" ] || [ "$INSTALL_DIR/data" = "$DATA" ] || rm -f "$INSTALL_DIR/data"
    there "$INSTALL_DIR/data" || ln -s "$DATA" "$INSTALL_DIR/data"
fi
# This script's own helpers: the copy it came with, unless converting moved it.
HELPERS="$SOURCE_REAL/scripts"
[ -f "$HELPERS/nmesh_config.py" ] || HELPERS="$TREE/scripts"

if CLI_AT="$(install_cli "$TREE")"; then
    ok "Command line: $CLI_AT (nmeshctl login)"
else
    CLI_AT=""
    warn "Could not install nmeshctl — run it as: python3 $TREE/scripts/nmeshctl.py"
fi

# ── configuration file ───────────────────────────────────────────────────────
# Node options belong in a file the operator (and the console) can edit, not
# baked into a service unit. What the file cannot express stays on the command
# line. The merge is the node's own code: one parser, one validator. Written by
# the node's account; what ends up in a file root runs is worked out here.
LEFTOVER=()
while IFS= read -r leftover; do
    [ -z "$leftover" ] || LEFTOVER+=("$leftover")
done < <("$PYTHON" -I -B "$HELPERS/nmesh_config.py" --unhandled ${NODE_ARGS[@]+"${NODE_ARGS[@]}"})
if as_account "$PYTHON" -I -B "$TREE/scripts/nmesh_config.py" "$CONFIG_FILE" \
        ${NODE_ARGS[@]+"${NODE_ARGS[@]}"} </dev/null >/dev/null; then
    ok "Options stored in $CONFIG_FILE"
    # Where it used to be, for whoever looks there.
    [ ! -L "$INSTALL_DIR/$CONFIG_NAME" ] || rm -f "$INSTALL_DIR/$CONFIG_NAME"
    [ -e "$INSTALL_DIR/$CONFIG_NAME" ] || ln -s "$CONFIG_FILE" "$INSTALL_DIR/$CONFIG_NAME"
else
    warn "Could not write $CONFIG_FILE — options stay on the command line"
    LEFTOVER=(${NODE_ARGS[@]+"${NODE_ARGS[@]}"})
fi

# ── the one root command the node may run ────────────────────────────────────
# Fleet's `update` runs the system package manager, with no human there. A general
# sudo rule would make any bug in the node root; this is one script, without
# arguments, running a fixed sequence, where only root writes.
settle_update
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
        # Root installs and later runs what this prints.
        SUDOERS=("$PYTHON" -I -B "$HELPERS/nmesh_sudoers.py")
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
# Membership of a group whose socket starts containers, and a container can
# bind-mount `/`: this is **root**, and said so wherever it is granted.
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

if [ -n "$RUN_USER" ]; then
    if is_root; then ok "The program is root's; the state belongs to $RUN_USER alone (mode 700)"
    else ok "Program and state belong to $RUN_USER"; fi
else
    warn "The node runs as $(id -un): every process of that user can read its identity key"
fi

# ── service ──────────────────────────────────────────────────────────────────
ARGS="${LEFTOVER[*]:-}"
for leftover in ${LEFTOVER[@]+"${LEFTOVER[@]}"}; do
    case "$leftover" in
        ""|*[!A-Za-z0-9_.,:/=@+-]*) [ "$INIT" = none ] \
            || fail "'$leftover' cannot be written in a service definition — run the node by hand with it, or leave it out";;
    esac
done
STEP_PYTHON=""
if is_root; then
    STEP_PYTHON="$PYTHON"
    if [ "$INIT" = openrc ] || [ "$INIT" = launchd ]; then
        QUOTED="$(shell_quote ${LEFTOVER[@]+"${LEFTOVER[@]}"})"
        service_wrapper "$INSTALL_DIR" "$DATA" "$RUN_USER" "$QUOTED" "$PYTHON" \
            > "$INSTALL_DIR/service" && chmod 755 "$INSTALL_DIR/service" \
            || fail "Could not write $INSTALL_DIR/service"
    fi
fi
case "$INIT" in
    systemd-system)
        info "Installing systemd unit $UNIT_PATH"
        TMP_UNIT="$(mktemp)"
        systemd_unit "$INSTALL_DIR" "$DATA" "$RUN_USER" "$ARGS" multi-user.target \
                     "$UPDATE_GRANTED" "$DOCKER_GRANTED" "$STEP_PYTHON" > "$TMP_UNIT"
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
        openrc_service "$INSTALL_DIR" "$DATA" "$RUN_USER" "$SERVICE" > "$TMP_RC"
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
        if [ -n "$STEP_PYTHON" ]; then
            launchd_plist "$INSTALL_DIR" "$DATA" "org.nmesh.$SERVICE" "" service
        else
            launchd_plist "$INSTALL_DIR" "$DATA" "org.nmesh.$SERVICE" "$ARGS"
        fi > "$UNIT_PATH"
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
            warn "Run it yourself with:  sudo -u $RUN_USER env HOME=$DATA NMESH_DATA=$DATA NMESH_CONFIG=$CONFIG_FILE $INSTALL_DIR/start.sh $ARGS"
        else
            warn "Run it yourself with:  cd $INSTALL_DIR && NMESH_DATA=$DATA NMESH_CONFIG=$CONFIG_FILE ./start.sh $ARGS"
        fi;;
esac

# ── start ────────────────────────────────────────────────────────────────────
STOPPED=false
if [ "$DO_START" != true ]; then
    info "Not starting now (--no-start)"
elif [ "$INIT" = none ]; then
    warn "Not starting: no service manager"
elif info "Starting NMesh…"; service restart; then
    ok "NMesh is running"
elif [ "$INIT" = runit ]; then
    # runsvdir is started by the Termux session's own profile, so a freshly
    # installed termux-services has no supervisor running yet.
    warn "Not started: no runit supervisor yet — close and reopen Termux, then: sv up $SERVICE"
else
    warn "The service did not start — see: $(service_hint "$INIT" "$SERVICE")"
fi

echo ""
echo "═══════════════════════════════════════════════════════════════"
echo "  Installed in : $INSTALL_DIR"
echo "  State in     : $DATA"
echo "  Settings in  : $CONFIG_FILE"
echo "  Runs as      : ${RUN_USER:-root}"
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
