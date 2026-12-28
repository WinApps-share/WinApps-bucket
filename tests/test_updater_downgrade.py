"""Regression tests for the custom updater's pre-commit downgrade guard."""

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


UPDATER = Path(__file__).resolve().parents[1] / "updater" / "main.py"
SPEC = importlib.util.spec_from_file_location("updater_main", UPDATER)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class VersionGuardTests(unittest.TestCase):
    def test_numeric_upgrades_and_same_version_maintenance(self):
        for current, candidate in (
            ("5.22.130.1019", "5.22.166.1003"),
            ("159.0.4402.9", "159.0.4402.10"),
            ("12.13.12.3", "12.13.12.3"),
            ("1.2", "1.2.0"),
            ("1.02", "1.2"),
            ("nightly", "nightly"),
        ):
            with self.subTest(current=current, candidate=candidate):
                MODULE.validate_version_change(current, candidate)

    def test_numeric_downgrades_are_rejected(self):
        for current, candidate in (
            ("5.22.166.1003", "5.22.130.1019"),
            ("159.0.4402.78", "159.0.4402.55"),
            ("1.10", "1.9"),
            ("1.2.0", "1.2"),
        ):
            with self.subTest(current=current, candidate=candidate):
                with self.assertRaisesRegex(ValueError, "阻止自动降级"):
                    MODULE.validate_version_change(current, candidate)

    def test_uncomparable_or_invalid_versions_require_review(self):
        for current, candidate in (
            ("1.2.0", "1.3.0-beta1"),
            ("1.3.0-beta1", "1.3.0"),
            ("1.2.0", None),
            ("1.2.0", 2),
            ("1.2.0", ""),
            ("1.2.0", "2.0 "),
            ("1.2.0", "9223372036854775808.1"),
            (None, "1.2.0"),
        ):
            with self.subTest(current=current, candidate=candidate):
                with self.assertRaises(ValueError):
                    MODULE.validate_version_change(current, candidate)


class UpdaterIntegrationTests(unittest.TestCase):
    def git(self, repo, *args):
        result = subprocess.run(
            ["git", "-C", str(repo), *args], check=True, capture_output=True, encoding="utf-8"
        )
        return result.stdout.strip()

    def make_package(self, repo, name, current, candidate, *, change=True):
        manifest = repo / "bucket" / f"{name}.json"
        manifest.write_text(json.dumps({"version": current, "hash": "old"}), encoding="utf-8")
        folder = repo / "updater" / name
        folder.mkdir()
        (folder / "state.txt").write_text("old", encoding="utf-8")
        script = (
            "import json\nfrom pathlib import Path\n"
            f"Path('bucket/{name}.json').write_text(json.dumps({{'version': {candidate!r}, 'hash': 'new'}}), encoding='utf-8')\n"
            f"Path('updater/{name}/state.txt').write_text('new', encoding='utf-8')\n"
            if change else "pass\n"
        )
        (folder / "updater.py").write_text(script, encoding="utf-8")

    def test_real_cli_restores_only_rejected_package_and_pushes_other_updates(self):
        with tempfile.TemporaryDirectory(prefix="winapps-updater-test-") as tmp:
            root = Path(tmp)
            repo, remote = root / "repo", root / "remote.git"
            repo.mkdir()
            remote.mkdir()
            self.git(repo, "init", "-b", "main")
            self.git(remote, "init", "--bare", "-b", "main")
            self.git(repo, "config", "user.name", "Updater Test")
            self.git(repo, "config", "user.email", "updater-test@example.invalid")
            self.git(repo, "config", "commit.gpgsign", "false")
            self.git(repo, "config", "core.autocrlf", "false")
            (repo / "bucket").mkdir()
            (repo / "updater").mkdir()
            shutil.copyfile(UPDATER, repo / "updater" / "main.py")
            self.make_package(repo, "a-downgrade", "5.22.166.1003", "5.22.130.1019")
            self.make_package(repo, "b-equal", "12.13.12.3", "12.13.12.3")
            self.make_package(repo, "c-upgrade", "159.0.4402.9", "159.0.4402.10")
            self.make_package(repo, "d-unknown", "1.2.3", "2.0-beta")
            self.make_package(repo, "e-invalid", "1.2.3", None)
            self.make_package(repo, "f-unchanged", "1.2.3", "1.2.3", change=False)
            self.git(repo, "add", ".")
            self.git(repo, "commit", "-m", "Fixture baseline")
            self.git(repo, "remote", "add", "origin", str(remote))
            self.git(repo, "push", "-u", "origin", "main")

            report_path = root / "report.json"
            result = subprocess.run(
                [sys.executable, "-B", str(repo / "updater" / "main.py"), "--report", str(report_path)],
                cwd=repo, capture_output=True, encoding="utf-8", timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("阻止自动降级", result.stdout)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual((report["checked"], report["succeeded"], report["updated"], report["unchanged"], report["failed"]), (6, 3, 2, 1, 3))
            entries = {entry["name"]: entry for entry in report["results"]}
            expected = {
                "a-downgrade": ("failed", False, "5.22.166.1003", "old"),
                "b-equal": ("success", True, "12.13.12.3", "new"),
                "c-upgrade": ("success", True, "159.0.4402.10", "new"),
                "d-unknown": ("failed", False, "1.2.3", "old"),
                "e-invalid": ("failed", False, "1.2.3", "old"),
                "f-unchanged": ("success", False, "1.2.3", "old"),
            }
            for name, (status, updated, version, metadata) in expected.items():
                with self.subTest(name=name):
                    self.assertEqual((entries[name]["status"], entries[name]["updated"]), (status, updated))
                    manifest_path = f"bucket/{name}.json"
                    state_path = f"updater/{name}/state.txt"
                    self.assertEqual(json.loads((repo / manifest_path).read_text(encoding="utf-8")), {"version": version, "hash": metadata})
                    self.assertEqual(json.loads(self.git(remote, "show", f"main:{manifest_path}")), {"version": version, "hash": metadata})
                    self.assertEqual(self.git(remote, "show", f"main:{state_path}"), metadata)
                    self.assertEqual((repo / state_path).read_text(encoding="utf-8"), metadata)
            self.assertEqual(self.git(repo, "rev-list", "--count", "HEAD"), "3")
            self.assertEqual(self.git(repo, "rev-parse", "HEAD"), self.git(remote, "rev-parse", "main"))
            self.assertEqual(self.git(repo, "status", "--porcelain"), "")


if __name__ == "__main__":
    unittest.main()
