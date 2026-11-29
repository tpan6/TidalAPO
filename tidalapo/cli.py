"""Console entry point (``TidalAPO-cli.exe`` in the portable build, or ``python -m tidalapo.cli``).

Subcommands:
  self-test       non-interactive bundle/software check (no audio hardware needed)
  devices         native WASAPI exclusive capabilities of every device (Windows)
  probe-local     feasibility probe 1: local files at several rates, exclusive + EQ
  probe-tidal     feasibility probe 2: TIDAL browser login + full-length stream check
  tones DIR       write 24-bit test tones at 44.1-192 kHz
  import-check F  validate an Equalizer APO preset and print the lavfi graph + headroom
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "self-test":
        from tidalapo.tools.selftest import run

        return run()
    if cmd == "devices":
        from tidalapo.audio.wasapi_probe import main as probe

        sys.argv = ["devices", *rest]
        return probe()
    if cmd == "probe-local":
        from tidalapo.probes.local_playback import main as probe

        sys.argv = ["probe-local", *rest]
        return probe()
    if cmd == "probe-tidal":
        from tidalapo.probes.tidal_route import main as probe

        sys.argv = ["probe-tidal", *rest]
        return probe()
    if cmd == "tones":
        from tidalapo.tools.signals import main as tones

        sys.argv = ["tones", *rest]
        tones()
        return 0
    if cmd == "import-check":
        from tidalapo.eq import ApoImportError, analyse, build_mpv_af, parse_apo_file

        usage = "usage: import-check PRESET.txt\n\nValidate an Equalizer APO preset and print the lavfi graph + headroom."
        if not rest or rest[0] in ("-h", "--help"):
            print(usage)
            return 0 if rest else 2
        try:
            result = parse_apo_file(rest[0])
        except OSError as exc:
            print(f"Cannot read {rest[0]}: {exc.strerror or exc}")
            return 1
        except ApoImportError as exc:
            print(exc)
            for w in exc.warnings:
                print(f"  note: {w}")
            return 1
        p = result.preset
        print(f"OK: {p.name}: preamp {p.preamp_db:+.2f} dB, {len(p.filters)} filters ({len(p.enabled_filters)} enabled)")
        for i in result.issues:
            print(f"  note: {i}")
        for f in p.filters:
            print(f"  {'ON ' if f.enabled else 'OFF'} {f.describe()}")
        for rate in (44100, 48000, 96000, 192000):
            print(f"  {analyse(p, rate).summary()}")
        print("mpv af:", build_mpv_af(p))
        return 0
    print(f"unknown command {cmd!r}\n{__doc__}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
