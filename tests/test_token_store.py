"""MOCKED tests of the keyring token store (fake keyring backend, no OS store)."""

from __future__ import annotations

import pytest

from tidalapo.auth.token_store import (
    CHUNK_CHARS,
    SERVICE,
    KeyringTokenStore,
    MemoryTokenStore,
    TokenStoreUnavailable,
)


def test_memory_store_describes_why_it_is_memory_only():
    assert MemoryTokenStore().describe() == "memory only (no secure OS credential store available)"
    assert MemoryTokenStore(reason="not saved").describe() == "memory only (not saved)"
    assert MemoryTokenStore(reason="not saved").persistent is False


class SecureBackend:
    priority = 5


class FakeKeyring:
    def __init__(self, backend=None):
        self.data = {}
        self._backend = backend or SecureBackend()

    def get_keyring(self):
        return self._backend

    def get_password(self, service, key):
        return self.data.get((service, key))

    def set_password(self, service, key, value):
        assert len(value) <= 1280, "Windows Credential Manager blob limit (1280 UTF-16 chars)"
        self.data[(service, key)] = value

    def delete_password(self, service, key):
        self.data.pop((service, key), None)


def test_round_trip_with_chunking_and_shrink():
    kr = FakeKeyring()
    store = KeyringTokenStore(keyring_module=kr)
    big = {"access_token": "a" * 2500, "refresh_token": "r" * 900, "is_pkce": True}
    store.save(big)
    assert int(kr.data[(SERVICE, "session#count")]) > 3
    assert store.load() == big
    store.save({"access_token": "short"})
    assert store.load() == {"access_token": "short"}
    assert all(len(v) <= CHUNK_CHARS for (s, k), v in kr.data.items() if k != "session#count")
    assert len([k for k in kr.data if k[1] != "session#count"]) == 1  # stale chunks removed
    store.clear()
    assert kr.data == {} and store.load() is None


def test_insecure_backend_refused():
    class Fail:
        priority = 0
    with pytest.raises(TokenStoreUnavailable):
        KeyringTokenStore(keyring_module=FakeKeyring(Fail()))


def test_corrupt_data_is_ignored():
    kr = FakeKeyring()
    store = KeyringTokenStore(keyring_module=kr)
    kr.data[(SERVICE, "session#count")] = "2"
    kr.data[(SERVICE, "session#0")] = "{not json"
    assert store.load() is None
