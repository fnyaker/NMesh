#!/usr/bin/env bash
#
# NMesh — launcher script (fully autonomous)
#
# Detects the OS, installs system build tools, creates a venv, installs Python
# dependencies, verifies everything, then launches the node with the web console.
#
#   ./start.sh                                  # node + console (options: nmesh.conf)
#   ./start.sh --no-udp                         # disable UDP hole punching
#   ./start.sh --connector-port 8795            # also expose the data connector
#   ./start.sh --spool /mnt/usb/mesh            # add a store-and-forward link
#   ./start.sh --console-host 0.0.0.0           # reach the console from the LAN
#
# Any extra arguments are passed straight to scripts/nmesh_node.py.
#
# Environment switches:
#   NMESH_SETUP_ONLY=1   install and verify everything, then stop (no node)
#   NMESH_SYSTEM_ONLY=1  install the system packages a node needs, then stop:
#                        no virtualenv, nothing run from it (install.sh, as root)
#   NMESH_VENV=path      virtualenv location (default .venv)
#   NMESH_DATA=path      node state directory (default ./data)
#   NMESH_CONFIG=path    node options file (default nmesh.conf next to this script)
#   OQS_INSTALL_PATH     where liboqs is installed (default ~/_oqs)
#
# Everything above the "MAIN" banner is definitions only: the test-suite sources
# this file with NMESH_START_LIB=1 to exercise them without installing anything.
set -euo pipefail
cd "$(dirname "$0")"
# The tree this script belongs to, whoever sourced it from wherever: the files
# that decide which liboqs is trusted are read from here, never from the
# current directory.
NMESH_TREE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── a tree on trial ──────────────────────────────────────────────────────────
# First, before a single definition below: an update writes the new tree and
# restarts onto it, and what is broken may be this very script, or the Python or
# packages it looks for. Each start is counted against a tree on trial, and after
# its chances the previous tree is put back (src/boot_guard.py, standard library
# only, run as a file and isolated: importing the package would import the very
# code on trial). Any interpreter already here will do; an interpreter that
# cannot run the guard is not an answer, so the next one is asked. A start
# counted here is not counted again by the launcher. An installation cut half-way
# may have taken `src` with it: the copy it left outside knows how to go back.
guard_file=src/boot_guard.py
[ -f "$guard_file" ] || guard_file=.nmesh-boot-guard.py
if [ -z "${NMESH_START_LIB:-}${NMESH_SETUP_ONLY:-}${NMESH_SYSTEM_ONLY:-}" ] \
   && [ -f "$guard_file" ]; then
    for guard_python in "${NMESH_VENV:-.venv}/bin/python" python3 python \
                        python3.14 python3.13 python3.12 python3.11 python3.10; do
        command -v "$guard_python" >/dev/null 2>&1 || continue
        "$guard_python" -I -c 'import sys; sys.exit(sys.version_info < (3, 8))' \
            >/dev/null 2>&1 || continue
        guard_status=0
        "$guard_python" -I "$guard_file" begin "$PWD" || guard_status=$?
        if [ "$guard_status" -eq 3 ]; then
            echo "[warn] The new version did not stay up — the previous one is back; starting it"
            exec bash "$PWD/start.sh" "$@"
        fi
        [ "$guard_status" -eq 0 ] || continue
        export NMESH_BOOT_COUNTED=1
        break
    done
fi

# ── from the layout before ───────────────────────────────────────────────────
# An installation this file is still the start.sh of is one program replaced in
# place. Once it is not on trial, src/boot.py turns it into versions side by side
# and puts its own start.sh here (Docs/Architecture/updates.md): start by that
# one from then on. A failure changes nothing, and this start goes on as it was.
# Not for a checkout, a version of an installation, or a virtualenv elsewhere.
if [ -z "${NMESH_START_LIB:-}${NMESH_SETUP_ONLY:-}${NMESH_SYSTEM_ONLY:-}${NMESH_VENV:-}" ] \
   && [ -d .venv ] && [ -f src/boot.py ] && [ -w . ] \
   && [ ! -e .git ] && [ ! -L .env ] && [ ! -e .nmesh-trial.json ]; then
    for guard_python in .venv/bin/python python3 python; do
        "$guard_python" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' \
            >/dev/null 2>&1 || continue
        "$guard_python" -I -B src/boot.py adopt --prefix "$PWD" \
            --data "${NMESH_DATA:-$PWD/data}" || true
        break
    done
    # (the bracket: this file must not look like that one)
    if grep -q 'nmesh[-]entry' start.sh; then exec sh "$PWD/start.sh" "$@"; fi
fi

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

# ── where "home" is when there is no session ─────────────────────────────────
# A node started by a service manager inherits almost nothing: no HOME, often no
# USER. Under `set -u` a bare $HOME then aborts the script outright — which is
# exactly how a systemd-started node died on "HOME: unbound variable", restart
# after restart. Resolve a directory we can actually write to instead: the
# environment if it is usable, the account's own passwd entry otherwise, and
# failing that the install directory, which belongs to the node by construction
# (step 0 above cd'd into it).
node_home() {
    if [ -n "${HOME:-}" ] && [ -d "${HOME:-}" ] && [ -w "${HOME:-}" ]; then
        echo "$HOME"; return
    fi
    local entry=""
    if command -v getent >/dev/null 2>&1; then
        entry="$(getent passwd "$(id -u)" 2>/dev/null | cut -d: -f6)" || entry=""
    fi
    if [ -n "$entry" ] && [ -d "$entry" ] && [ -w "$entry" ]; then
        echo "$entry"; return
    fi
    pwd
}

# ── package manager abstraction ──────────────────────────────────────────────
# Distros disagree on everything that matters here: whether pip and venv ship
# with the interpreter (Debian, Alpine and Arch split them out), whether pip may
# touch the system at all (PEP 668 marks Debian ≥12, Ubuntu ≥23.04, Fedora ≥38,
# Arch, openSUSE and Homebrew as "externally managed"), and how packages are
# named. Everything distro-specific lives in this section; the rest of the
# script only asks for capabilities.

# os-release is authoritative about the distro; the binary scan is only a
# fallback, since a stray apt-get or a container with several tools installed
# would otherwise decide for us.
family_from_id() {
    case "$1" in
        ubuntu|debian|linuxmint|pop|elementary|zorin|raspbian|kali|devuan|neon|debian-*) echo apt;;
        fedora|rhel|centos|rocky|almalinux|ol|amzn|nobara|scientific) echo dnf;;
        arch|manjaro|endeavouros|garuda|arcolinux|artix|cachyos) echo pacman;;
        opensuse|opensuse-leap|opensuse-tumbleweed|sles|sled|suse) echo zypper;;
        alpine|postmarketos) echo apk;;
        void) echo xbps;;
        *) echo "";;
    esac
}

