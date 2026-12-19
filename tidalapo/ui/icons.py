"""Small line-icon set (24x24 SVG, drawn for TidalAPO) rendered through Qt's SVG image plugin."""

from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_STROKE = 'fill="none" stroke="{c}" stroke-width="{w}" stroke-linecap="round" stroke-linejoin="round"'

# Each entry: inner SVG markup. "{s}" = stroke attributes, "{c}" = colour.
_ICONS: dict[str, str] = {
    "play": '<path d="M7 4.5v15l12.5-7.5z" fill="{c}"/>',
    "pause": '<rect x="6" y="4.5" width="4" height="15" rx="1" fill="{c}"/><rect x="14" y="4.5" width="4" height="15" rx="1" fill="{c}"/>',
    "next": '<path d="M5 5v14l10-7z" fill="{c}"/><rect x="16.5" y="5" width="2.5" height="14" rx="1" fill="{c}"/>',
    "prev": '<path d="M19 5v14L9 12z" fill="{c}"/><rect x="5" y="5" width="2.5" height="14" rx="1" fill="{c}"/>',
    "shuffle": '<g {s}><path d="M3 7h3.5c2 0 3.3 1 4.4 2.6l2.2 3.3c1.1 1.6 2.4 2.6 4.4 2.6H21"/>'
               '<path d="M3 17h3.5c1.4 0 2.4-.5 3.3-1.4"/><path d="M14.2 8.4c.9-.9 1.9-1.4 3.3-1.4H21"/>'
               '<path d="M18 4l3 3-3 3"/><path d="M18 12.5l3 3-3 3"/></g>',
    "repeat": '<g {s}><path d="M4 12V9.5A3.5 3.5 0 0 1 7.5 6H20"/><path d="M17 3l3 3-3 3"/>'
              '<path d="M20 12v2.5a3.5 3.5 0 0 1-3.5 3.5H4"/><path d="M7 21l-3-3 3-3"/></g>',
    "repeat_one": '<g {s}><path d="M4 12V9.5A3.5 3.5 0 0 1 7.5 6H20"/><path d="M17 3l3 3-3 3"/>'
                  '<path d="M20 12v2.5a3.5 3.5 0 0 1-3.5 3.5H4"/><path d="M7 21l-3-3 3-3"/><path d="M11 10.5l1.5-1v5"/></g>',
    "heart": '<path {s} d="M12 20s-7.2-4.5-9.2-9.1A4.9 4.9 0 0 1 12 6.6a4.9 4.9 0 0 1 9.2 4.3C19.2 15.5 12 20 12 20z"/>',
    "heart_filled": '<path fill="{c}" stroke="{c}" stroke-width="1.6" stroke-linejoin="round" '
                    'd="M12 20s-7.2-4.5-9.2-9.1A4.9 4.9 0 0 1 12 6.6a4.9 4.9 0 0 1 9.2 4.3C19.2 15.5 12 20 12 20z"/>',
    "queue": '<g {s}><path d="M4 6h12"/><path d="M4 11h12"/><path d="M4 16h7"/></g><path d="M15 14v7l5.5-3.5z" fill="{c}"/>',
    "volume": '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" fill="{c}"/><g {s}><path d="M15.5 9a4 4 0 0 1 0 6"/>'
              '<path d="M18 6.5a7.5 7.5 0 0 1 0 11"/></g>',
    "mute": '<path d="M4 9.5h3.5L12 5.5v13l-4.5-4H4z" fill="{c}"/><g {s}><path d="M16 9.5l5 5"/><path d="M21 9.5l-5 5"/></g>',
    "search": '<g {s}><circle cx="11" cy="11" r="6.5"/><path d="M20 20l-4.2-4.2"/></g>',
    "clock": '<g {s}><circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/></g>',
    "back": '<path {s} d="M14.5 5.5L8 12l6.5 6.5"/>',
    "forward": '<path {s} d="M9.5 5.5L16 12l-6.5 6.5"/>',
    "home": '<g {s}><path d="M3.5 11L12 4l8.5 7"/><path d="M6 9.5V20h12V9.5"/></g>',
    "note": '<g {s}><path d="M9 17.5V5.5l10-2v12"/><circle cx="6.5" cy="17.5" r="2.5"/><circle cx="16.5" cy="15.5" r="2.5"/></g>',
    "album": '<g {s}><circle cx="12" cy="12" r="8.5"/><circle cx="12" cy="12" r="2.5"/></g>',
    "playlist": '<g {s}><path d="M3.5 6h12"/><path d="M3.5 11h12"/><path d="M3.5 16h7"/>'
                '<path d="M18 17.5V9.5l3-1"/><circle cx="16" cy="17.5" r="2"/></g>',
    "artist": '<g {s}><circle cx="12" cy="8" r="4"/><path d="M4.5 20.5a7.5 7.5 0 0 1 15 0"/></g>',
    "mix": '<g {s}><circle cx="12" cy="12" r="1.8"/><path d="M8.5 8.5a5 5 0 0 0 0 7"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/>'
           '<path d="M5.6 5.6a9 9 0 0 0 0 12.8"/><path d="M18.4 5.6a9 9 0 0 1 0 12.8"/></g>',
    "folder": '<path {s} d="M3.5 6.5a2 2 0 0 1 2-2h4l2 2.2h7a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/>',
    "eq": '<g {s}><path d="M5 20v-6"/><path d="M5 10V4"/><path d="M12 20v-9"/><path d="M12 7V4"/><path d="M19 20v-4"/>'
          '<path d="M19 12V4"/><path d="M2.5 14h5"/><path d="M9.5 7h5"/><path d="M16.5 16h5"/></g>',
    "output": '<g {s}><path d="M4 17v-5a8 8 0 0 1 16 0v5"/><path d="M20 18a2 2 0 0 1-2 2h-1v-6h3z"/>'
              '<path d="M4 18a2 2 0 0 0 2 2h1v-6H4z"/></g>',
    "account": '<g {s}><circle cx="12" cy="12" r="9"/><circle cx="12" cy="10" r="3"/><path d="M6.5 18.2a6.5 6.5 0 0 1 11 0"/></g>',
    "file": '<g {s}><path d="M14 3.5H7a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8.5z"/><path d="M14 3.5v5h5"/></g>',
    "plus": '<g {s}><path d="M12 5v14"/><path d="M5 12h14"/></g>',
    "close": '<g {s}><path d="M6.5 6.5l11 11"/><path d="M17.5 6.5l-11 11"/></g>',
    "more": '<g fill="{c}"><circle cx="5.5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="18.5" cy="12" r="1.6"/></g>',
    # lyrics: a microphone (the queue keeps the list-with-play icon, so the two are easy to tell apart)
    "lyrics": '<g {s}><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0"/>'
              '<path d="M12 17.5V21"/><path d="M8.5 21h7"/></g>',
    "expand": '<g {s}><path d="M4 14.5V20h5.5"/><path d="M20 9.5V4h-5.5"/><path d="M4 20l6-6"/><path d="M20 4l-6 6"/></g>',
    "collapse": '<g {s}><path d="M6 12.5h5.5V18"/><path d="M18 11.5h-5.5V6"/></g>',
    "refresh": '<g {s}><path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3"/><path d="M19.5 4.5v4.5H15"/></g>',
    "chevron_left": '<path {s} d="M14 6l-6 6 6 6"/>',
    "chevron_down": '<path {s} d="M6 9l6 6 6-6"/>',
    # a hi-fi speaker box (line out), not the volume cone
    "speaker": '<g {s}><rect x="6" y="2.5" width="12" height="19" rx="2.5"/><circle cx="12" cy="14.5" r="3.6"/>'
               '<circle cx="12" cy="7" r="1.3"/></g>',
    "chevron_right": '<path {s} d="M10 6l6 6-6 6"/>',
    "explicit": '<rect x="4" y="4" width="16" height="16" rx="3" fill="{c}"/>',
    "share": '<g {s}><path d="M12 15V3.5"/><path d="M7.5 8L12 3.5 16.5 8"/><path d="M5 12.5v6a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-6"/></g>',
    "check": '<path {s} d="M5 12.5l4.5 4.5L19 7.5"/>',
}

