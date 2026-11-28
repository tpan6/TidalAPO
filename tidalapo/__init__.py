"""TidalAPO - Windows music player with WASAPI-exclusive output, per-track
sample-rate switching and an in-player Equalizer APO compatible parametric EQ.

Package layout (each layer only depends on the ones listed before it):

* ``tidalapo.eq``        - Equalizer APO preset parsing, biquad reference maths,
                           libavfilter (lavfi) graph rendering, headroom analysis.
* ``tidalapo.audio``     - playback engine interface, the libmpv implementation,
                           the sample-rate guard and a native WASAPI format probe.
* ``tidalapo.auth``      - OS-backed token storage (Windows Credential Manager).
* ``tidalapo.providers`` - streaming provider interface, local files provider and
                           the *unofficial* TIDAL provider (tidalapi).
* ``tidalapo.player``    - queue and controller glueing provider + engine.
* ``tidalapo.ui``        - PySide6 user interface.
"""

__version__ = "0.1.0"
