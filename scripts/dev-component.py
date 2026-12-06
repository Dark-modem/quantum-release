#!/usr/bin/env python3
"""Stage an unsigned Core Dev candidate from an already-produced local pack."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys


RECEIPT = "test-receipt.json"


class CandidateError(Exception):
    pass


def regular_file(path):
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise CandidateError("pack and receipt inputs must be regular files")
    stream = os.fdopen(os.open(path, flags), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise CandidateError("pack and receipt inputs must be regular files")
    return stream


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def check_receipt(path, identity):
    limit = 64 * 1024
    with regular_file(path) as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise CandidateError("test receipt exceeds 64 KiB")
    try:
        receipt = json.loads(raw, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        raise CandidateError("invalid test receipt JSON") from None
    if (not isinstance(receipt, dict) or set(receipt) != {*identity, "tests"}
            or any(receipt[key] != value for key, value in identity.items())):
        raise CandidateError("receipt identity mismatch")
    tests = receipt["tests"]
    if not isinstance(tests, list) or not tests:
        raise CandidateError("receipt must record tests")
    names = set()
    for test in tests:
        if (not isinstance(test, dict) or set(test) != {"name", "result"}
                or not isinstance(test["name"], str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]{0,127}", test["name"])
                or test["result"] not in ("pass", "fail", "skip") or test["name"] in names):
            raise CandidateError("invalid test result")
        names.add(test["name"])
    return raw


def stage(args):
    for field, pattern in (("engine", r"[a-z0-9]+(?:-[a-z0-9]+)*"),
                           ("version", r"v?[0-9][0-9A-Za-z._+-]{0,95}"),
                           ("commit", r"(?!0{40}$)[0-9a-f]{40}"),
                           ("sha256", r"[0-9a-f]{64}")):
        if not re.fullmatch(pattern, getattr(args, field)):
            raise CandidateError(f"invalid --{field}; supply an exact pinned value")
    name = f"{args.engine}-{args.version}-linux-{args.arch}.tar.gz"
    if args.pack.name != name:
        raise CandidateError("pack name mismatch; expected the pinned pack-engine basename")
    identity = {"component": f"core/{args.engine}", "os": "linux", "arch": args.arch,
                "version": args.version, "commit": args.commit, "sha256": args.sha256}
    proof = check_receipt(args.receipt, identity)
    manifest = {
        "schema": "quantum.dev-candidate/v1", "channel": "dev", "role": "cores",
        **identity, "name": name, "signature": "unsigned", "install_ready": False,
        "evidence": {"kind": "supplied-test-receipt", "name": RECEIPT,
                     "sha256": hashlib.sha256(proof).hexdigest()},
    }
    try:
        args.out.mkdir(mode=0o700)
    except FileExistsError:
        raise CandidateError("output already exists") from None
    try:
        digest = hashlib.sha256()
        with regular_file(args.pack) as source, (args.out / name).open("xb") as dest:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                dest.write(chunk)
        if digest.hexdigest() != args.sha256:
            raise CandidateError("pack SHA-256 mismatch")
        (args.out / RECEIPT).write_bytes(proof)
        # The manifest is written only after the pack and exact supplied receipt are present.
        (args.out / "manifest.json").write_bytes((json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    except (CandidateError, OSError, KeyboardInterrupt):
        shutil.rmtree(args.out, ignore_errors=True)
        raise


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Receipt JSON must match component (core/<engine>), os (linux), arch, version, "
               "commit and sha256, with a nonempty tests array of {name, result} records "
               "(pass, fail or skip). Results are supplied, not authenticated or rerun. "
               "Packs are not extracted or executed; no signature is added or trusted.")
    parser.add_argument("--engine", required=True)
    parser.add_argument("--version", required=True, help="exact version in the pack filename")
    parser.add_argument("--commit", required=True, help="full pinned source or ledger commit SHA")
    parser.add_argument("--arch", required=True, choices=("amd64", "arm64"))
    parser.add_argument("--sha256", required=True, help="independently pinned expected pack SHA-256")
    parser.add_argument("--pack", required=True, type=Path, help="existing pack-engine .tar.gz bytes")
    parser.add_argument("--receipt", required=True, type=Path, help="existing recorded test-receipt JSON")
    parser.add_argument("--out", required=True, type=Path, help="new candidate directory")
    try:
        stage(parser.parse_args())
    except (CandidateError, OSError) as exc:
        print(f"error: {exc if isinstance(exc, CandidateError) else 'local file I/O failed'}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
