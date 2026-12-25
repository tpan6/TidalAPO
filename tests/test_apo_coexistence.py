"""TidalAPO next to an installed Equalizer APO: whatever its config.txt looks like, the EQ is heard exactly once
and the user's own lines stay as they are. (Scratch folders only: see conftest.)"""

import sys

import pytest

from tidalapo.eq import system_eq
from tidalapo.eq.model import BiquadFilter, EqPreset, FilterKind, WidthType

K11 = "{1c325b8c-8b1f-4677-b782-407c8f4ce97f}"
OTHER = "{82599be8-f2b7-46ec-9b19-44f3bd106939}"
EQ = EqPreset("x", -6.0, (BiquadFilter(FilterKind.PEAKING, 100.0, 4.0, 1.0, WidthType.Q, apo_type="PK"),))
TEXT = system_eq.render([system_eq.Section(K11, "K11", EQ)])


def config(tmp_path, data: bytes):
    (tmp_path / "config.txt").write_bytes(data)
    return tmp_path


def reached(raw: bytes) -> tuple[bool, str]:
    """What Equalizer APO does with config.txt on the K11 (DeviceFilterFactory / ChannelFilterFactory: lines after a
    'Device:' for another device are skipped, 'Channel:' holds until the next one): (Include read?, channels)."""
    device, channels = True, "all"
    for line in raw.decode("utf-8", "replace").splitlines():
        key, _, value = (part.strip() for part in line.partition(":"))
        if key == "Device":
            device = value == "all" or K11 in value
        elif device and key == "Channel":
            channels = value
        elif device and line.strip() == system_eq.INCLUDE_LINE:
            return True, channels
    return False, channels


# ------------------------------------------------------------------ config.txt
@pytest.mark.parametrize("users", [
    b"Device: Headset\r\nPreamp: -5 dB\r\n",                         # (the EQ was skipped on every other device)
    b"Channel: L\r\nPreamp: -1 dB\r\n",                              # (... or played on the left only)
    b"\xef\xbb\xbfDevice: Headset\r\nPreamp: -5 dB\r\n",             # with a byte order mark
    b"Include: peace.txt\r\n",
    b"",
])
def test_the_eq_is_reached_whatever_the_users_config_selects(tmp_path, users):
    apo = config(tmp_path, users)
    system_eq.install(apo, TEXT)
    raw = (apo / "config.txt").read_bytes()
    assert reached(raw) == (True, "all") and raw.startswith(b"\xef\xbb\xbf") == users.startswith(b"\xef\xbb\xbf")
    assert system_eq.include_present(apo) and not system_eq.install(apo, TEXT)
    system_eq.uninstall(apo)
    assert (apo / "config.txt").read_bytes() == users


def test_a_line_that_ended_up_under_another_device_is_moved(tmp_path):
    """Installed by an older TidalAPO, or the user put a 'Device:' line above it."""
    ours = f"{system_eq.COMMENT_LINE}\r\n{system_eq.INCLUDE_LINE}\r\n".encode()
    users = b"Device: Headset\r\nPreamp: -5 dB\r\n"
    apo = config(tmp_path, users + ours)
    assert not system_eq.include_present(apo)
    assert system_eq.install(apo, TEXT)
    raw = (apo / "config.txt").read_bytes()
    assert raw == ours + users and reached(raw) == (True, "all")


@pytest.mark.parametrize("users", [
    "Include: Kopfh\u00f6rer.txt\r\n".encode("cp1252") + "Include: \u65e5\u672c.txt\r\n".encode(),  # old + new encoding
    b"# a\nPreamp: -1 dB\r\n",                                       # mixed line endings
    b"Preamp: -1 dB\r\n\r\n\r\n",
])
def test_the_users_lines_stay_byte_for_byte(tmp_path, users):
    apo = config(tmp_path, users)
    system_eq.install(apo, TEXT)
    assert (apo / "config.txt").read_bytes().startswith(users)
    system_eq.uninstall(apo)
    assert (apo / "config.txt").read_bytes() == users


# ------------------------------------------------------------------ which devices it runs on
class FakeRegistry:
    """Just enough of winreg for _has_apo: one device's FxProperties."""

    def __init__(self, values):
        self.values = list(values.items())

    def OpenKey(self, _root, _path):
        import contextlib

        return contextlib.nullcontext()

    def EnumValue(self, _key, i):
        if i >= len(self.values):
            raise OSError
        return (*self.values[i], 1)


@pytest.mark.parametrize("values, runs", [
    ({"{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},5": "{EACD2258-FCAC-4FF4-B36D-419E924A6D79}"}, True),    # pre-mix
    ({"{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},7": "{EC1CC9CE-FAED-4822-828A-82A81A6F018F}"}, True),    # post-mix only
    ({"{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},5": "{EACD2258-FCAC-4FF4-B36D-419E924A6D79}",
      "{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5": 1}, False),        # "Audio enhancements: Off" in Windows: not run
    ({"{1da5d803-d492-4edd-8c23-e0c0ffee7f0e},5": 0,
      "{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},5": "{EACD2258-FCAC-4FF4-B36D-419E924A6D79}"}, True),
    ({"{d04e05a6-594b-4fb6-a80d-01af5eed7d1d},5": "{00000000-0000-0000-0000-000000000000}"}, False),
])
def test_devices_equalizer_apo_runs_on(values, runs):
    assert system_eq._has_apo(FakeRegistry(values), None, K11) is runs


