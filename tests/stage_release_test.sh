#!/usr/bin/env bash
# stage-release.sh: the twelve release files, taken from a bundle's own
# bytes, signed with the published release key and verified. Synthetic
# bundles and throwaway keys; no build, no network.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/../scripts/stage-release.sh"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
passed=0; failed=0
ok()  { printf 'PASS: %s\n' "$1"; passed=$((passed + 1)); }
bad() { printf 'FAIL: %s\n' "$1" >&2; failed=$((failed + 1)); }
# verdict TITLE STATUS WANT — STATUS is an exit status or the result of a
# test built with `[ … ]; echo $?`; WANT 0 means it must hold.
verdict() {
    if [ "$2" -eq "$3" ]; then ok "$1"
    else bad "$1 (got $2, wanted $3; last output: $(tr '\n' ' ' < "$LOG" 2>/dev/null | cut -c1-260))"; fi
}
# refused TITLE PATTERN RC — the run must have failed (RC, non-zero) saying PATTERN
refused() {
    local title="$1" pattern="$2" rc="$3"
    if [ "$rc" -ne 0 ] && command grep -q -- "$pattern" "$LOG"; then ok "$title"
    else bad "$title (exit $rc; output: $(tr '\n' ' ' < "$LOG" | cut -c1-200))"; fi
}

openssl genpkey -algorithm ed25519 -out "$WORK/release.pem" 2>/dev/null
openssl pkey -in "$WORK/release.pem" -pubout -out "$WORK/release-public.pem"
openssl genpkey -algorithm ed25519 -out "$WORK/other.pem" 2>/dev/null
openssl pkey -in "$WORK/other.pem" -pubout -out "$WORK/other-public.pem"
PIN="$(openssl pkey -pubin -in "$WORK/release-public.pem" -outform DER | sha256sum | awk '{print $1}')"
OTHER_PIN="$(openssl pkey -pubin -in "$WORK/other-public.pem" -outform DER | sha256sum | awk '{print $1}')"
# The throwaway keys stand in for the published one; single cases change the pin.
export QUANTUM_RELEASE_KEY_PIN="$PIN"
BUNDLE_KEY="$WORK/release.pem"     # the key the synthetic bundle is signed with
LOG="$WORK/log"

sign() { openssl pkeyutl -sign -rawin -inkey "$1" -in "$2" -out "$2.sig"; }

pack() { # dir top — zip the directory dir/top into dir/top.zip with top as its single root
    python3 -I - "$1" "$2" <<'PY'
import os, sys, zipfile
root, top = sys.argv[1:3]
dst = os.path.join(root, top + ".zip")
base_dir = os.path.join(root, top)
with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
    for base, _, files in os.walk(base_dir):
        for f in sorted(files):
            full = os.path.join(base, f)
            z.write(full, os.path.join(top, os.path.relpath(full, base_dir)))
PY
}

make_bundle() { # out-dir version [omit-member] — a bundle in the layout build-release.sh writes; prints the zip path
    local d="$1" v="$2" omit="${3:-}" p="$1/quantum-bundle-$2" b
    mkdir -p "$p/bin"
    printf '#!/bin/bash\necho panel %s\n' "$v" > "$p/bin/quantum-panel-linux-amd64"
    printf 'arm64 %s\n' "$v" > "$p/bin/quantum-panel-linux-arm64"
    printf '#!/bin/bash\nSCRIPT_VERSION="v9.9.9"\n' > "$p/install-panel.sh"
    printf '#!/bin/bash\nQUANTUM_VERSION="%s"\n' "$v" > "$p/quantum"
    cp "${BUNDLE_KEY%.pem}-public.pem" "$p/signing-public.pem"
    ( cd "$p/bin" && sha256sum quantum-panel-linux-amd64 quantum-panel-linux-arm64 ../install-panel.sh ../quantum | sort -k2 > checksums.txt )
    sign "$BUNDLE_KEY" "$p/bin/checksums.txt"
    for b in quantum-panel-linux-amd64 quantum-panel-linux-arm64; do sign "$BUNDLE_KEY" "$p/bin/$b"; done
    [ -z "$omit" ] || rm -f "$p/$omit"
    pack "$d" "quantum-bundle-$v"
    printf '%s' "$d/quantum-bundle-$v.zip"
}

ZIP="$(make_bundle "$WORK/src" v1.2.3)"
STAGE="$WORK/stage"
rc=0; bash "$SCRIPT" "$ZIP" "$WORK/release.pem" "$STAGE" >"$LOG" 2>&1 || rc=$?
verdict "a built bundle stages" "$rc" 0
verdict "…into exactly twelve files" "$([ "$(ls -A "$STAGE" | wc -l)" -eq 12 ]; echo $?)" 0
verdict "…with the published key, not stamped unpublishable" \
    "$(command grep -q 'the key is the published release key' "$LOG" && ! command grep -q UNPUBLISHABLE "$LOG"; echo $?)" 0
