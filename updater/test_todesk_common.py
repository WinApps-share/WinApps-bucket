import hashlib
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import todesk_common as tc

OLD = "5.5.3.0"
NEW = "5.5.4.0"
FULL = f"https://dl.todesk.com/irrigation/ToDesk_{NEW}.exe"
LITE = "https://dl.todesk.com/windows/ToDesk_Lite.exe"
OLD_FULL = f"https://dl.todesk.com/irrigation/ToDesk_{OLD}.exe#/dl.7z"
OLD_LITE = "https://newdl.todesk.com/windows/ToDesk_Lite.exe"
OLD_HASH = "1" * 64
CONFIG = {
    "win_version": NEW, "win_link": FULL, "win_version_gray": "6.0.0.0",
    "win_link_gray": "https://dl.todesk.com/irrigation/ToDesk_6.0.0.0.exe",
    "lite_version": "null", "lite_link_x86": LITE,
    "lite_link_x64": "https://dl.todesk.com/windows/ToDesk_Lite_x64.exe",
}
PE_FIXTURE = b"MZ" + bytes(58) + struct.pack("<I", 64) + b"PE\x00\x00" + bytes(20)
NEW_HASH = hashlib.sha256(PE_FIXTURE).hexdigest()


def metadata(lite=False, version=NEW, **extra):
    return dict(status="Valid", signature_type="Authenticode", signer=tc.PUBLISHER,
                version=version, product_version=version,
                description="ToDesk Lite" if lite else "ToDesk", **extra)


def old_manifest(lite=False):
    return {"version": OLD, "url": OLD_LITE if lite else OLD_FULL, "hash": OLD_HASH,
            "shortcuts": [["ToDesk_Lite.exe" if lite else "ToDesk.exe", "ToDesk"]],
            "license": "Proprietary"}


