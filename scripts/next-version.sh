#!/usr/bin/env bash
# next-version.sh <repository> — the version of the NEXT pre-release: one
# patch above the highest vX.Y.Z tag in the repository, or v1.0.0 when
# there is none. Only that exact shape counts (vX.Y.Z): alpha, beta and
# dev tags are not releases of this line. Prints the tag; creates nothing.
set -euo pipefail

REPO="${1:?usage: next-version.sh <repository>}"
git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1 || { echo "not a git repository: $REPO" >&2; exit 1; }
# The tags the remote holds: a fresh clone may not have them yet.
git -C "$REPO" fetch --tags --quiet origin 2>/dev/null || true

highest="$(git -C "$REPO" tag -l 'v[0-9]*.[0-9]*.[0-9]*' \
    | grep -E '^v[0-9]+\.[0-9]+\.[0-9]+$' | sort -V | tail -n 1 || true)"
if [ -z "$highest" ]; then
    echo "v1.0.0"
    exit 0
fi
IFS=. read -r maj min pat <<< "${highest#v}"
printf 'v%d.%d.%d\n' "$((10#$maj))" "$((10#$min))" "$((10#$pat + 1))"
