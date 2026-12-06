#!/usr/bin/env python3
"""Produce or validate an operator-pinned Quantum v1 channel catalog offline."""

import argparse
import base64
from contextlib import contextmanager, nullcontext
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time


CATALOG_LIMIT = 1024 * 1024
PROOF_LIMIT = 64 * 1024
ARTIFACT_LIMIT = 256 * 1024 * 1024
SIGNATURE_SIZE = 64
PEM_LIMIT = 4096
MAX_ENTRIES = 256
ARCHES = ("amd64", "arm64")
CHANNELS = ("stable", "beta", "dev")
SCRIPTS = {"panel-installer", "agent-installer", "panel-console"}
CORES = {f"core/{core}" for core in (
    "backhaul", "chisel", "ctunnel", "easytier", "frp", "gost", "hysteria", "naive",
    "rathole", "sing-box", "udp2raw", "waterwall", "wireguard", "wstunnel", "xray",
)}
COMPONENTS = SCRIPTS | CORES | {"panel", "agent"}
TUPLE_FIELDS = ("component", "channel", "os", "arch")
CANDIDATE_FIELDS = ("component", "os", "arch", "version", "commit", "sha256", "release_set_sha256")
ENTRY_FIELDS = {*TUPLE_FIELDS, "version", "commit", "name", "url", "sha256",
                "test_receipt_sha256", "release_set_sha256"}
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
DEVICES = {"AUX", "CON", "NUL", "PRN"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}
SHA40 = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
DOWNLOAD = re.compile(r"https://github\.com/Dark-modem/quantum-(?:panel|agent|cores)/releases/download/(.+)")
TIMESTAMP = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})"
                       r"(?:\.([0-9]{1,9}))?(?:Z|\+00:00)")
EPOCH = datetime(1970, 1, 1)
SECOND_NS = 10**9
# SEQUENCE(AlgorithmIdentifier(id-Ed25519, absent parameters), BIT STRING(32 bytes)).
ED25519_SPKI_PREFIX = bytes.fromhex("302a300506032b6570032100")
PUBLIC_PEM = re.compile(rb"-----BEGIN PUBLIC KEY-----\n([A-Za-z0-9+/=\n]+)\n-----END PUBLIC KEY-----\n?")


class CatalogError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, _message):
        raise CatalogError("invalid or missing arguments; see --help", 2)


@contextmanager
def regular_file(path, label):
    problem = f"{label} must be a readable regular file"
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise CatalogError(problem)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise CatalogError(problem)
            yield stream
    except (OSError, ValueError):
        raise CatalogError(problem) from None


def read_bounded(path, limit, label):
    with regular_file(path, label) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise CatalogError(f"{label} exceeds {limit} bytes")
    return data


def raw_signature(path, label):
    data = read_bounded(path, SIGNATURE_SIZE, label)
    if len(data) != SIGNATURE_SIZE:
        raise CatalogError(f"{label} must be 64 raw Ed25519 bytes")
    return data


def decode_canonical_b64(value):
    data = base64.b64decode(value, validate=True)
    if base64.b64encode(data) != value:
        raise ValueError("noncanonical base64")
    return data


def public_key(path, label):
    pem = read_bounded(path, PEM_LIMIT, label).replace(b"\r\n", b"\n")
    match = PUBLIC_PEM.fullmatch(pem)
    try:
        der = decode_canonical_b64(match[1].replace(b"\n", b"")) if match else b""
    except ValueError:
        der = b""
    if len(der) != len(ED25519_SPKI_PREFIX) + 32 or not der.startswith(ED25519_SPKI_PREFIX):
        raise CatalogError(f"{label} must be an Ed25519 SPKI PEM")
    return der