detect_os() {
    OS_ID=""; OS_LIKE=""
    local release="${OS_RELEASE_FILE:-/etc/os-release}"
    if [ -r "$release" ]; then
        # shellcheck disable=SC1091
        . "$release"
        OS_ID="${ID:-}"; OS_LIKE="${ID_LIKE:-}"
    fi
    OS_KERNEL="$(uname -s)"

    # NixOS and Gentoo build their environment declaratively — running a
    # package manager behind the user's back is wrong there.
    case "$OS_ID" in
        nixos)  PKG=nix;    return;;
        gentoo) PKG=gentoo; return;;
    esac

    # Termux (Android) has no sudo and its own prefix.
    if [ -n "${PREFIX:-}" ] && [ -x "${PREFIX}/bin/pkg" ]; then PKG=termux; return; fi

    if [ "$OS_KERNEL" = "Darwin" ]; then PKG=brew; return; fi
    if [ "$OS_KERNEL" = "FreeBSD" ]; then PKG=freebsd; return; fi

    local family=""
    family="$(family_from_id "$OS_ID")"
    if [ -z "$family" ]; then
        local like
        for like in $OS_LIKE; do
            family="$(family_from_id "$like")"
            [ -n "$family" ] && break
        done
    fi
    # RHEL 7 / CentOS 7 predate dnf.
    if [ "$family" = dnf ] && ! command -v dnf &>/dev/null && command -v yum &>/dev/null; then
        family=yum
    fi
    if [ -n "$family" ]; then PKG="$family"; return; fi

    # Unnamed or exotic distro: trust whatever tool is actually installed.
    local candidate
    for candidate in apt-get dnf zypper pacman apk xbps-install yum; do
        if command -v "$candidate" &>/dev/null; then
            case "$candidate" in
                apt-get)      PKG=apt;;
                dnf)          PKG=dnf;;
                yum)          PKG=yum;;
                zypper)       PKG=zypper;;
                pacman)       PKG=pacman;;
                apk)          PKG=apk;;
                xbps-install) PKG=xbps;;
            esac
            return
        fi
    done
    PKG=unknown
}

# sudo is absent from most containers (which run as root anyway) and from
# Termux. Resolve once: empty prefix as root, an explicit refusal otherwise.
detect_sudo() {
    SUDO=""
    SUDO_NEEDS_PASSWORD=false
    if [ "$(id -u)" -eq 0 ]; then return; fi
    if [ "$PKG" = brew ] || [ "$PKG" = termux ]; then return; fi
    if command -v sudo &>/dev/null; then
        SUDO="sudo"
        # A password prompt is fine on a terminal; without one it would hang.
        if ! sudo -n true 2>/dev/null && [ ! -t 0 ]; then
            SUDO_NEEDS_PASSWORD=true
        fi
        return
    fi
    SUDO="none"
}

# Package names, per family. Empty means "not a separate package here".
#   python   the interpreter itself
#   pipvenv  what makes `python -m venv` produce a venv *with pip*
#   build    what liboqs needs to compile
#   optional nice to have (faster/cleaner build), never fatal
#   native   only needed when pip finds no wheel and compiles from source
pkg_names() {
    local role="$1"
    case "$PKG:$role" in
        apt:python)     echo "python3";;
        apt:pipvenv)    echo "python3-venv python3-pip";;
        apt:build)      echo "cmake gcc g++ make git ca-certificates";;
        apt:optional)   echo "ninja-build python3-dev pkg-config";;
        apt:native)     echo "libssl-dev libffi-dev cargo rustc";;

        # A release whose own python3 is too old often packages a newer one
        # beside it (Ubuntu 22.04, RHEL 8 and 9). Tried one by one.
        apt:newpython|dnf:newpython|yum:newpython) echo "python3.13 python3.12 python3.11";;
        zypper:newpython) echo "python313 python312 python311";;
        freebsd:newpython) echo "python312 python311";;

        dnf:python|yum:python)     echo "python3";;
        dnf:pipvenv|yum:pipvenv)   echo "python3-pip";;
        dnf:build|yum:build)       echo "cmake gcc gcc-c++ make git ca-certificates";;
        dnf:optional|yum:optional) echo "ninja-build python3-devel";;
        dnf:native|yum:native)     echo "openssl-devel libffi-devel cargo rust";;

        pacman:python)   echo "python";;
        pacman:pipvenv)  echo "python-pip";;
        pacman:build)    echo "cmake gcc make git ca-certificates";;
        pacman:optional) echo "ninja pkgconf";;
        pacman:native)   echo "openssl libffi rust";;

        zypper:python)   echo "python3";;
        zypper:pipvenv)  echo "python3-pip";;
        zypper:build)    echo "cmake gcc gcc-c++ make git ca-certificates";;
        zypper:optional) echo "ninja python3-devel pkg-config";;
        zypper:native)   echo "libopenssl-devel libffi-devel cargo rust";;

        apk:python)   echo "python3";;
        apk:pipvenv)  echo "py3-pip";;
        apk:build)    echo "cmake gcc g++ make git ca-certificates musl-dev";;
        apk:optional) echo "ninja python3-dev linux-headers pkgconf";;
        apk:native)   echo "openssl-dev libffi-dev cargo rust";;

        xbps:python)   echo "python3";;
        xbps:pipvenv)  echo "python3-pip";;
        xbps:build)    echo "cmake gcc make git ca-certificates";;
        xbps:optional) echo "ninja python3-devel pkg-config";;
        xbps:native)   echo "openssl-devel libffi-devel cargo rust";;

        brew:python)   echo "python";;
        brew:pipvenv)  echo "";;
        brew:build)    echo "cmake git";;
        brew:optional) echo "ninja";;
        brew:native)   echo "openssl@3 rust";;

        freebsd:python)   echo "python3";;
        freebsd:pipvenv)  echo "py311-pip";;
        freebsd:build)    echo "cmake git gcc gmake";;
        freebsd:optional) echo "ninja";;
        freebsd:native)   echo "openssl libffi rust";;

        termux:python)   echo "python";;
        termux:pipvenv)  echo "python-pip";;
        termux:build)    echo "cmake clang make git";;
        termux:optional) echo "ninja binutils";;
        termux:native)   echo "openssl libffi rust pkg-config";;
        # Android has no usable cryptography on PyPI — see termux_cryptography.
        termux:pycrypto) echo "python-cryptography";;

        *) echo "";;
    esac
}

PKG_REFRESHED=false
pkg_refresh() {
    [ "$PKG_REFRESHED" = true ] && return 0
    PKG_REFRESHED=true
    case "$PKG" in
        apt)    $SUDO env DEBIAN_FRONTEND=noninteractive apt-get update -qq || warn "apt-get update failed — continuing with the cached index";;
        apk)    $SUDO apk update -q || warn "apk update failed — continuing";;
        # Arch has no partial upgrades: refreshing the index and then pulling a
        # single package out of it can drag in libraries the installed system
        # does not match. A full -Syu is the only supported way to install.
        pacman) $SUDO pacman -Syu --noconfirm --needed || warn "pacman -Syu failed — continuing";;
        xbps)   $SUDO xbps-install -Sy || warn "xbps sync failed — continuing";;
        brew)   brew update &>/dev/null || true;;
        termux) pkg update -y &>/dev/null || true;;
    esac
    return 0
}