verdict "…with no leftover of the check itself" "$([ -z "$(ls -A "$STAGE" | command grep -v -x -f <(printf '%s\n' \
    quantum-bundle-v1.2.3.zip checksums.txt checksums.txt.sig install-panel.sh quantum \
    quantum-panel-linux-amd64 quantum-panel-linux-amd64.sig quantum-panel-linux-arm64 \
    quantum-panel-linux-arm64.sig signing-public.pem SHA256SUMS SHA256SUMS.sig))" ]; echo $?)" 0
rc=0; bash "$SCRIPT" --check "$STAGE" >"$LOG" 2>&1 || rc=$?
verdict "the stage passes --check" "$rc" 0

# A copy of the stage stands for the twelve files downloaded back from a release.
cp -a "$STAGE" "$WORK/download"
rc=0; bash "$SCRIPT" --check "$WORK/download" >/dev/null 2>&1 || rc=$?
verdict "a downloaded set passes --check" "$rc" 0
cp "$ZIP" "$WORK/download/quantum-bundle-v1.2.3.zip"; printf 'appended' >> "$WORK/download/quantum-bundle-v1.2.3.zip"
rc=0; bash "$SCRIPT" --check "$WORK/download" >"$LOG" 2>&1 || rc=$?
refused "a zip that still reads but is not the signed bytes is refused by the checksum list" 'does not match the files' "$rc"
cp "$ZIP" "$WORK/download/quantum-bundle-v1.2.3.zip"; head -c 300 "$ZIP" > "$WORK/download/quantum-bundle-v1.2.3.zip"
rc=0; bash "$SCRIPT" --check "$WORK/download" >"$LOG" 2>&1 || rc=$?
refused "a truncated download is refused" 'STAGE FAIL' "$rc"

tamper() { rm -rf "$WORK/t"; cp -a "$STAGE" "$WORK/t"; }   # a copy of the stage for the case to alter

tamper; printf '\n# changed\n' >> "$WORK/t/install-panel.sh"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a changed asset is refused as not the bundle's bytes" 'install-panel.sh differs from its member' "$rc"

tamper; sed -i '1s/^[0-9a-f]/0/' "$WORK/t/SHA256SUMS"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "an edited SHA256SUMS is refused by the checksum list" 'does not match the files' "$rc"

tamper; rm "$WORK/t/SHA256SUMS.sig"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a missing signature file is refused" 'expected twelve files, found 11' "$rc"

tamper; printf 'x\n' > "$WORK/t/notes.txt"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a thirteenth file is refused" 'expected twelve files, found 13' "$rc"

tamper; rm "$WORK/t/quantum-panel-linux-arm64.sig"; cp "$WORK/t/quantum-panel-linux-amd64.sig" "$WORK/t/quantum-panel-linux-arm64.sig"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a signature copied from another binary is refused as not the bundle's bytes" 'quantum-panel-linux-arm64.sig differs from its member' "$rc"

tamper; printf '%s\n' 'not a checksum list' > "$WORK/t/SHA256SUMS"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a checksum list without the ten lines is refused" 'must list ten files' "$rc"

tamper; printf 'extra\n' >> "$WORK/t/SHA256SUMS"
rc=0; bash "$SCRIPT" --check "$WORK/t" >"$LOG" 2>&1 || rc=$?
refused "a checksum list that is longer than the stage is refused" 'must list ten files' "$rc"

# A complete, consistent set made with ANOTHER key: every structural check
# passes and only the key check stops it.
BUNDLE_KEY="$WORK/other.pem"
OTHER_ZIP="$(make_bundle "$WORK/src-other" v1.2.6)"
BUNDLE_KEY="$WORK/release.pem"
rc=0; bash "$SCRIPT" "$OTHER_ZIP" "$WORK/other.pem" "$WORK/other-stage" >"$LOG" 2>&1 || rc=$?
refused "a complete set made with another key is refused" 'is not the published release key' "$rc"
verdict "…after the bundle's bytes and the checksum list had passed" \
    "$(command grep -q 'STAGE OK: SHA256SUMS matches all ten files it lists' "$LOG"; echo $?)" 0
verdict "…and its half-made stage is removed" "$([ -e "$WORK/other-stage" ]; echo $?)" 1

rc=0; QUANTUM_RELEASE_KEY_PIN="$OTHER_PIN" bash "$SCRIPT" --check "$STAGE" >"$LOG" 2>&1 || rc=$?
refused "the published set does not pass under another key's pin" 'is not the published release key' "$rc"