class Crypto:
    """Use fixed OpenSSL arguments and private scratch files, never a shell."""

    def __init__(self, scratch):
        executable = shutil.which("openssl")
        if not executable:
            raise CatalogError("OpenSSL 3 with Ed25519 support is required")
        self.executable = os.path.abspath(executable)
        self.scratch = scratch
        self.message = scratch / "message"
        self.public = scratch / "public.der"
        self.signature = scratch / "signature"

    def run(self, args, error):
        try:
            return subprocess.run(
                [self.executable, "pkeyutl", *args], cwd=self.scratch, timeout=30,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            raise CatalogError(error) from None

    def verify(self, data, signature, key, label):
        self.message.write_bytes(data)
        self.verify_file(self.message, signature, key, label)

    def verify_file(self, message, signature, key, label):
        self.signature.write_bytes(signature)
        self.public.write_bytes(key)
        self.run(["-verify", "-rawin", "-pubin", "-keyform", "DER", "-inkey", self.public,
                  "-in", message, "-sigfile", self.signature], f"{label} did not verify")

    def sign(self, data, private_key):
        # This path is operator-provisioned. Do not copy the private key into scratch
        # or let OpenSSL prompt/log; the resulting signature must match the public pin.
        with regular_file(private_key, "publisher signer") as stream:
            if not 0 < os.fstat(stream.fileno()).st_size <= PEM_LIMIT:
                raise CatalogError("publisher signer must be a bounded private PEM file")
        self.message.write_bytes(data)
        signature = self.run(["-sign", "-rawin", "-keyform", "PEM", "-inkey", private_key,
                              "-passin", "pass:", "-in", self.message], "publisher signer failed")
        if len(signature) != SIGNATURE_SIZE:
            raise CatalogError("publisher signer did not return a raw 64-byte Ed25519 signature")
        return signature


def unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def reject_constant(_value):
    raise ValueError("invalid JSON constant")


def bounded_int(value):
    if len(value) > 20:
        raise ValueError("integer out of range")
    return int(value)


def parse_json(data, label):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_keys,
                          parse_constant=reject_constant, parse_int=bounded_int)
    except (ValueError, RecursionError):
        raise CatalogError(f"{label} must be valid UTF-8 JSON without duplicate keys") from None


def check_fields(value, required, label, optional=()):
    if not isinstance(value, dict):
        raise CatalogError(f"{label} must be an object")
    missing = required - value.keys()
    if missing:
        raise CatalogError(f"{label}.{min(missing)} is required")
    if value.keys() - required - set(optional):
        raise CatalogError(f"{label} has unexpected fields")


def schema_v1(value, label):
    if type(value) is not int or value != 1:
        raise CatalogError(f"{label}.schema_version must be the integer 1")


def expiry(value, label):
    match = TIMESTAMP.fullmatch(value) if isinstance(value, str) else None
    if match:
        try:
            delta = datetime.fromisoformat(match[1]) - EPOCH
        except ValueError:
            match = None
    if not match:
        raise CatalogError(f"{label}.expires_at must be a UTC RFC3339 timestamp")
    instant = (delta.days * 86400 + delta.seconds) * SECOND_NS + int((match[2] or "").ljust(9, "0"))
    if instant <= time.time_ns():
        raise CatalogError(f"{label}.expires_at has expired")
    return instant


def check_string(value, regex, label):
    if not isinstance(value, str) or not regex.fullmatch(value):
        raise CatalogError(f"invalid {label}")


def check_url(value, name, label):
    match = DOWNLOAD.fullmatch(value) if isinstance(value, str) and len(value) <= 2048 else None
    if match:
        tag, sep, asset = re.sub(r"%2[bB]", "+", match[1]).rpartition("/")
        tags = re.sub(r"%2[fF]", "/", tag).split("/")
        if sep and asset == name and all(TOKEN.fullmatch(part) and not part.endswith(".") for part in tags):
            return
    raise CatalogError(f"{label}.url must be an approved GitHub release download for the exact name")


