"""Asynchronous cover-art loading with an on-disk HTTP cache and an in-memory pixmap cache.

Images are public CDN URLs (no tokens). Loading never blocks the UI thread: ``get()``
returns ``None`` until the picture arrives, then ``loaded`` fires and views repaint.
"""

from __future__ import annotations

import logging
import re
from collections import OrderedDict, deque
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkDiskCache, QNetworkReply, QNetworkRequest

from . import icons, theme
from .icons import screen_dpr

log = logging.getLogger(__name__)

_MAX_PIXMAPS = 1500
_MAX_IMAGES = 600
MAX_INFLIGHT = 8            # downloads at once; the rest wait, newest first
_SIZE_SUFFIX = re.compile(r"/\d+x\d+\.jpg$")


def image_base(url: str) -> str:
    """The same TIDAL image at any size (".../320x320.jpg" and ".../640x640.jpg" -> one key)."""
    return _SIZE_SUFFIX.sub("", url)


def rounded(img: QImage | QPixmap, size: int, radius: float, dpr: float | None = None) -> QPixmap:
    """Scale-to-fill (center crop) into a size x size pixmap with rounded corners
    (radius >= size/2 gives a circle), at *dpr* (default: the window's - drawn without resampling)."""
    dpr = dpr or screen_dpr()
    px = round(size * dpr)
    src = img if isinstance(img, QImage) else img.toImage()
    scaled = src.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    x, y = (scaled.width() - px) // 2, (scaled.height() - px) // 2
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, px, px), radius * dpr, radius * dpr)
    p.setClipPath(path)
    p.drawImage(0, 0, scaled, x, y, px, px)
    p.end()
    out.setDevicePixelRatio(dpr)
    return out


def placeholder(size: int, kind: str = "note", radius: float = 6, dpr: float | None = None) -> QPixmap:
    """The stand-in for a missing picture (made once per size and kind, not on every repaint)."""
    return _placeholder(size, kind, radius, dpr or screen_dpr())