# Install packages. Returns non-zero when the package manager refused, so the
# caller can fall back instead of dying.
pkg_install() {
    [ $# -gt 0 ] || return 0
    if [ "$SUDO" = "none" ]; then
        warn "Not root and sudo is missing — cannot install: $*"
        return 1
    fi
    if [ "${SUDO_NEEDS_PASSWORD:-false}" = true ]; then
        warn "sudo needs a password but there is no terminal to ask on."
        warn "Run once by hand:  sudo <package manager> install $*"
        return 1
    fi
    pkg_refresh
    case "$PKG" in
        apt)     $SUDO env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@";;
        dnf)     $SUDO dnf install -y "$@";;
        yum)     $SUDO yum install -y "$@";;
        pacman)  $SUDO pacman -S --noconfirm --needed "$@";;
        zypper)  $SUDO zypper --non-interactive install -y "$@";;
        apk)     $SUDO apk add --no-cache "$@";;
        xbps)    $SUDO xbps-install -y "$@";;
        brew)    brew install "$@";;
        freebsd) $SUDO pkg install -y "$@";;
        termux)  pkg install -y "$@";;
        *)       return 1;;
    esac
}

# Install a role, tolerating names this particular release does not ship
# (ninja-build vs ninja, python3-dev vs python3-devel…): try the whole set,
# then package by package so one unknown name never sinks the rest.
pkg_install_role() {
    local names; names="$(pkg_names "$1")"
    [ -n "$names" ] || return 0
    # shellcheck disable=SC2086
    if pkg_install $names; then return 0; fi
    local one rc=1
    for one in $names; do
        pkg_install "$one" >/dev/null 2>&1 && rc=0
    done
    return $rc
}

manual_hint() {
    warn "Install by hand, then re-run ./start.sh:"
    case "$PKG" in
        nix)    warn "  nix-shell -p python3 python3Packages.virtualenv cmake gcc gnumake git ninja";;
        gentoo) warn "  emerge -n dev-lang/python dev-build/cmake dev-vcs/git dev-build/ninja";;
        *)      warn "  cmake, a C/C++ compiler, make, git, and Python ≥3.11 with venv + pip";;
    esac
}

# ── python / venv / build helpers ────────────────────────────────────────────

# asyncio.timeout, which every link depends on, is Python 3.11. A node already
# installed on 3.10 keeps starting (src/compat.py carries what it lacks), but
# nothing new is built on it. A rebuild in progress says what it may settle for.
MIN_PYTHON_MINOR="${NMESH_VENV_REBUILD:-11}"

python_minor() {
    "$1" -c 'import sys;print(sys.version_info[1] if sys.version_info[0] == 3 else 0)' 2>/dev/null \
        || echo 0
}

# Newest first: a machine with several interpreters (deadsnakes, RHEL modules,
# Homebrew) should not be pinned to whatever `python3` happens to be.
# `find_python 10` accepts an older one than a new install would.
find_python() {
    PYTHON=""; PYTHON_VER=""
    local candidate minor least="${1:-$MIN_PYTHON_MINOR}"
    for candidate in python3.14 python3.13 python3.12 python3.11 python3 python3.10; do
        command -v "$candidate" &>/dev/null || continue
        minor="$(python_minor "$candidate")"
        case "$minor" in *[!0-9]*|"") continue;; esac
        [ "$minor" -ge "$least" ] || continue
        PYTHON="$candidate"; PYTHON_VER="3.$minor"
        return 0
    done
    return 1
}

install_python() {
    local name
    pkg_install_role python || true
    hash -r
    find_python && return 0
    for name in $(pkg_names newpython); do
        pkg_install "$name" >/dev/null 2>&1 || continue
        hash -r
        find_python && return 0
    done
    return 1
}

# Debian/Ubuntu ship python3 without ensurepip (`python3 -m venv` dies with
# "ensurepip is not available"), Alpine keeps pip in py3-pip, Arch in
# python-pip. A venv without pip is useless to us, so the probe checks both.
venv_capable() {
    local probe rc=0
    probe="$(mktemp -d)"
    "$PYTHON" -m venv "$probe/v" >/dev/null 2>&1 \
        && "$probe/v/bin/python" -m pip --version >/dev/null 2>&1 || rc=1
    rm -rf "$probe"
    return $rc
}

# A venv pinned to an interpreter a distro upgrade removed, or one created
# before pip was installable, is worse than no venv: everything in it fails.
venv_broken() {
    [ -x "$VENV/bin/python" ] || return 0
    "$VENV/bin/python" -c 'import sys' >/dev/null 2>&1 || return 0
    "$VENV/bin/python" -m pip --version >/dev/null 2>&1 || return 0
    return 1
}

# Which Python minor the virtualenv was made with, read from its own record:
# the system pass runs as root and must not run anything out of the venv.
venv_recorded_minor() {
    sed -n 's/^version\(_info\)\{0,1\} *= *3\.\([0-9][0-9]*\).*/\2/p' \
        "$VENV/pyvenv.cfg" 2>/dev/null | head -n 1
}

# none · broken · old (it runs, on a Python nothing new is built on) · ok
venv_state() {
    if [ ! -d "$VENV" ]; then echo none; return; fi
    if venv_broken; then echo broken; return; fi
    if [ "$(python_minor "$VENV/bin/python")" -ge "$MIN_PYTHON_MINOR" ]; then echo ok; else echo old; fi
}

# Make sure $PYTHON can create a virtualenv, and say how (VENV_TOOL). Since
# PEP 668 the system pip refuses to install anything anyway, so a working venv
# is the only path — never a fallback to installing into the system.
ensure_venv_tool() {
    VENV_TOOL="venv"
    venv_capable && return 0
    info "$PYTHON cannot create a virtualenv (no ensurepip/pip) — installing the missing packages…"
    pkg_install_role pipvenv || true
    # Debian keeps venv in a per-minor package when several interpreters are
    # installed; the python3-venv metapackage then points at the wrong one.
    if [ "$PKG" = apt ] && ! venv_capable; then
        pkg_install "python${PYTHON_VER}-venv" >/dev/null 2>&1 \
            || pkg_install "python3-full" >/dev/null 2>&1 || true
    fi
    hash -r
    venv_capable && return 0
    # Last resort: virtualenv bundles its own pip, so it works even when
    # ensurepip was stripped out of the interpreter.
    info "Still no usable venv — trying virtualenv…"
    case "$PKG" in
        apt|dnf|yum|zypper|xbps) pkg_install "python3-virtualenv" >/dev/null 2>&1 || true;;
        pacman)                  pkg_install "python-virtualenv" >/dev/null 2>&1 || true;;
        apk)                     pkg_install "py3-virtualenv" >/dev/null 2>&1 || true;;
    esac
    hash -r
    if "$PYTHON" -m virtualenv --version >/dev/null 2>&1; then
        VENV_TOOL="virtualenv"
    elif command -v virtualenv &>/dev/null; then
        VENV_TOOL="virtualenv-bin"
    else
        return 1
    fi
}