def entry_signature(value, label):
    if isinstance(value, str) and len(value) == 88:
        try:
            raw = decode_canonical_b64(value.encode("ascii"))
            if len(raw) == SIGNATURE_SIZE:
                return raw
        except ValueError:
            pass
    raise CatalogError(f"{label}.signature must be 64 raw Ed25519 bytes in padded base64")


def check_entry(value, label):
    check_fields(value, ENTRY_FIELDS, label, {"signature", "approval_sha256"})
    component = value["component"]
    if not isinstance(component, str) or component not in COMPONENTS:
        raise CatalogError(f"invalid {label}.component")
    if value["channel"] not in CHANNELS or value["os"] != "linux":
        raise CatalogError(f"invalid {label}.channel or {label}.os")
    if value["arch"] not in ARCHES and not (component in SCRIPTS and value["arch"] == "any"):
        raise CatalogError(f"invalid {label}.arch")
    for key, regex in (("version", TOKEN), ("commit", SHA40), ("name", TOKEN), ("sha256", SHA256),
                       ("test_receipt_sha256", SHA256), ("release_set_sha256", SHA256)):
        check_string(value[key], regex, f"{label}.{key}")
    name = value["name"]
    if name.endswith(".") or name.split(".", 1)[0].upper() in DEVICES:
        raise CatalogError(f"invalid {label}.name")
    check_url(value["url"], name, label)
    if component not in SCRIPTS or "signature" in value:
        entry_signature(value.get("signature"), label)
    if value["channel"] == "dev":
        if "approval_sha256" in value:
            raise CatalogError(f"{label}.approval_sha256 is forbidden in dev")
    else:
        check_string(value.get("approval_sha256"), SHA256, f"{label}.approval_sha256")


def parse_catalog(data):
    catalog = parse_json(data, "catalog.json")
    check_fields(catalog, {"schema_version", "generation", "expires_at", "entries"}, "catalog.json")
    schema_v1(catalog["schema_version"], "catalog.json")
    generation = catalog["generation"]
    if type(generation) is not int or not 0 < generation < (1 << 63):
        raise CatalogError("generation must be a positive signed 64-bit integer")
    expires = expiry(catalog["expires_at"], "catalog.json")
    entries = catalog["entries"]
    if not isinstance(entries, list) or len(entries) > MAX_ENTRIES:
        raise CatalogError(f"catalog.json entries must be a list of at most {MAX_ENTRIES} entries")
    indexed = {}
    for index, entry in enumerate(entries):
        label = f"entries[{index}]"
        check_entry(entry, label)
        key = tuple(entry[field] for field in TUPLE_FIELDS)
        if key in indexed:
            raise CatalogError(f"{label} has a duplicate tuple (component, channel, os, arch)")
        indexed[key] = entry
    return generation, expires, indexed


def panel_assembly(indexed, channel, arch):
    if channel not in CHANNELS or arch not in ARCHES:
        raise CatalogError("panel assembly requires a channel and amd64 or arm64", 2)
    sets = set()
    for role in ("panel", "panel-installer", "panel-console"):
        entry = indexed.get((role, channel, "linux", arch))
        if entry is None and role in SCRIPTS:
            entry = indexed.get((role, channel, "linux", "any"))
        if entry is None:
            raise CatalogError(f"panel assembly is missing {role} for the requested channel and platform")
        sets.add(entry["release_set_sha256"])
    if len(sets) != 1:
        raise CatalogError("panel assembly requires identical release_set_sha256 values")
    return sets.pop()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def summary(status, data, generation, indexed):
    return {"status": status, "catalog_sha256": sha256(data), "generation": generation, "entries": len(indexed)}


