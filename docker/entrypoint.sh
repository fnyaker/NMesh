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

mkdir -p "$DATA"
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