# ── replacing a virtualenv that exists ───────────────────────────────────────
# The one in place may be the only thing this node can run on, so it is moved
# aside whole and comes back unless the new one was installed *and verified* —
# by this same script, in a process of its own, because every failure in it is
# an exit. A virtualenv cannot be built elsewhere and moved in: its scripts
# carry the path they were made at.
rebuild_venv() {
    local least="$1" minor
    rm -rf "$VENV.old"
    mv "$VENV" "$VENV.old" || return 1
    echo "$$" > "$VENV.old/.nmesh-rebuild-pid" 2>/dev/null || true
    if NMESH_VENV_REBUILD="$least" NMESH_SETUP_ONLY=1 NMESH_VENV="$VENV" \
           bash "$NMESH_TREE/start.sh" </dev/null; then
        minor="$(python_minor "$VENV/bin/python")"
        if [ "$minor" -ge "$least" ]; then
            rm -rf "$VENV.old"
            return 0
        fi
    fi
    put_venv_back
    : > "$VENV/.nmesh-rebuild-failed" 2>/dev/null || true
    return 1
}

put_venv_back() {
    rm -rf "$VENV"
    mv "$VENV.old" "$VENV"
    rm -f "$VENV/.nmesh-rebuild-pid"
}

# A rebuild cut short (power, a killed service) left the old virtualenv aside.
# One still running belongs to somebody else — an installer beside a service
# that keeps restarting — and is waited for, within reason.
settle_interrupted_rebuild() {
    local pid waited=0
    [ -d "$VENV.old" ] || return 0
    pid="$(head -n 1 "$VENV.old/.nmesh-rebuild-pid" 2>/dev/null | tr -cd '0-9')" || pid=""
    while [ -n "$pid" ] && [ -d "$VENV.old" ] && kill -0 "$pid" 2>/dev/null \
          && [ "$waited" -lt "${NMESH_REBUILD_WAIT:-900}" ]; do
        [ "$waited" -gt 0 ] || info "The virtualenv is being rebuilt by process $pid — waiting for it…"
        sleep 5; waited=$((waited + 5))
    done
    [ -d "$VENV.old" ] || return 0
    warn "A virtualenv rebuild was interrupted — putting the previous one back"
    put_venv_back
}

# One failed rebuild a day: each costs minutes a node spends down.
rebuild_failed_lately() {
    [ -n "$(find "$VENV/.nmesh-rebuild-failed" -mmin -1440 2>/dev/null)" ]
}

have_build_tools() {
    local tool
    for tool in cmake make; do command -v "$tool" &>/dev/null || return 1; done
    # Either way build_liboqs.sh fetches the source: a clone, or the archive.
    command -v git &>/dev/null || command -v curl &>/dev/null || return 1
    command -v cc &>/dev/null || command -v gcc &>/dev/null || command -v clang &>/dev/null || return 1
    # liboqs needs a modern CMake; the 2.8 shipped by old enterprise distros
    # configures and then fails deep into the build.
    local cver major minor
    cver="$(cmake --version 2>/dev/null | head -1 | awk '{print $3}')"
    major="$(echo "$cver" | cut -d. -f1)"; minor="$(echo "$cver" | cut -d. -f2)"
    case "${major}${minor}" in *[!0-9]*|"") return 1;; esac
    [ "$major" -gt 3 ] && return 0
    [ "$major" -eq 3 ] && [ "$minor" -ge 18 ]
}

install_build_tools() {
    info "Installing the build tools liboqs needs (cmake, a C compiler)…"
    pkg_install_role build || warn "Some build packages could not be installed"
    pkg_install_role optional >/dev/null 2>&1 || true
    hash -r
    have_build_tools
}

# Asked for only by what is about to compile: a node whose liboqs is already
# there owes nothing to a compiler somebody removed since.
ensure_build_tools() {
    have_build_tools && return 0
    install_build_tools && return 0
    # Unknown distro, or one whose cmake is too old: pip ships official cmake
    # and ninja wheels, and the venv is ours to install into.
    if [ -n "${VIRTUAL_ENV:-}" ]; then
        info "No usable system build tooling — taking cmake and ninja from pip"
        # By digest or not at all: what compiles liboqs could change it.
        python -m pip install --quiet --only-binary :all: --require-hashes \
            -r "$NMESH_TREE/scripts/build-tools.lock" >/dev/null 2>&1 || true
        hash -r
        have_build_tools && return 0
    fi
    manual_hint
    warn "No usable cmake + C compiler — liboqs cannot be built."
    return 1
}

cpu_count() { nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 1; }

available_mem_mb() {
    if [ -r /proc/meminfo ]; then
        awk '/MemAvailable:/{print int($2/1024); exit}' /proc/meminfo
    elif command -v sysctl &>/dev/null; then
        sysctl -n hw.memsize 2>/dev/null | awk '{print int($1/1024/1024)}'
    fi
}

# ── post-quantum crypto helpers ──────────────────────────────────────────────
# liboqs-python (the wrapper) only looks for the shared library in
# $OQS_INSTALL_PATH (default ~/_oqs) and in the system linker paths. liboqs must
# therefore be installed into that prefix: any other location "works" only in
# the current shell via LD_LIBRARY_PATH and forces a full recompile on every
# run. And if the wrapper can't find the library on import, it silently clones
# and builds its own copy with unbounded parallelism (OOM on small machines) —
# so the checks below never `import oqs` unless the library is already on disk.
#
# No Linux distro ships a trustworthy prebuilt liboqs: Ubuntu/Debian never had
# one (removed from Debian unstable in April 2025) and Fedora's liboqs-devel is
# stuck on 0.10.0, too old to guarantee the ML-KEM-768 / ML-DSA-65 parameter
# sets this project requires. Source build stays the only correct path there.
# Homebrew's formula is official and current enough to trust, so macOS gets a
# fast path that skips the compile — verified against the required algorithms
# before use.