rc=0; QUANTUM_RELEASE_KEY_PIN=skip bash "$SCRIPT" "$OTHER_ZIP" "$WORK/other.pem" "$WORK/rehearsal" >"$LOG" 2>&1 || rc=$?
verdict "skip lets a rehearsal with a throwaway key stage" "$rc" 0
verdict "…and stamps it unpublishable" "$(command grep -q 'STAGE WARN: UNPUBLISHABLE' "$LOG"; echo $?)" 0

rc=0; bash "$SCRIPT" "$ZIP" "$WORK/other.pem" "$WORK/wrong-key" >"$LOG" 2>&1 || rc=$?
refused "signing the list with a key other than the bundle's is refused" 'does not verify against signing-public.pem' "$rc"
verdict "…and leaves no half-made stage" "$([ -e "$WORK/wrong-key" ]; echo $?)" 1

mkdir "$WORK/taken"; printf 'keep\n' > "$WORK/taken/marker"
rc=0; bash "$SCRIPT" "$ZIP" "$WORK/release.pem" "$WORK/taken" >/dev/null 2>&1 || rc=$?
verdict "an existing stage directory is refused" "$rc" 1
verdict "…and nothing in it is touched" "$([ "$(ls -A "$WORK/taken")" = marker ] && [ "$(cat "$WORK/taken/marker")" = keep ]; echo $?)" 0

cp "$ZIP" "$WORK/quantum-bundle-x.zip"
rc=0; bash "$SCRIPT" "$WORK/quantum-bundle-x.zip" "$WORK/release.pem" "$WORK/x" >"$LOG" 2>&1 || rc=$?
refused "a bundle without a release version in its name is refused" 'is named quantum-bundle-vX.Y.Z.zip' "$rc"

rc=0; bash "$SCRIPT" "$WORK/missing.zip" "$WORK/release.pem" "$WORK/x" >"$LOG" 2>&1 || rc=$?
refused "a missing bundle is refused" 'bundle not found' "$rc"
rc=0; bash "$SCRIPT" "$ZIP" "$WORK/missing.pem" "$WORK/x" >"$LOG" 2>&1 || rc=$?
refused "a missing signing key is refused" 'signing key not found' "$rc"

MISSING="$(make_bundle "$WORK/src-missing" v1.2.4 bin/quantum-panel-linux-arm64.sig)"
rc=0; bash "$SCRIPT" "$MISSING" "$WORK/release.pem" "$WORK/m-stage" >"$LOG" 2>&1 || rc=$?
refused "a bundle without one of the nine members is refused" 'quantum-panel-linux-arm64.sig is not exactly one member' "$rc"

# A script with a CR byte, consistent in every other way, still cannot ship.
CR_ZIP="$(make_bundle "$WORK/src-cr" v1.2.5)"
rm -rf "$WORK/src-cr/tree"; unzip -q "$CR_ZIP" -d "$WORK/src-cr/tree"
CR="$WORK/src-cr/tree/quantum-bundle-v1.2.5"
sed -i 's/$/\r/' "$CR/quantum"
( cd "$CR/bin" && sha256sum quantum-panel-linux-amd64 quantum-panel-linux-arm64 ../install-panel.sh ../quantum | sort -k2 > checksums.txt )
sign "$BUNDLE_KEY" "$CR/bin/checksums.txt"
pack "$WORK/src-cr/tree" quantum-bundle-v1.2.5
rm -f "$CR_ZIP"; mv "$WORK/src-cr/tree/quantum-bundle-v1.2.5.zip" "$CR_ZIP"
rc=0; bash "$SCRIPT" "$CR_ZIP" "$WORK/release.pem" "$WORK/cr-stage" >"$LOG" 2>&1 || rc=$?
refused "a script with a CR byte cannot be staged" 'quantum carries 2 CR byte' "$rc"

rc=0; bash "$SCRIPT" >/dev/null 2>&1 || rc=$?
verdict "no arguments → exit 2" "$rc" 2
rc=0; bash "$SCRIPT" --check >/dev/null 2>&1 || rc=$?
verdict "--check without a directory → exit 2" "$rc" 2
rc=0; bash "$SCRIPT" --help >"$LOG" 2>&1 || rc=$?
verdict "--help prints the header and exits 0" "$rc" 0
verdict "…starting with what the script is for" "$(command grep -q 'stage-release.sh — the twelve files' "$LOG"; echo $?)" 0

printf '== stage-release: %d passed, %d failed ==\n' "$passed" "$failed"
[ "$failed" -eq 0 ]
