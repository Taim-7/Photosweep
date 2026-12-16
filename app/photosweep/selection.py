"""Browse with a focus cursor and mark files with deliberate gestures."""
from PySide6.QtCore import (Qt, QModelIndex, QPersistentModelIndex, QItemSelection,
                            QItemSelectionModel, Signal, QTimer, QPoint, QRect)
from PySide6.QtWidgets import QApplication, QListView, QTableView, QAbstractItemView, QRubberBand

FLAGS = QItemSelectionModel.SelectionFlag
MODIFIERS = Qt.KeyboardModifier


def photo_check_rect(rect):
    rect = rect.adjusted(5, 5, -5, -5)
    return rect.adjusted(rect.width()-34, 7, -4, -rect.height()+39)


def selection_rows(selection):
    rows = set()
    for item in selection:
        if item.isValid():
            rows.update(range(item.top(), item.bottom()+1))
    return rows


class _SelectionInput:
    def __init__(self, parent=None):
        super().__init__(parent)
        self._anchor = QPersistentModelIndex()
        self._check = QPersistentModelIndex()
        self._press = None
        self._drag_point = QPoint()
        self._dragging = False
        self._drag_rows = None
        self._band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._edge_timer = QTimer(self)
        self._edge_timer.setInterval(45)
        self._edge_timer.timeout.connect(self._scroll_selection)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragEnabled(False)
        self.setAutoScroll(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)

    def selectionCommand(self, index, event=None):
        return FLAGS.NoUpdate

    def selectionChanged(self, selected, deselected):
        super().selectionChanged(selected, deselected)
        if self._drag_rows is not None:
            self._drag_rows.update(selection_rows(selected))

    def _scroll_offset(self):
        return QPoint(self.horizontalOffset(), self.verticalOffset())

    def _stop_drag(self):
        self._press = None
        self._check = QPersistentModelIndex()
        self._dragging = False
        self._edge_timer.stop()
        self._band.hide()

    def reset(self):
        if hasattr(self, '_band'):
            self._stop_drag()
            self._anchor = QPersistentModelIndex()
        super().reset()

    def _focus(self, index):
        if index.isValid():
            self.selectionModel().setCurrentIndex(index, FLAGS.NoUpdate)

    def _mark_range(self, first, last):
        self.markRows.emit(range(min(first, last), max(first, last)+1), False)

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self._stop_drag()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = event.position().toPoint()
        index = self.indexAt(point)
        if index.isValid():
            if not self._anchor.isValid():
                self._anchor = QPersistentModelIndex(self.currentIndex() if self.currentIndex().isValid() else index)
            self._focus(index)
            if not event.modifiers():
                self._check = QPersistentModelIndex(self.check_at(point))
        self._press = point + self._scroll_offset()
        event.accept()

    def _drag_rect(self):
        end = self._drag_point
        end = QPoint(max(0, min(self.viewport().width()-1, end.x())),
                     max(0, min(self.viewport().height()-1, end.y())))
        return QRect(self._press-self._scroll_offset(), end).normalized()

    def mouseMoveEvent(self, event):
        if self._press is None or not event.buttons() & Qt.MouseButton.LeftButton or self._check.isValid():
            return
        self._drag_point = event.position().toPoint()
        if not self._dragging and (self._drag_point+self._scroll_offset()-self._press).manhattanLength() < QApplication.startDragDistance():
            return
        self._dragging = True
        self._band.setGeometry(self._drag_rect())
        self._band.show()
        near_edge = self._drag_point.y() < 24 or self._drag_point.y() >= self.viewport().height()-24
        if near_edge and not self._edge_timer.isActive():
            self._edge_timer.start()
        elif not near_edge:
            self._edge_timer.stop()
        event.accept()

    def _scroll_selection(self):
        if not self._dragging or not self.isVisible():
            self._edge_timer.stop()
            return
        y, height = self._drag_point.y(), self.viewport().height()
        direction = -1 if y < 24 else 1
        depth = 24-y if direction < 0 else y-height+24
        bar = self.verticalScrollBar()
        before = bar.value()
        bar.setValue(before+direction*max(6, min(48, 6+2*depth)))
        if bar.value() == before:
            self._edge_timer.stop()
        self._band.setGeometry(self._drag_rect())

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            super().mouseReleaseEvent(event)
            return
        point = event.position().toPoint()
        clicked = self.indexAt(point)
        if self._dragging:
            self._drag_point = point
            self._drag_rows = set()
            rows = self._drag_rows
            try:
                self.setSelection(self._drag_rect(), FLAGS.Select | FLAGS.Rows)
            finally:
                self._drag_rows = None
            self.markRows.emit(rows, False)
            self._focus(clicked)
        elif self._check.isValid():
            if self.check_at(point) == self._check:
                self.markRows.emit((self._check.row(),), True)
            self._anchor = self._check
        elif clicked.isValid():
            if event.modifiers() & MODIFIERS.ShiftModifier and self._anchor.isValid():
                self._mark_range(self._anchor.row(), clicked.row())
            else:
                self._anchor = QPersistentModelIndex(clicked)
                if event.modifiers() & MODIFIERS.ControlModifier:
                    self.markRows.emit((clicked.row(),), True)
        self._stop_drag()
        event.accept()

    def mouseDoubleClickEvent(self, event):
        index = self.indexAt(event.position().toPoint())
        if event.button() == Qt.MouseButton.LeftButton and index.isValid() and not self.check_at(event.position().toPoint()).isValid():
            self._stop_drag()
            self._focus(index)
            self.openRequested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def focusOutEvent(self, event):
        self._stop_drag()
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        key = event.key()
        previous = self.currentIndex()
        modifiers = event.modifiers()
        if key == Qt.Key.Key_Delete and not modifiers:
            if not event.isAutoRepeat():
                self.deleteRequested.emit()
        elif key == Qt.Key.Key_Space and modifiers in (MODIFIERS.NoModifier, MODIFIERS.ControlModifier):
            if previous.isValid() and not event.isAutoRepeat():
                self.markRows.emit((previous.row(),), True)
        elif key == Qt.Key.Key_Escape:
            if self._press is not None:
                self._stop_drag()
            else:
                self.clearRequested.emit()
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and previous.isValid():
            self.openRequested.emit()
        elif key == Qt.Key.Key_A and modifiers == MODIFIERS.ControlModifier:
            self.markRows.emit(range(self.model().rowCount()), False)
        else:
            super().keyPressEvent(event)
            current = self.currentIndex()
            if current.isValid() and current != previous:
                if modifiers & MODIFIERS.ShiftModifier and previous.isValid():
                    if not self._anchor.isValid():
                        self._anchor = QPersistentModelIndex(previous)
                    self._mark_range(self._anchor.row(), current.row())
                else:
                    self._anchor = QPersistentModelIndex(current)
                self.scrollTo(current)
            return
        event.accept()


