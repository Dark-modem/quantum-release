#!/usr/bin/env bash
# The engine public key a build pins: from the published public half, from
# a private engine key on the machine — or, for a build that is published,
# not at all. Exercises the builder's engine_public_key function verbatim;
# throwaway keys in a private HOME; no build, no network.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILDER="$HERE/../scripts/build-release.sh"
PUBFILE="$HERE/../keys/engine-pub.b64"
PUBLISHED_PIN=40ab0b9f1360cc99cb2b85a698072edb2fbb6bbe6e4adcae11181d6d6b40160c   # alpha.29 and alpha.30 were built with it
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
mkdir -p "$WORK/home"
passed=0; failed=0
ok()  { printf 'PASS: %s\n' "$1"; passed=$((passed + 1)); }
bad() { printf 'FAIL: %s\n' "$1" >&2; failed=$((failed + 1)); }
# verdict TITLE STATUS WANT — STATUS is an exit status or the result of a
# test built with `[ … ]; echo $?`; WANT 0 means it must hold.
verdict() {
    if [ "$2" -eq "$3" ]; then ok "$1"; else bad "$1 (got $2, wanted $3; output: $(tr '\n' ' ' < "$OUT_FILE" | cut -c1-220))"; fi
}

LIB="$WORK/lib.sh"
awk '/^engine_public_key\(\) *\{/ { p = 1 } p { print } p && /^}/ { exit }' "$BUILDER" > "$LIB"
grep -q '^}$' "$LIB" || { echo "engine_public_key() not found in scripts/build-release.sh" >&2; exit 1; }

OUT_FILE="$WORK/out"; RC=0
run() { # [VAR=value…] — the function under that environment; sets RC and OUT_FILE
    local -a envs=()
    while [[ "${1:-}" != -- && $# -gt 0 ]]; do envs+=("$1"); shift; done
    [[ "${1:-}" == -- ]] && shift
    set +e
    env -u QUANTUM_ENGINE_PUB_B64 -u QUANTUM_ENGINE_SIGNING_KEY -u QUANTUM_REQUIRE_ENGINE_KEY \
        -u QUANTUM_ENGINE_KEY_PIN HOME="$WORK/home" "${envs[@]}" \
        bash -c 'set -euo pipefail; source "$1"; engine_public_key && printf "PUB=%s\nNOTICE=%s\n" "$ENGINE_PUB_B64" "${ENGINE_DEV_NOTICE:-}"' \
        _ "$LIB" >"$OUT_FILE" 2>&1
    RC=$?
    set -e
}
# says PATTERN — the last run's output carries PATTERN
says() { if command grep -q -- "$1" "$OUT_FILE"; then ok "$2"; else bad "$2"; fi; }
pins() { # value title — the last run pinned VALUE
    if command grep -q -x -- "PUB=$1" "$OUT_FILE"; then ok "$2"; else bad "$2 (pinned another key)"; fi
}

PUB="$(tr -d '\r\n' < "$PUBFILE")"
openssl genpkey -algorithm ed25519 -out "$WORK/other-private.pem" 2>/dev/null
OTHER="$(openssl pkey -in "$WORK/other-private.pem" -pubout -outform DER | base64 -w0)"
OTHER_PIN="$(printf '%s' "$OTHER" | sha256sum | awk '{print $1}')"
[ "$OTHER_PIN" != "$PUBLISHED_PIN" ] || { echo "the throwaway key collides with the published one" >&2; exit 1; }

verdict "keys/engine-pub.b64 is the key the published bundles pin" \
    "$([ "$(printf '%s' "$PUB" | sha256sum | awk '{print $1}')" = "$PUBLISHED_PIN" ]; echo $?)" 0

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$PUBFILE" --
verdict "a published build reads the public half from keys/engine-pub.b64" "$RC" 0
pins "$PUB" "…and pins exactly that key"
says '^NOTICE=$' "…with no DEV notice"

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$PUB" --
verdict "…or from the value itself" "$RC" 0
pins "$PUB" "…pinning the same key"

printf '%s\r\n' "$PUB" > "$WORK/crlf.b64"
run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$WORK/crlf.b64" --
verdict "a file with line endings still yields the bare value" "$RC" 0
pins "$PUB" "…pinning the same key"

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_SIGNING_KEY="$WORK/none/engine.key" --
verdict "a published build with no key anywhere is refused" "$RC" 1
says 'no engine-artifact key' "…and says what is missing"
verdict "…without generating a key" "$([ ! -e "$WORK/none" ]; echo $?)" 0

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$OTHER" --
verdict "a published build with another key is refused" "$RC" 1
says 'NOT the published one' "…and says the key is not the published one"

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$OTHER" QUANTUM_ENGINE_KEY_PIN="$OTHER_PIN" --
verdict "under its own pin that key is accepted" "$RC" 0
pins "$OTHER" "…and pinned"

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64=AAAA --
verdict "a value that is not a key is refused" "$RC" 1
says 'not a base64 DER SPKI ed25519 key' "…as not a key"
run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_PUB_B64="$PUB${PUB:0:4}" --
verdict "a valid key's text with a changed byte is refused" "$RC" 1
run QUANTUM_ENGINE_PUB_B64=AAAA --
verdict "a value that is not a key is refused even when the key is not required" "$RC" 1

run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_SIGNING_KEY="$WORK/other-private.pem" --
verdict "a private key on the machine is checked like a value" "$RC" 1
says 'NOT the published one' "…this one is not the published key"
run QUANTUM_REQUIRE_ENGINE_KEY=1 QUANTUM_ENGINE_SIGNING_KEY="$WORK/other-private.pem" QUANTUM_ENGINE_KEY_PIN="$OTHER_PIN" --
verdict "…and accepted under its own pin" "$RC" 0
pins "$OTHER" "…its public half pinned"

run QUANTUM_ENGINE_SIGNING_KEY="$WORK/other-private.pem" --
verdict "a local build derives the public half from a private key" "$RC" 0
pins "$OTHER" "…that key's"
says '^NOTICE=$' "…with no DEV notice"

run QUANTUM_ENGINE_PUB_B64="$PUB" QUANTUM_ENGINE_SIGNING_KEY="$WORK/other-private.pem" --
verdict "a given public half wins over a private key on the machine" "$RC" 0
pins "$PUB" "…pinning the given one"

rm -f "$WORK/home/.quantum-release/engine-signing.key"
run --
verdict "a local build with no key keeps the old behaviour: a DEV key is made" "$RC" 0
says '^NOTICE=1$' "…and the build is told"
verdict "…the key lands in the private HOME the build runs under" "$([ -f "$WORK/home/.quantum-release/engine-signing.key" ]; echo $?)" 0
DEV="$(openssl pkey -in "$WORK/home/.quantum-release/engine-signing.key" -pubout -outform DER | base64 -w0)"
pins "$DEV" "…and that DEV key is what gets pinned"

printf '== build-release engine key: %d passed, %d failed ==\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