# The shared library exists where the wrapper will look. No `import oqs`
# here — checking must never trigger the wrapper's surprise auto-build.
pq_lib_on_disk() {
    # The node's own test (src/liboqs_guard.py), loaded by path: importing the
    # package would import the wrapper, which is the thing being protected.
    python - "$NMESH_TREE/src/liboqs_guard.py" >/dev/null 2>&1 <<'PYEOF'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("liboqs_guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
sys.exit(0 if guard.library_on_disk() else 1)
PYEOF
}

# Full functional check: wrapper + library + the exact algorithms we need.
pq_ready() {
    pq_lib_on_disk || return 1
    python - >/dev/null 2>&1 <<'PYEOF'
import oqs
oqs.KeyEncapsulation("ML-KEM-768")
oqs.Signature("ML-DSA-65")
PYEOF
}

# ── reusing a liboqs that is already on this machine ─────────────────────────
# Compiling liboqs takes minutes, and it is the same library whatever prefix it
# ends up in. Installing to a *new* prefix (a user install moving to /opt, a
# second node, a changed --prefix) would otherwise pay that cost again for a
# build that is already sitting on disk.
#
# The test is functional, never a version string: the wrapper actually loads the
# candidate and both required algorithms answer. A library that fails that is
# not reused, it is rebuilt.
liboqs_usable_at() (
    [ -n "$1" ] && [ -d "$1" ] || return 1
    export OQS_INSTALL_PATH="$1"
    pq_ready
)

# ── which liboqs was proven ───────────────────────────────────────────────────
# `scripts/build_liboqs.sh` writes `nmesh-liboqs.lock` beside every build: the
# release, commit and archive digest it checked the source against. A library
# in a prefix without the current one was built before sources were checked
# (BUGSVULNS 92, 93), or from another lock, and is neither reused nor kept.
# A library the system provides (a distribution's package, Homebrew) carries
# no stamp and needs none: its packager signed it.
lock_identity() {
    grep -E '^LIBOQS_(VERSION|COMMIT|TARBALL_SHA256)=' "$1" 2>/dev/null | sort
}

liboqs_in_prefix() {
    local found
    for found in "$1"/lib/liboqs.* "$1"/lib64/liboqs.*; do
        [ -e "$found" ] && return 0
    done
    return 1
}

liboqs_proven_at() {
    [ -f "$1/nmesh-liboqs.lock" ] || return 1
    [ "$(lock_identity "$1/nmesh-liboqs.lock")" = "$(lock_identity "$NMESH_TREE/scripts/liboqs.lock")" ]
}

# A copy that another account could have rewritten since it was stamped is no
# better than an unstamped one: the stamp is a file like any other. Owned by
# this account or by root, and writable by neither group nor others.
liboqs_writable_by_others() {
    [ -n "$(find "$1" -maxdepth 3 ! -type l \( -perm -0002 -o -perm -0020 \) -print 2>/dev/null | head -n 1)" ] \
        && return 0
    [ -n "$(find "$1" -maxdepth 3 ! -user "$(id -u)" ! -user 0 -print 2>/dev/null | head -n 1)" ]
}

# The program directory of an older install belonged to the node's account, and
# handing it to root since does not say who wrote the library in it. Root loads
# none of those.
liboqs_was_the_nodes() {
    [ "$(id -u)" = 0 ] || return 1
    case "$1" in
        */envs/legacy/oqs) return 0;;
        */_oqs) [ -d "${1%/_oqs}/src" ] || [ -d "${1%/_oqs}/versions" ];;
        *) return 1;;
    esac
}

liboqs_unproven_at() {
    liboqs_in_prefix "$1" && ! liboqs_proven_at "$1"
}

# One job per core OOM-kills the build on machines with many cores but little
# RAM (~1.5 GB per compile unit) — cap jobs by available RAM.
liboqs_build_jobs() {
    local jobs mem
    jobs="$(cpu_count)"
    mem="$(available_mem_mb || true)"
    if [ -n "${mem:-}" ] && [ "$mem" -gt 0 ]; then
        mem=$(( mem / 1500 ))
        [ "$mem" -ge 1 ] || mem=1
        [ "$mem" -lt "$jobs" ] && jobs="$mem"
    fi
    echo "$jobs"
}

build_liboqs_into() {
    local prefix="$1" jobs build_dir
    ensure_build_tools || return 1
    jobs="$(liboqs_build_jobs)"
    info "Building liboqs with $jobs parallel job(s) (capped by available RAM)…"
    # Beside where it goes, never under HOME: root builds for the node's account
    # too, and must not compile in a directory that account can write.
    build_dir="${LIBOQS_BUILD_DIR:-$prefix.build}"
    LIBOQS_BUILD_DIR="$build_dir" bash "$NMESH_TREE/scripts/build_liboqs.sh" "$prefix" "$jobs" || return 1
    rm -rf "$build_dir"
}

# A library built before its source was checked is rebuilt next to it and
# swapped in only once the new one answers. A node that cannot rebuild — no
# network, no compiler — keeps what it has and says so: a node with no crypto
# at all is the one outcome worse than this.
replace_unproven_liboqs() {
    local next="$OQS_PREFIX.next" old="$OQS_PREFIX.unproven"
    warn "the liboqs in $OQS_PREFIX was built before its source was checked — rebuilding it from scripts/liboqs.lock"
    rm -rf "$next"
    if build_liboqs_into "$next" && liboqs_usable_at "$next" && liboqs_proven_at "$next"; then
        rm -rf "$old"
        mv "$OQS_PREFIX" "$old" && mv "$next" "$OQS_PREFIX" && rm -rf "$old"
        ok "liboqs rebuilt from a checked source"
        cache_liboqs "$OQS_PY_VER"
        return 0
    fi
    rm -rf "$next"
    warn "could not rebuild liboqs — keeping the one built before sources were checked; this node will try again at its next start"
    return 1
}

# Where a built liboqs is kept so the *next* install does not rebuild it. Keyed
# by the wrapper version: a wrapper bump must recompile, since the two have to
# stay in lockstep around the crypto.
liboqs_cache_dir() {
    local base="${NMESH_LIBOQS_CACHE:-}"
    if [ -z "$base" ]; then
        if [ "$(id -u)" = 0 ]; then
            base=/var/cache/nmesh
        else
            base="${XDG_CACHE_HOME:-$(node_home)/.cache}/nmesh"
        fi
    fi
    echo "$base/liboqs-$1"
}

# Keep a copy of what was just built. Best effort by design: a read-only or
# full /var/cache costs the next install a rebuild, it must never fail this one.
cache_liboqs() {
    local cache part
    cache="$(liboqs_cache_dir "${1:-}")"
    [ "$cache" != "$OQS_PREFIX" ] || return 0
    mkdir -p "$cache" 2>/dev/null || return 0
    liboqs_proven_at "$OQS_PREFIX" || return 0
    for part in lib lib64 include; do
        [ -d "$OQS_PREFIX/$part" ] || continue
        rm -rf "$cache/$part" 2>/dev/null || true
        cp -a "$OQS_PREFIX/$part" "$cache/" 2>/dev/null || return 0
    done
    cp "$OQS_PREFIX/nmesh-liboqs.lock" "$cache/" 2>/dev/null || return 0
    # The library is not a secret and the next install may run as someone else.
    chmod -R a+rX "$cache" 2>/dev/null || true
    return 0
}

# Prefixes worth looking at: only directories that *are* liboqs install trees.
# A system-wide library needs no copy at all — `pq_lib_on_disk` already finds it
# through the linker path, so we never get here for one.
liboqs_candidates() {
    local item
    liboqs_cache_dir "${1:-}"
    # OQS_REUSE_FROM is a colon-separated list, the way PATH is: install.sh
    # fills it with the places a previous install may have left a build.
    if [ -n "${OQS_REUSE_FROM:-}" ]; then
        local IFS=:
        for item in $OQS_REUSE_FROM; do
            [ -n "$item" ] && [ "$item" != "$OQS_PREFIX" ] && echo "$item"
        done
    fi
    # The other environments beside this one (envs/<digest>/oqs): a new version of
    # a Python package is no reason to compile this again.
    case "$OQS_PREFIX" in
        */envs/*/oqs) for item in "${OQS_PREFIX%/*/oqs}"/*/oqs; do
                          [ "$item" != "$OQS_PREFIX" ] && [ -d "$item" ] && echo "$item"
                      done;;
    esac
    for item in "$(node_home)/_oqs" "/opt/nmesh/_oqs"; do
        [ "$item" != "$OQS_PREFIX" ] && echo "$item"
    done
    return 0
}

