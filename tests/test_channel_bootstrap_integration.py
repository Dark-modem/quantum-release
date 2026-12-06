"""Offline --verify-only integration across the panel and agent wrappers."""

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


# The wrappers under test belong to other repositories, so their checkouts
# are named by the operator (any layout), relative to the current directory:
#   QUANTUM_WRAPPER_AGENT=../quantum-agent/install.sh
#   QUANTUM_WRAPPER_PANEL=../quantum-panel/install.sh
# A role without a path, or whose wrapper has no offline --verify-only mode
# yet, is a skip; the other role still runs.
WRAPPER_PATHS = {role: os.environ.get(f"QUANTUM_WRAPPER_{role.upper()}") for role in ("panel", "agent")}
CHANNELS = {
    "stable": ((), "v1.2.3"),
    "beta": (("--beta",), "v1.2.4-beta.1"),
    "dev": (("--dev",), "v1.2.5-dev.1"),
}
COMPONENTS = ("panel", "panel-installer", "panel-console", "agent", "agent-installer")
GENERATION = 7


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class ChannelBootstrapIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        markers = ("QUANTUM_CHANNEL_CATALOG_DIR", "QUANTUM_CHANNEL_PAYLOAD_DIR",
                   "catalog.json.sig", "--verify-only")
        cls.wrappers = {}
        for role, location in WRAPPER_PATHS.items():
            if not location:
                continue
            wrapper = Path(location).resolve()
            source = wrapper.read_text(encoding="utf-8") if wrapper.is_file() else ""
            if not all(marker in source for marker in markers):
                print(f"skip {role}: no offline --verify-only wrapper at {wrapper}", file=sys.stderr)
                continue
            cls.wrappers[role] = wrapper
        if not cls.wrappers:
            raise unittest.SkipTest("name the wrappers with QUANTUM_WRAPPER_PANEL / QUANTUM_WRAPPER_AGENT")
        if sys.platform != "linux" or os.geteuid() == 0:
            raise unittest.SkipTest("requires unprivileged Linux (WSL is supported)")
        cls.arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(os.uname().machine)
        if cls.arch is None:
            raise unittest.SkipTest("requires Linux amd64 or arm64")
        tools = {tool: shutil.which(tool) for tool in ("bash", "openssl", "uname")}
        if not all(tools.values()):
            raise unittest.SkipTest("requires Bash, uname and OpenSSL 3 with Ed25519")

        cls.root = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        trust, cls.payloads, tools_dir = (cls.root / name for name in ("trust", "payloads", "bin"))
        for folder in (trust, cls.payloads, tools_dir):
            folder.mkdir()
        cls.side_effects = cls.root / "unexpected-activity"
        cls.env = {
            "HOME": str(cls.root), "TMPDIR": str(cls.root), "LC_ALL": "C",
            "PATH": str(tools_dir), "QUANTUM_TEST_ACTIVITY": str(cls.side_effects),
            "QUANTUM_CHANNEL_CATALOG_DIR": str(trust),
            "QUANTUM_CHANNEL_PAYLOAD_DIR": str(cls.payloads),
        }
        # No inherited search path, configuration, or privileges: only verifier tools.
        for name, target in (tools | {"python3": sys.executable}).items():
            (tools_dir / name).symlink_to(Path(target).resolve())
        cls.bash, cls.openssl = (tools_dir / name for name in ("bash", "openssl"))
        for tool in ("curl", "wget", "sudo"):
            stub = tools_dir / tool
            stub.write_text(f'#!/bin/sh\nprintf "{tool}\\n" >> "$QUANTUM_TEST_ACTIVITY"\nexit 97\n',
                            encoding="utf-8")
            stub.chmod(0o700)

        cls.catalog_path = trust / "catalog.json"
        cls.signature_path = trust / "catalog.json.sig"
        cls.key = cls.root / "publisher.key"
        cls.key.write_bytes(cls.crypto("genpkey", "-algorithm", "Ed25519"))
        (trust / "publisher.pem").write_bytes(cls.crypto("pkey", "-in", cls.key, "-pubout"))
        cls.entries = [cls.entry(channel, version, component)
                       for channel, (_, version) in CHANNELS.items()
                       for component in COMPONENTS]
        cls.catalog_path.write_bytes(cls.catalog_bytes(cls.entries))
        cls.signature_path.write_bytes(cls.sign(cls.catalog_path))

    @classmethod
    def crypto(cls, *args):
        return subprocess.run([cls.openssl, *args], cwd=cls.root, env=cls.env,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              check=True, timeout=10).stdout

    @classmethod
    def sign(cls, path):
        return cls.crypto("pkeyutl", "-sign", "-rawin", "-inkey", cls.key, "-in", path)

    @classmethod
    def entry(cls, channel, version, component):
        binary = component in ("panel", "agent")  # the rest are scripts: arch "any"
        name = f"{channel}-{component}" + ("" if binary else ".sh")
        if binary:
            data = b"\x00synthetic binary\x00" + name.encode("ascii")
        else:
            # If a wrapper mistakenly runs a script, record only in the fixture.
            data = f'#!/bin/sh\nprintf "{name}\\n" >> "$QUANTUM_TEST_ACTIVITY"\nexit 98\n'.encode()
        asset = cls.payloads / name
        asset.write_bytes(data)
        entry = {
            "component": component, "channel": channel, "os": "linux",
            "arch": cls.arch if binary else "any", "version": version, "commit": "a" * 40,
            "name": name, "url": f"https://github.com/Dark-modem/quantum-panel/releases/download/{version}/{name}",
            "sha256": sha256(data), "test_receipt_sha256": sha256(f"receipt:{channel}".encode()),
            "release_set_sha256": sha256(channel.encode()),
        }
        if binary:
            entry["signature"] = base64.b64encode(cls.sign(asset)).decode("ascii")
        if channel != "dev":
            entry["approval_sha256"] = sha256(f"approval:{channel}".encode())
        return entry

    @staticmethod
    def catalog_bytes(entries):
        return (json.dumps({"schema_version": 1, "generation": GENERATION,
                            "expires_at": "2099-01-01T00:00:00Z", "entries": entries},
                           indent=2) + "\n").encode("utf-8")

    def replace_bytes(self, path, data):
        self.addCleanup(path.write_bytes, path.read_bytes())
        path.write_bytes(data)

    def run_wrapper(self, role, channel):
        switches, _ = CHANNELS[channel]
        result = subprocess.run(
            [self.bash, "--noprofile", "--norc", self.wrappers[role], "--verify-only", *switches],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", timeout=15,
        )
        if self.side_effects.exists():
            self.fail(f"unexpected payload or blocked tool invocation: {self.side_effects.read_text()}")
        return result

    def assert_verified(self, role, channel):
        result = self.run_wrapper(role, channel)
        _, version = CHANNELS[channel]
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"verified {role} {channel} {version} linux/{self.arch}", result.stdout)
        self.assertIn(f"catalog generation {GENERATION}, release set {sha256(channel.encode())}", result.stdout)

    def assert_refused(self, role, reason):
        result = self.run_wrapper(role, "stable")
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("verified ", result.stdout)
        self.assertIn(reason, result.stderr)

    def test_every_named_wrapper_verifies_its_release_set_per_channel(self):
        for channel in CHANNELS:
            for role in self.wrappers:
                with self.subTest(channel=channel, role=role):
                    self.assert_verified(role, channel)

    def test_missing_stable_does_not_fall_back_to_beta(self):
        without_stable = [entry for entry in self.entries if entry["channel"] != "stable"]
        self.replace_bytes(self.catalog_path, self.catalog_bytes(without_stable))
        self.replace_bytes(self.signature_path, self.sign(self.catalog_path))
        for role in self.wrappers:
            with self.subTest(role=role):
                self.assert_verified(role, "beta")
                self.assert_refused(role, f"no matching {role} entry for stable")

    def test_tampered_installer_hash_is_refused(self):
        for role in self.wrappers:
            with self.subTest(role=role):
                name = f"stable-{role}-installer.sh"
                asset = self.payloads / name
                self.replace_bytes(asset, asset.read_bytes() + b"# tampered\n")
                self.assert_refused(role, f"sha256 mismatch for {name}")

    def test_tampered_detached_catalog_signature_is_refused(self):
        signature = self.signature_path.read_bytes()
        self.replace_bytes(self.signature_path, bytes([signature[0] ^ 1]) + signature[1:])
        for role in self.wrappers:
            with self.subTest(role=role):
                self.assert_refused(role, "catalog signature")


if __name__ == "__main__":
    unittest.main()
