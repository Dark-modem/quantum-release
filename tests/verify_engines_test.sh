#!/usr/bin/env bash
# Offline regression test: sign a tarball containing only fixture text.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERIFIER="$HERE/../scripts/verify-engines.sh"
REAL_OPENSSL="$(type -P openssl)"
WORK="$(mktemp -d)"
trap 'command rm -rf -- "$WORK"' EXIT
SCRATCH="$WORK/scratch"
TRACE="$WORK/key-paths"
LEGACY_PEM="$WORK/legacy.pem"
mkdir -p "$SCRATCH" "$WORK"/{empty,empty-ledger,data,ledger/naive,drift/naive,zero-rows/naive}

VERSION=154.0.8037.49-5
PACK="naive-$VERSION-pack"
ART="naive-$VERSION-linux-amd64.tar.gz"
mkdir -p "$WORK/good/$PACK" "$WORK/mixed/other-1.0-pack" "$WORK/unsigned/$PACK"
"$REAL_OPENSSL" genpkey -algorithm ed25519 -out "$WORK/signer.pem"
"$REAL_OPENSSL" pkey -in "$WORK/signer.pem" -pubout -outform DER | base64 -w0 > "$WORK/pin"
printf '\n' >> "$WORK/pin"
cp "$WORK/pin" "$WORK/good/$PACK/ENGINE-PUB-KEY.txt"
cp "$WORK/pin" "$WORK/mixed/other-1.0-pack/ENGINE-PUB-KEY.txt"
printf '%s\n' 'Offline verifier test data.' > "$WORK/data/sample.txt"
tar -czf "$WORK/good/$PACK/$ART" -C "$WORK/data" sample.txt
( cd "$WORK/good/$PACK" && sha256sum "$ART" > "$ART.sha256" )
read -r SHA _ < "$WORK/good/$PACK/$ART.sha256"
"$REAL_OPENSSL" pkeyutl -sign -rawin -inkey "$WORK/signer.pem" -in "$WORK/good/$PACK/$ART" -out "$WORK/signature"
base64 -w0 "$WORK/signature" > "$WORK/good/$PACK/$ART.sig.b64"
cp -R "$WORK/good/$PACK" "$WORK/mixed/"
cp "$WORK/good/$PACK/"{ENGINE-PUB-KEY.txt,"$ART","$ART.sha256"} "$WORK/unsigned/$PACK/"
printf 'AAAA\n' > "$WORK/incorrect-pin"

manifest() {
    printf '{"core":"naive","versions":[{"tag":"naive-v%s","assets":%s}]}\n' "$VERSION" "$1"
}
manifest "{\"linux-amd64\":{\"sha256\":\"$SHA\"}}" > "$WORK/ledger/naive/MANIFEST.json"
manifest "{\"linux-amd64\":{\"sha256\":\"$(printf '%064d' 0)\"}}" > "$WORK/drift/naive/MANIFEST.json"
manifest '{}' > "$WORK/zero-rows/naive/MANIFEST.json"

# Even on a pre-fix verifier, never let OpenSSL write/read or rm unlink the
# shared path. Redirect it into this fixture; still use real crypto and I/O.
openssl() {
    local -a args=("$@")
    local i pem='' actual
    for i in "${!args[@]}"; do
        if [[ ${args[0]} = pkeyutl && ${args[i]} = -inkey ]]; then
            pem="${args[i+1]}"
        fi
        if [[ ${args[i]} = /tmp/eng-pub.pem ]]; then
            args[i]="$LEGACY_PEM"
        fi
    done
    if [[ -n $pem ]]; then
        actual="$pem"
        [[ $pem != /tmp/eng-pub.pem ]] || actual="$LEGACY_PEM"
        printf '%s\t%s\n' "$pem" "$(stat -c '%a' -- "$actual")" >> "$TRACE"
    fi
    command openssl "${args[@]}"
}
rm() {
    local path
    for path; do
        [[ $path != /tmp/eng-pub.pem ]] || return 0
    done
    command rm "$@"
}
export TRACE LEGACY_PEM
export -f openssl rm
umask 022  # Don't accidentally make a non-private PEM look private.

fails=0
check() {
    local name="$1" want="$2" diagnostic="$3" ledger="$4" allow="$5" packs="$6"
    local output rc=0 pin="${7:-$WORK/pin}"
    output=$(TMPDIR="$SCRATCH" QUANTUM_CORES_DIR="$WORK/$ledger" QUANTUM_ALLOW_NO_CORES_LEDGER="$allow" \
        bash "$VERIFIER" "$WORK/$packs" "$pin" 2>&1) || rc=$?
    if [[ $rc != "$want" || $output != *"$diagnostic"* ]]; then
        printf 'FAIL: %s (expected exit %s and %q, got exit %s)\n' "$name" "$want" "$diagnostic" "$rc" >&2
        fails=$((fails+1))
    else
        printf 'PASS: %s (exit %s)\n' "$name" "$rc"
    fi
    if [[ -n $(find "$SCRATCH" -mindepth 1 -maxdepth 1 -print -quit) ]]; then
        printf 'FAIL: temporary PEM not removed after %s\n' "$name" >&2
        fails=$((fails+1))
    fi
}

: > "$TRACE"
check 'ledger-matched signed archive (dashed version)' 0 'ledger: 1 packs matched' ledger 0 good
check 'explicit missing-ledger downgrade' 0 'WARNING: LEDGER SKIPPED' missing 1 good
mapfile -t keys < "$TRACE"
if [[ ${#keys[@]} = 2 && ${keys[0]} = "$SCRATCH/"*$'\t600' &&
      ${keys[1]} = "$SCRATCH/"*$'\t600' && ${keys[0]} != "${keys[1]}" ]]; then
    printf '%s\n' 'PASS: separate private PEM per run, no temp files left after verification'
else
    printf '%s\n' 'FAIL: expected a different 0600 temporary PEM in each run' >&2
    fails=$((fails+1))
fi

check 'empty store' 1 'no engine artifacts verified' ledger 0 empty
check 'key-only pack alongside signed pack' 1 'NO ARTIFACTS in other-1.0-pack' missing 1 mixed
check 'empty ledger directory even with downgrade flag' 1 'LEDGER ERROR:' empty-ledger 1 good
check 'present manifest but zero ledger asset rows' 1 'LEDGER ERROR:' zero-rows 0 good
check 'missing ledger without opt-in' 1 'FATAL: quantum-cores ledger not found' missing 0 good
check 'ledger digest drift' 1 'sha256 drift' drift 0 good
check 'pin mismatch' 1 'KEY MISMATCH' ledger 0 good "$WORK/incorrect-pin"
check 'missing signature' 1 'SIG FAIL' ledger 0 unsigned
[[ $fails = 0 ]]
