#!/usr/bin/env bash
# verify-bundle.sh <zip> <trusted-zip-sha256> — verify a Quantum release bundle
# BEFORE installing it (RUNBOOK-FIXES 25/31; phase 14). An operator or session
# 3 runs this on any machine with unzip + openssl; root is not needed.
#
# Checks, in order:
#   0. the ZIP's SHA-256 equals the independently trusted digest given as
#      argument 2 (or QUANTUM_BUNDLE_SHA256) — on a private copy, BEFORE
#      anything is unpacked or run. Every later check trusts material that
#      travels inside the ZIP (its own public key), so this digest is what
#      anchors the whole chain; take it from an independently authenticated
#      release record, never from the ZIP or a file next to it.
#   1. the zip contains MANIFEST.json + MANIFEST.json.sig + bin/checksums.txt
#      + bin/checksums.txt.sig + signing-public.pem + the two installers
#   2. MANIFEST.json's signature verifies against signing-public.pem
#   3. every file listed in bin/checksums.txt matches its sha256, and
#      checksums.txt's own signature verifies
#   4. MANIFEST.json's internal consistency: the binary sha256s recorded in
#      the MANIFEST match the checksums.txt entries; panel/agent version --
#      json self-reports match the MANIFEST's announced SHAs and versions
#   5. the RC line that RELEASE-READY.md must carry (print it for diffing)
#
# Usage: verify-bundle.sh quantum-bundle-vX.zip <trusted-zip-sha256>
set -uo pipefail