def validate(args, crypto):
    directory = args.catalog_dir if args.catalog_dir is not None else os.getenv("QUANTUM_CHANNEL_CATALOG_DIR")
    if not directory:
        raise CatalogError("a catalog directory is required (--catalog-dir or QUANTUM_CHANNEL_CATALOG_DIR)", 2)
    root = Path(directory)
    data = read_bounded(root / "catalog.json", CATALOG_LIMIT, "catalog.json")
    signature = raw_signature(root / "catalog.json.sig", "catalog signature")
    key = public_key(root / "publisher.pem", "publisher.pem")
    crypto.verify(data, signature, key, "catalog signature")
    generation, _, indexed = parse_catalog(data)
    report = summary("validated", data, generation, indexed)
    if args.assemble_panel is not None:
        report["panel_release_set_sha256"] = panel_assembly(indexed, *args.assemble_panel)
    return report


def verify_attestation(root, digest, key, expected, expires, crypto, label):
    path = root / f"{digest}.json"
    data = read_bounded(path, PROOF_LIMIT, label)
    if sha256(data) != digest:
        raise CatalogError(f"{label} SHA-256 mismatch")
    signature = raw_signature(path.with_suffix(".json.sig"), f"{label} signature")
    crypto.verify(data, signature, key, f"{label} signature")
    record = parse_json(data, label)
    check_fields(record, {"schema_version", "expires_at", *expected}, label)
    schema_v1(record["schema_version"], label)
    if expiry(record["expires_at"], label) < expires:
        raise CatalogError(f"{label}.expires_at is earlier than catalog expiry")
    for field, value in expected.items():
        if record[field] != value:
            raise CatalogError(f"{label}.{field} does not match the required value")


def verify_artifact(path, entry, key, crypto, label):
    needs_signature = "signature" in entry
    if needs_signature and key is None:
        raise CatalogError(f"{label} needs an independently supplied artifact public key")
    digest = hashlib.sha256()
    size = 0
    with regular_file(path, f"{label} artifact") as source:
        if os.fstat(source.fileno()).st_size > ARTIFACT_LIMIT:
            raise CatalogError(f"{label} artifact exceeds {ARTIFACT_LIMIT} bytes")
        with (crypto.message.open("wb") if needs_signature else nullcontext()) as snapshot:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                size += len(chunk)
                if size > ARTIFACT_LIMIT:
                    raise CatalogError(f"{label} artifact exceeds {ARTIFACT_LIMIT} bytes")
                digest.update(chunk)
                if snapshot is not None:
                    snapshot.write(chunk)
    if not size or digest.hexdigest() != entry["sha256"]:
        raise CatalogError(f"{label} artifact SHA-256 mismatch or empty artifact")
    if needs_signature:
        # The signature sees the same bytes that were hashed, even if the source moves.
        crypto.verify_file(crypto.message, entry_signature(entry["signature"], label), key,
                           f"{label} artifact signature")


def verify_evidence(args, entries, publisher, expires, crypto):
    root = Path(args.evidence_dir)
    test_key = public_key(Path(args.test_pub), "test public key")
    if test_key == publisher:
        raise CatalogError("test public key must be distinct from the publisher public key")
    owner_key = None
    if any(entry["channel"] != "dev" for entry in entries):
        if not args.owner_pub:
            raise CatalogError("beta and stable require an independently supplied owner public key")
        owner_key = public_key(Path(args.owner_pub), "owner public key")
        if owner_key in (publisher, test_key):
            raise CatalogError("owner public key must be distinct from the publisher and test public keys")
    binary_key = public_key(Path(args.binary_pub), "binary artifact public key") if args.binary_pub else None
    core_key = public_key(Path(args.core_pub), "core artifact public key") if args.core_pub else None
    checked_sets = set()
    for index, entry in enumerate(entries):
        label = f"entries[{index}]"
        set_hash = entry["release_set_sha256"]
        if set_hash not in checked_sets:
            data = read_bounded(root / "release-sets" / f"{set_hash}.json", CATALOG_LIMIT, f"{label} release set")
            if not data or sha256(data) != set_hash:
                raise CatalogError(f"{label} release set SHA-256 mismatch or empty release set")
            checked_sets.add(set_hash)
        candidate = {field: entry[field] for field in CANDIDATE_FIELDS}
        receipt_hash = entry["test_receipt_sha256"]
        verify_attestation(root / "test-receipts", receipt_hash, test_key,
                           {"kind": "test-receipt", "result": "pass", **candidate},
                           expires, crypto, f"{label} test receipt")
        if entry["channel"] != "dev":
            verify_attestation(root / "approvals", entry["approval_sha256"], owner_key,
                               {"kind": "owner-approval", "decision": "approve", **candidate,
                                "channel": entry["channel"], "test_receipt_sha256": receipt_hash},
                               expires, crypto, f"{label} owner approval")
        artifact_key = core_key if entry["component"] in CORES else binary_key
        verify_artifact(root / "artifacts" / entry["sha256"], entry, artifact_key, crypto, label)


