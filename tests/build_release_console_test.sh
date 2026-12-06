#!/usr/bin/env bash
# The console's version line is stamped at build time with the version being
# built. Exercises that block of the builder verbatim; fixture files only.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILDER="$HERE/../scripts/build-release.sh"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
passed=0; failed=0
ok()  { printf 'PASS: %s\n' "$1"; passed=$((passed + 1)); }
bad() { printf 'FAIL: %s\n' "$1" >&2; failed=$((failed + 1)); }
# verdict TITLE STATUS WANT — STATUS is an exit status or the result of a
# test built with `[ … ]; echo $?`; WANT 0 means it must hold.
verdict() {
    if [ "$2" -eq "$3" ]; then ok "$1"; else bad "$1 (got $2, wanted $3; output: $(tr '\n' ' ' < "$OUT_FILE" | cut -c1-200))"; fi
}

BLOCK="$WORK/block.sh"
awk '/^if \[ -s "\$OUT\/quantum" \]; then$/ { p = 1 } p { print } p && /^fi$/ { exit }' "$BUILDER" > "$BLOCK"
[ -s "$BLOCK" ] && command grep -q '^fi$' "$BLOCK" || { echo "the console stamp block was not found in the builder" >&2; exit 1; }

OUT_FILE="$WORK/log"; RC=0
run() { # — the block under $OUT and $VERSION
    : > "$OUT_FILE"
    set +e
    OUT="$WORK/out" VERSION="$VERSION" bash -c 'set -euo pipefail; source "$1"' _ "$BLOCK" >>"$OUT_FILE" 2>&1
    RC=$?
    set -e
}
verdict_line() { # expected title — the console's version line is exactly this
    if [ "$(command grep -c '^QUANTUM_VERSION=' "$WORK/out/quantum")" -eq 1 ] \
        && command grep -q -x -F -- "QUANTUM_VERSION=\"$1\"" "$WORK/out/quantum"; then ok "$2"
    else bad "$2 (got: $(command grep '^QUANTUM_VERSION=' "$WORK/out/quantum" 2>/dev/null | tr '\n' ' '))"; fi
}
VERSION="v1.2.3"
mkdir -p "$WORK/out"

CONSOLE='#!/usr/bin/env bash
# a comment naming QUANTUM_VERSION= in prose
SCRIPT_NAME="quantum"
QUANTUM_VERSION="v0.0.0-committed"
echo "console $QUANTUM_VERSION"
export X=QUANTUM_VERSION
'

printf '%s\n' "$CONSOLE" > "$WORK/out/quantum"; chmod 0755 "$WORK/out/quantum"
run
verdict "a console with a version line builds" "$RC" 0
verdict_line "v1.2.3" "…and its version line is the version being built"
verdict "…the rest of the file is untouched" \
    "$(command grep -q -x -F 'echo "console $QUANTUM_VERSION"' "$WORK/out/quantum" && command grep -q -x -F 'export X=QUANTUM_VERSION' "$WORK/out/quantum" && command grep -q -x -F '# a comment naming QUANTUM_VERSION= in prose' "$WORK/out/quantum"; echo $?)" 0
verdict "…still one version line" "$([ "$(command grep -c '^QUANTUM_VERSION=' "$WORK/out/quantum")" -eq 1 ]; echo $?)" 0
verdict "…and still executable" "$([ -x "$WORK/out/quantum" ]; echo $?)" 0
command grep -q -F 'console version: v1.2.3 (stamped at build time)' "$OUT_FILE"; verdict "…and the build says so" "$?" 0

VERSION="v0.0.0-dev.20261207.abc1234"
run
verdict_line "$VERSION" "a Dev build stamps its own tag"

printf '#!/usr/bin/env bash\nQUANTUM_VERSION="old"\r\necho hi\r\n' > "$WORK/out/quantum"
VERSION="v2.0.0"; run
verdict_line "v2.0.0" "a file with CRLF line endings gets the bare value"
verdict "…and loses no other line" "$(command grep -q -x -F $'echo hi\r' "$WORK/out/quantum"; echo $?)" 0

printf '#!/usr/bin/env bash\necho no version here\n' > "$WORK/out/quantum"
cp "$WORK/out/quantum" "$WORK/before"
run
verdict "a console without a version line builds" "$RC" 0
verdict "…unchanged" "$(cmp -s "$WORK/before" "$WORK/out/quantum"; echo $?)" 0
command grep -q 'NOTE: the console has no QUANTUM_VERSION line' "$OUT_FILE"; verdict "…and the build says it was not stamped" "$?" 0

: > "$WORK/out/quantum"
run
verdict "an empty console is left alone" "$RC" 0
verdict "…and stays empty" "$([ ! -s "$WORK/out/quantum" ]; echo $?)" 0

rm -f "$WORK/out/quantum"
run
verdict "no console at all is not an error here" "$RC" 0

printf '== build-release console version: %d passed, %d failed ==\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
