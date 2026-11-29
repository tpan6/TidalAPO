"""GUI entry point: ``python -m tidalapo``."""

from __future__ import annotations

import argparse
import logging
import sys

from tidalapo import __version__
from tidalapo.logsafe import setup_logging
from tidalapo.paths import logs_dir

log = logging.getLogger(__name__)


def default_ao() -> str:
    if sys.platform == "win32":
        return "wasapi"
    if sys.platform == "darwin":
        return "coreaudio"          # exclusive (hog mode) via mpv's coreaudio_exclusive
    return "null"


def build_controller(ao: str):
    from tidalapo.audio.mpv_engine import MpvEngine
    from tidalapo.auth.token_store import default_token_store
    from tidalapo.providers.tidal_unofficial import TidalUnofficialProvider
    from tidalapo.settings import AppSettings
    from tidalapo.ui.controller import Controller

    settings = AppSettings.load()
    tidal = TidalUnofficialProvider(default_token_store(), quality=settings.tidal_quality)

    def engine_factory(listener):
        from tidalapo.audio.engine import OutputSettings

        return MpvEngine(OutputSettings(ao=ao, device=settings.device, exclusive=settings.exclusive,
                                        allow_resampling=settings.allow_resampling, gapless=settings.gapless),
                         listener, volume=settings.volume)

    return Controller(ao, settings, engine_factory, tidal)


def style_app(app, online_images: bool = True) -> None:
    """Dark Fusion style + TidalAPO theme + the cover-art loader (disk-cached)."""
    from PySide6.QtGui import QColor, QPalette

    from tidalapo.paths import cache_dir
    from tidalapo.ui import images, theme

    app.setStyle("Fusion")
    pal = QPalette()
    for role, colour in ((QPalette.ColorRole.Window, theme.BG), (QPalette.ColorRole.Base, theme.BG),
                         (QPalette.ColorRole.AlternateBase, theme.ELEVATED), (QPalette.ColorRole.Button, theme.ELEVATED),
                         (QPalette.ColorRole.Text, theme.TEXT), (QPalette.ColorRole.WindowText, theme.TEXT),
                         (QPalette.ColorRole.ButtonText, theme.TEXT), (QPalette.ColorRole.Highlight, theme.ACCENT),
                         (QPalette.ColorRole.HighlightedText, "#000000"), (QPalette.ColorRole.Link, theme.ACCENT),
                         (QPalette.ColorRole.ToolTipBase, theme.ELEVATED), (QPalette.ColorRole.ToolTipText, theme.TEXT),
                         (QPalette.ColorRole.PlaceholderText, theme.DIM)):
        pal.setColor(role, QColor(colour))
    app.setPalette(pal)
    theme.apply(app)
    images.install(images.ImageLoader(cache_dir() / "images", offline=not online_images))
    from tidalapo.ui import icons

    app.setWindowIcon(icons.app_icon())


def set_windows_app_id() -> None:
    """Own taskbar identity (icon + grouping) instead of python's when started via pythonw."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TidalAPO.Player")
    except Exception:  # pragma: no cover - cosmetic only
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tidalapo", description="TidalAPO music player")
    ap.add_argument("--ao", default=default_ao(), help="mpv audio output (default: wasapi on Windows)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    setup_logging(logs_dir(), logging.DEBUG if args.debug else logging.INFO)
    log.info("TidalAPO %s starting (ao=%s)", __version__, args.ao)

    from PySide6.QtWidgets import QApplication, QMessageBox

    set_windows_app_id()
    app = QApplication(sys.argv[:1])
    app.setApplicationName("TidalAPO")
    style_app(app)
    try:
        controller = build_controller(args.ao)
    except Exception as exc:
        log.exception("startup failed")
        QMessageBox.critical(None, "TidalAPO", f"Startup failed:\n{exc}")
        return 1
    from tidalapo.ui.main_window import MainWindow

    window = MainWindow(controller)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
