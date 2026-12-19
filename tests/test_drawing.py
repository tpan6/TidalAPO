"""The cached text drawing (TextCache, paint_links) draws exactly what plain drawText drew.

Rows and cards are redrawn on every scroll frame, so their text is laid out once (QStaticText) instead of every
frame. These tests draw the same text both ways on an opaque surface - where the window would use ClearType -
and require identical pixels.

They need real fonts: Qt's offscreen platform has none on Windows (every glyph is a box, with made-up metrics),
so there the comparison runs in a child process on the normal Windows platform (it opens no window).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

STRINGS = ["Adventure of a Lifetime", "A very long title that will certainly not fit into its column at all",
           "Ünïcödé — ✓ ★ 日本語", "Album <b>not bold</b>", "", "4:23", "Last month", "303 101"]
LINKS = [("1", "Artist One"), ("2", "Artist Two"), (None, "Not a link"), ("3", "A Third, Long Name Here")]


def compare() -> list[str]:
    """Every case drawn both ways; the ones whose pixels differ."""
    from PySide6.QtCore import QRect, Qt
    from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter
    from PySide6.QtWidgets import QApplication

    from tidalapo.ui import theme
    from tidalapo.ui.widgets import TextCache, link_spans, paint_links, scaled_font

    app = QApplication.instance() or QApplication([])
    app.setStyleSheet(theme.STYLE)
    base = QFont(app.font())
    base.setPixelSize(14)
    bold = QFont(base)
    bold.setWeight(QFont.Weight.Medium)
    under = QFont(base)
    under.setUnderline(True)
    fonts = [base, bold, under, scaled_font(base, 0.92), scaled_font(base, 1.3, QFont.Weight.DemiBold)]

    def canvas(draw) -> QImage:
        img = QImage(900, 60, QImage.Format.Format_RGB32)
        img.fill(QColor(theme.BG))
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QColor("#d9d9d9"))
        draw(p)
        p.end()
        return img

    failures = []
    cache = TextCache()
    rects = [QRect(7, 10, 300, 48), QRect(3, 5, 120, 18), QRect(11, 0, 640, 20),
             QRect(0, 3, 40, 12)]                              # (the last: a line taller than its box)
    for rect in rects:
        for font in fonts:
            fm = QFontMetrics(font)
            for text in STRINGS:
                for align in (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignHCenter):
                    def plain(p, font=font, fm=fm, text=text, align=align, rect=rect):
                        p.setFont(font)
                        p.drawText(rect, int(align | Qt.AlignmentFlag.AlignVCenter),
                                   fm.elidedText(text, Qt.TextElideMode.ElideRight, rect.width()))

                    def cached(p, font=font, text=text, align=align, rect=rect):
                        for _ in range(2):                       # (laid out, then from the cache)
                            p.fillRect(p.device().rect(), QColor(theme.BG))
                            cache.draw(p, font, rect, text, align=align)

                    if canvas(plain) != canvas(cached):
                        failures.append(f"text {text!r} {font.key()} {int(align)} {rect.getRect()}")

    for width in (900, 260, 90):
        rect = QRect(5, 4, width - 10, 40)
        for hovered in (-1, 0, 1, 2):
            def plain_links(p, rect=rect, hovered=hovered):     # (the drawing before the cache)
                fm = QFontMetrics(base)
                spans = link_spans(fm, LINKS, rect)
                for i, (r, link_id, name) in enumerate(spans):
                    f = QFont(base)
                    f.setUnderline(i == hovered and link_id is not None)
                    p.setFont(f)
                    p.drawText(r, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), name)
                    if i < len(spans) - 1:
                        p.setFont(base)
                        p.drawText(QRect(r.right() + 1, r.y(), fm.horizontalAdvance(", ") + 2, r.height()),
                                   int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft), ",")

            def cached_links(p, rect=rect, hovered=hovered):
                for _ in range(2):
                    p.fillRect(p.device().rect(), QColor(theme.BG))
                    paint_links(p, base, LINKS, rect, QColor("#d9d9d9"), hovered)

            if canvas(plain_links) != canvas(cached_links):
                failures.append(f"links width {width} hovered {hovered}")
    return failures


def _has_fonts() -> bool:
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication([])
    return bool(QFontDatabase.families())


def test_cached_text_and_links_draw_the_same_pixels_as_drawText():
    if _has_fonts():
        failures = compare()
    elif sys.platform == "win32":
        env = {**os.environ, "QT_QPA_PLATFORM": "windows", "PYTHONIOENCODING": "utf-8"}
        out = subprocess.run([sys.executable, __file__], capture_output=True, text=True, encoding="utf-8", env=env,
                             timeout=120, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        assert out.returncode == 0, out.stderr[-2000:]
        failures = json.loads(out.stdout.strip().splitlines()[-1])
    else:
        pytest.skip("no fonts in this Qt platform")
    assert failures == []


def test_text_cache_stays_bounded():
    from PySide6.QtGui import QFont

    from tidalapo.ui.widgets import TextCache

    _has_fonts()
    cache = TextCache()
    font = QFont()
    for i in range(TextCache.LIMIT + 50):
        cache.get(font, f"t{i}", 100)
    assert len(cache._texts) <= TextCache.LIMIT


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    print(json.dumps(compare()))


def test_pictures_are_made_at_the_windows_pixel_ratio(monkeypatch):
    """Covers, placeholders and icons match the window's pixel ratio (screen x zoom), so they're copied to the
    screen as they are instead of being resampled on every repaint (they used to be made at 2x)."""
    from PySide6.QtGui import QColor, QImage

    from tidalapo.ui import icons, images

    _has_fonts()
    assert icons.screen_dpr() > 0
    for dpr in (1.0, 1.1, 2.0):
        monkeypatch.setattr(icons, "screen_dpr", lambda dpr=dpr: dpr)
        monkeypatch.setattr(images, "screen_dpr", lambda dpr=dpr: dpr)
        src = QImage(64, 64, QImage.Format.Format_RGB32)
        src.fill(QColor("#4a6fa5"))
        for pm in (images.rounded(src, 176, 6), images.placeholder(176, "album"), icons.pixmap("play", "#fff", 18)):
            assert pm.devicePixelRatio() == dpr
        assert images.rounded(src, 176, 6).width() == round(176 * dpr)
        assert images.placeholder(48, "note", 2) is images.placeholder(48, "note", 2)   # (made once, not per paint)
        assert icons.pixmap("play", "#fff", 18) is icons.pixmap("play", "#fff", 18)


def test_spectrum_bars_follow_the_accent():
    """The bars are teal, and gold while a hi-res track plays - also when the page was opened before it started."""
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QApplication

    from tidalapo.ui import theme
    from tidalapo.ui.spectrum import SpectrumView

    app = QApplication.instance() or QApplication([])
    v = SpectrumView(lambda: None)
    v.resize(600, 160)
    was = theme.ACCENT == theme.GOLD
    try:
        theme.set_accent(False)
        v._backdrop()
        teal = v._bar_brush.gradient().stops()
        theme.set_accent(True)
        v._backdrop()
        gold = v._bar_brush.gradient().stops()
        assert teal != gold and QColor(theme.GOLD) in [c for _, c in gold]
    finally:
        theme.set_accent(was)
        v.deleteLater()
        app.processEvents()
