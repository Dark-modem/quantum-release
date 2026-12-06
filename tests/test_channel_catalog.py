"""Hermetic catalog CLI tests; all bytes and signing keys are temporary fixtures."""

import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CLI = Path(__file__).resolve().parents[1] / "scripts" / "channel-catalog.py"
FUTURE = "2099-01-02T03:04:05Z"
PAST = "2000-01-02T03:04:05Z"
ORIGIN = "https://github.com/Dark-modem/quantum-panel/releases/download"
SET_HASH = "3" * 64


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, indent=1) + "\n").encode("utf-8")


def entry(component="panel", channel="dev", arch="amd64", **changes):
    name = component.replace("/", "-")
    value = {
        "component": component, "channel": channel, "os": "linux", "arch": arch,
        "version": "v1.2.3-rc.1+4", "commit": "a" * 40,
        "name": name, "url": f"{ORIGIN}/v1.2.3/{name}", "sha256": "b" * 64,
        "test_receipt_sha256": "2" * 64, "release_set_sha256": SET_HASH,
    }
    if component in {"panel", "agent"} or component.startswith("core/"):
        value["signature"] = base64.b64encode(bytes(64)).decode("ascii")
    if channel != "dev":
        value["approval_sha256"] = "4" * 64
    return value | changes


def catalog(*entries, **changes):
    return {"schema_version": 1, "generation": 7, "expires_at": FUTURE,
            "entries": list(entries)} | changes


class CatalogFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.openssl = shutil.which("openssl")
        if cls.openssl is None:
            raise RuntimeError("tests require OpenSSL 3 with Ed25519")
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.keys = Path(tmp.name)
        for role, algorithm in cls.key_algorithms.items():
            cls.private(role).write_bytes(cls.crypto("genpkey", "-algorithm", algorithm))
            cls.public(role).write_bytes(cls.crypto("pkey", "-in", cls.private(role), "-pubout"))

    @classmethod
    def private(cls, role):
        return cls.keys / f"{role}.key"

    @classmethod
    def public(cls, role):
        return cls.keys / f"{role}.pem"

    @classmethod
    def crypto(cls, *args):
        return subprocess.run(
            [cls.openssl, *map(str, args)], stdin=subprocess.DEVNULL,
            capture_output=True, timeout=10, check=True,
        ).stdout

    def setUp(self):
        # Fail clearly in the first RED run rather than in every subtest.
        self.assertTrue(CLI.is_file(), "catalog CLI is not implemented yet")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.installed = self.tmp / "catalog"
        self.installed.mkdir()
        self.pair = self.installed / "catalog.json"
        self.detached = self.installed / "catalog.json.sig"
        self.pin = self.installed / "publisher.pem"
        shutil.copyfile(self.public("publisher"), self.pin)

    def sign(self, path, role="publisher"):
        return self.crypto("pkeyutl", "-sign", "-rawin", "-inkey", self.private(role), "-in", path)

    def install_fixture(self, data, role="publisher"):
        if not isinstance(data, bytes):
            data = json_bytes(data)
        self.pair.write_bytes(data)
        self.detached.write_bytes(self.sign(self.pair, role))
        return data

    def run_cli(self, *args, catalog_dir=None):
        env = os.environ.copy()
        env.pop("QUANTUM_CHANNEL_CATALOG_DIR", None)
        if catalog_dir is not None:
            env["QUANTUM_CHANNEL_CATALOG_DIR"] = str(catalog_dir)
        return subprocess.run(
            [sys.executable, "-I", "-B", str(CLI), *map(str, args)],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
            env=env, timeout=15, check=False,
        )

    def assert_ok(self, result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def assert_rejected(self, result, reason, code=1):
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        self.assertIn(reason, json.loads(result.stderr)["error"])
        self.assertNotIn(str(self.tmp), result.stderr)
        self.assertNotIn(str(self.keys), result.stderr)
        self.assertNotIn("PRIVATE KEY", result.stderr)


class ValidateTests(CatalogFixture):
    key_algorithms = {"publisher": "ED25519", "untrusted": "ED25519", "wrong-algorithm": "X25519"}

    def validate(self, *args):
        return self.run_cli("validate", "--catalog-dir", self.installed, *args)

    def assert_invalid(self, data, reason):
        self.install_fixture(data)
        self.assert_rejected(self.validate(), reason)

    def test_validates_exact_bytes_with_operator_provisioned_key_from_env(self):
        data = json_bytes(catalog(entry())).replace(b"\n", b"\r\n")
        self.install_fixture(data)
        report = self.assert_ok(self.run_cli("validate", catalog_dir=self.installed))
        self.assertEqual(report, {"status": "validated", "generation": 7, "entries": 1,
                                  "catalog_sha256": digest(data)})
        self.assertEqual(self.pair.read_bytes(), data)
        self.assertEqual(len(self.detached.read_bytes()), 64)

    def test_requires_configured_directory_and_separate_publisher_pin(self):
        self.install_fixture(catalog(entry()))
        self.assert_rejected(self.run_cli("validate"), "catalog directory", code=2)
        self.pin.unlink()
        self.assert_rejected(self.validate(), "publisher.pem")

    def test_rejects_exact_byte_tampering_even_if_json_is_equivalent(self):
        data = self.install_fixture(catalog(entry()))
        self.pair.write_bytes(data + b" ")
        self.assert_rejected(self.validate(), "catalog signature")

    def test_rejects_base64_or_truncated_detached_catalog_signature(self):
        self.install_fixture(catalog(entry()))
        signature = self.detached.read_bytes()
        for changed in (base64.b64encode(signature), signature[:-1], signature + b"\n"):
            with self.subTest(length=len(changed)):
                self.detached.write_bytes(changed)
                self.assert_rejected(self.validate(), "catalog signature")

    def test_rejects_a_valid_signature_from_a_different_key(self):
        self.install_fixture(catalog(entry()), role="untrusted")
        self.assert_rejected(self.validate(), "catalog signature")

    def test_requires_single_ed25519_spki_pem(self):
        self.install_fixture(catalog(entry()))
        original = self.pin.read_bytes()
        for changed in (self.public("wrong-algorithm").read_bytes(), original * 2,
                        self.private("publisher").read_bytes()):
            with self.subTest():
                self.pin.write_bytes(changed)
                self.assert_rejected(self.validate(), "publisher.pem must be an Ed25519 SPKI PEM")

    def test_rejects_non_utf8_bom_duplicate_keys_and_nonfinite_json(self):
        valid = json_bytes(catalog(entry()))
        for data in (b"\xff" + valid, b"\xef\xbb\xbf" + valid,
                     valid.replace(b'"generation": 7', b'"generation": 7, "generation": 8'),
                     valid.replace(b'"os": "linux"', b'"os": "linux", "os": "linux"'),
                     valid.replace(b'"generation": 7', b'"generation": NaN')):
            with self.subTest():
                self.assert_invalid(data, "UTF-8 JSON")

    def test_strict_root_schema_types_and_generation_range(self):
        bad = (({"schema_version": True}, "schema_version"), ({"schema_version": 2}, "schema_version"),
               ({"generation": 0}, "generation"), ({"generation": 7.0}, "generation"),
               ({"generation": "7"}, "generation"), ({"generation": True}, "generation"),
               ({"generation": 1 << 63}, "generation"), ({"entries": {}}, "entries"),
               ({"surprise": 1}, "unexpected fields"))
        for change, reason in bad:
            with self.subTest(change=change):
                self.assert_invalid(catalog(entry(), **change), reason)

    def test_requires_future_utc_rfc3339_expiry(self):
        for invalid in (PAST, "2099-02-30T00:00:00Z", "2099-01-02T03:04:05+01:00",
                        "2099-01-02T03:04:05-00:00", "2099-01-02 03:04:05Z",
                        "2099-01-02T03:04:05", 4070908800):
            with self.subTest(invalid=invalid):
                self.assert_invalid(catalog(entry(), expires_at=invalid), "expires_at")
        self.install_fixture(catalog(expires_at="2099-01-02T03:04:05.123456789+00:00"))
        self.assertEqual(self.assert_ok(self.validate())["entries"], 0)

    def test_bounds_catalog_bytes_and_entry_count(self):
        self.assert_invalid(json_bytes(catalog()) + b" " * (1024 * 1024), "catalog.json exceeds")
        self.assert_invalid(catalog(*[entry()] * 257), "at most 256 entries")

    def test_entry_selection_tuple_is_unique_even_across_versions_and_commits(self):
        self.assert_invalid(catalog(entry(), entry(version="v9", commit="1" * 40)), "duplicate tuple")
        self.install_fixture(catalog(entry(), entry(arch="arm64"), entry(channel="beta")))
        self.assertEqual(self.assert_ok(self.validate())["entries"], 3)

    def test_rejects_unknown_roles_platforms_and_core_aliases(self):
        bad = (entry("protocol"), entry("core/unknown"), entry("core/singbox"), entry("core/../xray"),
               entry(arch="any"), entry("core/xray", arch="any"), entry(os="darwin"),
               entry(channel="latest"), entry(channel=[]), entry(arch=None))
        for value in bad:
            with self.subTest(value=value):
                self.assert_invalid(catalog(value), "entries[0]")
        self.install_fixture(catalog(entry("core/sing-box", arch="arm64"),
                                     entry("agent-installer", arch="any"), entry("agent")))
        self.assertEqual(self.assert_ok(self.validate())["entries"], 3)

    def test_safe_identifiers_and_exact_lowercase_digests(self):
        bad = ({"name": "../panel"}, {"name": "panel\\asset"}, {"name": "panel."}, {"name": "CON.txt"},
               {"version": "v1 $unsafe"}, {"version": "v" * 129}, {"version": 1},
               {"commit": "A" * 40}, {"commit": "a" * 39}, {"sha256": "G" * 64},
               {"test_receipt_sha256": "1" * 63}, {"release_set_sha256": None})
        for change in bad:
            with self.subTest(change=change):
                self.assert_invalid(catalog(entry(**change)), next(iter(change)))

    def test_url_is_a_project_github_release_download_for_this_basename(self):
        bad = [f"{ORIGIN}/v1.2.3/other", f"{ORIGIN}/v1.2.3/panel?token=untrusted",
               f"{ORIGIN}/v1.2.3/panel#frag", f"{ORIGIN}/v1.2.3/panel\n",
               f"{ORIGIN}/%2e%2e/panel", f"{ORIGIN}/v1.2.3%5cother/panel", f"{ORIGIN}//panel",
               ORIGIN.replace("https://", "http://") + "/v1/panel",
               ORIGIN.replace("github.com", "github.com:443") + "/v1/panel",
               ORIGIN.replace("github.com", "github.com@untrusted.example") + "/v1/panel",
               ORIGIN.replace("github.com", "github.com.untrusted.example") + "/v1/panel",
               ORIGIN.replace("github.com", "release-assets.githubusercontent.com") + "/v1/panel",
               ORIGIN.replace("Dark-modem", "unapproved") + "/v1/panel",
               ORIGIN.replace("/releases/download", "/releases/latest/download") + "/panel"]
        for url in bad:
            with self.subTest(url=url):
                self.assert_invalid(catalog(entry(url=url)), ".url")
        name = "panel+preview"
        self.install_fixture(catalog(entry(name=name, url=f"{ORIGIN}/panel%2Fv1.2.3/panel%2Bpreview")))
        self.assert_ok(self.validate())

    def test_binary_signatures_are_required_and_use_canonical_padded_base64(self):
        panel = entry()
        raw = panel.pop("signature")
        self.assert_invalid(catalog(panel), "signature")
        for invalid in (raw.rstrip("="), raw[:-3] + "B==", raw + "\n", base64.b64encode(bytes(63)).decode(), None):
            with self.subTest(invalid=invalid):
                self.assert_invalid(catalog(entry(signature=invalid)), "signature")
        self.install_fixture(catalog(entry("panel-console", arch="any", signature=raw)))
        self.assert_ok(self.validate())

    def test_approval_digest_is_required_for_beta_and_stable_and_forbidden_for_dev(self):
        for channel in ("beta", "stable"):
            with self.subTest(channel=channel):
                value = entry(channel=channel)
                del value["approval_sha256"]
                self.assert_invalid(catalog(value), "approval_sha256")
                self.assert_invalid(catalog(entry(channel=channel, approval_sha256="A" * 64)), "approval_sha256")
        self.assert_invalid(catalog(entry(approval_sha256=None)), "approval_sha256")

    def test_assembly_accepts_independent_versions_with_same_set_and_any_scripts(self):
        data = catalog(entry(channel="beta", arch="arm64"),
                       entry("panel-installer", "beta", "any", version="v7"),
                       entry("panel-console", "beta", "any", version="v2"))
        self.install_fixture(data)
        report = self.assert_ok(self.validate("--assemble-panel", "beta", "arm64"))
        self.assertEqual(report["panel_release_set_sha256"], SET_HASH)

    def test_assembly_does_not_mix_sets_or_fall_back_to_any_over_an_exact_row(self):
        data = catalog(entry(), entry("panel-installer", arch="any"), entry("panel-console", arch="any"),
                       entry("panel-installer", release_set_sha256="5" * 64))
        self.install_fixture(data)
        self.assert_ok(self.validate())  # Independent catalog entries can exist without forming a set.
        self.assert_rejected(self.validate("--assemble-panel", "dev", "amd64"), "release_set_sha256")

    def test_assembly_never_falls_back_to_a_different_channel_or_binary_arch(self):
        self.install_fixture(catalog(entry(), entry("panel-installer", "beta", "any"),
                                     entry("panel-console", arch="any")))
        self.assert_rejected(self.validate("--assemble-panel", "dev", "amd64"), "panel-installer")
        self.assert_rejected(self.validate("--assemble-panel", "dev", "arm64"), "panel assembly")


class ProduceTests(CatalogFixture):
    key_algorithms = dict.fromkeys(("publisher", "owner", "test", "binary", "core"), "ED25519")
    binding_fields = ("component", "os", "arch", "commit", "version", "sha256", "release_set_sha256")

    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_cli("produce", "--help").returncode, 0, "producer CLI is not implemented yet")
        self.evidence = self.tmp / "evidence"
        self.out = self.tmp / "new-catalog"
        self.draft = self.tmp / "draft.json"
        for directory in ("artifacts", "release-sets", "test-receipts", "approvals"):
            (self.evidence / directory).mkdir(parents=True)
        # Synthetic bytes playing the role of an existing release manifest.
        manifest = b'{"manifest_version":1,"release":"v1.2.3"}\r\n'
        self.set_hash = digest(manifest)
        self.set_path = self.evidence / "release-sets" / f"{self.set_hash}.json"
        self.set_path.write_bytes(manifest)

    def asset(self, candidate):
        return self.evidence / "artifacts" / candidate["sha256"]

    def document(self, folder, sha):
        path = self.evidence / folder / f"{sha}.json"
        return path, path.with_suffix(".json.sig")

    def attestation(self, folder, signer, candidate, **fields):
        record = {key: candidate[key] for key in self.binding_fields}
        data = json_bytes({"schema_version": 1, "expires_at": FUTURE, **record} | fields)
        sha = digest(data)
        path, signature = self.document(folder, sha)
        path.write_bytes(data)
        signature.write_bytes(self.sign(path, signer))
        return sha

    def receipt(self, candidate, signer="test", **changes):
        fields = {"kind": "test-receipt", "result": "pass"} | changes
        return self.attestation("test-receipts", signer, candidate, **fields)

    def approve(self, candidate, signer="owner", **changes):
        fields = {
            "kind": "owner-approval", "decision": "approve", "channel": candidate["channel"],
            "test_receipt_sha256": candidate["test_receipt_sha256"],
        } | changes
        approval = self.attestation("approvals", signer, candidate, **fields)
        return candidate | {"approval_sha256": approval}

    def candidate(self, component="panel", channel="dev", arch="amd64"):
        value = entry(component, channel, arch, release_set_sha256=self.set_hash)
        # The real tool must not execute even script-shaped input.
        payload = b"#!/bin/sh\r\nexit 117\r\n# " + f"{component}/{arch}".encode("ascii")
        value["sha256"] = digest(payload)
        path = self.asset(value)
        path.write_bytes(payload)
        if "signature" in value:
            signer = "core" if component.startswith("core/") else "binary"
            value["signature"] = base64.b64encode(self.sign(path, signer)).decode("ascii")
        value["test_receipt_sha256"] = self.receipt(value)
        return value

    def produce(self, *entries, **changes):
        # Exercise exact CRLF bytes, not a reserialization of the input.
        self.draft.write_bytes(json_bytes(catalog(*entries)).replace(b"\n", b"\r\n"))
        flags = {
            "draft": self.draft, "evidence_dir": self.evidence, "output_dir": self.out,
            "publisher_key": self.private("publisher"), "publisher_pub": self.public("publisher"),
            "test_pub": self.public("test"), "owner_pub": self.public("owner"),
            "binary_pub": self.public("binary"), "core_pub": self.public("core"),
        } | changes
        return self.run_cli("produce", *[arg for key, value in flags.items() if value is not None
                                         for arg in ("--" + key.replace("_", "-"), value)])

    def assert_no_output(self, result, reason):
        self.assert_rejected(result, reason)
        self.assertFalse(self.out.exists())

    def test_dev_produces_only_exact_pair_after_verified_receipt(self):
        candidate = self.candidate()
        before = self.asset(candidate).read_bytes()
        report = self.assert_ok(self.produce(candidate, owner_pub=None, core_pub=None))
        self.assertEqual({path.name for path in self.out.iterdir()}, {"catalog.json", "catalog.json.sig"})
        pair, sig = self.out / "catalog.json", self.out / "catalog.json.sig"
        self.assertEqual(pair.read_bytes(), self.draft.read_bytes())
        self.assertEqual(len(sig.read_bytes()), 64)
        self.assertEqual(report, {"status": "produced", "entries": 1, "generation": 7,
                                  "catalog_sha256": digest(self.draft.read_bytes())})
        self.crypto("pkeyutl", "-verify", "-rawin", "-pubin", "-inkey", self.public("publisher"),
                    "-in", pair, "-sigfile", sig)
        shutil.copyfile(self.public("publisher"), self.out / "publisher.pem")
        self.assert_ok(self.run_cli("validate", catalog_dir=self.out))
        self.assertEqual(self.asset(candidate).read_bytes(), before)

    def test_promotions_bind_same_core_bytes_to_separate_owner_approvals(self):
        dev = self.candidate("core/xray", arch="arm64")
        beta = self.approve(dev | {"channel": "beta"})
        stable = self.approve(dev | {"channel": "stable"})
        console = self.approve(self.candidate("panel-console", "stable", "any"))
        before = {path: path.read_bytes() for path in self.evidence.rglob("*") if path.is_file()}
        self.assertEqual(self.assert_ok(self.produce(dev, beta, stable, console, binary_pub=None))["entries"], 4)
        self.assertNotEqual(beta["approval_sha256"], stable["approval_sha256"])
        for field in ("sha256", "signature", "test_receipt_sha256", "release_set_sha256", "version", "commit"):
            self.assertEqual([beta[field], stable[field]], [dev[field]] * 2)
        self.assertEqual({path: path.read_bytes() for path in self.evidence.rglob("*") if path.is_file()}, before)

    def test_dev_rejects_missing_receipt_and_missing_receipt_signature(self):
        candidate = self.candidate()
        record, signature = self.document("test-receipts", candidate["test_receipt_sha256"])
        signature.unlink()
        self.assert_no_output(self.produce(candidate), "test receipt signature")
        record.unlink()
        self.assert_no_output(self.produce(candidate), "test receipt")

    def test_dev_rejects_test_receipt_signed_by_wrong_key(self):
        candidate = self.candidate()
        candidate["test_receipt_sha256"] = self.receipt(candidate, signer="publisher")
        self.assert_no_output(self.produce(candidate), "test receipt signature did not verify")

    def test_dev_rejects_tampered_test_receipt_bytes(self):
        candidate = self.candidate()
        record, _ = self.document("test-receipts", candidate["test_receipt_sha256"])
        record.write_bytes(record.read_bytes() + b" ")
        self.assert_no_output(self.produce(candidate), "test receipt SHA-256 mismatch")

    def test_rejects_stale_test_receipt_or_catalog_that_outlives_it(self):
        candidate = self.candidate()
        for stale in (PAST, "2098-01-02T03:04:05Z"):
            with self.subTest(expiry=stale):
                candidate["test_receipt_sha256"] = self.receipt(candidate, expires_at=stale)
                self.assert_no_output(self.produce(candidate), "test receipt.expires_at")

    def test_dev_rejects_signed_receipts_without_passing_result(self):
        candidate = self.candidate()
        for status in ("fail", "skip", True):
            with self.subTest(status=status):
                candidate["test_receipt_sha256"] = self.receipt(candidate, result=status)
                self.assert_no_output(self.produce(candidate), "test receipt.result")

    def test_dev_receipt_is_pinned_to_candidate_and_release_set(self):
        candidate = self.candidate()
        mismatches = {"component": "agent", "os": "other", "arch": "arm64", "version": "v2", "commit": "0" * 40,
                      "sha256": "0" * 64, "release_set_sha256": "0" * 64}
        for field, value in mismatches.items():
            with self.subTest(field=field):
                candidate["test_receipt_sha256"] = self.receipt(candidate, **{field: value})
                self.assert_no_output(self.produce(candidate), f"test receipt.{field} does not match")

    def test_requires_independently_pinned_test_authority(self):
        candidate = self.candidate()
        self.assert_no_output(self.produce(candidate, test_pub=self.public("publisher")),
                              "test public key must be distinct")

    def test_release_set_bytes_must_be_supplied_and_match_the_hash(self):
        candidate = self.candidate("panel-installer", arch="any")
        self.set_path.unlink()
        self.assert_no_output(self.produce(candidate), "release set")
        self.set_path.write_bytes(b"{}")
        self.assert_no_output(self.produce(candidate), "release set SHA-256 mismatch")

    def test_requires_exact_local_artifact_bytes_even_for_unsigned_scripts(self):
        candidate = self.candidate("agent-installer", arch="any")
        asset = self.asset(candidate)
        asset.unlink()
        self.assert_no_output(self.produce(candidate), "artifact")
        asset.write_bytes(b"changed on disk")
        self.assert_no_output(self.produce(candidate), "artifact SHA-256 mismatch")

    def test_rejects_shape_valid_artifact_signature_that_does_not_verify(self):
        candidate = self.candidate()
        signature = self.sign(self.asset(candidate), "publisher")
        candidate["signature"] = base64.b64encode(signature).decode("ascii")
        self.assert_no_output(self.produce(candidate), "artifact signature did not verify")

    def test_pins_are_required_for_binary_and_core_signature_verification(self):
        for component, flag in (("agent", "binary_pub"), ("core/xray", "core_pub")):
            with self.subTest(component=component):
                self.assert_no_output(self.produce(self.candidate(component), **{flag: None}), "artifact public key")

    def test_requires_one_owner_record_per_gated_entry_not_per_catalog(self):
        approved = self.approve(self.candidate(channel="beta"))
        second = self.candidate(channel="stable", arch="arm64")
        self.assert_no_output(self.produce(approved, second), "entries[1] owner approval")

    def test_requires_owner_public_key_when_producing_beta_or_stable(self):
        for channel in ("beta", "stable"):
            with self.subTest(channel=channel):
                approved = self.approve(self.candidate(channel=channel))
                self.assert_no_output(self.produce(approved, owner_pub=None), "owner public key")

    def test_owner_key_must_be_distinct_by_identity_not_file_or_pem_wrap(self):
        alias = self.tmp / "claimed-owner.pem"
        header, *body, footer = self.public("publisher").read_bytes().splitlines()
        encoded = b"".join(body)
        alias.write_bytes(b"\r\n".join((header, encoded[:32], encoded[32:], footer, b"")))
        approved = self.approve(self.candidate(channel="beta"), signer="publisher")
        self.assert_no_output(self.produce(approved, owner_pub=alias), "owner public key must be distinct")
        approved = self.approve(self.candidate(channel="beta"), signer="test")
        self.assert_no_output(self.produce(approved, owner_pub=self.public("test")), "owner public key must be distinct")

    def test_rejects_approval_signed_by_any_key_but_the_pinned_owner(self):
        approved = self.approve(self.candidate(channel="stable"), signer="publisher")
        self.assert_no_output(self.produce(approved), "owner approval signature did not verify")

    def test_owner_approval_binds_channel_role_platform_candidate_and_both_evidence_hashes(self):
        candidate = self.candidate(channel="stable")
        mismatches = {"channel": "beta", "component": "agent", "os": "other", "arch": "arm64", "version": "v2",
                      "commit": "0" * 40, "sha256": "0" * 64, "test_receipt_sha256": "0" * 64,
                      "release_set_sha256": "0" * 64}
        for field, value in mismatches.items():
            with self.subTest(field=field):
                approved = self.approve(candidate, **{field: value})
                self.assert_no_output(self.produce(approved), f"owner approval.{field} does not match")

    def test_owner_approval_must_be_current_and_cover_catalog_expiry(self):
        candidate = self.candidate(channel="beta")
        for stale in (PAST, "2098-01-02T03:04:05Z"):
            with self.subTest(expiry=stale):
                approved = self.approve(candidate, expires_at=stale)
                self.assert_no_output(self.produce(approved), "owner approval.expires_at")

    def test_owner_approval_must_be_an_affirmative_v1_approval(self):
        candidate = self.candidate(channel="beta")
        for changes in ({"decision": "reject"}, {"schema_version": True}, {"kind": "other"}):
            with self.subTest(changes=changes):
                self.assert_no_output(self.produce(self.approve(candidate, **changes)),
                                      f"owner approval.{next(iter(changes))}")

    def test_owner_approval_requires_exact_hash_and_raw_detached_signature(self):
        approved = self.approve(self.candidate(channel="stable"))
        record, signature = self.document("approvals", approved["approval_sha256"])
        raw = signature.read_bytes()
        signature.write_bytes(base64.b64encode(raw))
        self.assert_no_output(self.produce(approved), "owner approval signature")
        signature.write_bytes(raw)
        record.write_bytes(record.read_bytes() + b" ")
        self.assert_no_output(self.produce(approved), "owner approval SHA-256 mismatch")

    def test_producer_bounds_evidence_and_artifact_bytes(self):
        candidate = self.candidate()
        payload = self.asset(candidate)
        with payload.open("r+b") as stream:
            stream.truncate(256 * 1024 * 1024 + 1)
        self.assert_no_output(self.produce(candidate), "artifact exceeds")
        record, _ = self.document("test-receipts", candidate["test_receipt_sha256"])
        record.write_bytes(b" " * (64 * 1024 + 1))
        self.assert_no_output(self.produce(candidate), "test receipt exceeds")
        self.set_path.write_bytes(b" " * (1024 * 1024 + 1))
        self.assert_no_output(self.produce(candidate), "release set exceeds")

    def test_rejects_mismatched_publisher_signer_and_redacts_signing_errors(self):
        candidate = self.candidate()
        self.assert_no_output(self.produce(candidate, publisher_key=self.private("owner")), "catalog signature")
        bad_key = self.tmp / "fixture-private.key"
        bad_key.write_bytes(b"SYNTHETIC_PRIVATE_KEY_MARKER_MUST_NOT_BE_LOGGED")
        result = self.produce(candidate, publisher_key=bad_key)
        self.assert_no_output(result, "publisher signer")
        self.assertNotIn("SYNTHETIC_PRIVATE_KEY_MARKER", result.stderr)

    def test_never_overwrites_or_activates_an_existing_output_directory(self):
        candidate = self.candidate()
        self.out.mkdir()
        marker = self.out / "catalog.json"
        marker.write_bytes(b"previous bytes")
        self.assert_rejected(self.produce(candidate), "output directory already exists")
        self.assertEqual(list(self.out.iterdir()), [marker])
        self.assertEqual(marker.read_bytes(), b"previous bytes")


if __name__ == "__main__":
    unittest.main()
