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
    return "wasapi" if sys.platform == "win32" else "null"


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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="tidalapo", description="TidalAPO music player")
    ap.add_argument("--ao", default=default_ao(), help="mpv audio output (default: wasapi on Windows)")
    ap.add_argument("--debug", action="store_true")
    ap.add_argument("--version", action="version", version=__version__)
    args = ap.parse_args(argv)
    setup_logging(logs_dir(), logging.DEBUG if args.debug else logging.INFO)
    log.info("TidalAPO %s starting (ao=%s)", __version__, args.ao)

    from PySide6.QtWidgets import QApplication, QMessageBox

    app = QApplication(sys.argv[:1])
    app.setApplicationName("TidalAPO")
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
