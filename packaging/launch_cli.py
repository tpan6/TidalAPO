"""PyInstaller entry point for TidalAPO-cli.exe (console: self-test, probes, device report)."""

import sys

from tidalapo.cli import main

if __name__ == "__main__":
    sys.exit(main())
