"""Offline CD checks. Run with Python 3.11+ on Linux. No Docker socket or secrets."""
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT)]
from deployment import activate as server
from package_release import digest, FILES, version_for
from upload_release import send, verify_release


class DeployTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.commit = "f" * 40
        self.version = version_for(self.commit, "12345", "1")
        self.bundle = self.root / self.version
        self.bundle.mkdir()
        self.meta = {"version": self.version, "commit": self.commit, "layers": ["layer"]}
        self.old_tag = "drawio-agent:20261215-1502"
        self.new_tag = "drawio-agent:" + self.version
        self.running = self.old_tag
        self.old_config = (
            "services:\n  drawio-agent:\n    image: " + self.old_tag +
            "\n    environment:\n      SPRING_PROFILES_ACTIVE: prod\n"
            "  group-buy-market:\n    image: group-buy-market:20261215-1502\n"
        ).encode()
        with tarfile.open(self.bundle / FILES[0], "w:gz") as f:
            data = json.dumps([{"RepoTags": [self.new_tag]}]).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(data)
            f.addfile(info, io.BytesIO(data))
        with zipfile.ZipFile(self.bundle / FILES[1], "w") as z:
            z.writestr("index.html", '<script src="/assets/new.js"></script>')
            z.writestr("assets/new.js", "new")
        (self.bundle / FILES[2]).write_text(json.dumps(self.meta))
        self.sums = self.bundle / "SHA256SUMS"
        self.sums.write_bytes("".join(f"{digest(self.bundle / n)}  {n}\n" for n in FILES).encode())
        for field in ("APP", "WEB", "STATE"):
            path = self.root / field
            path.mkdir()
            self.mock(field, path)
        (server.WEB / "assets").mkdir()
        self.config = server.APP / "docker-compose.override.yml"
        self.config.write_bytes(self.old_config)
        self.index = server.WEB / "index.html"
        self.index.write_bytes(b"old-page")
        self.mock("docker", self.docker)
        self.mock("wait_ready", self.ready)

    def mock(self, field, value):
        p = patch.object(server, field, value)
        self.addCleanup(p.stop)
        p.start()

    def docker(self, *args):
        if args[0] == "compose":
            if "up" in args:
                self.assertEqual(args[-1], "drawio-agent")
                self.assertIn("--no-deps", args)
                self.running = self.config.read_text().split("image: ")[1].split()[0]
            return ""
        if args[0] == "exec":
            return "8091"
        if args[0] == "inspect":
            return "project " + self.running if "Labels" in args[2] else "old-id"
        if args[:2] == ("image", "inspect"):
            return '["layer"]' if "RootFS" in args[3] else "old-id"
        if args[1] in ("ls", "load"):
            return ""
        raise AssertionError(args)

    def ready(self, tag, port, index=None, **kwargs):
        self.assertEqual(tag, self.running)
        if index is not None:
            self.assertEqual(index, self.index.read_bytes())

    def test_roundtrip_and_manual_rollback(self):
        wire = io.BytesIO()
        send(self.bundle, wire)
        folder = self.root / "received"
        folder.mkdir()
        wire.seek(0)
        meta = server.receive(wire, folder)
        server.deploy(folder, meta)
        self.assertEqual(self.running, self.new_tag)
        self.assertIn(b"group-buy-market:20261215-1502", self.config.read_bytes())
        self.assertIn(b"assets/new.js", self.index.read_bytes())
        server.rollback(self.version)
        self.assertRestored()

    def assertRestored(self):
        self.assertEqual(self.running, self.old_tag)
        self.assertEqual(self.index.read_bytes(), b"old-page")
        self.assertEqual(self.config.read_bytes(), self.old_config)
        self.assertFalse((server.STATE / "pending").exists())

    def test_unhealthy_backend_rolls_back(self):
        def probe(tag, *args, **kwargs):
            if tag == self.new_tag:
                self.assertEqual(self.index.read_bytes(), b"old-page")
                raise RuntimeError("bad API")
        self.mock("wait_ready", probe)
        with self.assertRaisesRegex(RuntimeError, "bad API"):
            server.deploy(self.bundle, self.meta)
        self.assertRestored()

    def test_bad_frontend_rolls_back_after_switch(self):
        def probe(tag, port, index=None, **kwargs):
            if tag == self.new_tag and index:
                self.assertIn(b"new.js", self.index.read_bytes())
                raise RuntimeError("bad web")
        self.mock("wait_ready", probe)
        with self.assertRaisesRegex(RuntimeError, "bad web"):
            server.deploy(self.bundle, self.meta)
        self.assertRestored()

    def test_failed_rollback_is_recoverable(self):
        def probe(tag, *args, **kwargs):
            if (server.STATE / "pending").exists():
                raise RuntimeError("outage")
        with patch.object(server, "wait_ready", probe):
            with self.assertRaisesRegex(RuntimeError, "outage"):
                server.deploy(self.bundle, self.meta)
        pending = (server.STATE / "pending").read_text()
        self.assertEqual(pending, self.version)
        server.rollback(pending)
        self.assertRestored()

    def test_corrupt_transfer_never_switches(self):
        (self.bundle / FILES[0]).write_bytes(b"corrupt")
        wire = io.BytesIO()
        send(self.bundle, wire)
        wire.seek(0)
        with self.assertRaisesRegex(RuntimeError, "Checksum"):
            server.receive(wire, self.root)
        self.assertRestored()

    def test_foreign_tag_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Wrong image"):
            server.validate_image(self.bundle / FILES[0], "drawio-agent:wrong")

    def test_archive_traversal_blocked(self):
        with zipfile.ZipFile(self.bundle / FILES[1], "a") as z:
            z.writestr("assets/../../.env", "bad")
        with self.assertRaisesRegex(RuntimeError, "Invalid web"):
            server.deploy(self.bundle, self.meta)
        self.assertRestored()

    def test_modified_runner_files_rejected(self):
        env = dict(DRAWIO_AGENT_SOURCE_SHA=self.commit, GITHUB_RUN_ID="12345",
                   GITHUB_RUN_ATTEMPT="1", RELEASE_VERSION=self.version,
                   RELEASE_ROOT=str(self.root), RELEASE_DIGEST=digest(self.sums),
                   RUNNER_NAME="runner", BUILD_RUNNER="runner")
        self.assertEqual(verify_release(env), self.bundle)
        self.sums.write_text("forged")
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify_release(env)


if __name__ == "__main__":
    unittest.main(verbosity=2)
