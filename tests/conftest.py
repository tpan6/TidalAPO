"""Shared test setup: the tests run on real machines, so nothing here may touch the user's system."""

import sys

import pytest

TEST_KEY = r"Software\TidalAPO-tests"


@pytest.fixture(autouse=True)
def _never_touch_the_real_system(tmp_path_factory, monkeypatch):
    """Equalizer APO may really be installed where the tests run: point TidalAPO at an empty scratch folder
    (no config.txt -> "not installed") and report no devices, unless a test sets up its own. The start-up
    entry (Windows Run key / macOS launch agent / Linux autostart file) goes to a scratch place too."""
    monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(tmp_path_factory.mktemp("no-equalizer-apo")))
    monkeypatch.setattr("tidalapo.eq.system_eq.apo_devices", lambda: {})
    monkeypatch.setattr("tidalapo.eq.system_eq.default_device_guid", lambda: None)
    scratch = tmp_path_factory.mktemp("autostart")
    monkeypatch.setattr("tidalapo.autostart.RUN_KEY", TEST_KEY + r"\Run")
    monkeypatch.setattr("tidalapo.autostart.APPROVED_KEY", TEST_KEY + r"\Approved")
    monkeypatch.setattr("tidalapo.autostart._mac_plist", lambda: scratch / "com.tidalapo.player.plist")
    monkeypatch.setattr("tidalapo.autostart._linux_desktop", lambda: scratch / "tidalapo.desktop")


@pytest.fixture(scope="session", autouse=True)
def _remove_test_registry_key():
    yield
    if sys.platform == "win32":
        import winreg

        for sub in (TEST_KEY + r"\Run", TEST_KEY + r"\Approved", TEST_KEY):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, sub)
            except OSError:
                pass
