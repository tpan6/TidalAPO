"""GUI entry point: ``python -m tidalapo``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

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
    from tidalapo import winshell

    winshell.set_process_app_id()


#: Marks a QT_SCALE_FACTOR that TidalAPO set itself (from the zoom setting), as opposed to one the user set.
SCALE_MARK = "TIDALAPO_UI_SCALE"


def apply_ui_scale() -> float:
    """Ctrl + / Ctrl -: the saved size of everything, as Qt's scale factor. Must run before QApplication
    exists. A QT_SCALE_FACTOR the user set in the environment wins; one left by our own previous run (a
    zoom restart inherits the old process's environment) is replaced by the new setting."""
    from tidalapo.settings import AppSettings

    if os.environ.pop(SCALE_MARK, None) is not None:
        os.environ.pop("QT_SCALE_FACTOR", None)
    scale = AppSettings.load().ui_scale
    if "QT_SCALE_FACTOR" not in os.environ and abs(scale - 1.0) > 0.001:
        os.environ["QT_SCALE_FACTOR"] = f"{scale:.2f}"
        os.environ[SCALE_MARK] = "1"
    try:
        return float(os.environ.get("QT_SCALE_FACTOR", "1"))
    except ValueError:
        return 1.0


def relaunch_argv(extra: list[str]) -> list[str]:
    """The command line that starts this same TidalAPO again (frozen build or source checkout)."""
    args = [a for a in sys.argv[1:] if a not in ("--resume", "--minimized")] + extra   # (zoom: window open)
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    exe = pythonw if sys.platform == "win32" and pythonw.exists() else python
    launcher = Path(__file__).resolve().parent.parent / "packaging" / "launch_tidalapo.pyw"
    return [str(exe), str(launcher), *args]


def record_crashes(folder: Path) -> None:
    """Started without a console (pythonw, the frozen .exe, the Dock), Python's error output goes nowhere.
    Send it to the log instead: errors in Qt callbacks (sys.excepthook) and hard crashes (faulthandler,
    written to crash.log), so a window that never appears still leaves a trace."""
    import faulthandler

    def hook(kind, value, tb) -> None:
        log.error("unhandled error", exc_info=(kind, value, tb))

    sys.excepthook = hook
    try:
        global _crash_file
        _crash_file = open(folder / "crash.log", "a", encoding="utf-8")   # kept open for faulthandler
        faulthandler.enable(_crash_file)
    except OSError:
        log.debug("crash log unavailable", exc_info=True)


_crash_file = None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tidalapo", description="TidalAPO music player")
    ap.add_argument("--ao", default=default_ao(), help="mpv audio output (default: wasapi on Windows)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--stamp-shortcut", nargs="+", metavar="LNK", help=argparse.SUPPRESS)  # create_shortcuts.ps1
    ap.add_argument("--resume", action="store_true", help=argparse.SUPPRESS)   # zoom restart: keep playing
    ap.add_argument("--minimized", action="store_true", help="start minimized (used when starting with Windows)")
    args = ap.parse_args(argv)
    if args.stamp_shortcut:
        from tidalapo import winshell

        return 0 if all(winshell.stamp_shortcut(p) for p in args.stamp_shortcut) else 1
    setup_logging(logs_dir(), logging.DEBUG if args.debug else logging.INFO)
    record_crashes(logs_dir())

    from PySide6.QtWidgets import QApplication, QMessageBox

    set_windows_app_id()
    scale = apply_ui_scale()
    log.info("TidalAPO %s starting (ao=%s, zoom %d %%)", __version__, args.ao, round(scale * 100))
    app = QApplication(sys.argv[:1])
    app.setApplicationName("TidalAPO")
    style_app(app)
    try:
        controller = build_controller(args.ao)
    except Exception as exc:
        log.exception("startup failed")
        QMessageBox.critical(None, "TidalAPO", f"Startup failed:\n{exc}")
        return 1
    try:
        from tidalapo.ui.main_window import MainWindow

        window = MainWindow(controller)
        if args.minimized:
            window.showMinimized()          # started with Windows: in the taskbar / Dock, no window popping up
        else:
            window.show()
        from tidalapo.ui import frame_rate

        frame_rate.follow(window)           # animations at the screen's refresh rate (Qt's default: 60 Hz)
    except Exception as exc:
        log.exception("could not open the window")
        QMessageBox.critical(None, "TidalAPO", f"TidalAPO could not open its window:\n{exc}\n\n"
                             f"Details are in {logs_dir() / 'tidalapo.log'}")
        controller.shutdown()
        return 1
    from tidalapo import winshell

    winshell.set_window_identity(int(window.winId()))   # taskbar: "TidalAPO", its icon, pins TidalAPO itself
    if args.resume and (controller.settings.last_session or {}).get("playing"):
        controller.resume_playback_when_ready()
    from tidalapo import autostart

    autostart.refresh()                     # (start-up entry follows this copy if it moved)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
