"""Asynchronous cover-art loading with an on-disk HTTP cache and an in-memory pixmap cache.

Images are public CDN URLs (no tokens). Loading never blocks the UI thread: ``get()``
returns ``None`` until the picture arrives, then ``loaded`` fires and views repaint.
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkDiskCache, QNetworkReply, QNetworkRequest

from . import icons, theme

log = logging.getLogger(__name__)

_MAX_PIXMAPS = 1500
_MAX_IMAGES = 600


def rounded(img: QImage | QPixmap, size: int, radius: float, dpr: float = 2.0) -> QPixmap:
    """Scale-to-fill (center crop) into a size x size pixmap with rounded corners
    (radius >= size/2 gives a circle)."""
    px = int(size * dpr)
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


def placeholder(size: int, kind: str = "note", radius: float = 6, dpr: float = 2.0) -> QPixmap:
    px = int(size * dpr)
    out = QPixmap(px, px)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, px, px), radius * dpr, radius * dpr)
    p.fillPath(path, QColor("#1d3f3c" if kind == "folder" else "#1e1e1e"))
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

    def get(self, url: str | None, size: int, radius: float = 6.0) -> QPixmap | None:
        """The image as a rounded pixmap, or None while it is loading (``loaded`` fires later)."""
        if not url:
            return None
        key = (url, size, radius)
        pm = self._pixmaps.get(key)
        if pm is not None:
            self._pixmaps.move_to_end(key)
            return pm
        img = self._images.get(url)
        if img is None:
            self._request(url)
            return None
        pm = rounded(img, size, radius)
        self._pixmaps[key] = pm
        while len(self._pixmaps) > _MAX_PIXMAPS:
            self._pixmaps.popitem(last=False)
        return pm

    def _request(self, url: str) -> None:
        if self.offline or url in self._pending or url in self._failed:
            return
        self._pending.add(url)
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.Attribute.CacheLoadControlAttribute,
                         QNetworkRequest.CacheLoadControl.PreferCache)
        self._nam.get(req)

    def _finished(self, reply: QNetworkReply) -> None:
        url = reply.request().url().toString()
        self._pending.discard(url)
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
            while len(self._images) > _MAX_IMAGES:
                self._images.popitem(last=False)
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
