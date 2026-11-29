"""OS-backed token storage.

On Windows this uses ``keyring``'s WinVaultKeyring backend, i.e. the Windows
Credential Manager (Generic credentials, target names starting with
``TidalAPO/tidal``). Tokens are never written to plain files. If no secure
backend is available (e.g. a headless Linux box without Secret Service), the
store refuses to persist and the session stays in memory only.

Windows limits a credential blob to 2560 bytes (1280 UTF-16 characters), and
OAuth tokens can approach that, so values are split into chunks.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Protocol

log = logging.getLogger(__name__)

SERVICE = "TidalAPO/tidal"
CHUNK_CHARS = 1000
_INSECURE_BACKENDS = {
    "keyring.backends.fail.Keyring",
    "keyring.backends.null.Keyring",
    "keyrings.alt.file.PlaintextKeyring",
    "keyrings.alt.file.EncryptedKeyring",  # file based, password prompt in terminal
}


class TokenStoreUnavailable(RuntimeError):
    pass


class TokenStore(Protocol):
    def load(self) -> dict[str, Any] | None: ...
    def save(self, data: dict[str, Any]) -> None: ...
    def clear(self) -> None: ...
    @property
    def persistent(self) -> bool: ...
    def describe(self) -> str: ...


class MemoryTokenStore:
    """Fallback when no OS store exists (or saving was not requested). Nothing survives a restart."""

    def __init__(self, reason: str = "no secure OS credential store available") -> None:
        self._data: dict[str, Any] | None = None
        self._reason = reason

    def load(self) -> dict[str, Any] | None:
        return dict(self._data) if self._data else None

    def save(self, data: dict[str, Any]) -> None:
        self._data = dict(data)

    def clear(self) -> None:
        self._data = None

    @property
    def persistent(self) -> bool:
        return False

    def describe(self) -> str:
        return f"memory only ({self._reason})"


class KeyringTokenStore:
    def __init__(self, account: str = "session", keyring_module: Any = None) -> None:
        if keyring_module is None:
            import keyring as keyring_module  # noqa: PLC0415
        self._kr = keyring_module
        self._account = account
        backend = self._kr.get_keyring()
        name = f"{type(backend).__module__}.{type(backend).__qualname__}"
        priority = getattr(backend, "priority", 1)
        if name in _INSECURE_BACKENDS or (isinstance(priority, (int, float)) and priority <= 0):
            raise TokenStoreUnavailable(f"no secure credential store available (keyring backend: {name})")
        self._backend_name = name

    @property
    def persistent(self) -> bool:
        return True

    def describe(self) -> str:
        if "Windows" in self._backend_name or "WinVault" in self._backend_name:
            return "Windows Credential Manager"
        return f"OS keyring ({self._backend_name})"

    def _key(self, suffix: str) -> str:
        return f"{self._account}#{suffix}"

    def load(self) -> dict[str, Any] | None:
        try:
            count_s = self._kr.get_password(SERVICE, self._key("count"))
            if not count_s:
                return None
            parts = []
            for i in range(int(count_s)):
                part = self._kr.get_password(SERVICE, self._key(str(i)))
                if part is None:
                    log.warning("stored TIDAL session is incomplete; ignoring it")
                    return None
                parts.append(part)
            data = json.loads("".join(parts))
            return data if isinstance(data, dict) else None
        except Exception as exc:  # never leak token contents in the log
            log.warning("could not read the stored TIDAL session (%s)", type(exc).__name__)
            return None

    def save(self, data: dict[str, Any]) -> None:
        blob = json.dumps(data, separators=(",", ":"))
        chunks = [blob[i:i + CHUNK_CHARS] for i in range(0, len(blob), CHUNK_CHARS)] or [""]
        old_count = self._kr.get_password(SERVICE, self._key("count"))
        for i, chunk in enumerate(chunks):
            self._kr.set_password(SERVICE, self._key(str(i)), chunk)
        self._kr.set_password(SERVICE, self._key("count"), str(len(chunks)))
        if old_count and int(old_count) > len(chunks):
            for i in range(len(chunks), int(old_count)):
                self._delete(self._key(str(i)))

    def _delete(self, key: str) -> None:
        try:
            self._kr.delete_password(SERVICE, key)
        except Exception:
            pass

    def clear(self) -> None:
        count_s = None
        try:
            count_s = self._kr.get_password(SERVICE, self._key("count"))
        except Exception:
            pass
        self._delete(self._key("count"))
        for i in range(int(count_s) if count_s and count_s.isdigit() else 0):
            self._delete(self._key(str(i)))


def default_token_store() -> TokenStore:
    try:
        return KeyringTokenStore()
    except Exception as exc:
        log.warning("TIDAL login will not be remembered: %s", exc)
        return MemoryTokenStore()
