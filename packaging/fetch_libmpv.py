"""Download the pinned libmpv build (and the Vulkan loader it links against) for Windows and verify them.

Source: shinchiro/mpv-winbuild-cmake builds as published on SourceForge
(project 'mpv-player-windows', folder 'libmpv'). The archive and the extracted
DLL are both verified against pinned SHA-256 values (and the archive's MD5
matched SourceForge's published value when it was pinned).

The archive uses 7-Zip's BCJ2 filter, so it is extracted with ``tar`` (bsdtar /
libarchive, built into Windows 10/11) or 7-Zip (``7z``/``7za``/``7zr``).

Usage:  python packaging/fetch_libmpv.py [--dest libmpv]
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ARCHIVE = "mpv-dev-x86_64-20261101-git-48fca90e8c.7z"
URL = f"https://sourceforge.net/projects/mpv-player-windows/files/libmpv/{ARCHIVE}/download"
ARCHIVE_SHA256 = "30d3f9fa121ce24638610a9ae52f8957743f9dea416dd37dc4ff7e43589ef843"
DLL_NAME = "libmpv-2.dll"
DLL_SHA256 = "f40293dc5f4012f3f7bcc79de2b9bfb66309b87dbd33a47ee49ebff716eb8154"
# Embedded versions (verified from the binary): mpv v0.41.0-1374-g48fca90e8, FFmpeg N-128264-g078390418

# libmpv-2.dll has a hard import of vulkan-1.dll (used by mpv's video output only). GPU drivers
# normally install it into System32, but machines without one (VMs, CI runners, basic display
# adapter) lack it and Windows then refuses to load libmpv. The Khronos/LunarG Vulkan loader is
# open source (MIT/Apache-2.0) and redistributable; it is bundled next to libmpv-2.dll.
VULKAN_VERSION = "1.4.357.0"
VULKAN_ARCHIVE = f"VulkanRT-X64-{VULKAN_VERSION}-Components.zip"
VULKAN_URL = f"https://sdk.lunarg.com/sdk/download/{VULKAN_VERSION}/windows/{VULKAN_ARCHIVE}?Human=true"
VULKAN_ARCHIVE_SHA256 = "a14672efed15aafc7f5a16572d35cd3a3416eadf670aeee3cdf50ee32d5fbf83"
VULKAN_DLL_SHA256 = "cd862090370454630b31b174e3d4eb474fda38ea034998d1fe1767b0c99a8696"  # Authenticode-signed "Vulkan Loader"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def extract(archive: Path, outdir: Path) -> None:
    candidates = []
    if shutil.which("tar"):
        candidates.append(["tar", "-xf", str(archive), "-C", str(outdir), DLL_NAME])
    for exe in ("7z", "7za", "7zr", r"C:\Program Files\7-Zip\7z.exe"):
        if shutil.which(exe) or Path(exe).is_file():
            candidates.append([exe, "e", "-y", f"-o{outdir}", str(archive), DLL_NAME])
    errors = []
    for cmd in candidates:
        try:
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            if (outdir / DLL_NAME).is_file():
                return
        except (subprocess.CalledProcessError, OSError) as exc:
            errors.append(f"{cmd[0]}: {exc}")
    raise SystemExit("Could not extract the archive (BCJ2 7z). Install 7-Zip or use Windows 10/11 tar.exe.\n"
                     + "\n".join(errors))


def download(url: str, target: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "TidalAPO-build"})
    with urllib.request.urlopen(req, timeout=300) as resp, target.open("wb") as fh:
        shutil.copyfileobj(resp, fh)


def fetch_vulkan_loader(dest: Path, archive_path: str | None = None) -> None:
    target = dest / "vulkan-1.dll"
    if target.is_file() and sha256(target) == VULKAN_DLL_SHA256:
        print(f"{target} already present and verified.")
        return
    with tempfile.TemporaryDirectory() as td:
        archive = Path(archive_path) if archive_path else Path(td) / VULKAN_ARCHIVE
        if not archive_path:
            print(f"Downloading {VULKAN_ARCHIVE} ...")
            download(VULKAN_URL, archive)
        got = sha256(archive)
        if got != VULKAN_ARCHIVE_SHA256:
            raise SystemExit(f"Vulkan runtime archive checksum mismatch: {got} != {VULKAN_ARCHIVE_SHA256}")
        base = f"VulkanRT-X64-{VULKAN_VERSION}-Components/"
        with zipfile.ZipFile(archive) as z:
            dll = z.read(base + "x64/vulkan-1.dll")
            lic = z.read(base + "VulkanRT-License.txt")
        if hashlib.sha256(dll).hexdigest() != VULKAN_DLL_SHA256:
            raise SystemExit("vulkan-1.dll checksum mismatch")
        dest.mkdir(parents=True, exist_ok=True)
        target.write_bytes(dll)
        (dest / "VulkanRT-License.txt").write_bytes(lic)
    print(f"Installed and verified {target}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", default=str(Path(__file__).resolve().parents[1] / "libmpv"))
    ap.add_argument("--archive", help="use an already downloaded libmpv archive instead of downloading")
    ap.add_argument("--vulkan-archive", help="use an already downloaded Vulkan runtime components zip")
    a = ap.parse_args()
    dest = Path(a.dest)
    fetch_vulkan_loader(dest, a.vulkan_archive)
    target = dest / DLL_NAME
    if target.is_file() and sha256(target) == DLL_SHA256:
        print(f"{target} already present and verified.")
        return 0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        archive = Path(a.archive) if a.archive else tmp / ARCHIVE
        if not a.archive:
            print(f"Downloading {ARCHIVE} ...")
            download(URL, archive)
        got = sha256(archive)
        if got != ARCHIVE_SHA256:
            raise SystemExit(f"Archive checksum mismatch: {got} != {ARCHIVE_SHA256}")
        out = tmp / "x"
        out.mkdir()
        extract(archive, out)
        got = sha256(out / DLL_NAME)
        if got != DLL_SHA256:
            raise SystemExit(f"{DLL_NAME} checksum mismatch: {got} != {DLL_SHA256}")
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(out / DLL_NAME, target)
    print(f"Installed and verified {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