@pytest.mark.skipif(sys.platform != "win32", reason="Windows audio devices")
def test_the_default_device_can_be_asked_for():
    from tidalapo.audio.wasapi_probe import default_render_device

    name = default_render_device()                                         # (None: a PC without sound)
    assert name is None or len(system_eq.device_guid(name)) == 38


# ------------------------------------------------------------------ in the app: heard exactly once
if sys.platform != "darwin":                       # (Equalizer APO is Windows software: switched off on a Mac)
    from .test_gui_offscreen import app, make_window, pump  # noqa: F401  (app: the fixture)

    @pytest.fixture
    def apo(tmp_path, monkeypatch):
        folder = tmp_path / "apo"
        folder.mkdir()
        (folder / "config.txt").write_bytes(b"")
        monkeypatch.setenv("TIDALAPO_APO_CONFIG_DIR", str(folder))
        monkeypatch.setattr(system_eq, "apo_devices", lambda: {K11: "Speakers (FiiO K11)"})
        monkeypatch.setattr(system_eq, "default_device_guid", lambda: K11)
        return folder

    def heard(c, folder) -> list[str]:
        """Who applies the EQ to TidalAPO's sound now?"""
        who = ["TidalAPO"] if c.engine.status().eq_enabled else []
        text = (folder / system_eq.INCLUDE_FILE).read_text() if (folder / system_eq.INCLUDE_FILE).is_file() else ""
        in_apo = "Filter" in text.partition(f"Device: {K11}")[2].partition("Device:")[0]
        if not c.settings.exclusive and in_apo and reached((folder / "config.txt").read_bytes())[0]:
            who.append("Equalizer APO")
        return who

    def test_the_eq_plays_when_equalizer_apos_folder_cannot_be_written(app, tmp_path, apo, monkeypatch):  # noqa: F811
        """No permission: TidalAPO counted on Equalizer APO all the same, and shared mode had no EQ at all."""
        def refused(*_a):
            raise PermissionError(13, "Access is denied")

        w, c, _ = make_window(app, tmp_path, {}, device=f"wasapi/{K11}", exclusive=False)
        try:
            c.set_graphic_gains("graphic10", [4.0] + [0.0] * 9)
            monkeypatch.setattr(system_eq, "_write_atomic", refused)
            c.set_system_eq(True)
            assert c.system_eq_error()
            assert pump(app, 3, lambda: heard(c, apo) == ["TidalAPO"])
            monkeypatch.undo()
        finally:
            w.close()
            pump(app, 0.3)

    @pytest.mark.parametrize("old_eq", [False, True])
    def test_the_system_default_device_gets_the_eq_once(app, tmp_path, apo, old_eq):  # noqa: F811
        """'System default device' (a fresh install): other apps got no EQ, or - with an EQ saved for that DAC
        earlier - TidalAPO in shared mode got both."""
        saved = {}
        if old_eq:
            from tidalapo.eq.device_eq import DeviceEq
            saved = {f"wasapi/{K11}": DeviceEq(enabled=True, mode="graphic10", graphic10=[-6.0] + [0.0] * 9).to_dict()}
        w, c, _ = make_window(app, tmp_path, {}, device="auto", exclusive=False, device_eq=saved)
        try:
            c.set_graphic_gains("graphic10", [4.0] + [0.0] * 9)
            c.set_system_eq(True)
            assert pump(app, 3, lambda: heard(c, apo) == ["Equalizer APO"])
            assert "Gain 4 dB" in (apo / system_eq.INCLUDE_FILE).read_text()      # the EQ in use, not the old one
            assert "isn't" not in w.system_eq_box.note.text()
            c.set_output(exclusive=True)
            assert pump(app, 3, lambda: heard(c, apo) == ["TidalAPO"])
        finally:
            w.close()
            pump(app, 0.3)

    def test_an_eq_change_right_before_closing_reaches_equalizer_apo(app, tmp_path, apo):  # noqa: F811
        w, c, _ = make_window(app, tmp_path, {}, device=f"wasapi/{K11}", exclusive=True)
        try:
            c.set_system_eq(True)
            pump(app, 0.5)
            c.set_graphic_gains("graphic10", [5.0] + [0.0] * 9)
        finally:
            w.close()                                                 # (at once: before the 300 ms are over)
        assert "Gain 5 dB" in (apo / system_eq.INCLUDE_FILE).read_text()
        (apo / "config.txt").write_bytes(b"")
        pump(app, 1)
        assert (apo / "config.txt").read_bytes() == b""               # closed: it doesn't touch the files any more

    def test_says_when_equalizer_apos_own_eq_adds_to_this_one(app, tmp_path, apo):  # noqa: F811
        (apo / "config.txt").write_bytes(b"Include: MyHeadphones.txt\r\n")
        w, c, _ = make_window(app, tmp_path, {}, device=f"wasapi/{K11}", exclusive=True)
        note = w.system_eq_box.note
        try:
            c.set_graphic_gains("graphic10", [4.0] + [0.0] * 9)
            assert not note.text()                                    # exclusive mode bypasses it: nothing to say
            c.set_output(exclusive=False)
            assert pump(app, 3, lambda: "twice" in note.text())
            c.set_output(exclusive=True)
            assert pump(app, 3, lambda: not note.text())
            assert (apo / "config.txt").read_bytes() == b"Include: MyHeadphones.txt\r\n"      # (switched off: untouched)
        finally:
            w.close()
            pump(app, 0.3)
