"""PyInstaller entry point for TidalAPO.exe (windowed)."""

import sys

from tidalapo.app import main

if __name__ == "__main__":
    sys.exit(main())
