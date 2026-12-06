# Quantum channel catalog v1

This is an offline data contract, not a publish or activation mechanism. Runtime
readers get a directory from operator-provisioned `QUANTUM_CHANNEL_CATALOG_DIR`:

| File | Contract |
|---|---|
| `catalog.json` | Exact UTF-8 JSON bytes, without a BOM; at most 1 MiB. |
| `catalog.json.sig` | Detached Ed25519 signature over **all** `catalog.json` bytes, exactly 64 raw bytes, not base64. |
| `publisher.pem` | Separately provisioned, trusted Ed25519 public key, one PEM `PUBLIC KEY` block encoding SPKI (up to 4 KiB). Never trust a replacement key shipped with the catalog. |

Verify the signature before interpreting the JSON. Do not reserialize, normalize
line endings, or strip whitespace before hashing or verifying. Reject duplicate
JSON keys, unknown fields, and type coercion. The root fields are `schema_version`
(integer `1`), `generation` (positive signed 64-bit integer), `expires_at` (future
UTC RFC3339), and `entries` (a list of 0–256 objects). Timestamps use uppercase `T`
and `Z` or `+00:00`, optional 1–9 fractional second digits, and valid calendar
dates without leap seconds. The stateless CLI does not maintain a generation floor.

## Entry fields

| Field | Contract |
|---|---|
| `component` | `panel`, `agent`, `panel-installer`, `agent-installer`, `panel-console`, or `core/<canonical id>`. |
| `channel` | `stable`, `beta`, or `dev`. |
| `os`, `arch` | `linux` and `amd64` or `arm64`; `any` is allowed only for the two installers and console. |
| `version`, `name` | 1–128 ASCII characters, starting alphanumeric, then alphanumeric, `.`, `_`, `+`, or `-`. `name` is a basename: no trailing dot or reserved Windows device name. |
| `commit`, `sha256` | 40 lowercase hex characters for the full commit, and 64 for the exact asset bytes. |
| `url` | Up to 2048 characters; `https://github.com/Dark-modem/quantum-{panel,agent,cores}/releases/download/<tag>/<name>`. No credentials, ports, queries, fragments, unapproved repositories, or `latest` routes. The final segment must match `name`. Tag segments follow the identifier character rules without trailing dots; `%2F` may separate namespaced tag segments and `%2B` may encode `+`. No other escapes. |
| `signature` | Required for Panel, Agent, and Cores; optional for scripts. Standard padded base64 of the raw 64-byte Ed25519 asset signature (88 characters, ending `==`). |
| `test_receipt_sha256`, `release_set_sha256` | Required lowercase 64-hex SHA-256 digests of exact evidence bytes. |
| `approval_sha256` | Required lowercase 64-hex SHA-256 for `beta` and `stable`; the field must be absent in `dev`. |

Core identifiers accepted by the local v1 CLI: `backhaul`, `chisel`, `ctunnel`,
`easytier`, `frp`, `gost`, `hysteria`, `naive`, `rathole`, `sing-box`, `udp2raw`,
`waterwall`, `wireguard`, `wstunnel`, `xray`. Use `sing-box`, not the `singbox`
driver alias. An in-process or kernel-only engine without a signed artifact is
not a downloadable entry.

The exact `(component, channel, os, arch)` tuple is unique. For a panel assembly,
select `panel`, `panel-installer`, and `panel-console` in the **same channel** for
the requested Linux architecture. Use the exact architecture first, then `any`
only for a missing script row. All three must have the same `release_set_sha256`;
versions and commits may differ. Missing or mismatched members fail assembly,
not standalone catalog validation. No implicit fallback to another channel, an
older version, or an `any` row over a mismatched exact row.

## CLI

From the trusted release checkout, use Python 3.10+ and OpenSSL 3 from a trusted
`PATH`. Brackets below mark optional flags; they are not literal arguments.

```text
python3 -I -B scripts/channel-catalog.py produce --draft FILE --evidence-dir DIR
    --publisher-key PRIVATE_PEM --publisher-pub PUBLIC_PEM --test-pub PUBLIC_PEM
    --output-dir NEW_DIR [--owner-pub PUBLIC_PEM] [--binary-pub PUBLIC_PEM] [--core-pub PUBLIC_PEM]

python3 -I -B scripts/channel-catalog.py validate [--catalog-dir DIR] [--assemble-panel CHANNEL ARCH]
```