#: The TidalAPO logo (window/taskbar/shortcut icon): a dark rounded tile with an EQ-curve
#: running through three level bars - "a music player with a parametric EQ".
LOGO_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">
<defs>
 <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
  <stop offset="0" stop-color="#1d2b2a"/><stop offset="1" stop-color="#050707"/></linearGradient>
 <linearGradient id="wave" x1="0" y1="0" x2="1" y2="0">
  <stop offset="0" stop-color="#3be0d1"/><stop offset="1" stop-color="#7cf3ff"/></linearGradient>
</defs>
<rect x="8" y="8" width="240" height="240" rx="56" fill="url(#bg)"/>
<rect x="8.5" y="8.5" width="239" height="239" rx="55.5" fill="none" stroke="#3be0d1" stroke-opacity=".35" stroke-width="3"/>
<g fill="#ffffff" fill-opacity=".92">
 <rect x="62" y="104" width="22" height="92" rx="11"/>
 <rect x="117" y="64" width="22" height="132" rx="11"/>
 <rect x="172" y="124" width="22" height="72" rx="11"/>
</g>
<path d="M40 150 C 70 150, 80 92, 112 92 S 150 172, 184 150 S 206 118, 218 118" fill="none"
      stroke="url(#wave)" stroke-width="14" stroke-linecap="round"/>
