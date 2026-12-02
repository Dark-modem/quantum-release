#!/usr/bin/env bash
# Exercise only the builder's installer staging and MANIFEST generation.
# Synthetic source, self-reports and ELF headers; no builds or signing.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILDER="$HERE/../scripts/build-release.sh"
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
export WORK OUT="$WORK/out" VERSION=v1.0.0-fixture
mkdir -p "$OUT/bin" "$WORK/source"

# Run the actual builder blocks without entering the build/signing phases.
awk '/^echo "== installers / {copy=1} /^echo "== RELEASE-READY hash material / {exit} copy' \
    "$BUILDER" > "$WORK/installers.sh"
# The substitution also keeps the unpatched builder's legacy /tmp paths
# inside the fixture when demonstrating the regression.
awk '/<<PYMAN$/ {copy=1} copy {gsub("/tmp/[.]rc-", "$OUT/.rc-"); print} /^PYMAN$/ {exit}' \
    "$BUILDER" > "$WORK/manifest.sh"
[[ -s "$WORK/installers.sh" && -s "$WORK/manifest.sh" ]]

export AGENT_REPO="$WORK/source" AGENT_SHA=fixture PANEL_SHA=fixture PROTOCOL_SHA=fixture
export PROTO_PANEL=fixture PROTO_AGENT=fixture PROTO_PIN_MISMATCH=0
export BUILD_HOST=fixture BUILD_HOST_USER=fixture ENGINE_PUB_B64=fixture
export MANIFEST="$OUT/MANIFEST.json" EXPECTED_FILE="$OUT/bin/expected.json"
git() {
    [[ $1 == -C && $2 == "$AGENT_REPO" && $3 == show && $4 == "$AGENT_SHA":* ]] || return 1
    command cat -- "$AGENT_REPO/${4#*:}"
}
go() {
    [[ $1 == version ]] || return 1
    printf '%s\n' 'go version go1.26.9 linux/amd64'
}
export -f git go

printf '#!/bin/bash\nSCRIPT_VERSION="v1.7.2"\n' > "$AGENT_REPO/install-panel.sh"
touch "$AGENT_REPO/install-agent.sh" "$AGENT_REPO/quantum"
printf '%s\n' '{"agent_engines":["fixture"],"panel_features":["fixture"],"migrations":12}' > "$EXPECTED_FILE"
printf '%s\n' '{"features":["fixture"],"migrations":12}' > "$OUT/.rc-panel-vj.json"
printf '%s\n' '{"engines":["fixture"]}' > "$OUT/.rc-agent-vj.json"
python3 -I - "$OUT/bin" <<'PY'
import pathlib, struct, sys
root = pathlib.Path(sys.argv[1])
ident = b"\x7fELF\x02\x01\x01" + bytes(9)
for role in ("panel", "agent"):
    for arch, machine in (("amd64", 62), ("arm64", 183)):
        name = f"quantum-{role}-linux-{arch}"
        (root / name).write_bytes(struct.pack("<16sHHIQQQIHHHHHH",
            ident, 2, machine, 1, 0, 0, 0, 0, 64, 0, 0, 0, 0, 0))
        (root / (name + ".buildinfo")).write_text(f"arch={arch}\nbuild_time={role}-{arch}\n")
PY
export PANEL_AMD=fixture PANEL_ARM=fixture AGENT_AMD=fixture AGENT_ARM=fixture
export PANEL_BINFO="$OUT/bin/quantum-panel-linux-amd64.buildinfo"
export AGENT_BINFO="$OUT/bin/quantum-agent-linux-amd64.buildinfo"

fails=0
check() {
    local name="$1"
    shift
    if "$@"; then
        printf 'PASS: %s\n' "$name"
    else
        printf 'FAIL: %s\n' "$name" >&2
        fails=$((fails + 1))
    fi
}

bash -euo pipefail "$WORK/installers.sh"
check 'bundled panel installer preserves the pinned source bytes' \
    cmp -s "$AGENT_REPO/install-panel.sh" "$OUT/install-panel.sh"

bash -euo pipefail "$WORK/manifest.sh"
check 'each MANIFEST entry uses the matching binary buildinfo' python3 -I - "$MANIFEST" <<'PY'
import json, sys
with open(sys.argv[1]) as f:
    binaries = json.load(f)["binaries"]
expected = {f"quantum-{role}-linux-{arch}": {"arch": arch, "build_time": f"{role}-{arch}"}
            for role in ("panel", "agent") for arch in ("amd64", "arm64")}
actual = {name: info["build"] for name, info in binaries.items()}
if actual != expected:
    sys.exit(f"expected {expected}, got {actual}")
PY

manifest_refuses() {
    local output
    rm -f -- "$MANIFEST"
    if output="$(bash -euo pipefail "$WORK/manifest.sh" 2>&1)" || \
            [[ -e "$MANIFEST" || "$output" != *"$1"* ]]; then
        printf '%s\n' "$output" >&2
        return 1
    fi
}
arm="$OUT/bin/quantum-panel-linux-arm64"
cp "$OUT/bin/quantum-panel-linux-amd64.buildinfo" "$arm.buildinfo"
check 'MANIFEST refuses wrong buildinfo architecture' manifest_refuses 'quantum-panel-linux-arm64 buildinfo arch'
printf 'arch=arm64\nbuild_time=panel-arm64\n' > "$arm.buildinfo"
cp "$OUT/bin/quantum-panel-linux-amd64" "$arm"
check 'MANIFEST refuses a mislabeled ELF even with matching buildinfo' \
    manifest_refuses 'quantum-panel-linux-arm64 is not an ELF64 arm64 binary'
[[ $fails = 0 ]]
