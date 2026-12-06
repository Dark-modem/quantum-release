# quantum-release — offline release bundler

`scripts/build-release.sh <version>` builds quantum-panel + quantum-agent
(linux amd64+arm64) from the INTEGRATION-DONE.md SHAs, signs with the local
ed25519 dev key (`~/.quantum-release/dev-signing.key` — NEVER committed),
and packs `dist/quantum-bundle-<version>.zip` (bin/, installers,
checksums+signatures, signing-public.pem, README.txt).

Run on Linux/WSL:
```
QUANTUM_SIGNING_KEY=/path/to/dev-signing.key bash scripts/build-release.sh v0.3.0
```
Requires: go, git, openssl, python3. Env overrides: PANEL_SHA, AGENT_SHA,
QUANTUM_PANEL_REPO, QUANTUM_AGENT_REPO, RELEASE_ARCHS, PG_IMAGE_* n/a.
Docs: 00-ADMIN/RUNBOOK-FA.md (operator, Persian), 00-ADMIN/HANDOFF.md.

## Verify an offline bundle

Run `bash scripts/verify-bundle.sh <bundle.zip> <trusted-zip-sha256>` before
installation. Take the expected digest from an independently authenticated
release record — not from the downloaded ZIP, a file next to it or the ZIP's
own public key: every check after the first trusts material that travels
inside the ZIP, so the digest is what anchors the chain. Automation may supply
`QUANTUM_BUNDLE_SHA256` instead of the second argument. A missing or mismatching
digest fails before anything is unpacked or run; no signing key or root access
is needed. The verified snapshot's signatures, file hashes and native
self-reports are then checked.

`bash tests/installer_lifecycle_test.sh <verified-bundle.zip>` exercises a
disposable, network-isolated container from a locally available `ubuntu:24.04`
image and removes only the container it created. Exit 77 means Docker is not
reachable — a skip, not a pass. `bash tests/installer_lifecycle_guard_test.sh`
checks that resource ownership without Docker; it does not test an
installation. `bash tests/verify_bundle_pin_test.sh` checks that nothing is
unpacked before the digest is trusted.

## Build and publish on GitHub

A release does not need a laptop: the `Release` workflow of
`Dark-modem/quantum-panel` runs these scripts on a GitHub runner. A merge
into `main` publishes the next `vX.Y.Z` as a pre-release, the owner's
confirmation turns that same release into `Latest`, and a Dev build is
started by hand from `dev` and is never what a default install resolves to.

```
bash scripts/next-version.sh <panel-repo>            # the next vX.Y.Z; creates nothing
QUANTUM_PANEL_REPO=… QUANTUM_AGENT_REPO=… PANEL_SHA=… AGENT_SHA=… \
QUANTUM_SIGNING_KEY=<release key, written from the repository's secret> \
QUANTUM_ENGINE_PUB_B64=keys/engine-pub.b64 QUANTUM_REQUIRE_ENGINE_KEY=1 \
QUANTUM_CORES_DIR=<a clone of quantum-cores> ENGINES_LABEL=<that clone's commit> \
    bash scripts/build-release.sh vX.Y.Z
bash scripts/verify-bundle.sh dist/quantum-bundle-vX.Y.Z.zip <its sha256>
bash scripts/stage-release.sh dist/quantum-bundle-vX.Y.Z.zip <release key> <stage-dir>
```

- `keys/engine-pub.b64` is the PUBLIC half of the engine-artifact key — the
  one the agent binaries pin (`alpha.29` and `alpha.30` were built with it).
  The private half never leaves the machine that signs engine artifacts.
  With `QUANTUM_REQUIRE_ENGINE_KEY=1` a build without that exact key stops;
  it never generates a DEV key.
- `stage-release.sh` makes the twelve files of a release from the bundle's
  own bytes: nine come out of the ZIP, and `SHA256SUMS` with its signature
  is the only thing written new. It refuses a key that is not the published
  release key — the one `install-agent.sh` pins. `--check <dir>` verifies a
  finished set: the stage, or the twelve files downloaded back from the
  release.
- The console in a bundle reports the release it belongs to: the builder
  stamps its `QUANTUM_VERSION` line with the version being built. The two
  installers are the committed bytes and keep their own versions.
- `QUANTUM_RELEASE_KEY_PIN=skip` is for a rehearsal with a throwaway key
  only; such a stage is stamped `UNPUBLISHABLE` and must not be published.

`bash tests/stage_release_test.sh`, `bash tests/next_version_test.sh`,
`bash tests/build_release_key_test.sh` and `bash tests/build_release_console_test.sh`
cover the scripts without a build, a network or the real keys.

## Channel catalog v1 (offline)

`scripts/channel-catalog.py` produces and validates the signed channel catalog
that a wrapper reads when it is pointed at one (`stable`, `beta`, `dev`). It is
a data contract only: it fetches, builds and activates nothing, and the public
one-liners do not use it yet. The contract, the evidence layout and the
commands are in `docs/channel-catalog-v1.md`. `scripts/dev-component.py` stages
an unsigned Core Dev candidate next to its supplied test receipt.

## v0.3.1 status (2026-11-05)

NOT built. The release gate (INTEGRATION-DONE.md "E2E: PASS") was not met:
the integration session recorded "E2E: FAIL 2026-11-05 netns e2e not
completed". v0.3.0 must not be deployed (pre-v2-hello agent, pre-phase2
panel). Rebuild with build-release.sh v0.3.1 once the gate turns green —
the SHAs to use are listed in INTEGRATION-DONE.md at that time.