# Will this node have to compile liboqs? Answered from files alone, for the
# system pass: the destination and the places a build may be reused from. A
# wrong "no" is put right by the second pass (NMESH_SYSTEM_ONLY=all).
liboqs_must_be_built() {
    local item
    liboqs_proven_at "$1" && return 1
    local IFS=:
    for item in ${OQS_REUSE_FROM:-}; do
        if [ -n "$item" ] && liboqs_proven_at "$item"; then return 1; fi
    done
    return 0
}

adopt_liboqs() {
    local candidate
    while read -r candidate; do
        [ -n "$candidate" ] || continue
        liboqs_proven_at "$candidate" || continue
        liboqs_writable_by_others "$candidate" && continue
        liboqs_was_the_nodes "$candidate" && continue
        liboqs_usable_at "$candidate" || continue
        mkdir -p "$OQS_PREFIX"
        # lib on most systems, lib64 on Fedora/openSUSE — copy whichever exist,
        # headers included: the wrapper only needs the shared object, but a
        # complete prefix is what a later rebuild-check expects to find.
        local part copied=false
        for part in lib lib64 include; do
            [ -d "$candidate/$part" ] || continue
            cp -a "$candidate/$part" "$OQS_PREFIX/" 2>/dev/null && copied=true
        done
        cp "$candidate/nmesh-liboqs.lock" "$OQS_PREFIX/" 2>/dev/null || copied=false
        [ "$copied" = true ] || continue
        # Copying is not proof: re-check *at the destination* before believing
        # it — named explicitly rather than through the ambient
        # OQS_INSTALL_PATH, so this holds wherever it is called from.
        if liboqs_usable_at "$OQS_PREFIX"; then
            ADOPTED_FROM="$candidate"
            return 0
        fi
    done < <(liboqs_candidates "${1:-}")
    return 1
}

# ── the system half, on its own ──────────────────────────────────────────────
# What only root can install, for a node that runs as another account. install.sh
# runs this from the copy it was launched from; everything else is then done by
# the node's account in a tree root never executes anything from.
system_packages() {
    local had
    had="$(venv_recorded_minor)"
    if ! find_python && ! install_python; then
        [ -n "$had" ] || return 1
        warn "Python 3.$had is all this machine has — the existing virtualenv is kept as it is"
    elif [ -z "$had" ] || [ "$had" -lt "$MIN_PYTHON_MINOR" ]; then
        ensure_venv_tool || [ -n "$had" ] || return 1
    fi
    if [ "$NMESH_SYSTEM_ONLY" = all ] \
       || liboqs_must_be_built "${OQS_INSTALL_PATH:-$(node_home)/_oqs}"; then
        have_build_tools || install_build_tools || warn "Build tools still incomplete"
    fi
    if [ "$NMESH_SYSTEM_ONLY" = all ]; then pkg_install_role native || true; fi
    return 0
}

# ── is the cryptography install actually usable? ─────────────────────────────
# `import cryptography` proves nothing. The top-level package is pure Python and
# imports happily on top of a binding that cannot load — which is how a venv
# holding a _rust.abi3.so built against another interpreter passed both the
# fast-start probe and the verification, and the install then died three modules
# deeper on "ImportError: dlopen failed: cannot locate symbol PyModule_Type".
# (pip caches a wheel it built by version and ABI tag, not by the interpreter it
# was built for; abi3 wheels are reused across Python versions, so a Python
# upgrade under an existing pip cache hands you exactly that.)
#
# So ask for what src/crypto.py actually uses — the AEAD and the KDF — and run
# them, since importing the class is not the same as the extension working.
CRYPTO_CHECK='from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives import hashes
AESGCM(b"k" * 32).encrypt(b"n" * 12, b"probe", None)
HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"probe").derive(b"secret")'

crypto_ready() {
    python -c "$CRYPTO_CHECK" >/dev/null 2>&1
}

# ── cryptography on Android ──────────────────────────────────────────────────
# A Rust extension built on any other Linux carries no -lpython: there, the
# interpreter is the executable and exports its own symbols. Termux's does not —
# its symbols live in libpython3.x.so — so a PyPI wheel installs cleanly and then
# fails to load with "cannot locate symbol PyModule_Type", and building the same
# sdist locally reproduces it, because pyo3 omits that link by design. Termux
# builds and ships python-cryptography for exactly this reason. Take theirs.
#
# Their packages install into the system site-packages, which a venv hides. The
# switch for that lives in pyvenv.cfg and can be turned on after the fact — no
# need to throw away a venv that is otherwise fine.
venv_sees_system_packages() {
    local cfg="$VENV/pyvenv.cfg" tmp=""
    [ -f "$cfg" ] || return 1
    grep -qi '^include-system-site-packages *= *true' "$cfg" && return 0
    tmp="$(mktemp)" || return 1
    grep -vi '^include-system-site-packages' "$cfg" > "$tmp" 2>/dev/null || true
    echo "include-system-site-packages = true" >> "$tmp"
    cat "$tmp" > "$cfg" && rm -f "$tmp"
}

termux_cryptography() {
    info "Android: taking cryptography from Termux (PyPI's Rust wheels do not load here)…"
    pkg_install_role pycrypto || return 1
    venv_sees_system_packages || return 1
    # A broken copy inside the venv would shadow the one that works.
    python -m pip uninstall -y cryptography >/dev/null 2>&1 || true
    hash -r
    crypto_ready
}

# ── the Python packages ──────────────────────────────────────────────────────
# scripts/requirements.lock names each package at one version, with the digest of
# every file it may be. pip takes nothing else.
REQUIREMENTS_LOCK="$NMESH_TREE/scripts/requirements.lock"

pip_locked() {
    python -m pip install --require-hashes "$@" -r "$REQUIREMENTS_LOCK"
}

# Is there a prebuilt file for this machine in the lock? Decided by what the
# machine is, never by "the locked install failed": whoever can make it fail
# would be choosing what gets installed instead.
wheels_locked() {
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64|Linux-aarch64|Linux-arm64|Darwin-arm64) [ "$PKG" != termux ];;
        *) return 1;;
    esac
}

# Termux provides cryptography itself, at its own version. The wrapper, the only
# other thing a node imports, still comes from the lock.
pip_locked_wrapper() {
    local one rc=0
    one="$(mktemp)" || return 1
    awk '/^[a-z]/{on = /^liboqs-python==/} on' "$REQUIREMENTS_LOCK" > "$one"
    [ -s "$one" ] && python -m pip install --quiet --no-deps --require-hashes -r "$one" || rc=1
    rm -f "$one"
    return $rc
}

have_packages() { pq_lib_on_disk && pq_ready && crypto_ready; }

pip_unlocked() { python -m pip install -r "$NMESH_TREE/requirements.txt"; }

install_packages() {
    local locked=true
    if [ ! -f "$REQUIREMENTS_LOCK" ]; then
        # An updater older than the lock wrote this tree and may have left it out.
        warn "scripts/requirements.lock is missing from this tree — installing whatever versions pip finds, unverified"
        locked=false
        pip_unlocked && return 0
    elif [ "$PKG" = termux ] && crypto_ready; then
        pip_locked_wrapper && return 0
    else
        pip_locked --quiet --only-binary :all: && return 0
    fi
    # Offline, with everything a node runs on already here, is no reason for a
    # node to stay down.
    if have_packages; then
        warn "pip install failed — going on with the packages already installed"
        return 0
    fi
    # No prebuilt file (32-bit ARM, RISC-V…): cryptography is compiled, which
    # needs Rust and the OpenSSL/FFI headers.
    warn "pip install failed — installing what a build from source needs and retrying…"
    pkg_install_role build || true
    pkg_install_role native || true
    hash -r
    if [ "$locked" = true ]; then
        warn "Building from the locked sources; the build's own helpers are what pip finds, unverified"
        pip_locked && return 0
        wheels_locked && return 1
        warn "The locked packages do not install on this platform ($(uname -s) $(uname -m)) — taking whatever versions pip finds, unverified"
    fi
    pip_unlocked
}