</svg>"""


def logo_svg(gold: bool = False) -> str:
    """The logo; *gold*: the EQ line (and the tile's edge) in TIDAL's hi-res gold, while hi-res plays."""
    if not gold:
        return LOGO_SVG
    return (LOGO_SVG.replace('stop-color="#3be0d1"/><stop offset="1" stop-color="#7cf3ff"',
                             'stop-color="#ffd432"/><stop offset="1" stop-color="#fff0a6"')
            .replace('stroke="#3be0d1"', 'stroke="#ffd432"')
            .replace("#1d2b2a", "#2b2614"))


_app_icons: dict[bool, QIcon] = {}


def logo_pixmap(size: int, gold: bool = False) -> QPixmap:
    renderer = QSvgRenderer(QByteArray(logo_svg(gold).encode()))
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p)
    p.end()
    return pm


def app_icon(gold: bool = False) -> QIcon:
    ic = _app_icons.get(gold)
    if ic is None:
        ic = QIcon()
        for s in (16, 20, 24, 32, 40, 48, 64, 128, 256):
            ic.addPixmap(logo_pixmap(s, gold))
        _app_icons[gold] = ic
    return ic


def svg_markup(name: str, color: str = "#ffffff", stroke: float = 1.8) -> str:
    body = _ICONS[name].replace("{s}", _STROKE).replace("{c}", color).replace("{w}", f"{stroke:g}")
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">{body}</svg>'


def screen_dpr() -> float:
    """The pixel ratio the window draws at: the screen's, times the zoom (Ctrl + / -).

    Pictures made at exactly this ratio are copied to the screen as they are; at any other (they used to be
    made at 2x) they are resampled on every repaint - for a scroll frame's covers at 110 % zoom, ~8x the work.
    """
    from PySide6.QtGui import QGuiApplication

    app = QGuiApplication.instance()
    # (each screen's own ratio, not app.devicePixelRatio(): that one keeps its startup value after a live zoom)
    dpr = max((s.devicePixelRatio() for s in app.screens()), default=0.0) if app is not None else 0.0
    return round(dpr, 3) if dpr > 0 else 1.0


def pixmap(name: str, color: str = "#ffffff", size: int = 20, stroke: float = 1.8,
           dpr: float | None = None) -> QPixmap:
    """The icon as a pixmap at *dpr* (default: the window's, see screen_dpr)."""
    return _pixmap(name, color, size, stroke, dpr or screen_dpr())


@lru_cache(maxsize=512)
def _pixmap(name: str, color: str, size: int, stroke: float, dpr: float) -> QPixmap:
    renderer = QSvgRenderer(QByteArray(svg_markup(name, color, stroke).encode()))
    pm = QPixmap(round(size * dpr), round(size * dpr))
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(p)
    p.end()
    pm.setDevicePixelRatio(dpr)
    return pm


@lru_cache(maxsize=512)
def icon(name: str, color: str = "#ffffff", size: int = 20, active: str | None = None) -> QIcon:
    """*active*: colour used for the button's checked state."""
    ic = QIcon()
    ic.addPixmap(pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(pixmap(name, active or color, size), QIcon.Mode.Normal, QIcon.State.On)
    ic.addPixmap(pixmap(name, "#555555", size), QIcon.Mode.Disabled, QIcon.State.Off)
    return ic


def names() -> list[str]:
    return sorted(_ICONS)
