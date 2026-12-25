"""Validated ToDesk downloads for the repository's scheduled Windows updater."""
import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent.parent
CONFIG_URL = "https://www.todesk.com/api/config/getConfig?type=1"
PUBLISHER = "Hainan YouQu Technology Co., Ltd"
HOSTS = {"dl.todesk.com", "newdl.todesk.com"}


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){3}", value):
        raise ValueError(f"Invalid four-part version: {value!r}")
    return tuple(map(int, value.split(".")))


def get_config():
    with urlopen(CONFIG_URL, timeout=30) as response:
        data = json.load(response)
    if data["code"] != 200000:
        raise ValueError("ToDesk config API did not return success")
    config = {}
    for item in data["data"]["list"]:
        name = item["name"]
        if name in config:
            raise ValueError(f"Duplicate config field: {name}")
        config[name] = item["value"]
    return config


def candidate(config, lite):
    if lite:
        version = config.get("lite_version")
        # The official config currently reports lite_version as the string "null".
        # Do not infer the Lite version from the full client's release log.
        if version in (None, "", "null"):
            version = None
        else:
            version_tuple(version)
        url = config["lite_link_x86"]
    else:
        version = config["win_version"]
        version_tuple(version)
        url = config["win_link"]
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or parsed.netloc not in HOSTS
            or parsed.query or parsed.fragment):
        raise ValueError("Unexpected download origin or URL parameters")
    filename = "ToDesk_Lite.exe" if lite else f"ToDesk_{version}.exe"
    if not parsed.path.endswith("/" + filename):
        raise ValueError("Unexpected installer filename")
    return version, url


def download(url, path):
    aria2 = shutil.which("aria2c")
    if not aria2:
        raise RuntimeError("aria2c is unavailable; no manifest changed")
    # One ordinary download. Do not solve or retry a verification challenge.
    subprocess.run(
        [aria2, "--no-conf=true", "--max-tries=1", "--connect-timeout=15",
         "--timeout=30", "--split=1", "--max-connection-per-server=1",
         "--check-certificate=true", "--allow-overwrite=false",
         "--auto-file-renaming=false", "--file-allocation=none",
         "--dir=" + str(path.parent), "--out=" + path.name, url],
        check=True, timeout=300,
    )
    if path.with_name(path.name + ".aria2").exists():
        raise ValueError("aria2 download did not finish")
    print(f"[INFO] Downloaded {path.stat().st_size} bytes")


def verify_pe(path):
    size = path.stat().st_size
    with path.open("rb") as file:
        header = file.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("Download is not a Windows PE executable (possibly HTML)")
        offset = struct.unpack_from("<I", header, 60)[0]
        if offset < 64 or offset + 24 > size:
            raise ValueError("Invalid PE header offset")
        file.seek(offset)
        if file.read(4) != b"PE\0\0":
            raise ValueError("Invalid PE signature")


def windows_metadata(path):
    # Windows validates the Authenticode signature, including trust, rather than
    # merely finding a certificate embedded in the file. The EXE is never run.
    if os.name != "nt":
        raise RuntimeError("Trusted Authenticode validation requires Windows")
    powershell = shutil.which("powershell.exe")
    if not powershell:
        raise RuntimeError("Windows PowerShell is unavailable")
    command = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$p = $env:WINAPPS_TODESK_VERIFY_PATH
