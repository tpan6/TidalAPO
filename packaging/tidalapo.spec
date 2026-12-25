# PyInstaller spec for the portable Windows build (onedir).
#   python packaging/fetch_libmpv.py
#   python -m PyInstaller packaging/tidalapo.spec --noconfirm --clean
# Produces dist/TidalAPO/ with TidalAPO.exe (GUI) and TidalAPO-cli.exe (console tools).
# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

import os

ROOT = Path(SPECPATH).resolve().parent  # noqa: F821 - provided by PyInstaller
# TIDALAPO_LIBMPV_FILE: test-only override (e.g. a Linux libmpv.so for a smoke build).
LIBMPV = Path(os.environ.get("TIDALAPO_LIBMPV_FILE") or ROOT / "libmpv" / "libmpv-2.dll")
if not LIBMPV.is_file():
    raise SystemExit("libmpv-2.dll missing - run: python packaging/fetch_libmpv.py")
BINARIES = [(str(LIBMPV), ".")]
EXTRA_DATAS = []
VULKAN = LIBMPV.parent / "vulkan-1.dll"  # libmpv-2.dll imports it; bundled for PCs without a GPU driver
if VULKAN.is_file():
    BINARIES.append((str(VULKAN), "."))
    EXTRA_DATAS.append((str(LIBMPV.parent / "VulkanRT-License.txt"), "."))
elif not os.environ.get("TIDALAPO_LIBMPV_FILE"):
    raise SystemExit("vulkan-1.dll missing - run: python packaging/fetch_libmpv.py")

HIDDEN = [
    "keyring.backends.Windows",
    "tidalapo.probes.local_playback",
    "tidalapo.probes.tidal_route",
    "tidalapo.tools.selftest",
    "tidalapo.audio.wasapi_probe",
]
EXCLUDES = ["tkinter", "numpy", "pytest", "IPython", "matplotlib"]
# The docs' text files (the README's screenshots stay out of the app).
DATAS = [(str(ROOT / "README.md"), "."), (str(ROOT / "LICENSE"), "."), (str(ROOT / "NOTICE"), ".")] + [
    (str(f), "docs") for f in sorted((ROOT / "docs").glob("*.md"))]


def analysis(script):
    return Analysis(  # noqa: F821
        [str(ROOT / "packaging" / script)],
        pathex=[str(ROOT)],
        binaries=BINARIES,
        datas=DATAS + EXTRA_DATAS,
        hiddenimports=HIDDEN,
        excludes=EXCLUDES,
        noarchive=False,
    )


a_gui = analysis("launch_gui.py")
a_cli = analysis("launch_cli.py")
pyz_gui = PYZ(a_gui.pure)  # noqa: F821
pyz_cli = PYZ(a_cli.pure)  # noqa: F821

ICON = ROOT / "packaging" / "tidalapo.ico"   # python packaging/make_icon.py
ICON_ARG = {"icon": str(ICON)} if ICON.is_file() else {}

exe_gui = EXE(  # noqa: F821
    pyz_gui, a_gui.scripts, [], exclude_binaries=True, name="TidalAPO",
    console=False, upx=False, disable_windowed_traceback=False, **ICON_ARG,
)
exe_cli = EXE(  # noqa: F821
    pyz_cli, a_cli.scripts, [], exclude_binaries=True, name="TidalAPO-cli",
    console=True, upx=False, **ICON_ARG,
)
coll = COLLECT(  # noqa: F821
    exe_gui, a_gui.binaries, a_gui.datas,
    exe_cli, a_cli.binaries, a_cli.datas,
    name="TidalAPO", upx=False,
)
