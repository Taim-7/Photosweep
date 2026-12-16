import threading

from PySide6.QtCore import QObject, Signal, QRunnable, QThreadPool, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from .imaging import load_qimage


def original_pool():
    app = QApplication.instance()
    pool = getattr(app, '_photosweep_original_pool', None)
    if pool is None:
        pool = QThreadPool(app)
        pool.setMaxThreadCount(2)
        app._photosweep_original_pool = pool
        app.aboutToQuit.connect(pool.clear)
        app.aboutToQuit.connect(pool.waitForDone)
    return pool


class _ReadOriginal(QRunnable):
    def __init__(self, request):
        super().__init__()
        self.request = request

    def run(self):
        request = self.request
        try:
            if request.cancelled.is_set():
                return
            image, error = QImage(), ''
            try:
                image = load_qimage(request.path)
                if image.isNull():
                    error = 'The image decoder returned no pixels.'
            except Exception as exc:
                error = f'The original could not be opened: {exc}'
            if not request.cancelled.is_set():
                request.ready.emit(image, error, request.generation)
        except RuntimeError:
            pass
        finally:
            try:
                request.finished.emit()
            except RuntimeError:
                pass


class OriginalRequest(QObject):
    ready = Signal(QImage, str, int)
    finished = Signal()

    def __init__(self, path, parent, generation=0):
        # The request outlives a closed viewer until its decoder has returned.
        # Destroying its signal emitter during a worker emission can crash Qt.
        super().__init__(QApplication.instance())
        self.path = path
        self.generation = generation
        self.cancelled = threading.Event()
        self.destroyed.connect(self.cancelled.set)
        self.finished.connect(self.deleteLater, Qt.ConnectionType.QueuedConnection)

    def start(self):
        original_pool().start(_ReadOriginal(self))

    def cancel(self):
        self.cancelled.set()