`produce` validates the draft and all evidence before signing the exact draft
bytes. It verifies its own result against `--publisher-pub`, then writes only
`catalog.json` and `catalog.json.sig` in a new directory with an existing parent.
It refuses to overwrite an existing directory. It does not copy `publisher.pem`,
consult the runtime directory setting, or activate the result. The private PEM
is supplied by path and used noninteractively. Key material, paths, and OpenSSL
diagnostics are not logged.
`validate` uses `--catalog-dir` if given, otherwise `QUANTUM_CHANNEL_CATALOG_DIR`.
It verifies the publisher signature and metadata, not the artifact URL contents,
asset signatures, receipts, or owner approvals. Those require their own evidence
and trust roots. Neither command fetches, extracts, builds, or executes an asset.

Exit `0` writes one JSON object with `status` (`produced` or `validated`),
`catalog_sha256`, `generation`, and `entries` (count). `--assemble-panel` adds
`panel_release_set_sha256` on success. Error exits `1` (verification/I/O) and
`2` (usage) write one JSON object to stderr with `status: "error"` and `error`.

## Local producer evidence

The directory layout is local to the producer; it adds no catalog fields.
Each `<digest>` below is the lowercase SHA-256 of the named file's exact bytes.
No paths or key identities are selected by the draft beyond those digests.

```text
artifacts/<sha256>
release-sets/<release_set_sha256>.json
test-receipts/<test_receipt_sha256>.json
test-receipts/<test_receipt_sha256>.json.sig
approvals/<approval_sha256>.json
approvals/<approval_sha256>.json.sig
```

- **Artifact**: supply the existing nonempty asset bytes (up to 256 MiB). For
  `build-release.sh` outputs, reuse the digest from `bin/checksums.txt` and
  base64-encode the raw asset `.sig` for a signed entry. For `pack-engine.sh`
  outputs, reuse the asset's `.sha256` and `.sig.b64`. Consume prior output
  only; neither script is invoked. `--binary-pub` is required for signed non-Core
  assets and `--core-pub` for Core assets. Pin these keys outside the evidence;
  the producer verifies both the SHA-256 and any asset signature on the same bytes.
- **Release set**: supply the exact immutable compatibility evidence bytes
  (nonempty, up to 1 MiB). Use an existing manifest as an input to that evidence;
  the producer checks the digest, not the manifest's semantics. The signed test
  receipt attests to the artifact and this specific set, and the owner approves
  the same pair for the requested channel. One set can cover independent panel
  and script assets.
- **Test receipt**: strict UTF-8 JSON with exactly `schema_version: 1`,
  `kind: "test-receipt"`, `result: "pass"`, `expires_at`, and
  `component`, `os`, `arch`, `version`, `commit`, `sha256`, `release_set_sha256`
  copied from the candidate. The detached signature authenticates the exact
  bytes against the independently supplied `--test-pub`. All channels, including
  automatic `dev`, need this binding. A test receipt is channel-independent so
  the same tested bytes can be promoted without rebuilding.
- **Owner approval**: for **each** `beta` or `stable` entry, supply strict UTF-8
  JSON with exactly `schema_version: 1`, `kind: "owner-approval"`,
  `decision: "approve"`, `expires_at`, the same seven candidate fields, plus
  `channel` and `test_receipt_sha256` from the entry. Its signature must verify
  with `--owner-pub`. All three authority keys (publisher, tests, owner) must
  be distinct Ed25519 identities. An approval for beta does not approve stable.

Receipts and approvals are limited to 64 KiB each and use detached raw 64-byte
Ed25519 signatures. The catalog cannot outlive any of them. Missing, expired,
incorrectly signed, or mismatched evidence blocks the entire output. Promotion
changes channel metadata and approval, not the tested asset bytes, SHA-256,
version, commit, or artifact signature. Test execution, trust-key provisioning,
remote publication, CI, and activation are outside this tool.

## Tests

```sh
python3 -I -B tests/test_channel_catalog.py -v
python3 -I -B tests/test_dev_component.py -v
QUANTUM_WRAPPER_AGENT=/path/to/quantum-agent/install.sh \
QUANTUM_WRAPPER_PANEL=/path/to/quantum-panel/install.sh \
python3 -I -B tests/test_channel_bootstrap_integration.py -v
```

Each wrapper belongs to its own repository and is named by its variable
(relative paths resolve from the current directory). A role that is not named,
or whose wrapper has no offline `--verify-only` mode yet, is left out; the test
skips when neither is named. It needs unprivileged Linux (WSL is supported)
with Bash and OpenSSL 3.

Use explicit files for scoped verification; broad discovery can include
cross-repository integration tests. The catalog tests generate ephemeral
independent keys and synthetic data in private temporary directories. No
pre-existing keys, real uploads, downloads, installation, or service changes
are involved.