# The same packages again, past the pip cache, when what is installed will not load.
reinstall_packages() {
    if [ -f "$REQUIREMENTS_LOCK" ]; then
        pip_locked --force-reinstall --no-cache-dir "$@"
    else
        python -m pip install --force-reinstall --no-cache-dir "$@" cryptography
    fi
}

# ── verifying an import ──────────────────────────────────────────────────────
# Two rules, both learned from the same one-line failure ("src import failed —
# check project structure", with the traceback thrown away and the structure
# perfectly fine).
#
# 1. Show what Python actually said. A verification that hides its own error
#    sends the operator hunting for a missing directory when the real cause is
#    an ImportError three modules deep, or a dependency that installed but
#    cannot load. The output is indented so a traceback reads as an aside.
# 2. Import the project the way the node does. scripts/nmesh_node.py puts the
#    project root on sys.path itself, so the node starts wherever it is called
#    from; this check relied on `python -c` doing that implicitly, from the
#    current directory. PYTHONSAFEPATH=1 in the environment (or `python -P`, or
#    any wrapper that isolates the interpreter) drops it — and the check then
#    fails on a machine where the node would have run perfectly. Naming the
#    directory removes the difference.
verify_import() {
    local label="$1" code="$2" out=""
    if out="$(PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}" python -c "$code" 2>&1)"; then
        [ -n "$label" ] && ok "$label"
        return 0
    fi
    [ -n "$out" ] && printf '%s\n' "$out" | sed 's/^/       /' >&2
    return 1
}

# ─────────────────────────────── MAIN ────────────────────────────────────────
# The test-suite sources everything above without running any of what follows.
if [ -n "${NMESH_START_LIB:-}" ]; then return 0; fi

detect_os
detect_sudo
case "$PKG" in
    unknown)    warn "Unknown package manager — system dependencies will not be installed automatically.";;
    nix|gentoo) info "OS: ${OS_ID} — declarative packaging, nothing will be installed automatically.";;
    *)          info "OS: ${OS_ID:-$OS_KERNEL} (${PKG})";;
esac

VENV="${NMESH_VENV:-.venv}"

if [ -n "${NMESH_SYSTEM_ONLY:-}" ]; then
    system_packages || { manual_hint; fail "This machine has no Python ≥ 3.11 that can create a virtualenv: https://www.python.org/downloads/"; }
    ok "System packages ready"
    exit 0
fi

# ── step 1: a virtualenv, on a Python ≥ 3.11 ─────────────────────────────────
# One that works is used as it is, without probing the system again.
[ -n "${NMESH_VENV_REBUILD:-}" ] || settle_interrupted_rebuild
case "$(venv_state)" in
    ok) ;;
    old)
        OLD_VER="3.$(python_minor "$VENV/bin/python")"
        # Whoever named a virtualenv of their own decides what it runs on.
        if [ -n "${NMESH_VENV:-}" ]; then
            :
        elif [ -z "${NMESH_SETUP_ONLY:-}" ] && rebuild_failed_lately; then
            info "A newer Python did not work here in the last day — not trying again yet"
        elif { find_python || { [ -n "${NMESH_SETUP_ONLY:-}" ] && install_python; }; } \
             && ensure_venv_tool; then
            info "Moving the virtualenv from Python $OLD_VER to $PYTHON_VER (the old one is kept until the new one works)…"
            rebuild_venv 11 && ok "Virtualenv rebuilt on Python $PYTHON_VER" \
                || warn "The rebuild did not succeed — still on the Python $OLD_VER virtualenv"
        fi
        if [ "$(venv_state)" = old ]; then
            warn "════════════════════════════════════════════════════════════"
            warn "This node runs on Python $OLD_VER. NMesh needs 3.11 or newer:"
            warn "it still starts, with a stand-in for what $OLD_VER lacks, and"
            warn "a later version will not. Install python3.11 or newer (and its"
            warn "venv package), then start again: the virtualenv follows by itself."
            warn "════════════════════════════════════════════════════════════"
        fi;;
    broken)
        warn "Existing virtualenv in $VENV is unusable — recreating it"
        LEAST=11
        if ! find_python && ! install_python && find_python 10; then
            LEAST=10        # a node that ran here is not refused for its Python's age
        fi
        if [ -n "$PYTHON" ] && ensure_venv_tool && rebuild_venv "$LEAST"; then
            ok "Virtualenv recreated on Python $PYTHON_VER"
        elif [ "$(python_minor "$VENV/bin/python")" -ge 10 ]; then
            # It has lost its pip, not its packages: enough to run on.
            warn "Could not recreate it — going on with it, since its Python still runs"
        else
            manual_hint
            fail "The virtualenv could not be recreated (see output above)"
        fi;;
    none)
        info "Checking Python…"
        if ! find_python; then
            info "No Python ≥ 3.$MIN_PYTHON_MINOR found — installing it…"
            # The environment of another version, on a node that runs on 3.10.
            install_python || { [ -n "${NMESH_SETUP_ONLY:-}" ] && [ -n "${NMESH_VENV:-}" ] && find_python 10; } || { manual_hint; fail "NMesh needs Python 3.11 or newer, and the newest one here is $(python3 --version 2>/dev/null || echo "none at all"). Install it: https://www.python.org/downloads/"; }
        fi
        ok "Python $PYTHON_VER ($PYTHON)"
        ensure_venv_tool || { manual_hint; fail "Cannot create a virtualenv: $PYTHON has no working venv/pip and virtualenv is unavailable."; }
        info "Creating virtualenv in $VENV…"
        case "$VENV_TOOL" in
            venv)           "$PYTHON" -m venv "$VENV";;
            virtualenv)     "$PYTHON" -m virtualenv "$VENV";;
            virtualenv-bin) virtualenv -p "$PYTHON" "$VENV";;
        esac || fail "Failed to create virtualenv"
        venv_broken && fail "Virtualenv created without a working pip — remove $VENV and re-run";;
esac
# shellcheck disable=SC1091
. "$VENV/bin/activate"
ok "Virtualenv active ($VENV)"

# ── step 2: Python dependencies ──────────────────────────────────────────────
OQS_PREFIX="${OQS_INSTALL_PATH:-$(node_home)/_oqs}"
# Exported, not just computed: the wrapper reads this variable at import time,
# and so do the probes below. Without it they fall back to their own idea of
# "home", which is not necessarily the one this script just used — the library
# would be built in one place and looked for in another.
export OQS_INSTALL_PATH="$OQS_PREFIX"

