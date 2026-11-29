"""Render the TidalAPO logo (tidalapo/ui/icons.py: LOGO_SVG) into packaging/tidalapo.ico.

The .ico holds PNG images at 16-256 px (Windows Vista+ format), used by the desktop/Start-menu
shortcuts and the PyInstaller build. Run from the repository root:

    python packaging/make_icon.py
"""

from __future__ import annotations

import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIZES = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)


def ico_bytes(pngs: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, data = b"", b""
    for size, png in pngs:
        dim = 0 if size >= 256 else size          # 0 means 256 in the ICO directory
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset + len(data))
        data += png
    return header + entries + data


def main() -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    sys.path.insert(0, str(ROOT))
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance() or QGuiApplication([])  # QPixmap needs an application
    assert app is not None
    from tidalapo.ui.icons import logo_pixmap

    pngs = []
    for size in SIZES:
        buf = QByteArray()
        dev = QBuffer(buf)
        dev.open(QIODevice.OpenModeFlag.WriteOnly)
        logo_pixmap(size).save(dev, "PNG")
        pngs.append((size, bytes(buf)))
    out = ROOT / "packaging" / "tidalapo.ico"
    out.write_bytes(ico_bytes(pngs))
    logo_pixmap(512).save(str(ROOT / "packaging" / "tidalapo.png"), "PNG")
    print(f"wrote {out} ({len(SIZES)} sizes) and tidalapo.png")
    if "--icns" in sys.argv:          # macOS app icon (needs Apple's iconutil, i.e. a Mac)
        import shutil
        import subprocess

        iconset = ROOT / "packaging" / "tidalapo.iconset"
        shutil.rmtree(iconset, ignore_errors=True)
        iconset.mkdir()
        for base in (16, 32, 128, 256, 512):
            logo_pixmap(base).save(str(iconset / f"icon_{base}x{base}.png"), "PNG")
            logo_pixmap(base * 2).save(str(iconset / f"icon_{base}x{base}@2x.png"), "PNG")
        icns = ROOT / "packaging" / "tidalapo.icns"
        subprocess.run(["iconutil", "-c", "icns", "-o", str(icns), str(iconset)], check=True)
        shutil.rmtree(iconset, ignore_errors=True)
        print(f"wrote {icns}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