def write_new_pair(directory, data, signature):
    # No key is written, and an already provisioned directory is never replaced.
    try:
        directory.mkdir()
    except FileExistsError:
        raise CatalogError("output directory already exists; choose a new directory") from None
    created = []
    try:
        # A reader cannot see a valid pair before both writes finish.
        for name, value in (("catalog.json.sig", signature), ("catalog.json", data)):
            path = directory / name
            with path.open("xb") as stream:
                created.append(path)
                stream.write(value)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        directory.rmdir()
        raise


def produce(args, crypto):
    data = read_bounded(Path(args.draft), CATALOG_LIMIT, "catalog draft")
    generation, expires, indexed = parse_catalog(data)
    publisher = public_key(Path(args.publisher_pub), "publisher public key")
    verify_evidence(args, indexed.values(), publisher, expires, crypto)
    signature = crypto.sign(data, Path(args.publisher_key).absolute())
    crypto.verify(data, signature, publisher, "catalog signature")
    if expires <= time.time_ns():
        raise CatalogError("catalog.json.expires_at has expired")
    write_new_pair(Path(args.output_dir), data, signature)
    return summary("produced", data, generation, indexed)


def arguments():
    parser = Parser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verifier = commands.add_parser("validate", help="verify the catalog with its operator-provisioned publisher.pem")
    verifier.add_argument("--catalog-dir", help="defaults to QUANTUM_CHANNEL_CATALOG_DIR")
    verifier.add_argument("--assemble-panel", nargs=2, metavar=("CHANNEL", "ARCH"),
                          help="also check panel/installer/console compatibility; does not install anything")
    verifier.set_defaults(handler=validate)
    producer = commands.add_parser("produce", help="check local evidence and sign the exact draft bytes")
    producer.add_argument("--draft", required=True, help="v1 catalog JSON to verify and sign verbatim")
    producer.add_argument("--evidence-dir", required=True, help="directory of content-addressed local evidence")
    producer.add_argument("--publisher-key", required=True, help="local publisher private PEM path")
    producer.add_argument("--publisher-pub", required=True, help="independently pinned publisher SPKI PEM")
    producer.add_argument("--test-pub", required=True, help="independently pinned test authority SPKI PEM")
    producer.add_argument("--owner-pub", help="independent owner SPKI PEM; required for beta or stable")
    producer.add_argument("--binary-pub", help="trusted artifact SPKI PEM for panel, agent and signed scripts")
    producer.add_argument("--core-pub", help="trusted artifact SPKI PEM for cores")
    producer.add_argument("--output-dir", required=True, help="new directory for catalog.json and its raw signature")
    producer.set_defaults(handler=produce)
    return parser.parse_args()


def main():
    try:
        args = arguments()
        with tempfile.TemporaryDirectory(prefix="quantum-channel-") as tmp:
            report = args.handler(args, Crypto(Path(tmp)))
    except (CatalogError, OSError) as error:
        message = str(error) if isinstance(error, CatalogError) else "local catalog I/O failed"
        print(json.dumps({"status": "error", "error": message}), file=sys.stderr)
        return error.code if isinstance(error, CatalogError) else 1
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
