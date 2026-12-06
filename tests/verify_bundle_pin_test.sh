#!/usr/bin/env bash
# The trusted archive digest is a prerequisite to extraction, not a check
# of the release note after running the bundled software.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
printf 'fixture' > "$work/bundle.zip"
export CALLED="$work/called" PATH="$work:$PATH"
cat > "$work/unzip" <<'SH'
#!/usr/bin/env bash
printf 'called\n' > "$CALLED"
exit 1
SH
chmod +x "$work/unzip"
unset QUANTUM_BUNDLE_SHA256
fail=0
for mode in missing invalid mismatch matching; do
    rm -f -- "$CALLED"
    args=("$work/bundle.zip")
    case "$mode" in
        invalid) args+=(not-a-digest);;
        mismatch) args+=("$(printf '%064d' 0)");;
        matching) args+=("$(sha256sum "$work/bundle.zip" | cut -d' ' -f1)");;
    esac
    rc=0; bash "$here/../scripts/verify-bundle.sh" "${args[@]}" > "$work/output" 2>&1 || rc=$?
    if (( rc == 0 )); then echo "FAIL: invalid archive accepted ($mode)"; fail=1
    elif [[ $mode == matching && ! -f $CALLED ]]; then echo 'FAIL: trusted input never reached extraction'; fail=1
    elif [[ $mode != matching && -f $CALLED ]]; then echo "FAIL: extraction attempted before trust ($mode)"; fail=1
    else echo "PASS: $mode"; fi
done
exit "$fail"
