import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).resolve().parents[1] / "scripts" / "dev-component.py"
COMMIT = "1234567890abcdef1234567890abcdef12345678"
PACK = "xray-26.11.9-linux-arm64.tar.gz"
PAYLOAD = b"synthetic opaque pack bytes\n"
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class DevComponentTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "candidate"
        self.pack = self.root / PACK
        self.pack.write_bytes(PAYLOAD)
        # An existing pack directory may also carry a detached signature; it isn't a candidate input.
        self.pack.with_name(PACK + ".sig.b64").write_text("synthetic sidecar", encoding="ascii")
        self.receipt_path = self.root / "checks.json"
        self.receipt = {
            "component": "core/xray", "os": "linux", "arch": "arm64",
            "version": "26.11.9", "commit": COMMIT, "sha256": DIGEST,
            "tests": [{"name": "config-check", "result": "pass"},
                      {"name": "tunnel-test", "result": "skip"}],
        }
        self.save_receipt()

    def save_receipt(self):
        self.receipt_path.write_bytes((json.dumps(self.receipt, indent=2) + "\n").encode())

    def run_tool(self, **overrides):
        flags = {
            "engine": "xray", "version": "26.11.9", "commit": COMMIT,
            "arch": "arm64", "sha256": DIGEST, "pack": self.pack,
            "receipt": self.receipt_path, "out": self.out,
        }
        flags.update(overrides)
        args = [arg for key, value in flags.items() if value is not None
                for arg in (f"--{key}", str(value))]
        return subprocess.run([sys.executable, "-I", "-B", str(TOOL), *args],
                              capture_output=True, text=True, timeout=30)

    def assert_rejected(self, result, reason):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(reason, result.stderr)
        self.assertFalse(self.out.exists(), "invalid input must not leave a candidate")

    def test_copies_only_pinned_pack_and_exact_receipt(self):
        result = self.run_tool()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual({path.name for path in self.out.iterdir()},
                         {PACK, "test-receipt.json", "manifest.json"})
        self.assertEqual((self.out / PACK).read_bytes(), PAYLOAD)
        proof = self.receipt_path.read_bytes()
        self.assertEqual((self.out / "test-receipt.json").read_bytes(), proof)
        manifest = json.loads((self.out / "manifest.json").read_bytes())
        self.assertEqual(manifest, {
            "schema": "quantum.dev-candidate/v1", "channel": "dev",
            "role": "cores", "component": "core/xray", "os": "linux", "arch": "arm64",
            "version": "26.11.9", "commit": COMMIT, "name": PACK, "sha256": DIGEST,
            "signature": "unsigned", "install_ready": False,
            "evidence": {"kind": "supplied-test-receipt", "name": "test-receipt.json",
                         "sha256": hashlib.sha256(proof).hexdigest()},
        })

    def test_pack_digest_mismatch_leaves_no_candidate(self):
        self.pack.write_bytes(PAYLOAD + b"tamper")
        self.assert_rejected(self.run_tool(), "pack SHA-256 mismatch")

    def test_receipt_must_bind_every_candidate_identity_field(self):
        for key, value in {
            "component": "core/gost", "os": "windows", "arch": "amd64", "version": "26.11.8",
            "commit": "a" * 40, "sha256": "b" * 64,
        }.items():
            with self.subTest(field=key):
                old = self.receipt[key]
                self.receipt[key] = value
                self.save_receipt()
                self.assert_rejected(self.run_tool(), "receipt identity mismatch")
                self.receipt[key] = old

    def test_requires_nonempty_recorded_tests(self):
        self.receipt["tests"] = []
        self.save_receipt()
        self.assert_rejected(self.run_tool(), "receipt must record tests")

    def test_refuses_to_invent_or_normalize_test_results(self):
        self.receipt["tests"] = [{"name": "smoke", "result": True}]
        self.save_receipt()
        self.assert_rejected(self.run_tool(), "invalid test result")

    def test_rejects_unpinned_or_unsafe_metadata(self):
        for field, value in [("version", "latest"), ("commit", "main"), ("commit", "0" * 40),
                             ("engine", "../../xray"), ("sha256", "ab"), ("arch", "386")]:
            with self.subTest(field=field, value=value):
                self.assert_rejected(self.run_tool(**{field: value}), f"--{field}")

    def test_rejects_pack_name_mismatching_pinned_version_or_platform(self):
        alternate = self.root / "xray-26.11.9-linux-amd64.tar.gz"
        alternate.write_bytes(PAYLOAD)
        self.assert_rejected(self.run_tool(pack=alternate), "pack name mismatch")

    def test_rejects_duplicate_receipt_keys(self):
        raw = self.receipt_path.read_bytes().replace(b'{\n', b'{\n  "commit": "' + b'a' * 40 + b'",\n', 1)
        self.receipt_path.write_bytes(raw)
        self.assert_rejected(self.run_tool(), "invalid test receipt JSON")

    def test_never_overwrites_output(self):
        self.out.mkdir()
        old = self.out / PACK
        old.write_bytes(b"untouched")
        result = self.run_tool()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("output already exists", result.stderr)
        self.assertEqual(list(self.out.iterdir()), [old])
        self.assertEqual(old.read_bytes(), b"untouched")


if __name__ == "__main__":
    unittest.main()
