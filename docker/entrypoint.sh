#!/bin/sh
# Start a node from NMESH_* environment variables — as *starting values*.
#
# The node's settings live in one file, $NMESH_CONFIG (default
# $NMESH_DATA/nmesh.conf): in the volume, so they survive the container being
# recreated, which is what every image update does. The variables below are
# written into that file, and again only when a variable itself changes. So what
# is saved in the console holds across restarts, and editing the compose file
# still has its effect: whichever was decided last wins.
#
#   NMESH_LISTEN          mesh TCP listen addr     (default 0.0.0.0:9000)
#   NMESH_PUBLIC_ADDRESS  address(es) other nodes reach this one at, host or
#                           host:port, comma separated (optional; a container
#                           cannot see the machine's own address)
#   NMESH_CONSOLE_HOST    web console bind host    (default 0.0.0.0)
#   NMESH_CONSOLE_PORT    web console port         (default 8787)
#   NMESH_CONSOLE_PASSWORD  console password of the first start (optional; read
#                           straight from the env by nmesh_node.py, ignored once
#                           one is stored in $NMESH_DATA — if unset, a strong one
#                           is generated and kept in $NMESH_DATA/console.first-password)
#   NMESH_CONNECTOR_PORT  data connector port      (optional)
#   NMESH_SPOOL           spool directory          (optional, store-and-forward)
#   NMESH_DATA            state directory          (default /data)
#   NMESH_CONFIG          settings file            (default $NMESH_DATA/nmesh.conf)
#   NMESH_FLEET           1 to enable the fleet app (remote management +
#                           deployment, served at /fleet). Off unless asked for:
#                           it can open a shell. The console's Apps tab toggles
#                           it too, and that choice persists in NMESH_DATA.
#   NMESH_NO_TLS          1 to disable console TLS (not recommended)
#
# Arguments after the image name are passed to the node, and win over the file.
#
# The node runs as `nmesh`, never as root. This script may start as root, and
# usually does, for what only root can do: give that account a volume an older
# image filled as root, a copy of the SSH keys mounted for root, and the group of
# a mounted Docker socket. It then runs itself again as that account. Started as
# any other user (`user:` in compose), it goes straight on with what it is given.
#
# An image is one version: nothing here installs or switches one. Update by
# replacing the image; everything the node keeps is in the volume.
set -e

APP="${NMESH_APP:-/app}"
DATA="${NMESH_DATA:-/data}"
export NMESH_CONFIG="${NMESH_CONFIG:-$DATA/nmesh.conf}"
LISTEN="${NMESH_LISTEN:-0.0.0.0:9000}"
CONSOLE_HOST="${NMESH_CONSOLE_HOST:-0.0.0.0}"
CONSOLE_PORT="${NMESH_CONSOLE_PORT:-8787}"

truth() {
    case "$1" in ''|0|false|False|FALSE|no|off) echo false;; *) echo true;; esac
}
FLEET="$(truth "$NMESH_FLEET")"
NO_TLS="$(truth "$NMESH_NO_TLS")"

# As root, all but the last line is preparation: nothing here follows a link the
# node could have left in its volume.
become_nmesh() {
    account="${NMESH_ACCOUNT:-nmesh}"
    if [ "$(id -u "$account" 2>/dev/null)" = 0 ] || ! setpriv --reuid "$account" --clear-groups true 2>/dev/null; then
        echo "nmesh: cannot become the $account account (capabilities dropped?):" \
             "the node runs as root in this container" >&2
        return 0
    fi
    as="--reuid=$account --regid=$(id -g "$account")"
    mkdir -p "$DATA"
    find "$DATA" ! -user "$account" -exec chown -h "$account:" {} + \
        || echo "nmesh: could not give all of $DATA to $account" >&2
    # Settings an older image kept in the program directory (below).
    [ ! -f "$APP/nmesh.conf" ] || chown -h "$account" "$APP/nmesh.conf" 2>/dev/null || true

    # Keys are mounted where root's are, and a key its owner alone may read is no
    # use to another account. The copy lives and dies with the container.
    home="${NMESH_HOME:-/home/nmesh}"
    if [ -n "$(ls -A "${NMESH_ROOT_SSH:-/root/.ssh}" 2>/dev/null)" ]; then
        rm -rf "$home/.ssh"
        if (umask 077 && mkdir "$home/.ssh" \
            && cp -RL "${NMESH_ROOT_SSH:-/root/.ssh}/." "$home/.ssh/") \
           && chmod -R go= "$home/.ssh" && chown -R "$account:" "$home/.ssh"; then :
        else echo "nmesh: the SSH keys in /root/.ssh could not be given to $account" >&2
        fi
    fi

    # The socket is its group's: that group, whatever its number, goes along.
    socket="${DOCKER_HOST:-unix:///var/run/docker.sock}"
    socket="${socket#unix://}"
    if [ -S "$socket" ]; then
        groups="--groups=$(stat -L -c %g "$socket")"
    else
        groups=--clear-groups
    fi

    for place in "${NMESH_SPOOL:-$DATA}" "$(dirname "$NMESH_CONFIG")"; do
        [ ! -d "$place" ] || setpriv $as "$groups" \
            test -w "$place" || echo "nmesh: $account (uid $(id -u "$account")) cannot write" \
            "in $place: give it that directory on the host" >&2
    done
    export HOME="$home" USER="$account" LOGNAME="$account"
    exec setpriv $as "$groups" --no-new-privs \
        "$0" "$@"
}
[ "$(id -u)" != 0 ] || become_nmesh "$@"

mkdir -p "$DATA"
if [ ! -w "$DATA" ]; then
    echo "nmesh: $(id -un 2>/dev/null || id -u) cannot write in $DATA. Start the" \
         "container as root once (it hands the volume over), or chown the volume." >&2
fi
# Settings saved by an image that kept them outside the volume. The variables
# overrode them at every start, so those still go on top, once (`--seed`).
if [ ! -e "$NMESH_CONFIG" ] && [ -f "$APP/nmesh.conf" ]; then
    (umask 077 && cp "$APP/nmesh.conf" "$NMESH_CONFIG") \
        && echo "nmesh: settings moved from $APP/nmesh.conf to $NMESH_CONFIG"
fi

if ! python "$APP/scripts/nmesh_config.py" "$NMESH_CONFIG" --seed \
        "listen=$LISTEN" "console-host=$CONSOLE_HOST" "console-port=$CONSOLE_PORT" \
        "public-address=$NMESH_PUBLIC_ADDRESS" \
        "connector-port=$NMESH_CONNECTOR_PORT" "spool=$NMESH_SPOOL" \
        "fleet=$FLEET" "no-tls=$NO_TLS"; then
    # Nowhere to keep them (a read-only volume): say them on the command line.
    set -- --listen "$LISTEN" --console-host "$CONSOLE_HOST" --console-port "$CONSOLE_PORT" "$@"
    [ -n "$NMESH_PUBLIC_ADDRESS" ] && set -- --public-address "$NMESH_PUBLIC_ADDRESS" "$@"
    [ -n "$NMESH_CONNECTOR_PORT" ] && set -- --connector-port "$NMESH_CONNECTOR_PORT" "$@"
    [ -n "$NMESH_SPOOL" ] && set -- --spool "$NMESH_SPOOL" "$@"
    [ "$FLEET" = true ] && set -- --fleet "$@"
    [ "$NO_TLS" = true ] && set -- --no-tls "$@"
fi

# exec: the node itself receives the stop signal, not a shell that ignores it.
exec python -u "$APP/scripts/nmesh_node.py" --data "$DATA" "$@"