@lru_cache(maxsize=256)
def _placeholder(size: int, kind: str, radius: float, dpr: float) -> QPixmap:
    px = round(size * dpr)
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, px, px), radius * dpr, radius * dpr)
    p.fillPath(path, QColor(theme.ACCENT_DIM if kind == "folder" else "#1e1e1e"))
    glyph = icons.pixmap(kind, theme.ACCENT if kind == "folder" else "#5a5a5a", max(12, size * 2 // 5), dpr=dpr)
    g = glyph.width()      # physical pixels; draw 1:1 (this painter works in physical pixels)
    p.drawPixmap(QRectF((px - g) / 2, (px - g) / 2, g, g), glyph, QRectF(0, 0, g, glyph.height()))
    p.end()
    out.setDevicePixelRatio(dpr)
    return out


class ImageLoader(QObject):
    loaded = Signal(str)   # url

    def __init__(self, cache_dir: Path | None = None, parent: QObject | None = None, offline: bool = False) -> None:
        super().__init__(parent)
        self.offline = offline
        self._nam = QNetworkAccessManager(self)
        if cache_dir is not None:
            disk = QNetworkDiskCache(self)
            disk.setCacheDirectory(str(cache_dir))
            disk.setMaximumCacheSize(400 * 1024 * 1024)
            self._nam.setCache(disk)
        self._nam.finished.connect(self._finished)
        self._images: OrderedDict[str, QImage] = OrderedDict()
        self._pixmaps: OrderedDict[tuple, QPixmap] = OrderedDict()
        self._pending: set[str] = set()
        self._failed: set[str] = set()
        self._waiting: deque[str] = deque()        # not sent yet: newest (= on screen now) first
        self._inflight = 0
        self._variants: dict[str, str] = {}        # image_base -> largest loaded url of that image
        self._stand_ins: dict[tuple, tuple[str, QPixmap]] = {}   # (url, size, radius) -> (other size, pixmap)

    def get(self, url: str | None, size: int, radius: float = 6.0) -> QPixmap | None:
        """The image as a rounded pixmap, or None while it is loading (``loaded`` fires later)."""
        if not url:
            return None
        key = (url, size, radius, screen_dpr())    # (after a zoom change: made again at the new ratio)
        pm = self._pixmaps.get(key)
        if pm is not None:
            self._pixmaps.move_to_end(key)
            return pm
        img = self._images.get(url)
        if img is None:
            self._request(url, priority=size >= 200)
            # Meanwhile show the same artwork at another size if it's already here (lists load 160 px,
            # the song page wants 640 px): instant, and the sharp one replaces it when it arrives.
            alt = self._variants.get(image_base(url))
            alt_img = self._images.get(alt) if alt else None
            if alt_img is None:
                return None
            hit = self._stand_ins.get(key)
            if hit is None or hit[0] != alt:                  # (scaled once, not on every repaint)
                hit = (alt, rounded(alt_img, size, radius))
                self._stand_ins[key] = hit
                while len(self._stand_ins) > 300:
                    self._stand_ins.pop(next(iter(self._stand_ins)))
            return hit[1]
        pm = rounded(img, size, radius)
        self._pixmaps[key] = pm
        while len(self._pixmaps) > _MAX_PIXMAPS:
            self._pixmaps.popitem(last=False)
        return pm

    def prefetch(self, urls: list[str | None]) -> None:
        """Load images before they are shown (the playing / next track's covers)."""
        for url in urls:
            if url and url not in self._images:
                self._request(url, back=True)

    def _request(self, url: str, priority: bool = False, back: bool = False) -> None:
        if self.offline or url in self._failed or url in self._images:
            return
        if url in self._pending:
            if url in self._waiting and not back:            # asked again (scrolled back to it): to the front
                self._waiting.remove(url)
                self._waiting.appendleft(url)
            return
        self._pending.add(url)
        if back:
            self._waiting.append(url)                         # prefetch: after everything on screen
        else:
            self._waiting.appendleft(url)                     # newest first: what is on screen right now
        if priority and not back:
            self._send(self._waiting.popleft())               # a big cover being looked at: start now
        self._pump()

    def _pump(self) -> None:
        while self._waiting and self._inflight < MAX_INFLIGHT:
            self._send(self._waiting.popleft())

    def _send(self, url: str) -> None:
        self._inflight += 1
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                         QNetworkRequest.CacheLoadControl.PreferCache)
        req.setPriority(QNetworkRequest.Priority.HighPriority)
        self._nam.get(req)

    def _finished(self, reply: QNetworkReply) -> None:
        url = reply.request().url().toString()
        self._pending.discard(url)
        self._inflight = max(0, self._inflight - 1)
        self._pump()
        try:
            if reply.error() != QNetworkReply.NetworkError.NoError:
                self._failed.add(url)
                log.debug("cover art not loaded (%s)", reply.errorString())
                return
            img = QImage()
            if not img.loadFromData(reply.readAll()):
                self._failed.add(url)
                return
            self._images[url] = img
            base = image_base(url)
            best = self._variants.get(base)
            best_img = self._images.get(best) if best else None
            if best_img is None or img.width() >= best_img.width():
                self._variants[base] = url
            while len(self._images) > _MAX_IMAGES:
                old, _ = self._images.popitem(last=False)
                if self._variants.get(image_base(old)) == old:
                    del self._variants[image_base(old)]
        finally:
            reply.deleteLater()
        self.loaded.emit(url)


_LOADER: ImageLoader | None = None


def install(loader: ImageLoader) -> None:
    global _LOADER
    _LOADER = loader


def get_loader() -> ImageLoader:
    """The app's loader (installed by the app); an offline one until then (tests, tools)."""
    global _LOADER
    if _LOADER is None:
        _LOADER = ImageLoader(offline=True)
    return _LOADER
