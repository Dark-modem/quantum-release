#!/usr/bin/env bash
# stage-release.sh — the twelve files of one published Quantum release, in
# the layout the installers read, taken from a built bundle's own bytes.
#
#   stage-release.sh <bundle.zip> <signing-key> <stage-dir>   stage, sign, verify
#   stage-release.sh --check <stage-dir>                      verify a stage, or a download
#
# The stage holds exactly twelve files:
#   quantum-bundle-<V>.zip                  the bundle build-release.sh made
#   checksums.txt checksums.txt.sig         its bin/checksums.txt
#   install-panel.sh quantum                its two scripts
#   quantum-panel-linux-amd64  + .sig       its panel binaries
#   quantum-panel-linux-arm64  + .sig
#   signing-public.pem                     its key
#   SHA256SUMS SHA256SUMS.sig               over the other ten, signed here
# Nine of them are the ZIP's own bytes (checked member by member); only
# SHA256SUMS and its signature are made by this script. --check verifies a
# finished set — the one just staged, or the twelve files downloaded back
# from a published release.
#
# The key must be the published release key, the one install-agent.sh pins
# (RELEASE_KEY_PIN is the sha256 of its DER form): a bundle signed with any
# other key is refused on every server that runs the public installer. A
# rehearsal with a throwaway key sets QUANTUM_RELEASE_KEY_PIN=skip; such a
# stage is stamped UNPUBLISHABLE in its output and must never be published.
set -euo pipefail

RELEASE_KEY_PIN="${QUANTUM_RELEASE_KEY_PIN:-66fec7fd4eeaaefd5881a6af8a23eece644cfe74d83093f975c37fa6a16ab40e}"

fail() { echo "STAGE FAIL: $*" >&2; exit 1; }
ok()   { echo "STAGE OK: $*"; }
usage() {
    cat >&2 <<'USAGE'
usage: stage-release.sh <bundle.zip> <signing-key> <stage-dir>
       stage-release.sh --check <stage-dir>
USAGE
    exit 2
}
need() { command -v "$1" >/dev/null 2>&1 || fail "need $1"; }

# member ZIP MEMBER DEST — one member, by its path below the bundle's top
# directory, out of the zip and into DEST. The member must exist exactly once.
member() {
    local rc=0
    if command -v unzip >/dev/null; then
        [ "$(unzip -Z1 "$1" "*/$2" 2>/dev/null | wc -l)" -eq 1 ] || fail "$2 is not exactly one member of $(basename -- "$1")"
        unzip -q -p "$1" "*/$2" > "$3" 2>/dev/null || rc=$?
    else
        python3 -I - "$1" "$2" "$3" <<'PY' || rc=$?
import sys, zipfile
archive, suffix, dest = sys.argv[1:4]
with zipfile.ZipFile(archive) as bundle:
    names = [n for n in bundle.namelist()
             if n.count("/") == suffix.count("/") + 1 and n.endswith("/" + suffix)]
    if len(names) != 1:
        sys.exit(1)
    with bundle.open(names[0]) as src, open(dest, "wb") as out:
        for chunk in iter(lambda: src.read(1 << 20), b""):
            out.write(chunk)
PY
    fi
    [ "$rc" -eq 0 ] && [ -s "$3" ] || fail "cannot read $2 out of $(basename -- "$1")"
}

# The nine assets the release takes out of the bundle: member path : file name.
MEMBERS=(
    "bin/checksums.txt:checksums.txt"
    "bin/checksums.txt.sig:checksums.txt.sig"
    "install-panel.sh:install-panel.sh"
    "quantum:quantum"
    "bin/quantum-panel-linux-amd64:quantum-panel-linux-amd64"
    "bin/quantum-panel-linux-amd64.sig:quantum-panel-linux-amd64.sig"
    "bin/quantum-panel-linux-arm64:quantum-panel-linux-arm64"
    "bin/quantum-panel-linux-arm64.sig:quantum-panel-linux-arm64.sig"
    "signing-public.pem:signing-public.pem"
)

stage() { # zip key dir
    local zip="$1" key="$2" dir="$3" name
    [ -f "$zip" ] || fail "bundle not found: $zip"
    [ -f "$key" ] || fail "signing key not found: $key"
    name="$(basename -- "$zip")"
    [[ "$name" =~ ^quantum-bundle-(v[0-9][A-Za-z0-9.-]*)\.zip$ ]] \
        || fail "a bundle is named quantum-bundle-vX.Y.Z.zip (got: $name)"
    [ ! -e "$dir" ] || fail "stage directory already exists: $dir (nothing is overwritten)"
    mkdir -p -- "$dir"
    cp -- "$zip" "$dir/$name"
    # A stage that fails any check is removed whole: nothing half-made stays behind.
    if ! stage_fill "$dir/$name" "$dir" "$key"; then
        rm -rf -- "$dir"
        fail "nothing staged — the incomplete stage was removed"
    fi
    ok "staged $name in $dir"
}

stage_fill() ( # zip-inside-the-stage stage-dir key — nine assets, then the signed list, then every check
    local zip="$1" dir="$2" key="$3" m
    cd -- "$dir"
    for m in "${MEMBERS[@]}"; do member "$zip" "${m%%:*}" "${m#*:}"; done
    sha256sum checksums.txt checksums.txt.sig install-panel.sh quantum "$(basename -- "$zip")" \
        quantum-panel-linux-amd64 quantum-panel-linux-amd64.sig \
        quantum-panel-linux-arm64 quantum-panel-linux-arm64.sig \
        signing-public.pem > SHA256SUMS
    openssl pkeyutl -sign -rawin -inkey "$key" -in SHA256SUMS -out SHA256SUMS.sig \
        || { echo "STAGE FAIL: cannot sign SHA256SUMS with $key" >&2; exit 1; }
    check .
)

