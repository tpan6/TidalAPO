"""The EQ for the rest of Windows (Equalizer APO's TidalAPO.txt) and starting with Windows."""

import plistlib
import sys

import pytest

from tidalapo import autostart
from tidalapo.eq import system_eq
from tidalapo.eq.apo_parser import parse_apo_text
from tidalapo.eq.model import BiquadFilter, EqPreset, FilterKind, WidthType

GUID = "{1c325b8c-8b1f-4677-b782-407c8f4ce97f}"
USER_CONFIG = "# Include: He6.txt\r\n# Include: He6se_V2.txt\r\n# Include: He6se_V2_Oratory.txt\r\n"


def preset():
    return EqPreset("He6", -6.5, (
        BiquadFilter(FilterKind.PEAKING, 105.0, 4.0, 0.7, WidthType.Q, apo_type="PK"),
        BiquadFilter(FilterKind.HIGH_SHELF, 10000.0, -3.0, 0.7, WidthType.Q, apo_type="HSC"),
    ))


@pytest.fixture
def apo(tmp_path):
    (tmp_path / "config.txt").write_bytes(USER_CONFIG.encode())
    return tmp_path


def test_device_guid():
    assert system_eq.device_guid("wasapi/{1C325B8C-8B1F-4677-B782-407C8F4CE97F}") == GUID
    assert system_eq.device_guid("auto") is None and system_eq.device_guid(None) is None


def test_render_one_section_per_device():
    text = system_eq.render([system_eq.Section(GUID, "Speakers (FiiO K11) - He6", preset()),
                             system_eq.Section("{00000000-0000-0000-0000-000000000001}", "Other - EQ off", None)])
    lines = text.split("\r\n")
    assert f"Device: {GUID}" in lines and "Preamp: -6.5 dB" in lines
    assert lines[-2] == "Device: all"                      # (anything after the Include: every device again)
    assert "# Other - EQ off: no EQ" in lines
    # the filters are Equalizer APO syntax that reads back to the same EQ
    k11 = text.split(f"Device: {GUID}")[1].split("Device:")[0]
    back = parse_apo_text(k11, "x").preset
    assert back.preamp_db == -6.5 and len(back.filters) == 2
    assert back.filters[0].freq_hz == 105.0 and back.filters[1].kind is FilterKind.HIGH_SHELF


def test_install_keeps_the_users_lines_and_uninstall_restores_them(apo):
    text = system_eq.render([system_eq.Section(GUID, "K11", preset())])
    assert system_eq.install(apo, text)
    cfg = (apo / "config.txt").read_bytes().decode()
    assert cfg.startswith(USER_CONFIG)                     # their lines, byte for byte, CRLF kept
    assert cfg.endswith(f"{system_eq.COMMENT_LINE}\r\n{system_eq.INCLUDE_LINE}\r\n")
    assert (apo / "TidalAPO.txt").read_bytes() == text.encode()
    assert system_eq.include_present(apo) and system_eq.other_active_lines(apo) == []
    assert not system_eq.install(apo, text)               # nothing changed: nothing written (no APO reload)
    assert system_eq.uninstall(apo)
    assert (apo / "config.txt").read_bytes() == USER_CONFIG.encode()     # exactly as it was
    assert not (apo / "TidalAPO.txt").exists() and not system_eq.include_present(apo)


def test_other_active_lines_are_reported(apo):
    (apo / "config.txt").write_text("Include: He6.txt\n# Include: Meze.txt\nPreamp: -3 dB\n")
    system_eq.install(apo, system_eq.render([]))
    assert system_eq.other_active_lines(apo) == ["Include: He6.txt", "Preamp: -3 dB"]


def test_config_dir_override(apo, monkeypatch):
    monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(apo))
    assert system_eq.config_dir() == apo
    monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(apo / "missing"))
    assert system_eq.config_dir() is None


# ------------------------------------------------------------------ start with Windows / at login
def test_autostart_command_starts_minimized():
    cmd = autostart.command()
    assert cmd[-1] == "--minimized"
    if not getattr(sys, "frozen", False):
        assert cmd[1].endswith("launch_tidalapo.pyw")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows registry")
def test_autostart_windows_run_entry():
    import subprocess
    import winreg

    assert "TidalAPO-tests" in autostart.RUN_KEY          # (conftest: never the real start-up list)
    autostart.set_enabled(True)
    assert autostart.is_enabled()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.RUN_KEY) as k:
        assert winreg.QueryValueEx(k, "TidalAPO")[0] == subprocess.list2cmdline(autostart.command())
    assert not autostart.disabled_by_windows()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, autostart.APPROVED_KEY) as k:   # Task Manager: off
        winreg.SetValueEx(k, "TidalAPO", 0, winreg.REG_BINARY, bytes([3]) + bytes(11))
    assert autostart.disabled_by_windows()
    autostart.set_enabled(False)
    assert not autostart.is_enabled()
    autostart.set_enabled(False)                           # (already off: fine)


def test_autostart_macos_launch_agent(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    autostart.set_enabled(True)
    assert autostart.is_enabled()
    plist = plistlib.loads(autostart._mac_plist().read_bytes())
    assert plist["RunAtLoad"] is True and plist["ProgramArguments"][-1] == "--minimized"
    autostart.set_enabled(False)
    assert not autostart.is_enabled()


def test_zoom_restart_does_not_start_minimized(monkeypatch):
    from tidalapo.app import relaunch_argv

    monkeypatch.setattr(sys, "argv", ["tidalapo", "--minimized"])
    assert "--minimized" not in relaunch_argv(["--resume"])