$s = Get-AuthenticodeSignature -LiteralPath $p
$v = [System.Diagnostics.FileVersionInfo]::GetVersionInfo($p)
[ordered]@{
  status = [string]$s.Status
  signature_type = [string]$s.SignatureType
  signer = if ($s.SignerCertificate) {
    $s.SignerCertificate.GetNameInfo([System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName, $false)
  } else { '' }
  version = '{0}.{1}.{2}.{3}' -f $v.FileMajorPart,$v.FileMinorPart,$v.FileBuildPart,$v.FilePrivatePart
  product_version = $v.ProductVersion
  description = $v.FileDescription
} | ConvertTo-Json -Compress
"""
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", command],
        env={**os.environ, "WINAPPS_TODESK_VERIFY_PATH": str(path.resolve())},
        capture_output=True, encoding="utf-8", errors="strict",
        check=True, timeout=120,
    )
    return json.loads(result.stdout)


def verify_metadata(metadata, lite, expected_version):
    if metadata.get("status") != "Valid" or metadata.get("signature_type") != "Authenticode":
        raise ValueError(f"Invalid Authenticode signature: {metadata.get('status')}")
    if metadata.get("signer") != PUBLISHER:
        raise ValueError("Unexpected ToDesk signing publisher")
    wanted = "ToDesk Lite" if lite else "ToDesk"
    if metadata.get("description") != wanted:
        raise ValueError(f"Unexpected product: {metadata.get('description')!r}")
    version = metadata["version"]
    version_tuple(version)
    if version_tuple(metadata["product_version"]) != version_tuple(version):
        raise ValueError("File and product versions disagree")
    if expected_version is not None and version_tuple(expected_version) != version_tuple(version):
        raise ValueError("Downloaded version does not match the official API")
    return version


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_update(old, version, url, digest, lite):
    current = version_tuple(old["version"])
    new = version_tuple(version)
    if new < current:
        raise ValueError("Refusing to downgrade current manifest")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid SHA-256")
    # Same-version repack/different content requires a maintainer review.
    if new == current and digest != old["hash"].lower():
        raise ValueError("Same-version content changed; manual review required")
    return dict(old, version=version, url=url if lite else url + "#/dl.7z", hash=digest)


def update_one(name, verify_current=False, root=ROOT, dry_run=False):
    lite = name == "todesk-lite"
    if not lite and name != "todesk":
        raise ValueError("Unknown ToDesk manifest")
    target = root / "bucket" / f"{name}.json"
    old = json.loads(target.read_text(encoding="utf-8"))
    expected, url = candidate(get_config(), lite)
    if expected is not None and version_tuple(expected) < version_tuple(old["version"]):
        raise ValueError("API version is older than current manifest")
    # The full installer has a versioned URL. Lite is rolling, so always
    # inspect its actual file version (API often has no Lite version).
    if (not lite and not verify_current and expected == old["version"]
            and old["url"] == url + "#/dl.7z"):
        print(f"[INFO] {name}: {expected} unchanged")
        return False
    with tempfile.TemporaryDirectory(prefix="winapps-todesk-") as directory:
        path = Path(directory) / ("ToDesk_Lite.exe" if lite else "ToDesk_Setup.exe")
        download(url, path)
        verify_pe(path)
        version = verify_metadata(windows_metadata(path), lite, expected)
        digest = sha256(path)
        updated = manifest_update(old, version, url, digest, lite)
    print(f"[INFO] {name}: Authenticode publisher and version verified; SHA256 {digest}")
    if updated == old:
        print(f"[INFO] {name}: version and hash unchanged")
        return False
    if dry_run:
        print(f"[INFO] {name}: verified candidate {version}, SHA256 {digest}; dry run")
        return True
    # No mutation before every check passes. Replace atomically.
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=target.parent,
                                     delete=False, newline="\n") as file:
        temp = Path(file.name)
        json.dump(updated, file, indent=4, ensure_ascii=False)
        file.write("\n")
    try:
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    print(f"[INFO] {name}: verified version {version}, SHA256 {digest}")
    return True


def main(name):
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify-current", action="store_true",
                        help="Re-download and verify even when full version is unchanged")
    parser.add_argument("--dry-run", action="store_true",
                        help="Validate candidate without writing the manifest")
    args = parser.parse_args()
    update_one(name, args.verify_current or os.environ.get("TODESK_VERIFY_CURRENT") == "true",
               dry_run=args.dry_run)
