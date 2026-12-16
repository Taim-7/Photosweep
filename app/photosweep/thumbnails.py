from __future__ import annotations

import atexit
from collections import OrderedDict

from PySide6.QtCore import QObject, Signal, Slot, QRunnable, QThreadPool, QSize, Qt
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtWidgets import QApplication


def decode_thumbnail(path: str) -> QImage:
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and (size.width() > 512 or size.height() > 512):
        reader.setScaledSize(size.scaled(QSize(512, 512), Qt.AspectRatioMode.KeepAspectRatio))
    return reader.read()


class _Bridge(QObject):
    ready = Signal(str, QImage, int)
    changed = Signal(str)

    def __init__(self, cache, parent):
        super().__init__(parent)
        self.cache = cache
        self.ready.connect(self.deliver, Qt.ConnectionType.QueuedConnection)

    @Slot(str, QImage, int)
    def deliver(self, path, image, generation):
        self.cache.deliver(path, image, generation)


class _Read(QRunnable):
    def __init__(self, path, bridge, generation):
        super().__init__()
        self.path, self.bridge, self.generation = path, bridge, generation

    def run(self):
        try:
            image = decode_thumbnail(self.path)
        except Exception:
            image = QImage()
        try:
            self.bridge.ready.emit(self.path, image, self.generation)
        except RuntimeError:
            pass  # The application may already have closed.


class ThumbnailCache:
    def __init__(self, max_items=128, max_bytes=64*1024*1024, max_pending=48):
        self.max_items, self.max_bytes, self.max_pending = max_items, max_bytes, max_pending
        self.items = OrderedDict()
        self.pending = set()
        self.bytes = 0
        self.generation = 0
        self.bridge = None
        self.pool = None
        self.closed = False
        atexit.register(self.close)

    def signals(self):
        if self.bridge is None:
            app = QApplication.instance()
            if app is None:
                raise RuntimeError('Create the application before requesting previews')
            self.bridge = _Bridge(self, app)
            self.pool = QThreadPool(self.bridge)
            self.pool.setMaxThreadCount(3)
            app.aboutToQuit.connect(self.close)
        return self.bridge

    def get(self, path, priority=False):
        if not path or self.closed:
            return QPixmap()
        if path in self.items:
            self.items.move_to_end(path)
            return self.items[path][0]
        limit = self.max_pending+(4 if priority else 0)
        if path not in self.pending and len(self.pending) < limit:
            bridge = self.signals()
            self.pending.add(path)
            self.pool.start(_Read(path, bridge, self.generation), 1 if priority else 0)
        return QPixmap()

    def is_pending(self, path):
        return path in self.pending

    def invalidate_pending(self):
        self.generation += 1
        if self.pool is not None:
            self.pool.clear()
        self.pending.clear()
        for path in list(self.items):
            if self.items[path][0].isNull():
                self.items.pop(path)

    def deliver(self, path, image, generation):
        if self.closed or generation != self.generation:
            return
        self.pending.discard(path)
        pixmap = QPixmap.fromImage(image) if not image.isNull() else QPixmap()
        cost = pixmap.width()*pixmap.height()*4
        previous = self.items.pop(path, None)
        if previous:
            self.bytes -= previous[1]
        self.items[path] = (pixmap, cost)
        self.bytes += cost
        while len(self.items) > self.max_items or self.bytes > self.max_bytes:
            _, (_, old_cost) = self.items.popitem(last=False)
            self.bytes -= old_cost
        self.bridge.changed.emit(path)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.generation += 1
        if self.pool is not None:
            try:
                self.pool.clear()
                self.pool.waitForDone(5000)
            except RuntimeError:
                pass
        self.pending.clear()
        self.items.clear()
        self.bytes = 0
