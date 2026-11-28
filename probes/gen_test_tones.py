"""Write 24-bit stereo test tones at 44.1/48/88.2/96/176.4/192 kHz."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tidalapo.tools.signals import main  # noqa: E402

if __name__ == "__main__":
    main()
