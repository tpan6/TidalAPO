"""Start TidalAPO from a source checkout, from any folder and without a console window.

This is the command a taskbar pin uses (see tidalapo/winshell.py): a pin can't keep a working directory,
so ``pythonw -m tidalapo`` would not find the package. The PyInstaller build uses its .exe instead.
"""
import runpy
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    runpy.run_module("tidalapo", run_name="__main__", alter_sys=True)
except SystemExit:
    raise
except BaseException:            # (there is no console to print to: say it in a box, not silently)
    text = traceback.format_exc()
    try:
        from tidalapo.paths import logs_dir

        (logs_dir() / "startup-error.txt").write_text(text, encoding="utf-8")
    except Exception:
        pass
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, "TidalAPO could not start:\n\n" + text[-1500:], "TidalAPO", 0x10)
    raise