class CandidateTests(unittest.TestCase):
    def test_stable_version_not_gray(self):
        self.assertEqual(tc.candidate(CONFIG, False), (NEW, FULL))

    def test_lite_without_version(self):
        self.assertEqual(tc.candidate(CONFIG, True), (None, LITE))

    def test_lite_version_independent(self):
        self.assertEqual(tc.candidate(dict(CONFIG, lite_version=OLD), True), (OLD, LITE))

    def test_unexpected_origin_and_filename(self):
        for url in ("https://dl.todesk.com.example.org/ToDesk_5.5.4.0.exe",
                    "http://dl.todesk.com/irrigation/ToDesk_5.5.4.0.exe",
                    "https://dl.todesk.com/official/ToDesk_Installer.exe",
                    FULL + "?token=foo",
                    "https://dl.todesk.com@evil.example/ToDesk_5.5.4.0.exe"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                tc.candidate(dict(CONFIG, win_link=url), False)

    def test_invalid_api_version(self):
        with self.assertRaises(ValueError):
            tc.candidate(dict(CONFIG, win_version="latest"), False)


class ValidationTests(unittest.TestCase):
    def test_pe_and_hash(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"installer.exe"
            p.write_bytes(PE_FIXTURE)
            tc.verify_pe(p)
            self.assertEqual(tc.sha256(p), NEW_HASH)

    def test_reject_html_truncated_and_wrong_offset(self):
        for data in (b"<!DOCTYPE html>captcha", b"MZ", b"MZ"+bytes(62),
                     PE_FIXTURE[:-10]):
            with tempfile.TemporaryDirectory() as d:
                p = Path(d)/"installer.exe"
                p.write_bytes(data)
                with self.assertRaises(ValueError):
                    tc.verify_pe(p)

    def test_signature_and_version(self):
        self.assertEqual(tc.verify_metadata(metadata(), False, NEW), NEW)
        self.assertEqual(tc.verify_metadata(metadata(True, OLD), True, None), OLD)

    def test_bad_signature_wrong_publisher_or_product(self):
        for bad in ({"status":"NotSigned"}, {"status":"HashMismatch"},
                    {"signer":"Another publisher"}, {"signature_type":"Catalog"},
                    {"description":"ToDesk Lite"}, {"product_version":OLD},
                    {"version":OLD, "product_version":OLD}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                tc.verify_metadata(dict(metadata(), **bad), False, NEW)

    def test_reject_same_version_changed_hash_and_rollback(self):
        with self.assertRaises(ValueError):
            tc.manifest_update(old_manifest(), OLD, OLD_FULL[:-7], NEW_HASH, False)
        with self.assertRaises(ValueError):
            tc.manifest_update(old_manifest(), "5.5.2.0", FULL, NEW_HASH, False)

    def test_update_only_version_url_hash(self):
        old = old_manifest()
        new = tc.manifest_update(old, NEW, FULL, NEW_HASH, False)
        self.assertEqual(new, dict(old, version=NEW, url=FULL+"#/dl.7z", hash=NEW_HASH))

    def test_safe_url_change_same_hash(self):
        self.assertEqual(tc.manifest_update(old_manifest(True), OLD, LITE, OLD_HASH, True),
                         dict(old_manifest(True), url=LITE))

    @patch("todesk_common.shutil.which", return_value="aria2c")
    @patch("todesk_common.subprocess.run")
    def test_aria2_single_ordinary_request(self, run, which):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"installer.exe"
            p.write_bytes(PE_FIXTURE)
            tc.download(FULL, p)
        args = run.call_args.args[0]
        self.assertIn("--max-tries=1", args)
        self.assertIn("--check-certificate=true", args)
        self.assertFalse(any("user-agent" in a for a in args))
        self.assertEqual(args[-1], FULL)


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root/"bucket").mkdir()

    def put(self, name, data):
        path = self.root/"bucket"/(name+".json")
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def invoke(self, name, payload, meta, config=CONFIG, **kwargs):
        with patch.object(tc,"get_config",return_value=config), \
             patch.object(tc,"download",side_effect=lambda url,p:p.write_bytes(payload)), \
             patch.object(tc,"windows_metadata",return_value=meta) as sig:
            result=tc.update_one(name, root=self.root, **kwargs)
            return result, sig

    def test_new_full_and_lite_manifests(self):
        for name, lite in (("todesk",False),("todesk-lite",True)):
            with self.subTest(name=name):
                p=self.put(name,old_manifest(lite))
                changed,_=self.invoke(name,PE_FIXTURE,metadata(lite))
                self.assertTrue(changed)
                self.assertEqual(json.loads(p.read_text()),
                                 dict(old_manifest(lite), version=NEW, hash=NEW_HASH,
                                      url=LITE if lite else FULL+"#/dl.7z"))

    def test_html_preserves_manifest_and_skips_signature(self):
        p=self.put("todesk",old_manifest())
        before=p.read_bytes()
        with patch.object(tc,"get_config",return_value=CONFIG), \
             patch.object(tc,"download",side_effect=lambda url,p:p.write_bytes(b"<html>CAPTCHA</html>")), \
             patch.object(tc,"windows_metadata") as sig:
            with self.assertRaises(ValueError):
                tc.update_one("todesk",root=self.root)
            sig.assert_not_called()
        self.assertEqual(p.read_bytes(),before)

    def test_signature_failure_preserves_manifest(self):
        p=self.put("todesk",old_manifest())
        before=p.read_bytes()
        with self.assertRaises(ValueError):
            self.invoke("todesk",PE_FIXTURE,dict(metadata(), status="HashMismatch"))
        self.assertEqual(p.read_bytes(),before)

    def test_dry_run_does_not_write(self):
        p=self.put("todesk",old_manifest())
        before=p.read_bytes()
        changed,_=self.invoke("todesk",PE_FIXTURE,metadata(),dry_run=True)
        self.assertTrue(changed)
        self.assertEqual(p.read_bytes(),before)

    def test_unchanged_full_skips_download_unless_forced(self):
        p=self.put("todesk",old_manifest())
        config=dict(CONFIG,win_version=OLD,win_link=OLD_FULL[:-7])
        # The fragment suffix '#/dl.7z' is seven characters.
        with patch.object(tc,"get_config",return_value=config),patch.object(tc,"download") as dl:
            self.assertFalse(tc.update_one("todesk",root=self.root))
            dl.assert_not_called()
        before=p.read_bytes()
        with self.assertRaisesRegex(ValueError,"Same-version"):
            self.invoke("todesk",PE_FIXTURE,metadata(False,OLD),config,verify_current=True)
        self.assertEqual(p.read_bytes(),before)

    def test_lite_rolling_url_no_version_requires_validation(self):
        p=self.put("todesk-lite",old_manifest(True))
        before=p.read_bytes()
        with self.assertRaisesRegex(ValueError,"Same-version"):
            self.invoke("todesk-lite",PE_FIXTURE,metadata(True,OLD))
        self.assertEqual(p.read_bytes(),before)

    def test_dedicated_wrappers_discovered_and_no_generic_checkver(self):
        import main as updater_main
        names={name for name,_ in updater_main.discover_updaters()}
        self.assertIn("todesk",names)
        self.assertIn("todesk-lite",names)
        for name in ("todesk", "todesk-lite"):
            manifest=json.loads((tc.ROOT/"bucket"/f"{name}.json").read_text())
            self.assertNotIn("autoupdate",manifest)
            self.assertNotIn("checkver",manifest)


if __name__ == "__main__":
    unittest.main()
