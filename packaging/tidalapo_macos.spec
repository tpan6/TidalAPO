# PyInstaller spec for the macOS app bundle (Apple Silicon, arm64).
#   brew install mpv
#   python packaging/make_icon.py --icns
#   python -m PyInstaller packaging/tidalapo_macos.spec --noconfirm --clean
# Produces dist/TidalAPO.app (the GUI). The console tools are inside it:
#   dist/TidalAPO.app/Contents/MacOS/TidalAPO-cli self-test | devices | probe-local | probe-tidal ...
# libmpv (and the Homebrew libraries it links to: FFmpeg, libplacebo, ...) are bundled into
# Contents/Frameworks, so the app runs on Macs without Homebrew.
# -*- mode: python ; coding: utf-8 -*-
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - provided by PyInstaller
sys.path.insert(0, str(ROOT))
from tidalapo import __version__  # noqa: E402


def find_libmpv() -> Path:
    env = os.environ.get("TIDALAPO_LIBMPV_FILE")
    if env:
        return Path(env)
    dirs = []
    try:
        dirs.append(Path(subprocess.check_output(["brew", "--prefix", "mpv"], text=True).strip()) / "lib")
    except Exception:
        pass
    dirs += [Path("/opt/homebrew/lib"), Path("/usr/local/lib")]
    for d in dirs:
        for name in ("libmpv.2.dylib", "libmpv.dylib"):
            if (d / name).is_file():
                return d / name
    raise SystemExit("libmpv not found - install it with: brew install mpv")


LIBMPV = find_libmpv()
# Keep the conventional name; PyInstaller also collects its dependencies and rewrites their paths.
BINARIES = [(str(LIBMPV.resolve()), ".")]
HIDDEN = [
    "keyring.backends.macOS",
    "tidalapo.probes.local_playback",
    "tidalapo.probes.tidal_route",
    "tidalapo.tools.selftest",
    "MediaPlayer",                  # media keys / Now Playing (imported when the window opens)
]
EXCLUDES = ["tkinter", "numpy", "pytest", "IPython", "matplotlib"]
# The docs' text files (the README's screenshots stay out of the app).
DATAS = [(str(ROOT / "README.md"), "."), (str(ROOT / "LICENSE"), "."), (str(ROOT / "NOTICE"), ".")] + [
    (str(f), "docs") for f in sorted((ROOT / "docs").glob("*.md"))]
ICNS = ROOT / "packaging" / "tidalapo.icns"


def analysis(script):
    return Analysis(  # noqa: F821
        [str(ROOT / "packaging" / script)],
        pathex=[str(ROOT)],
        binaries=BINARIES,
        datas=DATAS,
        hiddenimports=HIDDEN,
        excludes=EXCLUDES,
        noarchive=False,
    )


a_gui = analysis("launch_gui.py")
a_cli = analysis("launch_cli.py")
pyz_gui = PYZ(a_gui.pure)  # noqa: F821
pyz_cli = PYZ(a_cli.pure)  # noqa: F821

exe_gui = EXE(  # noqa: F821
    pyz_gui, a_gui.scripts, [], exclude_binaries=True, name="TidalAPO",
    console=False, upx=False, argv_emulation=False, target_arch="arm64",
    codesign_identity=None, entitlements_file=None,
)
exe_cli = EXE(  # noqa: F821
    pyz_cli, a_cli.scripts, [], exclude_binaries=True, name="TidalAPO-cli",
    console=True, upx=False, target_arch="arm64", codesign_identity=None,
)
coll = COLLECT(  # noqa: F821
    exe_gui, a_gui.binaries, a_gui.datas,
    exe_cli, a_cli.binaries, a_cli.datas,
    name="TidalAPO", upx=False,
)
app = BUNDLE(  # noqa: F821
    coll,
    name="TidalAPO.app",
    icon=str(ICNS) if ICNS.is_file() else None,
    bundle_identifier="com.tidalapo.player",
    version=__version__,
    info_plist={
        "CFBundleName": "TidalAPO",
        "CFBundleDisplayName": "TidalAPO",
        "CFBundleShortVersionString": __version__,
        "NSHighResolutionCapable": True,
        "LSMinimumSystemVersion": "12.0",
        "LSApplicationCategoryType": "public.app-category.music",
    },
)