check() ( # dir — every check below is fatal
    local dir="$1" name="" f m der want got c tmp
    local -a present expected=() ten=()
    [ -d "$dir" ] || fail "not a directory: $dir"
    cd -- "$dir"
    tmp="$(mktemp)" || fail "cannot get a temporary file"
    trap 'rm -f -- "$tmp"' EXIT

    # 1. exactly the twelve files, no symlinks, the bundle named as a release
    mapfile -t present < <(ls -A)
    [ "${#present[@]}" -eq 12 ] || fail "expected twelve files, found ${#present[@]}: ${present[*]:-none}"
    for f in "${present[@]}"; do
        [ -f "$f" ] && [ ! -L "$f" ] || fail "not a regular file: $f"
        [[ "$f" == quantum-bundle-* ]] && name="$f"
    done
    [[ "$name" =~ ^quantum-bundle-(v[0-9][A-Za-z0-9.-]*)\.zip$ ]] \
        || fail "no bundle named quantum-bundle-vX.Y.Z.zip"
    expected=("$name" SHA256SUMS SHA256SUMS.sig)
    for m in "${MEMBERS[@]}"; do expected+=("${m#*:}"); done
    diff <(printf '%s\n' "${expected[@]}" | sort) <(printf '%s\n' "${present[@]}" | sort) >/dev/null \
        || fail "the stage does not hold exactly the twelve release files"
    for f in "${expected[@]}"; do [[ "$f" == SHA256SUMS* ]] || ten+=("$f"); done

    # 2. the nine assets are the ZIP's own bytes
    for m in "${MEMBERS[@]}"; do
        member "$name" "${m%%:*}" "$tmp"
        cmp -s "$tmp" "${m#*:}" || fail "${m#*:} differs from its member inside $name"
    done
    ok "the nine assets are the bundle's own bytes"

    # 3. the signed checksum list covers exactly the other ten and matches them
    [ "$(wc -l < SHA256SUMS)" -eq 10 ] || fail "SHA256SUMS must list ten files (has $(wc -l < SHA256SUMS))"
    sha256sum -c --quiet SHA256SUMS || fail "SHA256SUMS does not match the files"
    diff <(awk '{print $NF}' SHA256SUMS | sort) <(printf '%s\n' "${ten[@]}" | sort) >/dev/null \
        || fail "SHA256SUMS does not list exactly the other ten files"
    ok "SHA256SUMS matches all ten files it lists"

    # 4. the key is the published release key
    der="$(openssl pkey -pubin -in signing-public.pem -outform DER 2>/dev/null | sha256sum | awk '{print $1}')"
    [[ "$der" =~ ^[0-9a-f]{64}$ ]] || fail "signing-public.pem is not a public key"
    if [ "$RELEASE_KEY_PIN" = skip ]; then
        echo "STAGE WARN: UNPUBLISHABLE — the release key check was skipped (rehearsal key, DER sha256 $der)"
    elif [ "$der" != "$RELEASE_KEY_PIN" ]; then
        fail "signing-public.pem is not the published release key (DER sha256 $der, want $RELEASE_KEY_PIN)"
    else
        ok "the key is the published release key"
    fi

    # 5. every signature verifies against that key
    for f in SHA256SUMS checksums.txt quantum-panel-linux-amd64 quantum-panel-linux-arm64; do
        openssl pkeyutl -verify -rawin -pubin -inkey signing-public.pem -in "$f" -sigfile "$f.sig" >/dev/null 2>&1 \
            || fail "the signature of $f does not verify against signing-public.pem"
    done
    ok "SHA256SUMS, checksums.txt and both panel binaries are signed by that key"

    # 6. the published panel binaries are the ones the signed checksums.txt names
    for f in quantum-panel-linux-amd64 quantum-panel-linux-arm64; do
        want="$(awk -v a="$f" '$2==a || $2=="*"a {print $1}' checksums.txt)"
        [ -n "$want" ] || fail "checksums.txt has no line for $f"
        got="$(sha256sum "$f" | awk '{print $1}')"
        [ "$got" = "$want" ] || fail "$f is not the binary the signed checksums.txt names"
    done
    ok "both panel binaries match the signed checksums.txt"

    # 7. no CR byte in the text files a server reads line by line
    for f in SHA256SUMS checksums.txt install-panel.sh quantum signing-public.pem; do
        c="$(tr -cd '\r' < "$f" | wc -c)"
        [ "$c" -eq 0 ] || fail "$f carries $c CR byte(s)"
    done
    ok "no CR byte in the text files"

    echo "== digests =="
    sha256sum "$name" quantum-panel-linux-amd64 quantum-panel-linux-arm64 install-panel.sh
    ok "verified $name"
)

for tool in openssl sha256sum awk; do need "$tool"; done
command -v unzip >/dev/null || need python3

case "${1:-}" in
    --check) [ $# -eq 2 ] || usage; check "$2" ;;
    -h|--help) awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "$0" ;;
    *)       [ $# -eq 3 ] || usage; stage "$1" "$2" "$3" ;;
esac
