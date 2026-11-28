"""Feasibility probe 2 (unofficial TIDAL login + full-length stream). See tidalapo/probes/tidal_route.py."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tidalapo.probes.tidal_route import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