ZIP="${1:?usage: verify-bundle.sh <quantum-bundle.zip> <trusted-zip-sha256>}"
EXPECTED_SHA=${2:-${QUANTUM_BUNDLE_SHA256:-}}
[[ $# -le 2 && $EXPECTED_SHA =~ ^[[:xdigit:]]{64}$ ]] || {
    echo 'VERIFY FAIL: supply the independently trusted ZIP SHA-256 as argument 2 or QUANTUM_BUNDLE_SHA256' >&2
    exit 2
}
command -v unzip >/dev/null || { echo "need unzip"; exit 2; }
command -v openssl >/dev/null || { echo "need openssl"; exit 2; }
command -v python3 >/dev/null || { echo "need python3"; exit 2; }

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf -- "$WORK"' EXIT

fail() { echo "VERIFY FAIL: $*" >&2; exit 1; }
ok() { echo "VERIFY OK: $*"; }

# Verify and extract the same private snapshot even if the input is replaced.
cp -- "$ZIP" "$WORK/input.zip" || fail 'cannot stage input ZIP'
THIS_ZIP_SHA=$(sha256sum "$WORK/input.zip" | cut -d' ' -f1) || fail 'cannot hash input ZIP'
[[ $THIS_ZIP_SHA == "${EXPECTED_SHA,,}" ]] || fail 'ZIP SHA-256 differs from the trusted pin'
ok 'ZIP matches independently supplied SHA-256'
unzip -q "$WORK/input.zip" -d "$WORK/tree" || fail "cannot unzip $ZIP"
D="$(find "$WORK/tree" -maxdepth 1 -mindepth 1 -type d -print -quit)"
[ -n "$D" ] || fail "the zip has no top-level directory"
echo "== bundle: $(basename "$ZIP") =="

# 1. presence
for f in MANIFEST.json MANIFEST.json.sig bin/checksums.txt bin/checksums.txt.sig \
         signing-public.pem install-agent.sh install-panel.sh; do
    [ -f "$D/$f" ] || fail "missing $f"
done
ok "all required files present"

# 2. MANIFEST signature (against the bundle's own public key)
openssl pkeyutl -verify -rawin -pubin -inkey "$D/signing-public.pem" \
    -in "$D/MANIFEST.json" -sigfile "$D/MANIFEST.json.sig" >/dev/null 2>&1 \
    || fail "MANIFEST.json signature does NOT verify against signing-public.pem"
ok "MANIFEST.json signature verified"

# 3. checksums.txt contents + signature
( cd "$D/bin" && sha256sum -c checksums.txt >/dev/null 2>&1 ) \
    || fail "bin/checksums.txt does not match the shipped files"
ok "every shipped file matches bin/checksums.txt"
openssl pkeyutl -verify -rawin -pubin -inkey "$D/signing-public.pem" \
    -in "$D/bin/checksums.txt" -sigfile "$D/bin/checksums.txt.sig" >/dev/null 2>&1 \
    || fail "checksums.txt signature does NOT verify"
ok "checksums.txt signature verified"

# 4. MANIFEST internal consistency
python3 -I - "$D" <<'PY' || exit 1
import json, os, sys, hashlib, subprocess

def self_report(binary):
    run = subprocess.run([binary, 'version', '--json'], capture_output=True, check=True, timeout=20)
    return json.loads(run.stdout)

d = sys.argv[1]
man = json.load(open(os.path.join(d, "MANIFEST.json")))
sums = {}
for line in open(os.path.join(d, "bin", "checksums.txt")):
    h, _, name = line.strip().partition("  ")
    sums[name.strip()] = h

for bname, info in man["binaries"].items():
    if bname not in sums:
        sys.exit("FATAL: MANIFEST binary %s is missing from checksums.txt" % bname)
    if info["sha256"] != sums[bname]:
        sys.exit("FATAL: MANIFEST sha256 for %s != checksums.txt" % bname)
    real = hashlib.sha256(open(os.path.join(d, "bin", bname), "rb").read()).hexdigest()
    if real != info["sha256"]:
        sys.exit("FATAL: %s content sha256 != MANIFEST" % bname)

# run the amd64 binaries if this host can (self-reported vs announced)
amd_panel = os.path.join(d, "bin", "quantum-panel-linux-amd64")
amd_agent = os.path.join(d, "bin", "quantum-agent-linux-amd64")
if os.uname().machine == "x86_64" and os.access(amd_panel, os.X_OK):
    pj = self_report(amd_panel)
    if pj.get("sha") != man["sources"]["panel"]["sha"]:
        sys.exit("FATAL: panel self-reported sha != MANIFEST sources.panel.sha")
    if pj.get("version") != man["release"]:
        sys.exit("FATAL: panel self-reported version != MANIFEST release")
    if pj.get("migrations") != man.get("panel_migrations"):
        sys.exit("FATAL: panel migrations != MANIFEST")
    print("   panel self-report matches the MANIFEST (amd64 ran)")
    aj = self_report(amd_agent)
    if aj.get("sha") != man["sources"]["agent"]["sha"]:
        sys.exit("FATAL: agent self-reported sha != MANIFEST sources.agent.sha")
    if sorted(aj.get("engines", [])) != sorted(man.get("agent_engines", [])):
        sys.exit("FATAL: agent engines != MANIFEST agent_engines")
    if sorted(aj.get("engines", [])) != sorted(man.get("expected_agent_engines", [])):
        sys.exit("FATAL: agent engines != MANIFEST expected_agent_engines (source)")
    print("   agent self-report matches the MANIFEST incl. the engine set (amd64 ran)")
else:
    print("   (not x86_64 or binaries not executable: skipping the live self-report check)")

print("   MANIFEST internal consistency OK")
PY

# 5. the RELEASE-READY RC line: when the announcement file travels with the
#    zip (sibling <zip>.RC-LINE.txt), its SHAs must match the signed MANIFEST
#    and its zip hash must be the hash of THIS zip — RELEASE-READY.md then
#    cannot point at a different zip. Inside a zip the RC line would be
#    circular (a zip cannot contain its own hash), so it ships outside.
SIB="${ZIP%.zip}.RC-LINE.txt"
if [ -f "$SIB" ]; then
    RC_LINE="$(cat "$SIB")"
elif [ -f "$D/RC-LINE.txt" ]; then
    RC_LINE="$(cat "$D/RC-LINE.txt")"
else
    RC_LINE=""
fi
if [ -n "$RC_LINE" ]; then
    python3 -I - "$D" "$RC_LINE" "$THIS_ZIP_SHA" <<'PY' || exit 1
import json, os, re, sys
d, line, zsha = sys.argv[1], sys.argv[2], sys.argv[3]
m = json.load(open(os.path.join(d, "MANIFEST.json")))
hashes = re.findall(r"\b[0-9a-f]{40,64}\b", line)
if len(hashes) < 4:
    sys.stderr.write("RC line lacks the four hashes (zip/protocol/panel/agent): " + line + "\n")
    sys.exit(1)
if hashes[0] != zsha:
    sys.stderr.write("RC line announces zip " + hashes[0] + " but THIS zip is " + zsha + "\n")
    sys.exit(1)
for pos, key in ((2, "panel"), (3, "agent"), (1, "protocol")):
    want = m["sources"][key]["sha"]
    if hashes[pos] != want:
        sys.stderr.write("RC line %s SHA %s != MANIFEST %s\n" % (key, hashes[pos], want))
        sys.exit(1)
print("RC line matches THIS zip and the signed MANIFEST")
PY
    echo "$RC_LINE"
else
    echo "NOTE: no RC-LINE.txt next to the zip — the RELEASE-READY RC line was not cross-checked"
fi
ok "bundle verified end to end"
