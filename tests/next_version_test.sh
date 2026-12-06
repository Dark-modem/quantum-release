#!/usr/bin/env bash
# next-version.sh: the version a pre-release gets.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../scripts/next-version.sh"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
passed=0; failed=0

check() { # title expected tags…
    local title="$1" want="$2" repo="$WORK/r$((passed + failed))" got rc=0
    shift 2
    git init -q "$repo"
    git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m init
    local t
    for t in "$@"; do git -C "$repo" tag "$t"; done
    got="$(bash "$SCRIPT" "$repo" 2>&1)" || rc=$?
    if [ "$rc" -eq 0 ] && [ "$got" = "$want" ]; then
        printf 'PASS: %s\n' "$title"; passed=$((passed + 1))
    else
        printf 'FAIL: %s (want %s, got %s, rc %s)\n' "$title" "$want" "$got" "$rc" >&2; failed=$((failed + 1))
    fi
    local left
    left="$(git -C "$repo" tag | wc -l)"
    if [ "$left" -ne "$#" ]; then
        printf 'FAIL: %s created a tag\n' "$title" >&2; failed=$((failed + 1))
    fi
}

check 'no release yet → v1.0.0' v1.0.0
check 'one release → the next patch' v1.0.1 v1.0.0
check 'nine patches → ten, not one' v1.0.10 v1.0.9
check 'the highest wins, by number not by text' v1.10.1 v1.2.3 v1.10.0 v1.9.9
check 'alpha, beta and dev tags are not releases of the line' v1.0.1 \
    v1.0.0-alpha.30 v1.0.0-beta.1 v0.0.0-dev.20261206.abc1234 v1.0.0
check 'only pre-release-shaped tags → the first release' v1.0.0 v1.0.0-alpha.30 v0.0.0-dev.20261206.abc1234
check 'a leading zero does not make an octal' v2.0.1 v2.0.0 v1.09.5

rc=0
bash "$SCRIPT" "$WORK/nowhere" >/dev/null 2>&1 || rc=$?
if [ "$rc" -eq 1 ]; then printf 'PASS: not a repository → exit 1\n'; passed=$((passed + 1))
else printf 'FAIL: not a repository → exit %s\n' "$rc" >&2; failed=$((failed + 1)); fi

printf '== next-version: %d passed, %d failed ==\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
