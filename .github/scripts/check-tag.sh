#!/usr/bin/env bash
#
# Refuse a release whose tag is not the version it carries:
#
#     .github/scripts/check-tag.sh <tag>
#
# A node decides whether to update by comparing the tag with its own
# src/version.py. A tag that says otherwise is an update offered for ever, or
# never. `1.2.3` is how releases are tagged; `v1.2.3` means the same.
set -euo pipefail

[ $# -eq 1 ] || { echo "usage: check-tag.sh <tag>" >&2; exit 2; }
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
version="$(sed -n 's/^__version__ = "\([^"]*\)"$/\1/p' "${VERSION_FILE:-$root/src/version.py}")"
[ -n "$version" ] || { echo "no __version__ in src/version.py" >&2; exit 1; }
if [ "${1#v}" != "$version" ]; then
    echo "tag $1, but src/version.py says $version — tag the commit that carries it" >&2
    exit 1
fi
echo "tag $1 is version $version"