if pq_ready && ! liboqs_unproven_at "$OQS_PREFIX" && crypto_ready; then
    ok "Dependencies already installed (fast start)"
else
    info "Installing Python dependencies…"
    # Before pip touches cryptography on Android: every wheel PyPI has for it is
    # unusable here, and so is a local build of the sdist. Termux's own package
    # is the one that loads, so take it first — then pip finds the requirement
    # already satisfied and never fetches a wheel that cannot work.
    if [ "$PKG" = termux ] && ! crypto_ready; then
        termux_cryptography && ok "cryptography from Termux's own package" \
            || warn "Termux's python-cryptography did not take — falling back to pip"
    fi
    install_packages || fail "pip install failed (see output above)"

    # pip is satisfied by a *version*, so a cryptography that installs cleanly
    # and cannot load is a state it will never leave on its own: nothing is
    # missing, so nothing is reinstalled. That is the Python-upgrade case — the
    # wheel in the cache was built against the old interpreter and its abi3 tag
    # says nothing about that. Ask for it again, past the cache, and if a source
    # build is what it takes, put the headers and the Rust toolchain in first.
    if ! crypto_ready; then
        warn "cryptography is installed but its binding will not load — reinstalling it past the pip cache…"
        reinstall_packages --quiet --only-binary :all: \
            || warn "the reinstall failed — trying a source build next"
    fi
    if ! crypto_ready; then
        warn "still no usable binding — building cryptography from source…"
        pkg_install_role build || true
        pkg_install_role native || true
        hash -r
        # Android quirk: setuptools-rust derives the target triple from Python's
        # platform tag, which is not the one the Termux toolchain builds for, and
        # the compile dies before it starts. rustc knows its own host triple.
        if [ "$PKG" = termux ] && command -v rustc >/dev/null 2>&1; then
            CARGO_BUILD_TARGET="$(rustc -vV | awk '/^host: /{print $2}')"
            if [ -n "$CARGO_BUILD_TARGET" ]; then
                export CARGO_BUILD_TARGET
                info "Compiling for $CARGO_BUILD_TARGET (the Termux toolchain's own target)"
            fi
            # And link the interpreter in. pyo3 leaves -lpython out on purpose —
            # correct where the executable exports its own symbols, wrong on
            # Android, where they live in libpython3.x.so and the finished .so
            # cannot resolve PyModule_Type. This is the same reason Termux
            # builds its own package; the build here is only the last resort.
            TERMUX_PY_VER="$(python -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null)"
            if [ -n "${TERMUX_PY_VER:-}" ] && [ -n "${PREFIX:-}" ]; then
                export RUSTFLAGS="${RUSTFLAGS:-} -C link-arg=-L${PREFIX}/lib -C link-arg=-lpython${TERMUX_PY_VER}"
            fi
        fi
        reinstall_packages --no-binary cryptography || true
    fi

    if ! pq_ready && [[ "$(uname -s)" == "Darwin" ]] && command -v brew &>/dev/null; then
        info "macOS — trying prebuilt liboqs via Homebrew (skips the long compile)…"
        brew list liboqs &>/dev/null || brew install liboqs || true
    fi

    # The wrapper version keys the cache, for reusing a build and for keeping
    # one, so it is resolved before either.
    OQS_PY_VER=$(python -c "import importlib.metadata as m; print(m.version('liboqs-python'))") \
        || fail "liboqs-python is not installed"
    if liboqs_unproven_at "$OQS_PREFIX"; then
        replace_unproven_liboqs || true
    fi
    if ! pq_ready; then
        if adopt_liboqs "$OQS_PY_VER"; then
            ok "Reused the liboqs already built in $ADOPTED_FROM (no recompile)"
        fi
    fi

    if ! pq_ready; then
        # Build the liboqs release matching the installed wrapper so the two
        # stay in lockstep — a mismatched wrapper/library pair around the
        # crypto is not acceptable, even when it happens to load.
        info "Building liboqs from source, verified against scripts/liboqs.lock (one-time — a few minutes)…"
        build_liboqs_into "$OQS_PREFIX" || fail "liboqs could not be built (see output above)"
        # Keep a copy so the next install — another prefix, another node on this
        # machine — reuses it instead of spending these minutes again.
        cache_liboqs "$OQS_PY_VER"
    fi

    pq_ready || fail "post-quantum crypto still unusable after install — try: rm -rf $OQS_PREFIX $VENV && ./start.sh"
    ok "Python dependencies installed"
fi

# ── step 3: verify imports ───────────────────────────────────────────────────
info "Verifying imports…"
if pq_ready; then
    ok "liboqs-python (ML-KEM-768, ML-DSA-65)"
else
    # Say why, but only once the library is known to be on disk: importing the
    # wrapper without it is what triggers its surprise auto-build.
    if pq_lib_on_disk; then
        verify_import "" "import oqs
oqs.KeyEncapsulation('ML-KEM-768')
oqs.Signature('ML-DSA-65')" || true
    else
        echo "       no liboqs shared library under ${OQS_INSTALL_PATH:-?} or in the linker path" >&2
    fi
    fail "liboqs-python check failed — try: rm -rf $OQS_PREFIX $VENV && ./start.sh"
fi
verify_import "cryptography (AES-GCM/HKDF)" "$CRYPTO_CHECK" \
    || fail "cryptography is installed but unusable — try: rm -rf $VENV && ./start.sh"
# Only claim a structure problem when there really is one: this is the install
# tree, and a copy that arrived without src/ is a different fault — and a
# different fix — from a module in it that raises on import.
[ -f "src/__init__.py" ] \
    || fail "src/__init__.py is missing from $PWD — this tree is incomplete, re-install from a full checkout"
verify_import "src (NMesh core)" "import src" \
    || fail "src import failed — the error above says why"

# Setup-only mode: everything above is the install path, nothing below it is.
# CI and "did my machine get set up?" checks stop here instead of starting a node.
if [ -n "${NMESH_SETUP_ONLY:-}" ]; then
    ok "Setup complete (NMESH_SETUP_ONLY set — not launching the node)"
    exit 0
fi

# ── step 4: launch ───────────────────────────────────────────────────────────
DATA="${NMESH_DATA:-./data}"
mkdir -p "$DATA"

# Defaults are NOT injected here any more. This script used to prepend
# `--udp 9001 --stun` on every launch, and a command-line flag beats the
# configuration file by design — so `udp`, `no_udp` and `stun` could be set in
# nmesh.conf and were then silently ignored, the file describing a node that
# behaved differently. The defaults now live in src/config.py, in one place,
# where they can actually be changed.
EXTRA_ARGS=("$@")

# NMESH_UDP_PORT stays honoured: asking for a port through the environment is an
# explicit request, like passing the flag.
if [ -n "${NMESH_UDP_PORT:-}" ]; then
    EXTRA_ARGS=(--udp "$NMESH_UDP_PORT" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"})
fi

echo ""
echo "═══════════════════════════════════════════════════════════════"
echo "  NMesh starting — state in $DATA"
echo "═══════════════════════════════════════════════════════════════"
echo ""

# The `+` form: macOS still ships bash 3.2, where an empty array is "unbound".
exec python -u scripts/nmesh_node.py --data "$DATA" ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"}
