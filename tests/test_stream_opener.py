"""Players open DASH manifests one at a time (FFmpeg's DASH reader resets libxml2's global state after each one,
which crashes another player reading a manifest at that moment)."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import threading
import time
from types import SimpleNamespace

import pytest

from tidalapo.audio import mpv_loader
from tidalapo.audio.mpv_loader import StreamOpener, is_dash

START, END, LOADED = 6, 7, 8
FAKE_MPV = SimpleNamespace(MpvEventID=SimpleNamespace(START_FILE=START, END_FILE=END, FILE_LOADED=LOADED))


class FakePlayer:
    def __init__(self):
        self.callbacks, self.loaded = [], []

    def register_event_callback(self, cb):
        self.callbacks.append(cb)

    def command(self, name, url, *args):
        self.loaded.append(url)

    def event(self, eid):
        for cb in self.callbacks:
            cb(SimpleNamespace(event_id=SimpleNamespace(value=eid)))


def free():
    if mpv_loader._DASH_OPEN.acquire(blocking=False):
        mpv_loader._DASH_OPEN.release()
        return True
    return False


def test_dash_is_recognised():
    assert is_dash(r"C:\Users\x\AppData\Local\Temp\tidalapo-1.mpd") and is_dash("https://h/a.MPD?token=1")
    assert not is_dash("https://sp-pr-fa.audio.tidal.com/x.flac?token=1") and not is_dash("song.flac")


def test_a_manifest_is_held_until_its_player_has_opened_it():
    p = FakePlayer()
    o = StreamOpener(FAKE_MPV, p)
    o.load("a.mpd", "replace")
    assert o.holding and not free()
    p.event(START)
    assert o.holding                                    # (still reading the manifest)
    p.event(LOADED)
    assert not o.holding and free()


def test_a_failed_open_lets_go_too():
    p = FakePlayer()
    o = StreamOpener(FAKE_MPV, p)
    o.load("a.mpd")
    p.event(START)
    p.event(END)
    assert not o.holding and free()


def test_replacing_a_song_keeps_the_hold_until_the_new_one_has_opened():
    p = FakePlayer()
    o = StreamOpener(FAKE_MPV, p)
    o.load("a.mpd", "replace")
    p.event(START)
    o.load("b.mpd", "replace")                          # (a skipped before it finished opening)
    p.event(END)                                        # a's end: b hasn't opened yet
    assert o.holding
    p.event(START)
    assert o.holding
    p.event(END)                                        # b failed
    assert not o.holding and free()


def test_a_direct_file_after_a_manifest_lets_go_once_it_starts():
    p = FakePlayer()
    o = StreamOpener(FAKE_MPV, p)
    o.load("a.mpd", "replace")
    p.event(START)
    o.load("b.flac", "replace")
    p.event(END)
    assert o.holding                                    # (a's opening only ends when b starts)
    p.event(START)
    assert not o.holding and free()


def test_direct_files_never_wait_or_hold():
    other = FakePlayer()
    StreamOpener(FAKE_MPV, other).load("x.mpd")         # another player is opening a manifest
    try:
        p = FakePlayer()
        o = StreamOpener(FAKE_MPV, p)
        t0 = time.monotonic()
        o.load("b.flac")
        assert time.monotonic() - t0 < 0.1 and p.loaded == ["b.flac"] and not o.holding
    finally:
        other.event(START)
        other.event(LOADED)
    assert free()


def test_a_second_player_waits_for_the_first_to_finish_opening():
    a, b = FakePlayer(), FakePlayer()
    oa, ob = StreamOpener(FAKE_MPV, a), StreamOpener(FAKE_MPV, b)
    oa.load("a.mpd")
    t = threading.Thread(target=ob.load, args=("b.mpd",))
    t.start()
    time.sleep(0.2)
    assert b.loaded == []                               # (waiting)
    a.event(START)
    a.event(LOADED)
    t.join(2)
    assert b.loaded == ["b.mpd"] and ob.holding
    b.event(START)
    b.event(LOADED)
    assert free()


def test_a_hold_never_outlasts_open_hold_s(monkeypatch):
    monkeypatch.setattr(mpv_loader, "OPEN_HOLD_S", 0.2)
    p = FakePlayer()
    o = StreamOpener(FAKE_MPV, p)
    o.load("a.mpd")                                     # (the player never reports back)
    time.sleep(0.5)
    assert not o.holding and free()
    o.release()                                         # (letting go twice is harmless)
    assert free()


RACE = textwrap.dedent('''
    import sys, threading
    sys.path.insert(0, sys.argv[2])
    from pathlib import Path
    from tidalapo.audio.mpv_loader import StreamOpener, create_player, import_mpv

    mpd = Path(sys.argv[1])
    mpv = import_mpv()
    count = [0]

    def worker():
        p = create_player(mpv, ao="null", video=False, idle=True, load_scripts=False, ytdl=False,
                          msg_level="all=no")
        ended = threading.Event()
        p.event_callback("end-file")(lambda _e: ended.set())
        opener = StreamOpener(mpv, p)
        for _ in range(int(sys.argv[3])):
            ended.clear()
            opener.load(str(mpd))
            ended.wait(5)
            count[0] += 1
        p.terminate()
        opener.release()

    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    print("opened", count[0])
''')


def test_players_opening_manifests_side_by_side_dont_crash(tmp_path):
    """The crash itself: 4 real libmpv players in one process each open a DASH manifest over and over (without the
    one-at-a-time rule this crashes within a few seconds - an access violation in mpv's "opener" thread)."""
    try:
        mpv_loader.import_mpv()
    except Exception as exc:
        pytest.skip(f"libmpv unavailable: {exc}")
    mpd = tmp_path / "t.mpd"
    mpd.write_text('<?xml version="1.0" encoding="UTF-8"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
                   'profiles="urn:mpeg:dash:profile:isoff-main:2011" type="static" minBufferTime="PT4S" '
                   'mediaPresentationDuration="PT3M"><Period id="0"><AdaptationSet id="0" contentType="audio" '
                   'mimeType="audio/mp4"><Representation id="FLAC,44100,16" codecs="flac" bandwidth="900000" '
                   'audioSamplingRate="44100"><SegmentTemplate timescale="44100" initialization="init.mp4" '
                   'media="seg$Number$.mp4" startNumber="1"><SegmentTimeline><S d="176128" r="44"/>'
                   '</SegmentTimeline></SegmentTemplate></Representation></AdaptationSet></Period></MPD>')
    script = tmp_path / "race.py"
    script.write_text(RACE)
    root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    r = subprocess.run([sys.executable, str(script), str(mpd), root, "100"], capture_output=True, text=True,
                       timeout=180)
    assert r.returncode == 0, f"crashed (exit {r.returncode:#x}): {r.stderr[-500:]}"
    assert "opened 400" in r.stdout


def test_players_start_whatever_number_format_the_system_uses(tmp_path):
    """libmpv refuses to start unless the number format (LC_NUMERIC) is "C", and Qt's QApplication switches to the
    system's on macOS and Linux - which crashed the Mac app's player. create_player sets "C" first."""
    code = textwrap.dedent('''
        import locale, sys
        sys.path.insert(0, sys.argv[1])
        from tidalapo.audio.mpv_loader import create_player, import_mpv
        mpv = import_mpv()
        for name in ("German_Germany.1252", "de_DE.UTF-8", "fr_FR.UTF-8", "en_US.UTF-8", "C.UTF-8"):
            try:
                locale.setlocale(locale.LC_NUMERIC, name)
                break
            except locale.Error:
                continue
        else:
            print("SKIP no other number format here")
            sys.exit(0)
        p = create_player(mpv, ao="null", video=False, idle=True, load_scripts=False)
        print("OK" if p.handle else "NO HANDLE", name)
        p.terminate()
    ''')
    try:
        mpv_loader.import_mpv()
    except Exception as exc:
        pytest.skip(f"libmpv unavailable: {exc}")
    root = str(__import__("pathlib").Path(__file__).resolve().parents[1])
    r = subprocess.run([sys.executable, "-c", code, root], capture_output=True, text=True, timeout=60)
    if r.stdout.startswith("SKIP"):
        pytest.skip(r.stdout.strip())
    assert r.returncode == 0 and r.stdout.startswith("OK"), (r.returncode, r.stdout, r.stderr[-800:])
