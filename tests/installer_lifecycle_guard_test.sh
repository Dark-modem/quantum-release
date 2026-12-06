#!/usr/bin/env bash
# Exercise the lifecycle runner's resource ownership, without a Docker daemon.
set -euo pipefail
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir -p "$tmp/bin" "$tmp/repo/tests/.lifecycle-work" "$tmp/scratch"
cp "$here/installer_lifecycle_test.sh" "$tmp/repo/tests/"
printf 'not owned by the test\n' > "$tmp/repo/tests/.lifecycle-work/keep"
python3 -I - "$tmp/input.zip" <<'PY'
from zipfile import ZipFile
import sys
with ZipFile(sys.argv[1], 'w') as bundle:
    bundle.writestr('bundle/example', 'test input')
PY
export TMPDIR="$tmp/scratch" TRACE="$tmp/trace" PATH="$tmp/bin:$PATH"
export OWN_ID=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
cat > "$tmp/bin/docker" <<'SH'
#!/usr/bin/env bash
printf '%s' "$1" >> "$TRACE"
case "$1" in
    run|rm|cp) printf ' %s' "${@:2}" >> "$TRACE" ;;
esac
printf '\n' >> "$TRACE"
case "$1" in
    info) [[ $CASE != offline ]] ;;
    run|create)
        if [[ $CASE == collision ]]; then printf '%064d\n' 99; exit 125; fi
        printf '%s\n' "$OWN_ID" ;;
    start) exit 0 ;;
    cp) [[ $CASE != copy_error ]] || exit 7 ;;
    rm) [[ $CASE != cleanup_error ]] ;;
    ps|exec) exit 0 ;;
    *) exit 90 ;;
esac
SH
chmod +x "$tmp/bin/docker"
failed=0
check() {
    if "$@"; then printf 'PASS: %s\n' "$title"; else printf 'FAIL: %s\n' "$title"; failed=1; fi
}
run_case() {
    export CASE=$1
    : > "$TRACE"; rc=0
    LIFECYCLE_CT=quantum-test-other-job bash "$tmp/repo/tests/installer_lifecycle_test.sh" "$2" > "$tmp/out" 2>&1 || rc=$?
}
untouched() { ! grep -Eq '^(rm|cp|exec)( |$)' "$TRACE"; }
run_case offline "$tmp/input.zip"
title='unavailable daemon is a skip, not a pass'; check test "$rc" = 77
title='no container access after a daemon skip'; check untouched
run_case missing "$tmp/absent.zip"
title='missing bundle exits non-zero'; check test "$rc" -ne 0
title='missing bundle never touches containers'; check untouched
run_case collision "$tmp/input.zip"
title='name collision is an error'; check test "$rc" -ne 0
title='failed creation never removes or uses a namesake'; check untouched
run_case copy_error "$tmp/input.zip"
title='copy failure propagates'; check test "$rc" -ne 0
title='only the exact container ID returned by Docker is removed'; check test "$(grep -E '^rm( |$)' "$TRACE" || :)" = "rm -f $OWN_ID"
title='the copy targets the container ID, not its name'; check grep -Fq "$OWN_ID:/bundle" "$TRACE"
title='pre-existing workspace contents survived every path'; check test -f "$tmp/repo/tests/.lifecycle-work/keep"
title='per-run scratch released'; check test -z "$(ls -A "$TMPDIR")"
exit "$failed"