class SelectionListView(_SelectionInput, QListView):
    markRows = Signal(object, bool)
    clearRequested = Signal()
    openRequested = Signal()
    deleteRequested = Signal()

    def check_at(self, point):
        index = self.indexAt(point)
        if index.isValid() and photo_check_rect(self.visualRect(index)).contains(point):
            record = index.data(Qt.ItemDataRole.UserRole)
            if record is not None and not record.is_ref:
                return index
        return QModelIndex()


class SelectionTableView(_SelectionInput, QTableView):
    markRows = Signal(object, bool)
    clearRequested = Signal()
    openRequested = Signal()
    deleteRequested = Signal()

    def check_at(self, point):
        index = self.indexAt(point)
        if index.isValid() and index.column() == 0 and index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return index
        return QModelIndex()


def sync_selection(view, rows):
    """Restore marks after a model/filter change."""
    selection = QItemSelection()
    rows = sorted(set(rows))
    if rows:
        start = previous = rows[0]
        for row in rows[1:]:
            if row != previous+1:
                selection.select(view.model().index(start, 0), view.model().index(previous, 0))
                start = row
            previous = row
        selection.select(view.model().index(start, 0), view.model().index(previous, 0))
    view.selectionModel().select(selection, FLAGS.ClearAndSelect | FLAGS.Rows)
