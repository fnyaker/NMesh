#!/bin/sh
# nmesh-entry: the stable <prefix>/start.sh. Settles which version runs
# (boot.py), then starts it. Options go to scripts/nmesh_node.py.
#   NMESH_STEP_ONLY=1       settle and stop: what a service runs as root
#   NMESH_STEP_DONE=1       the service has just taken the step: once is one start
#   NMESH_SERVICE_MANAGED=1 something else starts the node again when it dies
prefix=$(cd "$(dirname "$0")" && pwd) && cd "$prefix" || exit 1
DATA=${NMESH_DATA:-$prefix/data}

step() {
    # Any Python will do; the version's own last, for a machine with no other,
    # and never one the node could write to.
    own="$prefix/current/.env/venv/bin/python"
    case $(readlink "$prefix/current") in *-legacy) own="" ;; esac
    for py in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python "$own"; do
        "$py" -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null || continue
        "$py" -I -B "$prefix/boot.py" step --prefix "$prefix" --data "$DATA" ${NMESH_USER:+--user "$NMESH_USER"}
        return
    done
}

launch() {
    # The real directory: `current` may name another one while this node runs.
    tree=$(cd "$prefix/current" 2>/dev/null && pwd -P) || {
        echo "[nmesh] no version is installed in $prefix: run install.sh" >&2; exit 1; }
    export NMESH_CONFIG="${NMESH_CONFIG:-$prefix/nmesh.conf}" OQS_INSTALL_PATH="$tree/.env/oqs"
    mkdir -p "$DATA"
    set -- "$tree/.env/venv/bin/python" -u "$tree/scripts/nmesh_node.py" --data "$DATA" "$@"
    [ -n "$watch" ] || exec "$@"
    # A background job of `sh` has no input and ignores Ctrl-C: give it the
    # first, and turn the second into the stop it understands.
    NMESH_WATCHED=1 "$@" <&3 3<&- &
    child=$!
    [ -z "$stopping" ] || kill -TERM "$child"
    wait "$child"; status=$?
    while kill -0 "$child" 2>/dev/null; do wait "$child"; status=$?; done
}

if [ -n "${NMESH_STEP_ONLY:-}" ]; then step; exit 0; fi
[ -z "${NMESH_UDP_PORT:-}" ] || set -- --udp "$NMESH_UDP_PORT" "$@"
watch="" stopping="" child="" status=0
state=0
[ -n "${NMESH_STEP_DONE:-}" ] && [ -n "${NMESH_SERVICE_MANAGED:-}" ] || { step; state=$?; }
if [ "$state" -ne 10 ] || [ -n "${NMESH_SERVICE_MANAGED:-}" ]; then launch "$@"; fi

# On trial with nothing to start it again: stay, and do it.
watch=1
exec 3<&0
trap 'stopping=1; [ -z "$child" ] || kill -TERM "$child" 2>/dev/null' TERM INT HUP
while [ -z "$stopping" ]; do
    launch "$@"
    # 0 stopped, 75 already running, 85 start me again.
    [ -z "$stopping" ] && [ "$status" -ne 0 ] && [ "$status" -ne 75 ] || exit "$status"
    child=""
    step; state=$?
    [ "$state" -ne 0 ] || [ "$status" -eq 85 ] || exit "$status"
    [ "$status" -eq 85 ] || sleep 1
done
exit "$status"
