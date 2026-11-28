"""Redaction of credentials and signed stream URLs from logs and UI messages.

Every log handler installed by :func:`setup_logging` carries
:class:`RedactingFilter`, which also covers records emitted by tidalapi,
requests/urllib3 and the libmpv log bridge.
"""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from pathlib import Path

_URL = re.compile(r"(?i)\b(https?|wss?)://([^/\s'\"<>]+)([^\s'\"<>]*)")
_JWT = re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")
_KV = re.compile(
    r"(?i)([\"']?\b(?:access_?token|refresh_?token|id_?token|token|code|device_?code|"
    r"client_?secret|client_?id|authorization|password|secret|session_?id|sessionId|"
    r"code_?verifier|code_?challenge|keyId|key_?id)[\"']?\s*[:=]\s*[\"']?)([^\s\"'&,;}]+)"
)
_LONG_SECRET = re.compile(r"\b[A-Za-z0-9_-]{48,}\b")


def redact(text: object) -> str:
    """Remove anything that looks like a credential or a signed URL."""
    s = str(text)
    s = _URL.sub(lambda m: f"{m.group(1)}://{m.group(2)}/<redacted>" if m.group(3) not in ("", "/") else m.group(0), s)
    s = _JWT.sub("<redacted-jwt>", s)
    s = _BEARER.sub(lambda m: f"{m.group(1)} <redacted>", s)
    s = _KV.sub(lambda m: f"{m.group(1)}<redacted>", s)
    s = _LONG_SECRET.sub("<redacted>", s)
    return s


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # malformed format args - keep the raw template
            message = str(record.msg)
        record.msg = redact(message)
        record.args = None
        if record.exc_info:
            # Render the traceback now so it can be redacted too.
            formatter = logging.Formatter()
            record.exc_text = redact(formatter.formatException(record.exc_info))
            record.exc_info = None
        return True


def setup_logging(log_dir: Path | None = None, level: int = logging.INFO) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:  # windowed (frozen) apps have no console
        handlers.append(logging.StreamHandler())
    if log_dir is not None:
        handlers.append(logging.handlers.RotatingFileHandler(
            log_dir / "tidalapo.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"))
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(RedactingFilter())
        root.addHandler(h)
    # Third-party request logging at DEBUG would include full URLs; keep it quiet.
    for noisy in ("urllib3", "requests", "tidalapi"):
        logging.getLogger(noisy).setLevel(max(level, logging.INFO))
