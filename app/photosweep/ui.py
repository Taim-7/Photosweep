from __future__ import annotations

from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime
import json
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import traceback

from PySide6.QtCore import Qt, QSize, QAbstractListModel, QAbstractTableModel, QModelIndex, QThread, Signal, Slot, QTimer, QUrl, QEvent, QLockFile, QItemSelectionModel
from PySide6.QtGui import QPixmap, QImage, QImageReader, QImageWriter, QPainter, QPen, QColor, QFont, QDesktopServices, QIcon, QAction, QShortcut, QKeySequence, QTransform
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QPushButton, QFrame, QStackedWidget, QTableWidget, QTableWidgetItem, QHeaderView,
    QComboBox, QSpinBox, QCheckBox, QPlainTextEdit, QLineEdit, QFileDialog, QMessageBox,
    QProgressBar, QSplitter, QListView, QAbstractItemView, QStyledItemDelegate, QStyleOptionButton,
    QStyle, QTableView, QDialog, QGraphicsView, QGraphicsScene, QMenu, QScrollArea, QSizePolicy,
    QTextBrowser, QListWidget, QListWidgetItem,
)

from .cache import Cache
from . import diagnostics
from .intake import ensure_separate
from .classifier import version_for
from .domain import APP_NAME, CATEGORIES, IMAGE_EXTS, MODES, Record, Source, Settings, ScanResult, Control, Cancelled, human_size, data_dir, norm, within
from . import __version__
from .scan_process import run_scan
from .matching import picture_score, refresh_group_scores
from .quality import edit_clue, original_reason
from .orientation import compose, effective, ROTATIONS
from .processing import image_workers
from . import operations, power
from .originals import OriginalRequest
from .thumbnails import ThumbnailCache
from .selection import SelectionListView, SelectionTableView, sync_selection
from .similarity import display_percentage
from .view_data import duplicate_paths, photo_key, prepare_view
from .help_content import TOPICS, topic_html

STYLE = '''
* { font-family: "Segoe UI", "DejaVu Sans"; font-size: 13px; color: #213149; }
QMainWindow, QDialog { background: #f5f7fb; }
QWidget#page { background: #f5f7fb; }
QWidget#options { background: white; }
QFrame#sidebar { background: #122137; border: 0; }
QLabel#brand { color: white; font-size: 19px; font-weight: 700; }
QLabel#brandSub { color: #91a5bf; font-size: 12px; }
QLabel#sidebarNote { color: #91a5bf; font-size: 12px; }
QPushButton#nav { text-align: left; padding: 12px 10px; color: #b5c4d7; border: 0; background: transparent; border-radius: 8px; font-weight: 600; }
QPushButton#nav:checked { background: #24413f; color: #7ce0ca; }
QPushButton#nav:hover { background: #21334b; }
QLabel#eyebrow { color: #168577; font-size: 10px; font-weight: 700; letter-spacing: 1px; }
QLabel#title { font-size: 25px; font-weight: 700; color: #17263a; }
QLabel#muted { color: #617188; }
QLabel#sectionTitle { font-size: 14px; font-weight: 650; }
QLabel#statValue { font-size: 25px; font-weight: 700; }
QFrame#card { background: white; border: 1px solid #dde4ed; border-radius: 12px; }
QFrame#preview { background: #edf1f7; border: 1px solid #dbe2ec; border-radius: 10px; }
QPushButton { background: white; padding: 8px 12px; border: 1px solid #d4dce7; border-radius: 7px; font-weight: 600; }
QPushButton:hover { background: #eef3f8; border-color: #b4c3d5; }
QPushButton:disabled { color: #a1acbb; background: #f3f5f8; }
QPushButton#primary { background: #147d70; color: white; border: 1px solid #147d70; }
QPushButton#primary:hover { background: #10675d; }
QPushButton#primary:disabled { background: #9dc4be; border-color: #9dc4be; }
QPushButton#danger { color: #ab3e42; border-color: #e1bfc2; }
QPushButton#danger:disabled { color: #9da9b9; border-color: #dce2ea; background: #f3f5f8; }
QLineEdit, QComboBox, QSpinBox, QPlainTextEdit { background: white; border: 1px solid #d3dce8; padding: 7px 9px; border-radius: 6px; selection-background-color: #147d70; }
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTableView:focus, QListView:focus { border: 1px solid #147d70; }
QPushButton:focus { border: 1px solid #147d70; }
QComboBox::drop-down { border: 0; width: 24px; }
QTableView, QTableWidget, QListView { background: white; border: 1px solid #e0e6ef; border-radius: 8px; alternate-background-color: #f8fafc; outline: 0; }
QTableView::item { border-bottom: 1px solid #edf0f5; padding: 5px; }
QTableView::item:selected { background: #e5f2ef; color: #142c29; }
QHeaderView::section { background: #f8fafc; border: 0; border-bottom: 1px solid #dde4ed; color: #617188; padding: 7px; font-size: 11px; font-weight: 650; }
QCheckBox { spacing: 7px; }
QProgressBar { border: 0; background: #e4eaf2; border-radius: 4px; height: 8px; text-align: center; }
QProgressBar::chunk { background: #1c9b88; border-radius: 4px; }
QSplitter::handle { background: transparent; width: 10px; }
QScrollArea { border: 0; background: transparent; }
QScrollBar:vertical { width: 10px; background: #edf1f6; border-radius: 5px; margin: 0; }
QScrollBar::handle:vertical { background: #bac6d5; min-height: 30px; border-radius: 5px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QToolTip { background: #13273b; color: white; padding: 6px; border: 0; }
'''
_ASSETS = Path(__file__).resolve().parent/'assets'
_DOWN = (_ASSETS/'chevron-down.svg').as_posix().replace('"', '\\"')
_UP = (_ASSETS/'chevron-up.svg').as_posix().replace('"', '\\"')
STYLE += f'''
QComboBox::down-arrow {{ image: url("{_DOWN}"); width: 10px; height: 7px; }}
QSpinBox::up-button {{ subcontrol-origin: border; subcontrol-position: top right; width: 22px; border: 0; }}
QSpinBox::down-button {{ subcontrol-origin: border; subcontrol-position: bottom right; width: 22px; border: 0; }}
QSpinBox::up-arrow {{ image: url("{_UP}"); width: 9px; height: 6px; }}
QSpinBox::down-arrow {{ image: url("{_DOWN}"); width: 9px; height: 6px; }}
'''


def label(text='', name='', wrap=False):
    value = QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setObjectName(name)
    value.setWordWrap(wrap)
    return value


def button(text, callback=None, primary=False):
    value = QPushButton(text)
    if primary:
        value.setObjectName('primary')
    if callback:
        value.clicked.connect(callback)
    return value


def nav_icon(kind):
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(QColor('#a9bcd0'), 1.6))
    if kind == 0:
        painter.drawRoundedRect(3, 7, 18, 13, 2, 2)
        painter.drawLine(3, 7, 3, 4); painter.drawLine(3, 4, 10, 4); painter.drawLine(10, 4, 13, 7)
    elif kind == 1:
        painter.drawRoundedRect(8, 3, 12, 15, 2, 2)
        painter.drawRoundedRect(3, 7, 12, 15, 2, 2)
    elif kind == 2:
        painter.drawRoundedRect(3, 3, 18, 18, 3, 3)
        painter.drawEllipse(7, 7, 3, 3)
        painter.drawLine(4, 18, 10, 12); painter.drawLine(10, 12, 15, 17); painter.drawLine(15, 17, 19, 13)
    else:
        painter.drawEllipse(3, 3, 18, 18)
        painter.drawLine(12, 7, 12, 13); painter.drawLine(12, 13, 16, 15)
    painter.end()
    return QIcon(pixmap)


def card():
    frame = QFrame()
    frame.setObjectName('card')
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(10)
    return frame, layout


def read_activity_tail(path: Path, limit=5000):
    try:
        with path.open('rb') as stream:
            position = stream.seek(0, 2)
            chunks, line_count, loaded = [], 0, 0
            while position > 0 and line_count <= limit and loaded < 8*1024*1024:
                start = max(0, position-65536)
                stream.seek(start)
                data = stream.read(position-start)
                chunks.append(data)
                line_count += data.count(b'\n')
                loaded += len(data)
                position = start
        data = b''.join(reversed(chunks))
        if position > 0:
            data = data.partition(b'\n')[2]
        return b'\n'.join(data.splitlines()[-limit:]).decode('utf8', errors='replace')
    except FileNotFoundError:
        return ''
    except OSError as exc:
        return f'Previous Activity could not be opened: {exc}'


class Worker(QThread):
    progress = Signal(str, int, int, str)
    finished_result = Signal(object)
    failed = Signal(str)

    def __init__(self, callback):
        super().__init__()
        self.callback = callback
        self.control = Control()
        self._last_progress = None

    def report(self, phase, current, total, detail):
        now = time.monotonic()
        if (self._last_progress is None or phase != self._last_progress[0]
                or now-self._last_progress[1] >= 0.075 or (total > 0 and current >= total)):
            self._last_progress = phase, now
            self.progress.emit(phase, current, total, detail)

    def run(self):
        try:
            value = self.callback(self.control, self.report)
            self.finished_result.emit(value)
        except Exception:
            self.failed.emit(traceback.format_exc())
        finally:
            self.callback = None


PIXMAPS = ThumbnailCache()


def oriented_pixmap(pixmap, orientation=0, turns=0):
    if orientation == 1:
        pixmap = pixmap.transformed(QTransform().scale(-1, 1))
    elif orientation == 2:
        pixmap = pixmap.transformed(QTransform().rotate(180))
    elif orientation == 3:
        pixmap = pixmap.transformed(QTransform().scale(1, -1))
    elif orientation == 4:
        pixmap = pixmap.transformed(QTransform(0, 1, 1, 0, 0, 0))
    elif orientation == 5:
        pixmap = pixmap.transformed(QTransform().rotate(90))
    elif orientation == 6:
        pixmap = pixmap.transformed(QTransform(0, -1, -1, 0, 0, 0))
    elif orientation == 7:
        pixmap = pixmap.transformed(QTransform().rotate(270))
    if type(turns) is int and turns % 4:
        pixmap = pixmap.transformed(QTransform().rotate(90*(turns % 4)))
    return pixmap


class Preview(QLabel):
    activated = Signal()

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.activated.emit()
        super().mouseDoubleClickEvent(event)

    def __init__(self, text=''):
        super().__init__(text)
        self.source = QPixmap()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTextFormat(Qt.TextFormat.PlainText)

    def sizeHint(self):
        return QSize(250, 220)

    def minimumSizeHint(self):
        return QSize(100, 80)

    def setPixmap(self, pixmap):
        self.source = pixmap
        self.update()

    def clear(self):
        self.source = QPixmap()
        super().clear()

    def paintEvent(self, event):
        if self.source.isNull():
            return super().paintEvent(event)
        painter = QPainter(self)
        scaled = self.source.scaled(max(1, self.width()-12), max(1, self.height()-12), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
        painter.drawPixmap((self.width()-scaled.width())//2, (self.height()-scaled.height())//2, scaled)


class GroupModel(QAbstractListModel):
    def __init__(self, groups=None):
        super().__init__()
        self.groups = groups or []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.groups)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.groups):
            return None
        group = self.groups[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return group.keeper.name
        if role == Qt.ItemDataRole.UserRole:
            return group
        if role == Qt.ItemDataRole.ToolTipRole:
            return group.keeper.path


class GroupDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(0, 90)

    def paint(self, painter, option, index):
        group = index.data(Qt.ItemDataRole.UserRole)
        painter.save()
        painter.setClipRect(option.rect)
        rect = option.rect.adjusted(5, 4, -5, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#e9f5f1' if selected else '#ffffff'))
        painter.drawRoundedRect(rect, 8, 8)
        image_rect = rect.adjusted(10, 10, 0, 0)
        image_rect.setSize(QSize(64, 64))
        painter.setBrush(QColor('#edf1f7'))
        painter.drawRoundedRect(image_rect, 5, 5)
        pixmap = oriented_pixmap(PIXMAPS.get(group.keeper.thumb), group.keeper.view_orientation, group.keeper.view_rotation)
        if not pixmap.isNull():
            scaled = pixmap.scaled(image_rect.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(image_rect.x()+(64-scaled.width())//2, image_rect.y()+(64-scaled.height())//2, scaled)
        x = rect.x()+86
        painter.setFont(QFont('Segoe UI', 10, QFont.Weight.DemiBold))
        painter.setPen(QColor('#1b3042'))
        text = painter.fontMetrics().elidedText(group.keeper.name, Qt.TextElideMode.ElideMiddle, rect.width()-100)
        painter.drawText(x, rect.y()+27, text)
        painter.setFont(QFont('Segoe UI', 9))
        painter.setPen(QColor('#6a788a'))
        potential = group.display_space()
        painter.drawText(x, rect.y()+48, painter.fontMetrics().elidedText(f'{len(group.members)} files  ·  {human_size(potential)}', Qt.TextElideMode.ElideRight, rect.width()-100))
        painter.setPen(QColor('#138170' if group.exact else '#8b6a26'))
        painter.drawText(x, rect.y()+69, painter.fontMetrics().elidedText('EXACT CONTENTS' if group.exact else group.method.upper(), Qt.TextElideMode.ElideRight, rect.width()-100))
        painter.restore()


class FileModel(QAbstractTableModel):
    changed = Signal()
    HEADERS = ['Select', 'File', 'Size', 'Dimensions', 'Match', 'Status']

    def __init__(self, marked):
        super().__init__()
        self.marked = marked
        self.group = None

    def rowCount(self, parent=QModelIndex()):
        return len(self.group.members) if self.group and not parent.isValid() else 0

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if section == 4 and self.group:
                return 'Similarity' if self.group.method == 'Similar photos' else 'Capture' if self.group.method == 'EXIF capture time' else 'Name match' if self.group.method == 'Filename' else 'Match'
            return self.HEADERS[section]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not self.group or not index.isValid() or not 0 <= index.row() < len(self.group.members) or not 0 <= index.column() < len(self.HEADERS):
            return None
        record = self.group.members[index.row()]
        protected = record.is_ref or record.user_kept_at or record is self.group.keeper
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0 and not protected:
            return Qt.CheckState.Checked if record.path in self.marked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.DisplayRole:
            score = self.group.scores.get(record.id)
            review_keeper = record is self.group.keeper and self.group.keeper_review
            match = ('Reference' if review_keeper else 'Kept file') if record is self.group.keeper else 'Same time' if self.group.method == 'EXIF capture time' else display_percentage(score)
            return ['', record.name, human_size(record.size), f'{record.width} × {record.height}' if record.width else 'Folder' if record.is_folder else '—',
                    match, 'Protected' if record.is_ref else 'Review' if review_keeper else 'Keep' if protected else 'Exact copy' if self.group.exact_copy(record) else 'Similar copy'][index.column()]
        if role == Qt.ItemDataRole.ToolTipRole:
            if index.column() == 4:
                if self.group.method == 'Similar photos':
                    return 'Visual structure and colour compared directly with the kept original, after resizing and any allowed rotation. This is an estimate, not a probability or proof of identical file contents. Exact copy status uses full file hashes.'
                return 'Match against the kept original, using '+self.group.method+'. A filename or timestamp match does not prove identical file contents.'
            if index.column() == 5 and self.group.exact_copy(record):
                return 'Verified identical to another retained file in this group. The match percentage compares it with the kept original.'
            if record is self.group.keeper:
                reason = self.group.keeper_reason or original_reason(record)
                if self.group.match_review:
                    reason += '\n'+self.group.match_review
                if self.group.keeper_review:
                    reason += '\nReview main photo before removing similar copies'
                return record.path+'\n'+reason
            _, clue = edit_clue(record)
            if clue:
                return record.path+'\n'+clue
            note = f'\nShares data through {record.nlink} hard links; removing this path alone does not free that data.' if record.nlink > 1 and not record.is_folder else ''
            return record.path+note
        if role == Qt.ItemDataRole.ForegroundRole and protected:
            return QColor('#147d70')
        if role == Qt.ItemDataRole.BackgroundRole and record.path in self.marked and not protected:
            return QColor('#e5f2ef')

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        flags = Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
        if self.group and index.isValid() and index.column() == 0:
            record = self.group.members[index.row()]
            if not record.is_ref and not record.user_kept_at and record is not self.group.keeper:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
        return flags

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role == Qt.ItemDataRole.CheckStateRole and self.group and index.isValid() and 0 <= index.row() < len(self.group.members) and index.column() == 0:
            record = self.group.members[index.row()]
            if record.is_ref or record.user_kept_at or record is self.group.keeper:
                return False
            if value == Qt.CheckState.Checked.value or value == Qt.CheckState.Checked:
                self.marked.add(record.path)
            else:
                self.marked.discard(record.path)
            self.dataChanged.emit(index, index)
            self.changed.emit()
            return True
        return False

    def set_group(self, group):
        self.beginResetModel()
        self.group = group
        self.endResetModel()
        self.headerDataChanged.emit(Qt.Orientation.Horizontal, 4, 4)


class PhotoModel(QAbstractListModel):
    def __init__(self, marked):
        super().__init__()
        self.records = []
        self.marked = marked
        self.tile_size = QSize(184, 214)

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.records)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.records):
            return None
        record = self.records[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return record.name
        if role == Qt.ItemDataRole.UserRole:
            return record
        if role == Qt.ItemDataRole.ToolTipRole:
            return record.path + '\n' + record.reason


class PhotoDelegate(QStyledItemDelegate):
    def __init__(self, model, toggle=None, category_selection=False):
        super().__init__()
        self.model = model
        self.toggle = toggle
        self.category_selection = category_selection

    def sizeHint(self, option, index):
        return self.model.tile_size

    def paint(self, painter, option, index):
        record = index.data(Qt.ItemDataRole.UserRole)
        painter.save()
        painter.setClipRect(option.rect)
        rect = option.rect.adjusted(5, 5, -5, -5)
        selected = (bool(option.state & QStyle.StateFlag.State_Selected) if self.category_selection
                    else record.path in self.model.marked)
        focused = bool(option.state & QStyle.StateFlag.State_HasFocus)
        painter.setBrush(QColor('#e8f5f0' if selected else '#ffffff'))
        painter.setPen(QPen(QColor('#295eac' if focused else '#168577' if selected else '#dce4ee'), 2 if focused else 1))
        painter.drawRoundedRect(rect, 9, 9)
        image_rect = rect.adjusted(8, 8, -8, -58)
        painter.fillRect(image_rect, QColor('#f0f3f8'))
        pixmap = oriented_pixmap(PIXMAPS.get(record.thumb), orientation=record.view_orientation, turns=record.view_rotation)
        if not pixmap.isNull():
            scaled = pixmap.scaled(image_rect.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            painter.drawPixmap(image_rect.x()+(image_rect.width()-scaled.width())//2, image_rect.y()+(image_rect.height()-scaled.height())//2, scaled)
        painter.setPen(QColor('#22354a'))
        painter.setFont(QFont('Segoe UI', 9, QFont.Weight.DemiBold))
        painter.drawText(rect.x()+10, rect.bottom()-34, painter.fontMetrics().elidedText(record.name, Qt.TextElideMode.ElideMiddle, rect.width()-20))
        painter.setFont(QFont('Segoe UI', 8))
        painter.setPen(QColor('#64748a'))
        painter.drawText(rect.x()+10, rect.bottom()-15, painter.fontMetrics().elidedText(f'{record.kind} · {human_size(record.size)}', Qt.TextElideMode.ElideRight, rect.width()-20))
        if not record.is_ref and not self.category_selection:
            marked = record.path in self.model.marked
            painter.setBrush(QColor('#147d70' if marked else '#ffffff'))
            painter.setPen(QColor('#147d70' if marked else '#8b9baf'))
            painter.drawEllipse(rect.right()-28, rect.top()+12, 20, 20)
            if marked:
                painter.setPen(Qt.GlobalColor.white)
                painter.drawText(rect.right()-23, rect.top()+27, '✓')
        if record.is_ref:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#def1e9'))
            painter.drawRoundedRect(rect.x()+8, rect.top()+8, 88, 23, 4, 4)
            painter.setFont(QFont('Segoe UI', 8, QFont.Weight.DemiBold))
            painter.setPen(QColor('#147d70'))
            painter.drawText(rect.x()+12, rect.top()+25, 'PROTECTED')
        painter.restore()


class CategoryBatchDialog(QDialog):
    """Independent selection: no removal marks, no Delete shortcut."""
    def __init__(self, main, records):
        super().__init__(main)
        self.setWindowTitle('Change photo types')
        self.resize(1000, 670)
        self.setMinimumSize(650, 420)
        box = QVBoxLayout(self)
        box.addWidget(label('Choose the photos whose category you want to change. Ctrl or Shift to select several.', 'muted', True))
        self.model = PhotoModel(set())
        self.model.records = list(records)
        self.model.tile_size = QSize(184, 200)
        self.grid = QListView()
        self.grid.setModel(self.model)
        self.grid.setItemDelegate(PhotoDelegate(self.model, category_selection=True))
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setLayoutMode(QListView.LayoutMode.Batched)
        self.grid.setBatchSize(300)
        self.grid.setUniformItemSizes(True)
        self.grid.setGridSize(self.model.tile_size)
        self.grid.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.setDragEnabled(False)
        self.grid.setAutoScroll(True)
        self.grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        PIXMAPS.signals().changed.connect(self.thumbnail_ready)
        box.addWidget(self.grid, 1)
        controls = QHBoxLayout()
        self.count = label('0 selected', 'sectionTitle')
        controls.addWidget(self.count, 1)
        controls.addWidget(button('Select all shown', self.grid.selectAll))
        controls.addWidget(button('Clear selection', self.grid.clearSelection))
        box.addLayout(controls)
        controls = QHBoxLayout()
        self.category = QComboBox()
        self.category.addItem('Choose a category…', None)
        self.category.addItem('Use automatic category', '')
        for category in CATEGORIES:
            self.category.addItem(category, category)
        controls.addWidget(self.category, 1)
        self.apply_button = button('Change category', self.accept, True)
        self.apply_button.setEnabled(False)
        controls.addWidget(self.apply_button)
        controls.addWidget(button('Cancel', self.reject))
        box.addLayout(controls)
        self.grid.selectionModel().selectionChanged.connect(self.update_count)
        self.category.currentIndexChanged.connect(self.update_count)
        self.finished.connect(self.disconnect_thumbnails)

    def thumbnail_ready(self, _):
        self.grid.viewport().update()

    def disconnect_thumbnails(self, _):
        try:
            PIXMAPS.signals().changed.disconnect(self.thumbnail_ready)
        except (RuntimeError, TypeError):
            pass

    def selection(self):
        return [self.model.records[index.row()] for index in self.grid.selectionModel().selectedIndexes()]

    def update_count(self, *_):
        count = sum(selection.bottom()-selection.top()+1
                    for selection in self.grid.selectionModel().selection())
        self.count.setText(f'{count:,} selected')
        self.apply_button.setEnabled(count > 0 and self.category.currentData() is not None)


class GalleryView(SelectionListView):
    resized = Signal()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


class ZoomView(QGraphicsView):
    changed = Signal()
    interacted = Signal()

    def __init__(self, path=None, orientation=0, turns=0):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.item = None
        self.source = QPixmap()
        self.orientation, self.turns = orientation, turns
        self.request = None
        self.item_is_preview = False
        self.zoom_bounds = (.01, 32)
        self.generation = 0
        self.path = None
        self.fitted = True
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        for scrollbar in (self.horizontalScrollBar(), self.verticalScrollBar()):
            scrollbar.sliderMoved.connect(lambda _: self.interacted.emit())
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QColor('#e4eaf2'))
        if path:
            self.set_path(path, orientation, turns)

    def set_path(self, path, orientation=0, turns=0, preview=None):
        previous = self.orientation, self.turns
        self.orientation, self.turns = orientation, turns
        if self.path == path and previous == (orientation, turns):
            return
        if self.path == path and not self.source.isNull():
            self.item.setPixmap(oriented_pixmap(self.source, orientation, turns))
            self.scene().setSceneRect(self.item.boundingRect())
            self.fit()
            return
        self.cancel_load()
        self.generation += 1
        token = self.generation
        self.path = path
        self.source = QPixmap()
        self.scene().clear()
        self.item = None
        self.resetTransform()
        self.item_is_preview = preview is not None and not preview.isNull()
        self.message = None
        if self.item_is_preview:
            self.set_image(preview)
        else:
            self.show_message('Loading original…')
        self.request = OriginalRequest(path, self, token)
        self.request.ready.connect(self.loaded, Qt.ConnectionType.QueuedConnection)
        self.request.start()

    @Slot(QImage, str, int)
    def loaded(self, image, error, generation=None):
        if generation is not None and generation != self.generation:
            return
        if self.request is None or self.request.cancelled.is_set():
            return
        self.request = None
        if error or image.isNull():
            self.source = QPixmap()
            self.item_is_preview = False
            self.show_message(error or 'The image decoder returned no pixels.')
            self.changed.emit()
            return
        self.item_is_preview = False
        self.set_image(QPixmap.fromImage(image))

    def set_image(self, pixmap):
        self.scene().clear()
        self.message = None
        self.source = pixmap
        self.item = self.scene().addPixmap(oriented_pixmap(self.source, self.orientation, self.turns))
        self.item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self.scene().setSceneRect(self.item.boundingRect())
        self.fit()

    def show_message(self, text):
        self.scene().clear()
        self.item = None
        self.message = self.scene().addText(text)
        self.message.setDefaultTextColor(QColor('#677c96') if self.backgroundBrush().color().lightness() >= 128 else QColor('#b6c7dc'))
        self.message.setTextWidth(max(180, self.viewport().width()-40))
        self.scene().setSceneRect(self.message.boundingRect())
        self.resetTransform()
        self.centerOn(self.message)

    def cancel_load(self):
        if self.request is not None:
            self.request.cancel()
            self.request = None

    def closeEvent(self, event):
        self.cancel_load()
        super().closeEvent(event)

    def fit(self):
        self.fitted = True
        if self.item is not None:
            self.fitInView(self.item, Qt.AspectRatioMode.KeepAspectRatio)
        self.changed.emit()

    def actual(self):
        if self.item is None or self.item_is_preview:
            return
        self.fitted = False
        self.resetTransform()
        self.changed.emit()

    def rotate(self, direction):
        self.turns = (self.turns+direction) % 4
        if self.item is not None:
            self.item.setPixmap(oriented_pixmap(self.source, self.orientation, self.turns))
            self.scene().setSceneRect(self.item.boundingRect())
            self.fit()

    def mirror(self):
        self.orientation = compose(1, compose(ROTATIONS[self.turns % 4], self.orientation))
        self.turns = 0
        if self.item is not None:
            self.item.setPixmap(oriented_pixmap(self.source, self.orientation, 0))
            self.scene().setSceneRect(self.item.boundingRect())
            self.fit()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, 'fitted', False):
            self.fit()

    def wheelEvent(self, event):
        delta = event.angleDelta().y()
        if delta:
            self.zoom_steps(delta/120)
            self.interacted.emit()
        event.accept()

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        if event.buttons() & Qt.MouseButton.LeftButton:
            self.interacted.emit()

    def linked_state(self):
        if self.item is None or self.item_is_preview:
            return None
        rect = self.item.boundingRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return None
        viewport = self.viewport().rect()
        fit_scale = min(max(1, viewport.width()-4)/rect.width(), max(1, viewport.height()-4)/rect.height())
        center = self.mapToScene(viewport.center())
        x = max(0., min(1., (center.x()-rect.x())/rect.width()))
        y = max(0., min(1., (center.y()-rect.y())/rect.height()))
        return x, y, self.transform().m11()/fit_scale

    def set_linked_state(self, state):
        if state is None or self.item is None or self.item_is_preview:
            return
        rect = self.item.boundingRect()
        if rect.width() <= 0 or rect.height() <= 0:
            return
        viewport = self.viewport().rect()
        fit_scale = min(max(1, viewport.width()-4)/rect.width(), max(1, viewport.height()-4)/rect.height())
        x, y, magnification = state
        low, high = self.zoom_bounds
        scale = max(low, min(high, fit_scale*magnification))
        self.fitted = magnification <= 1.001
        self.setTransform(QTransform.fromScale(scale, scale))
        self.centerOn(rect.x()+x*rect.width(), rect.y()+y*rect.height())
        self.changed.emit()

    def zoom_steps(self, steps):
        factor = 1.2 ** max(-12, min(12, steps))
        low, high = self.zoom_bounds
        if self.item is not None and low <= self.transform().m11()*factor <= high:
            self.fitted = False
            self.scale(factor, factor)
            self.changed.emit()



class FilenameLabel(QLabel):
    def __init__(self, text):
        super().__init__()
        self.full_text = ''
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setObjectName('sectionTitle')
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setMaximumHeight(32)
        self.setText(text)

    def setText(self, text):
        self.full_text = text
        self.setAccessibleName(text)
        self.setToolTip(text)
        super().setText(self.fontMetrics().elidedText(text, Qt.TextElideMode.ElideMiddle, max(0, self.contentsRect().width())))

    def clear(self):
        self.setText('')

    def resizeEvent(self, event):
        super().resizeEvent(event)
        super().setText(self.fontMetrics().elidedText(self.full_text, Qt.TextElideMode.ElideMiddle, max(0, self.contentsRect().width())))


class MainWindow(QMainWindow):
    resultsChanged = Signal()

    def __init__(self, directory=None, models=None, restore_async=False):
        super().__init__()
        QImageReader.supportedImageFormats()
        QImageWriter.supportedImageFormats()
        self.directory = Path(directory or data_dir())
        self.models = Path(models or Path(__file__).resolve().parent.parent/'models')
        self.result = None
        self.browser = None
        self.worker = None
        self.run_state="idle"; self.action_counts=Counter(); self.stage_counts={}; self.problem_code=""
        self._task_active = False
        self.marked = set()
        self._exact_marks = frozenset()
        self.group = None
        self.compared = None
        self.last_phase = ''
        self._loading_preferences = False
        self._photo_order_cache = {}
        self._category_counts = Counter()
        self._category_undo = []
        self._shown_duplicate_paths = set()
        self._photo_rows = {}
        self._records_by_path = {}
        self._duplicate_paths = set()
        self._duplicate_space = 0
        self._applying_result = False
        self._action_buttons = {}
        self._close_after_stop = False
        self._shutdown_armed = False
        self._shutdown_ready = False
        self._shutdown_deadline = 0
        self._awake = False
        self.shutdown_timer = QTimer(self)
        self.shutdown_timer.setInterval(250)
        self.shutdown_timer.timeout.connect(self.shutdown_tick)
        self.setWindowTitle('PhotoSweep · Photo cleaner')
        self.resize(1440, 940)
        self.setMinimumSize(1060, 620)
        self.setStyleSheet(STYLE)
        root = QWidget()
        self.setCentralWidget(root)
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        sidebar = QFrame()
        sidebar.setObjectName('sidebar')
        sidebar.setFixedWidth(188)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(16, 25, 16, 20)
        side.addWidget(label('PhotoSweep', 'brand'))
        side.addWidget(label('Your library, lighter.', 'brandSub'))
        side.addSpacing(28)
        self.nav = []
        self.pages = QStackedWidget()
        for i, text in enumerate(['Scan folders', 'Duplicates', 'Photo types', 'Activity']):
            b = button(text, lambda checked=False, i=i: self.show_page(i))
            b.setObjectName('nav')
            b.setCheckable(True)
            b.setIcon(nav_icon(i))
            b.setIconSize(QSize(18, 18))
            b.setToolTip(text+f' · Ctrl+{i+1}')
            side.addWidget(b)
            self.nav.append(b)
            shortcut = QShortcut(QKeySequence(f'Ctrl+{i+1}'), self)
            shortcut.activated.connect(lambda i=i: self.show_page(i))
        side.addStretch()
        side.addWidget(label('LOCAL & PRIVATE', 'sidebarNote'))
        side.addWidget(label('Your photos stay\non your computer.', 'sidebarNote'))
        side.addSpacing(16)
        self.help_button = button('Help', self.open_help)
        self.help_button.setObjectName('nav')
        self.help_button.setCheckable(True)
        self.help_button.setToolTip('Search the offline guide · F1')
        side.addWidget(self.help_button)
        side.addWidget(label('Version '+__version__, 'sidebarNote'))
        layout.addWidget(sidebar)
        main = QVBoxLayout()
        main.setContentsMargins(22, 20, 22, 18)
        main.setSpacing(12)
        layout.addLayout(main, 1)
        self.build_scan()
        self.build_duplicates()
        self.build_photos()
        self.build_activity()
        self.build_help()
        help_shortcut = QShortcut(QKeySequence('F1'), self)
        help_shortcut.activated.connect(self.open_help)
        viewer_shortcut = QShortcut(QKeySequence('F11'), self)
        viewer_shortcut.activated.connect(self.open_current_viewer)
        main.addWidget(self.pages, 1)
        main.addWidget(self.duplicate_actions)
        main.addWidget(self.photo_actions)
        footer, foot = card()
        foot.setContentsMargins(14, 9, 14, 9)
        foot.setSpacing(6)
        self.progress_title = label('Ready when you are.', 'sectionTitle')
        self.progress_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.progress_detail = FilenameLabel('Add a folder to start. Files stay where they are during scanning.')
        self.progress_detail.setObjectName('muted')
        self.progress_detail.setMaximumHeight(30)
        self.progress_bar = QProgressBar()
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setValue(0)
        self.progress_bar.setFixedHeight(6)
        self.pause_button = button('Pause', self.toggle_pause)
        self.stop_button = button('Stop', self.stop)
        self.pause_button.hide()
        self.stop_button.hide()
        self.cancel_shutdown_button = button('Cancel shutdown', self.cancel_shutdown)
        self.cancel_shutdown_button.hide()
        line = QHBoxLayout()
        text_box = QVBoxLayout()
        text_box.setSpacing(3)
        text_box.addWidget(self.progress_title)
        text_box.addWidget(self.progress_detail)
        line.addLayout(text_box, 1)
        line.addWidget(self.pause_button)
        line.addWidget(self.stop_button)
        line.addWidget(self.cancel_shutdown_button)
        foot.addLayout(line)
        foot.addWidget(self.progress_bar)
        main.addWidget(footer)
        self.show_page(0)
        self.load_preferences()
        PIXMAPS.signals().changed.connect(self.thumbnail_ready)
        if (self.directory/'catalogue.sqlite3').is_file():
            sort_order = self.photo_sort.currentIndex()
            if restore_async:
                self.launch(lambda c, p: self.read_previous(c, p, sort_order), self.accept_previous)
                self.progress_title.setText('Opening saved scan…')
            else:
                try:
                    self.accept_previous(self.read_previous(Control(), lambda *args: None, sort_order))
                except Exception as exc:
                    self.log(f'Previous results could not be opened: {exc}')
        self.setAcceptDrops(True)
        if not self.busy():
            self.compact_status()

    def open_help(self, topic=None):
        if not isinstance(topic, str):
            topic = ['scan', 'similarity', 'selection', 'recovery', 'start'][self.pages.currentIndex()]
        self.help_search.clear()
        self.show_page(4)
        self.filter_help()
        for row in range(self.help_topics.count()):
            if self.help_topics.item(row).data(Qt.ItemDataRole.UserRole) == topic:
                self.help_topics.setCurrentRow(row)
                break

    def open_guide(self):
        root = Path(__file__).resolve().parent.parent
        path = root.parent/'Help.html' if (root.parent/'Help.html').is_file() else root/'Read_me.html'
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def open_licences(self):
        path = Path(__file__).resolve().parent.parent.parent/'Licences/index.html'
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def update_review_density(self):
        if not hasattr(self, 'file_table'):
            return
        compact = self.height() < 720
        self.compare_path.setVisible(not compact)
        for image in [self.keep_image, self.copy_image]:
            image.record_label.setVisible(not compact)
        self.file_table.setMaximumHeight(106 if compact else 185)
        if hasattr(self, 'photo_details'):
            self.photo_details.setVisible(not compact)

    def read_previous(self, control, progress, sort_order):
        cache = Cache(self.directory)
        try:
            result = cache.load_result(control, progress)
            control.check()
            if result is not None:
                progress('Preparing result views', 0, 0, 'Restoring duplicate groups and photo tiles')
            display = prepare_view(result, sort_order, control.check) if result is not None else None
            return {'result': result, 'display': display, 'activity': read_activity_tail(self.directory/'activity.log')}
        except Cancelled:
            return {'cancelled': True}
        finally:
            cache.close()

    def accept_previous(self, outcome):
        if self.result is not None:
            return
        if outcome.get('activity'):
            activity = outcome['activity'].replace('Started Similar pictures · dupeGuru scan', 'Started Find similar photos scan')
            self.activity.setPlainText(activity)
        if outcome.get('cancelled'):
            self.progress_title.setText('Saved-scan loading stopped. Start a scan to continue.')
        elif outcome.get('result'):
            self.accept_result(outcome['result'], restored=True, display=outcome['display'])
        else:
            self.progress_title.setText('Ready when you are.')

    @Slot(str)
    def thumbnail_ready(self, path):
        self.group_list.viewport().update()
        self.photo_grid.viewport().update()
        if self.group and self.group.members and (self.group.keeper.thumb == path or self.keep_image.source.isNull()):
            self.set_preview(self.keep_image, self.group.keeper)
        if self.compared and (self.compared.thumb == path or self.copy_image.source.isNull()):
            self.set_preview(self.copy_image, self.compared)
        record = self.selected_photo()
        if record and (record.thumb == path or self.photo_preview.source.isNull()):
            self.set_preview(self.photo_preview, record)

    def page(self, eyebrow, title, description):
        page = QWidget()
        page.setObjectName('page')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        header = QVBoxLayout()
        header.setSpacing(3)
        header.addWidget(label(eyebrow, 'eyebrow'))
        header.addWidget(label(title, 'title'))
        subtitle = label(description, 'muted', True)
        header.addWidget(subtitle)
        layout.addLayout(header)
        self.pages.addWidget(page)
        return layout

    def build_scan(self):
        layout = self.page('YOUR COLLECTION', 'Scan your library', 'Find duplicate files and sort photos, screenshots, documents and receipts.')
        stats = QHBoxLayout()
        self.stat_values = []
        for heading, initial, note in [('Files indexed', '0', 'Across your scan folders'), ('Duplicate copies', '0', 'Review before removing'), ('Potential space', '0 B', 'Excludes protected originals')]:
            frame, box = card()
            box.setContentsMargins(16, 10, 16, 10)
            row = QHBoxLayout()
            row.addWidget(label(heading, 'muted'), 1)
            value = label(initial, 'statValue')
            self.stat_values.append(value)
            row.addWidget(value)
            box.addLayout(row)
            frame.setToolTip(note)
            frame.setMaximumHeight(68)
            stats.addWidget(frame)
        layout.addLayout(stats)
        columns = QHBoxLayout()
        source_frame, source_box = card()
        top = QHBoxLayout()
        top.addWidget(label('Scan folders', 'sectionTitle'), 1)
        self.add_button = button('+ Add folder', self.add_folder)
        self.remove_button = button('Remove', self.remove_folder)
        top.addWidget(self.add_button)
        top.addWidget(self.remove_button)
        source_box.addLayout(top)
        self.intake_button=button('Compare a new folder…',self.start_intake)
        self.intake_button.setToolTip('Find photos from one folder that already exist in your saved library. Library originals are protected.')
        compare_row=QHBoxLayout()
        compare_row.addWidget(self.intake_button,1)
        self.library_button=button('Library folders…',self.manage_library)
        compare_row.addWidget(self.library_button)
        source_box.addLayout(compare_row)
        self.promote_button=button('Remember this folder for future comparisons',self.promote_incoming)
        self.promote_button.hide()
        source_box.addWidget(self.promote_button)
        source_box.addWidget(label('Drop folders here. Tick Protect for originals you want to keep.', 'muted', True))
        self.source_table = QTableWidget(0, 2)
        self.source_table.setHorizontalHeaderLabels(['FOLDER', 'PROTECT'])
        self.source_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.source_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        self.source_table.setColumnWidth(1, 78)
        self.source_table.verticalHeader().hide()
        self.source_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.source_table.setMinimumHeight(100)
        self.source_table.setAlternatingRowColors(True)
        self.source_table.itemChanged.connect(self.sources_changed)
        source_box.addWidget(self.source_table, 1)
        source_box.addWidget(label('Protection applies at once. Rescan to remove protection from earlier results.', 'muted', True))
        columns.addWidget(source_frame, 3)
        settings_frame, settings_box = card()
        settings_box.addWidget(label('Scan options', 'sectionTitle'))
        options = QWidget()
        options.setObjectName('options')
        option_box = QVBoxLayout(options)
        option_box.setContentsMargins(0, 0, 4, 0)
        option_box.setSpacing(10)
        self.mode = QComboBox()
        for name, text in MODES.items():
            self.mode.addItem(text, name)
        self.mode.currentIndexChanged.connect(self.mode_changed)
        option_box.addWidget(self.mode)
        hardness = QHBoxLayout()
        hardness.addWidget(label('Match threshold'), 1)
        self.threshold = QSpinBox()
        self.threshold.setRange(1, 100)
        self.threshold.setSuffix('%')
        self.threshold.setValue(95)
        hardness.addWidget(self.threshold)
        option_box.addLayout(hardness)
        self.scaled = QCheckBox('Compare different image sizes')
        self.scaled.setChecked(True)
        self.rotated = QCheckBox('Compare rotations and mirrors')
        self.rotated.setChecked(True)
        self.rotated.setToolTip('Find sideways and mirrored copies. Camera orientation tags apply automatically in every image view.')
        self.careful = QCheckBox('Careful accuracy (slower)')
        self.careful.setChecked(True)
        self.careful.setToolTip('More detailed comparisons, colour and luminance candidate searches, and three views of each original for photo types.')
        self.classify = QCheckBox('Sort images by type with local AI')
        self.classify.setChecked(True)
        self.photos_only = QCheckBox('Scan image files only')
        self.photos_only.setChecked(True)
        for control in [self.scaled, self.rotated, self.careful, self.classify, self.photos_only]:
            option_box.addWidget(control)
        self.basic_types=QCheckBox('Suggest photo types without a model')
        self.basic_types.setToolTip('Uses camera and screenshot clues or a matching copy you labelled. Uncertain files stay in Needs review.')
        option_box.addWidget(self.basic_types)
        self.text_types=QCheckBox('Read text for better sorting (slower)')
        self.text_types.setToolTip('Checks only uncertain, text-like images on this computer. Improves document, receipt and screenshot suggestions. Leave off for quick sorting.')
        option_box.addWidget(self.text_types)
        self.text_types.toggled.connect(lambda _: self.save_preferences())
        option_box.addWidget(button('More options…', self.advanced))
        self.extra = Settings()
        self.careful.toggled.connect(lambda _: self.save_preferences())
        option_box.addStretch()
        option_scroll = QScrollArea()
        option_scroll.viewport().setObjectName('options')
        option_scroll.setWidgetResizable(True)
        option_scroll.setWidget(options)
        settings_box.addWidget(option_scroll, 1)
        self.shutdown_box = QCheckBox('Shut down after this scan')
        self.shutdown_box.setEnabled(power.supported())
        self.shutdown_box.setToolTip('Windows stays awake for the scan. After a clean finish, you have 60 seconds to cancel shutdown.')
        settings_box.addWidget(self.shutdown_box)
        self.start_button = button('Start scan', self.start_scan, True)
        self.start_button.setMinimumHeight(40)
        settings_box.addWidget(self.start_button)
        columns.addWidget(settings_frame, 2)
        layout.addLayout(columns, 1)
        layout.addWidget(label('The first scan reads each image. Later scans reuse unchanged analysis. No files move during a scan.', 'muted', True))

    def build_duplicates(self):
        layout = self.page('DUPLICATE REVIEW', 'Review duplicates', 'Compare the originals, choose what to keep and select the copies you want to remove.')
        tools = QHBoxLayout()
        self.group_filter = QComboBox()
        for t in ['All groups', 'Contains exact copies', 'No exact copies', 'Needs review']:
            self.group_filter.addItem(t)
        self.group_filter.setMaximumWidth(185)
        self.group_filter.currentIndexChanged.connect(self.filter_groups)
        self.group_search = QLineEdit()
        self.group_search.setPlaceholderText('Search filenames or folders…')
        self.group_search.setClearButtonEnabled(True)
        self.group_search_timer = QTimer(self)
        self.group_search_timer.setSingleShot(True)
        self.group_search_timer.timeout.connect(self.filter_groups)
        self.group_search.textChanged.connect(lambda _: self.group_search_timer.start(160))
        tools.addWidget(self.group_filter)
        tools.addWidget(self.group_search, 1)
        mark = button('Select copies')
        menu = QMenu(mark)
        menu.addAction('Exact copies only · replace selection', lambda: self.mark_duplicates(True))
        menu.addAction('Add exact copies in shown groups', lambda: self.mark_duplicates(True, add=True))
        menu.addAction('Add suggested copies in shown groups', lambda: self.mark_duplicates(False, suggested=True))
        menu.addAction('Add all copies in shown groups', lambda: self.mark_duplicates(False))
        menu.addAction('Clear copies in shown groups', self.clear_shown_duplicates)
        menu.addSeparator()
        menu.addAction('Clear all selections', self.clear_marks)
        mark.setMenu(menu)
        tools.addWidget(mark)
        tools.addWidget(button('Export', self.export))
        layout.addLayout(tools)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        self.duplicate_splitter = splitter
        self.group_list = QListView()
        self.group_list.setMinimumWidth(205)
        self.group_list.setMaximumWidth(350)
        self.group_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.group_list.setUniformItemSizes(True)
        self.group_list.setLayoutMode(QListView.LayoutMode.Batched)
        self.group_list.setBatchSize(150)
        self.group_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.group_model = GroupModel()
        self.group_list.setModel(self.group_model)
        self.group_list.setItemDelegate(GroupDelegate())
        self.group_list.selectionModel().currentChanged.connect(self.select_group)
        splitter.addWidget(self.group_list)
        right = QWidget()
        right_box = QVBoxLayout(right)
        right_box.setContentsMargins(0, 0, 0, 0)
        right_box.setSpacing(8)
        self.group_caption = label('Choose a duplicate group to compare.', 'sectionTitle')
        self.group_caption.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        right_box.addWidget(self.group_caption)
        preview = QHBoxLayout()
        self.keep_image, keep_frame = self.preview_panel('KEPT FILE')
        self.copy_image, copy_frame = self.preview_panel('SELECTED COPY')
        preview.addWidget(keep_frame)
        preview.addWidget(copy_frame)
        right_box.addLayout(preview, 1)
        self.compare_path = FilenameLabel('')
        self.compare_path.setObjectName('muted')
        self.compare_path.setMaximumHeight(20)
        self.compare_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        right_box.addWidget(self.compare_path)
        self.file_model = FileModel(self.marked)
        self.file_model.changed.connect(self.update_selection)
        self.file_table = SelectionTableView()
        self.file_table.setModel(self.file_model)
        self.file_table.deleteRequested.connect(lambda: self.delete_selected('duplicates'))
        self.file_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.file_table.setAlternatingRowColors(True)
        self.file_table.setShowGrid(False)
        self.file_table.verticalHeader().hide()
        self.file_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.file_table.setColumnWidth(0, 48)
        for column, width in [(2, 92), (3, 112), (4, 82), (5, 106)]:
            self.file_table.setColumnWidth(column, width)
        self.file_table.setMinimumHeight(82)
        self.file_table.setMaximumHeight(185)
        self.file_table.selectionModel().currentChanged.connect(self.select_copy)
        self.file_table.markRows.connect(lambda rows, toggle: self.mark_rows('duplicates', rows, toggle))
        self.file_table.clearRequested.connect(lambda: self.clear_visible_marks(
            {record.path for record in self.group.members} if self.group else set()))
        self.file_table.openRequested.connect(self.zoom_compare)
        self.keep_image.activated.connect(self.zoom_compare)
        self.copy_image.activated.connect(self.zoom_compare)
        right_box.addWidget(self.file_table)
        controls = QHBoxLayout()
        controls.addWidget(label('Click to browse · Ctrl-click or drag to mark', 'muted', True), 1)
        self.auto_align = QCheckBox('Align copies')
        self.auto_align.setChecked(True)
        self.auto_align.setToolTip('Rotate the preview to match the kept file. To preview a mirror match, use Compare large. Original files stay unchanged.')
        self.auto_align.toggled.connect(self.refresh_previews)
        self.auto_align.toggled.connect(lambda _: self.save_preferences())
        controls.addWidget(self.auto_align)
        right_box.addLayout(controls)
        actions = QHBoxLayout()
        self.make_keeper = button('Keep this file', self.change_keeper)
        self.make_keeper.setEnabled(False)
        actions.addWidget(self.make_keeper)
        self.compare_button = button('Compare large', self.zoom_compare, True)
        self.compare_button.setToolTip('Open the full-size comparison · Enter or F11')
        self.compare_button.setEnabled(False)
        self.ignore_button = button('Ignore group', self.ignore_group)
        self.ignore_button.setEnabled(False)
        actions.addWidget(self.compare_button)
        actions.addWidget(self.ignore_button)
        actions.addStretch()
        right_box.addLayout(actions)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setSizes([265, 820])
        layout.addWidget(splitter, 1)
        self.duplicate_actions = self.action_bar('duplicates')

    def preview_panel(self, title):
        frame = QFrame()
        frame.setObjectName('preview')
        box = QVBoxLayout(frame)
        box.setContentsMargins(10, 8, 10, 8)
        box.setSpacing(5)
        heading = label(title, 'eyebrow')
        box.addWidget(heading)
        image = Preview('No image selected')
        image.heading = heading
        image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        image.setMinimumSize(80, 48)
        image.setToolTip('Double-click to open the large viewer')
        box.addWidget(image, 1)
        image.record_label = FilenameLabel('')
        image.record_label.setObjectName('muted')
        box.addWidget(image.record_label)
        return image, frame

    def build_photos(self):
        layout = self.page('PHOTO TYPES', 'Sort your photos', 'Review suggested categories, correct uncertain results and select the images you no longer need.')
        line = QHBoxLayout()
        self.category = QComboBox()
        self.category.addItem('All items', '')
        for c in CATEGORIES:
            self.category.addItem(c, c)
        self.category.currentIndexChanged.connect(self.filter_photos)
        self.category.setMaximumWidth(190)
        self.photo_search = QLineEdit()
        self.photo_search.setPlaceholderText('Search filenames or folders…')
        self.photo_search.setClearButtonEnabled(True)
        self.photo_search_timer = QTimer(self)
        self.photo_search_timer.setSingleShot(True)
        self.photo_search_timer.timeout.connect(self.filter_photos)
        self.photo_search.textChanged.connect(lambda _: self.photo_search_timer.start(160))
        self.photo_sort = QComboBox()
        for title in ['Largest first', 'Smallest first', 'Newest first', 'Oldest first', 'Filename']:
            self.photo_sort.addItem(title)
        self.photo_sort.currentIndexChanged.connect(self.filter_photos)
        self.photo_sort.currentIndexChanged.connect(lambda _: self.save_preferences())
        self.photo_sort.setMaximumWidth(140)
        self.photo_density = QComboBox()
        self.photo_density.addItems(['Large tiles', 'Compact tiles', 'Single column'])
        self.photo_density.setMaximumWidth(135)
        self.photo_density.setToolTip('Choose the gallery tile size')
        self.photo_density.currentIndexChanged.connect(self.set_photo_density)
        line.addWidget(self.category)
        line.addWidget(self.photo_search, 1)
        line.addWidget(self.photo_sort)
        line.addWidget(self.photo_density)
        line.addWidget(button('Select shown', self.select_shown))
        line.addWidget(button('Clear', self.clear_marks))
        layout.addLayout(line)
        self.category_summary = label('No scanned images yet.', 'muted', True)
        orientation_tools = QHBoxLayout()
        orientation_tools.addWidget(self.category_summary, 1)
        self.orientation_button = button('Review orientation…', self.review_orientation)
        orientation_tools.addWidget(self.orientation_button)
        self.large_viewer_button = button('Open large viewer', self.open_large_viewer, True)
        self.large_viewer_button.setToolTip('Enter, F11 or double-click an image')
        self.large_viewer_button.setEnabled(False)
        orientation_tools.addWidget(self.large_viewer_button)
        layout.addLayout(orientation_tools)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.setHandleWidth(12)
        self.photo_splitter = splitter
        self.photo_model = PhotoModel(self.marked)
        self.photo_grid = GalleryView()
        self.photo_grid.setModel(self.photo_model)
        self.photo_grid.deleteRequested.connect(lambda: self.delete_selected('photos'))
        self.photo_grid.setItemDelegate(PhotoDelegate(self.photo_model, self.toggle_record_mark))
        self.photo_grid.setViewMode(QListView.ViewMode.IconMode)
        self.photo_grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.photo_grid.setMovement(QListView.Movement.Static)
        self.photo_grid.setGridSize(QSize(184, 214))
        self.photo_grid.setUniformItemSizes(True)
        self.photo_grid.setSpacing(0)
        self.photo_grid.setLayoutMode(QListView.LayoutMode.Batched)
        self.photo_grid.setBatchSize(300)
        self.photo_grid.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.photo_grid.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.photo_grid.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.photo_grid.resized.connect(self.layout_photo_tiles)
        self.photo_grid.selectionModel().currentChanged.connect(self.select_photo)
        self.photo_grid.markRows.connect(lambda rows, toggle: self.mark_rows('photos', rows, toggle))
        self.photo_grid.clearRequested.connect(lambda: self.clear_visible_marks(self._photo_rows.keys()))
        self.photo_grid.openRequested.connect(self.open_large_viewer)
        self.photo_grid.setToolTip('Click or use arrows to browse. Ctrl-click, Shift-click, drag or Space to mark.')
        splitter.addWidget(self.photo_grid)
        info, info_box = card()
        info.setMinimumWidth(210)
        info_box.setContentsMargins(12, 12, 12, 12)
        self.photo_preview = Preview('Select an image')
        self.photo_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.photo_preview.setMinimumHeight(110)
        self.photo_preview.setToolTip('Double-click to open the large viewer')
        self.photo_preview.activated.connect(self.open_large_viewer)
        info_box.addWidget(self.photo_preview, 1)
        self.photo_name = FilenameLabel('')
        self.photo_metadata = label('', 'muted', True)
        self.photo_metadata.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        info_box.addWidget(self.photo_name)
        self.photo_details = QWidget()
        details = QVBoxLayout(self.photo_details)
        details.setContentsMargins(0, 0, 0, 0)
        details.setSpacing(5)
        details.addWidget(self.photo_metadata)
        rotation = QHBoxLayout()
        for text, direction in [('↶ Left', -1), ('Right ↷', 1), ('Reset', 0)]:
            control = button(text, lambda checked=False, d=direction: self.rotate_photo(d))
            control.setToolTip('Reset view rotation' if direction == 0 else 'Rotate left' if direction < 0 else 'Rotate right')
            control.setAccessibleName(control.toolTip())
            control.setStyleSheet('QPushButton { padding: 6px 8px; }')
            rotation.addWidget(control)
        details.addLayout(rotation)
        self.correct_category = QComboBox()
        self.correct_category.addItem('Use automatic category', '')
        for category in CATEGORIES:
            self.correct_category.addItem(category, category)
        self.correct_category.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        correction = QHBoxLayout()
        correction.addWidget(self.correct_category, 1)
        correction.addWidget(button('Save', self.save_category))
        details.addLayout(correction)
        category_actions = QHBoxLayout()
        category_actions.addWidget(button('Change multiple…', self.change_multiple_categories), 1)
        self.category_undo_button = button('Undo', self.undo_category_change)
        self.category_undo_button.setToolTip('Undo the last category change during this session')
        self.category_undo_button.setEnabled(False)
        category_actions.addWidget(self.category_undo_button)
        details.addLayout(category_actions)
        details.addWidget(button('Open original', self.open_photo))
        info_box.addWidget(self.photo_details)
        self.photo_mark_button = button('Mark this photo', self.toggle_photo_mark)
        info_box.addWidget(self.photo_mark_button)
        browse = QHBoxLayout()
        browse.addWidget(button('‹ Previous', lambda: self.browse_photo(-1)))
        browse.addWidget(button('Next ›', lambda: self.browse_photo(1)))
        info_box.addLayout(browse)
        splitter.addWidget(info)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([610, 420])
        layout.addWidget(splitter, 1)
        self.photo_actions = self.action_bar('photos')

    def action_bar(self, context):
        frame, box = card()
        box.setContentsMargins(14, 10, 14, 10)
        frame.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        row = QHBoxLayout()
        caption = label('0 files selected', 'sectionTitle')
        caption.setWordWrap(True)
        setattr(self, context+'_selection', caption)
        row.addWidget(caption, 1)
        quarantine = button('Quarantine…', lambda: self.act('quarantine', context), True)
        quarantine.setToolTip('Move selected files to a folder you choose. Undo from Activity.')
        recycle = button('Recycle…', lambda: self.act('recycle', context))
        recycle.setToolTip('Send selected files to the Windows Recycle Bin.')
        recycle.setObjectName('danger')
        copy = button('Copy…', lambda: self.act('copy', context))
        row.addWidget(quarantine)
        row.addWidget(recycle)
        row.addWidget(copy)
        self._action_buttons[context] = [quarantine, recycle, copy]
        for control in self._action_buttons[context]:
            control.setEnabled(False)
        box.addLayout(row)
        return frame

    def build_activity(self):
        layout = self.page('ACTIVITY', 'Activity', 'Scan results, read errors and the history of your file actions.')
        row = QHBoxLayout()
        row.addWidget(button('Undo last quarantine', self.undo))
        self.copy_report_button=button('Copy diagnostics',self.copy_diagnostics)
        row.addWidget(self.copy_report_button)
        row.addWidget(button('Export scan CSV', self.export))
        row.addWidget(button('Reset ignored groups', self.reset_ignored))
        row.addWidget(button('Open app data folder', lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.directory)))))
        row.addStretch()
        layout.addLayout(row)
        self.activity = QPlainTextEdit()
        self.activity.setReadOnly(True)
        self.activity.setMaximumBlockCount(5000)
        self.activity.setToolTip('Shows up to 5,000 recent lines. Open the app data folder for the complete activity.log.')
        layout.addWidget(self.activity, 1)

    def copy_diagnostics(self):
        QApplication.clipboard().setText(diagnostics.report(self.result,self.models,self.action_counts,self.run_state,self.stage_counts,self.problem_code))
        self.progress_detail.setText('Diagnostics copied. Paste them into your support conversation.')

    def manage_library(self):
        if self.busy(): return
        with closing(Cache(self.directory)) as cache: roots=cache.archive_roots()
        dialog=QDialog(self);dialog.setWindowTitle('Saved library folders');dialog.resize(620,360)
        layout=QVBoxLayout(dialog)
        layout.addWidget(label('These folders are protected during a new-folder comparison. Forgetting a folder does not delete its photos.', 'muted',True))
        listing=QListWidget();listing.addItems(roots);listing.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        layout.addWidget(listing)
        line=QHBoxLayout();forget=button('Forget selected folders',lambda:None);forget.setEnabled(False)
        listing.itemSelectionChanged.connect(lambda:forget.setEnabled(bool(listing.selectedItems())))
        def forget_selected():
            items=listing.selectedItems()
            with closing(Cache(self.directory)) as cache,cache.db:
                cache.db.executemany('DELETE FROM library_roots WHERE path=?',[(i.text(),) for i in items])
            for item in items: listing.takeItem(listing.row(item))
        forget.clicked.connect(forget_selected)
        line.addWidget(forget);line.addStretch();line.addWidget(button('Done',dialog.accept));layout.addLayout(line)
        dialog.exec()

    def start_intake(self,checked=False,path=None):
        if self.busy(): return
        with closing(Cache(self.directory)) as cache: roots=cache.archive_roots()
        if not roots:
            QMessageBox.information(self,'Scan your library first','Scan the folders you want to keep first. Then choose Compare a new folder.')
            return
        path=path or QFileDialog.getExistingDirectory(self,'Compare a new folder against your saved library')
        if not path: return
        try: ensure_separate(path,roots)
        except ValueError as e:
            QMessageBox.information(self,'Choose a separate folder',str(e));return
        if not self.clear_marks(): return
        settings=self.settings()
        settings.mode='exact' if settings.mode=='exact' else 'picture'
        settings.intake=True
        sources=[*(Source(root,True) for root in roots),Source(str(Path(path).absolute()),False)]
        order=self.photo_sort.currentIndex()
        self.action_counts['compare']+=1; self.run_state='running'; self.stage_counts={}; self.problem_code=''
        self.log('Comparing a new folder with the saved library. Only files from the new folder can be selected for removal.')
        self.launch(lambda c,p:self.scan_for_view(sources,settings,order,c,p),self.scan_finished)

    def promote_incoming(self):
        if self.busy() or not self.result or not self.result.settings.intake or self.result.cancelled: return
        roots=[x.path for x in self.result.sources if not x.protected]
        with closing(Cache(self.directory)) as cache: cache.remember_roots(roots)
        self.action_counts['add_to_library']+=1
        self.promote_button.hide()
        self.progress_detail.setText('This folder will be protected in future comparisons.')

    def build_help(self):
        layout = self.page('HELP', 'Help & guidance', 'Search the offline guide for selection, similarity, rotation and restoring files.')
        row = QHBoxLayout()
        self.help_search = QLineEdit()
        self.help_search.setPlaceholderText('Search help, e.g. Ctrl, similarity or undo…')
        self.help_search.setClearButtonEnabled(True)
        self.help_search.textChanged.connect(self.filter_help)
        row.addWidget(self.help_search, 1)
        row.addWidget(button('Printable guide', self.open_guide))
        row.addWidget(button('Licences', self.open_licences))
        layout.addLayout(row)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        self.help_topics = QListWidget()
        self.help_topics.setMinimumWidth(190)
        self.help_topics.setMaximumWidth(285)
        self.help_topics.setSpacing(3)
        self.help_topics.setWordWrap(True)
        self.help_topics.setResizeMode(QListView.ResizeMode.Adjust)
        self.help_topics.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.help_topics.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.help_topics.setStyleSheet('QListWidget { padding: 7px; } QListWidget::item { padding: 7px 0; border-radius: 5px; } QListWidget::item:selected { background: #e5f2ef; color: #126c60; }')
        self.help_topics.currentItemChanged.connect(self.show_help_topic)
        self.help_body = QTextBrowser()
        self.help_body.setOpenLinks(False)
        self.help_body.setOpenExternalLinks(False)
        self.help_body.setStyleSheet('QTextBrowser { background: white; border: 1px solid #dde4ed; border-radius: 10px; padding: 18px; }')
        self.help_body.anchorClicked.connect(lambda url: self.open_help(url.path()) if url.scheme() == 'help' else None)
        splitter.addWidget(self.help_topics)
        splitter.addWidget(self.help_body)
        splitter.setSizes([240, 900])
        layout.addWidget(splitter, 1)
        self.help_status = label('F1 opens help for your current page. This guide works offline.', 'muted', True)
        layout.addWidget(self.help_status)
        shortcut = QShortcut(QKeySequence('Ctrl+F'), self.pages.widget(4))
        shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        shortcut.activated.connect(lambda: (self.help_search.setFocus(), self.help_search.selectAll()))
        self.filter_help()

    def filter_help(self):
        text = self.help_search.text().strip().casefold()
        words = re.findall(r'\w+', text)
        aliases = {'recovery': 'delete deleted deletion remove trash recycle bin undo restore',
                   'similarity': 'percent percentage accuracy score similar match duplicate',
                   'orientation': 'auto rotate rotation upright sideways mirror',
                   'selection': 'ctrl click drag rectangle shift multi select'}
        previous = self.help_topics.currentItem()
        name = previous.data(Qt.ItemDataRole.UserRole) if previous else None
        self.help_topics.clear()
        for topic, title, body in TOPICS:
            searchable = re.sub(r'<[^>]+>', ' ', title+' '+body+' '+aliases.get(topic, '')).casefold()
            if not text or all(word in searchable for word in words):
                item = QListWidgetItem(title)
                item.setData(Qt.ItemDataRole.UserRole, topic)
                item.setToolTip(title)
                bounds = self.help_topics.fontMetrics().boundingRect(0, 0, self.help_topics.minimumWidth()-48, 1000, Qt.TextFlag.TextWordWrap, title)
                item.setSizeHint(QSize(0, bounds.height()+16))
                self.help_topics.addItem(item)
        if self.help_topics.count():
            row = next((n for n in range(self.help_topics.count()) if self.help_topics.item(n).data(Qt.ItemDataRole.UserRole) == name), 0)
            self.help_topics.setCurrentRow(row)
        else:
            self.help_body.setHtml('<h2>No matching topics</h2><p>Try a shorter search, such as select, similarity, rotate or undo.</p>')
        self.help_status.setText(f'{self.help_topics.count()} topics found' if text else 'F1 opens help for your current page. This guide works offline.')

    def show_help_topic(self, current, previous=None):
        if current:
            self.help_body.setHtml(topic_html(current.data(Qt.ItemDataRole.UserRole)))

    def show_page(self, index):
        self.pages.setCurrentIndex(index)
        self.duplicate_actions.setVisible(index == 1)
        self.photo_actions.setVisible(index == 2)
        for i, b in enumerate(self.nav):
            b.setChecked(i == index)
        self.help_button.setChecked(index == 4)

    def add_folder(self, checked=False, path=None):
        path = path or QFileDialog.getExistingDirectory(self, 'Choose a photo or file folder')
        if not path:
            return
        for row, source in enumerate(self.sources()):
            if norm(source.path) == norm(path):
                return row
        row = self.source_table.rowCount()
        self.source_table.insertRow(row)
        cell = QTableWidgetItem(str(Path(path).absolute()))
        cell.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
        self.source_table.setItem(row, 0, cell)
        protect = QTableWidgetItem()
        protect.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        protect.setCheckState(Qt.CheckState.Unchecked)
        self.source_table.setItem(row, 1, protect)
        self.source_table.setRowHeight(row, 43)
        self.save_preferences()
        return row

    def remove_folder(self):
        for row in sorted({i.row() for i in self.source_table.selectedIndexes()}, reverse=True):
            self.source_table.removeRow(row)
        self.save_preferences()

    def sources(self):
        return [Source(self.source_table.item(row, 0).text(), self.source_table.item(row, 1).checkState() == Qt.CheckState.Checked)
                for row in range(self.source_table.rowCount()) if self.source_table.item(row, 0) and self.source_table.item(row, 1)]

    def effective_sources(self):
        if self.result and self.result.settings.intake: return list(self.result.sources)
        merged = {norm(s.path): Source(s.path, s.protected) for s in self.result.sources} if self.result else {}
        for source in self.sources():
            existing = merged.get(norm(source.path))
            merged[norm(source.path)] = Source(source.path, source.protected or bool(existing and existing.protected))
        return list(merged.values())

    def sources_changed(self, item=None):
        self.save_preferences()
        if not self.result:
            return
        sources = self.effective_sources()
        if sources == self.result.sources:
            return
        protected = [s.path for s in sources if s.protected]
        for record in self.result.records:
            if any(within(record.path, root) or (record.is_folder and within(root, record.path)) for root in protected):
                record.is_ref = True
                self.marked.discard(record.path)
        for group in self.result.groups:
            group.invalidate()
        self.reindex_duplicates()
        self.result.sources = sources
        self.refresh_summary()
        self.update_selection()
        if not self.busy():
            self.persist_result()

    def settings(self):
        settings = Settings(**asdict(self.extra))
        settings.intake=False; settings.basic_types=self.basic_types.isChecked(); settings.text_types=self.text_types.isChecked()
        settings.mode = self.mode.currentData()
        settings.threshold = self.threshold.value()
        settings.scaled, settings.rotated = self.scaled.isChecked(), self.rotated.isChecked()
        settings.careful = self.careful.isChecked()
        settings.classify, settings.photos_only = self.classify.isChecked(), self.photos_only.isChecked()
        return settings

    def mode_changed(self):
        mode = self.mode.currentData()
        from .deep_text import available as text_available
        self.text_types.setVisible(mode=='organise')
        self.text_types.setEnabled(mode=='organise' and text_available(self.models))
        self.threshold.setEnabled(mode not in {'exact', 'exif', 'organise'})
        self.scaled.setEnabled(mode in {'picture', 'exif'})
        self.rotated.setEnabled(mode == 'picture')
        self.photos_only.setEnabled(mode not in {'picture', 'exif', 'organise', 'tags'})
        if mode in {'picture', 'exif', 'organise'}:
            self.photos_only.setChecked(True)
        elif mode == 'tags':
            self.photos_only.setChecked(False)
        if mode == 'organise':
            self.classify.setChecked(True)
        self.classify.setEnabled(mode != 'organise')

    def advanced(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('More scan options')
        dialog.setMinimumWidth(480)
        box = QVBoxLayout(dialog)
        mixed = QCheckBox('Allow different file extensions in a group')
        mixed.setChecked(self.extra.mixed)
        weighting = QCheckBox('Give longer filename words more weight')
        weighting.setChecked(self.extra.word_weighting)
        similar = QCheckBox('Match similar words (slower)')
        similar.setChecked(self.extra.similar_words)
        wider = QCheckBox('Wider search for similar photos (slower)')
        wider.setChecked(self.extra.wider_search)
        wider.setToolTip('Check more candidates for unusual edits. Large scans take longer.')
        reuse = QCheckBox('Reuse matches when pictures are unchanged')
        reuse.setChecked(self.extra.reuse_matches)
        reuse.setToolTip('Uncheck to compare every photo again. Saved thumbnails and image analysis can still be used.')
        for control in [mixed, weighting, similar, wider, reuse]:
            box.addWidget(control)
        processing = QGridLayout()
        workers = QComboBox()
        workers.addItem('Automatic', 0)
        workers.addItem('High usage', -1)
        for count in range(1, 17):
            workers.addItem(f'Up to {count} ' + ('worker' if count == 1 else 'workers'), count)
        workers.setCurrentIndex(max(0, workers.findData(self.extra.workers)))
        workers.setToolTip('High usage reads more images at once. Use fewer workers on a slow or network drive.')
        processing.addWidget(label('CPU power'), 0, 0)
        processing.addWidget(workers, 0, 1)
        device = QComboBox()
        for title, value in [('CPU only (default)', 'cpu'), ('Automatic (test CPU and GPU)', 'auto'), ('Prefer graphics card', 'gpu')]:
            device.addItem(title, value)
        device.setCurrentIndex(max(0, device.findData(self.extra.ai_device)))
        device.setToolTip('The graphics card can run photo categories and orientation. File reading and matching use the CPU.')
        processing.addWidget(label('Photo model device'), 1, 0)
        processing.addWidget(device, 1, 1)
        box.addLayout(processing)
        box.addWidget(label('Music tags, separated by commas'))
        tags = QLineEdit(self.extra.tags)
        box.addWidget(tags)
        box.addWidget(label('Minimum file size in KB (0 includes all files)'))
        minimum = QSpinBox()
        minimum.setRange(0, 1_000_000)
        minimum.setValue(self.extra.min_size//1024)
        box.addWidget(minimum)
        box.addWidget(label('Excluded names or patterns, one per line'))
        exclusions = QPlainTextEdit(self.extra.exclusions)
        exclusions.setMaximumHeight(150)
        box.addWidget(exclusions)
        done = button('Save options', dialog.accept, True)
        box.addWidget(done)
        if dialog.exec():
            self.extra.mixed, self.extra.word_weighting = mixed.isChecked(), weighting.isChecked()
            self.extra.similar_words, self.extra.workers = similar.isChecked(), workers.currentData()
            self.extra.wider_search, self.extra.ai_device = wider.isChecked(), device.currentData()
            self.extra.reuse_matches = reuse.isChecked()
            self.extra.tags, self.extra.exclusions = tags.text(), exclusions.toPlainText()
            self.extra.min_size = minimum.value()*1024
            self.save_preferences()

    def save_preferences(self):
        if not hasattr(self, 'extra') or self._loading_preferences:
            return
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            payload = {'format_version': 3, 'sources': [asdict(s) for s in self.sources()], 'settings': asdict(self.settings()), 'photo_sort': self.photo_sort.currentIndex(), 'photo_density': self.photo_density.currentIndex(), 'align_previews': self.auto_align.isChecked()}
            temporary = self.directory/'preferences.tmp'
            temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf8')
            temporary.replace(self.directory/'preferences.json')
        except OSError as exc:
            self.log(f'Scan options could not be saved: {exc}')

    def load_preferences(self):
        path = self.directory/'preferences.json'
        if not path.is_file():
            self.mode_changed()
            return
        self._loading_preferences = True
        try:
            payload = json.loads(path.read_text(encoding='utf8'))
            self.extra = Settings.from_saved(payload.get('settings', {}))
            version = payload.get('format_version', 0)
            version = version if type(version) is int else 0
            if version < 2 and self.extra.mode == 'picture':
                self.extra.rotated = True
            if version < 3 and self.extra.ai_device == 'auto':
                self.extra.ai_device = 'cpu'
            saved_sources = payload.get('sources', [])
            if not isinstance(saved_sources, list):
                saved_sources = []
            for source in saved_sources:
                if not isinstance(source, dict) or not isinstance(source.get('path'), str) or not source['path'].strip():
                    continue
                row = self.add_folder(path=source['path'])
                protect = self.source_table.item(row, 1)
                protected = bool(source.get('protected')) or protect.checkState() == Qt.CheckState.Checked
                protect.setCheckState(Qt.CheckState.Checked if protected else Qt.CheckState.Unchecked)
            self.mode.setCurrentIndex(max(0, self.mode.findData(self.extra.mode)))
            self.threshold.setValue(self.extra.threshold)
            self.scaled.setChecked(self.extra.scaled)
            self.rotated.setChecked(self.extra.rotated)
            self.auto_align.setChecked(payload.get('align_previews', True) is not False)
            self.basic_types.setChecked(self.extra.basic_types)
            self.text_types.setChecked(self.extra.text_types)
            self.careful.setChecked(self.extra.careful)
            self.classify.setChecked(self.extra.classify)
            self.photos_only.setChecked(self.extra.photos_only)
            for name, maximum, control in [('photo_sort', 4, self.photo_sort), ('photo_density', 2, self.photo_density)]:
                value = payload.get(name, 0)
                control.setCurrentIndex(max(0, min(maximum, value)) if type(value) is int else 0)
        except Exception as exc:
            self.log(f'Scan options could not be loaded: {exc}')
        finally:
            self._loading_preferences = False
            self.mode_changed()

    def busy(self):
        return self._task_active

    def start_scan(self):
        if self.busy():
            return
        sources, settings = self.sources(), self.settings()
        if not sources:
            self.add_folder()
            sources = self.sources()
        if not sources:
            return
        self.save_preferences()
        if not self.clear_marks():
            return
        self.action_counts['scan']+=1; self.run_state='running'; self.stage_counts={}; self.problem_code=''
        self.log(f'Started {MODES[settings.mode]} scan of {len(sources)} folder(s).')
        sort_order = self.photo_sort.currentIndex()
        self.launch(lambda c, p: self.scan_for_view(sources, settings, sort_order, c, p), self.scan_finished)
        if self.shutdown_box.isChecked() and power.supported():
            self._shutdown_armed = True
            self.shutdown_box.setChecked(False)
            self.cancel_shutdown_button.show()
            try:
                self._awake = power.keep_awake(True)
            except OSError:
                self._awake = False
            self.log('Shutdown requested for this scan.')
            if not self._awake:
                self.log('Windows did not accept the request to stay awake.')

    def scan_for_view(self, sources, settings, sort_order, control, progress):
        result = run_scan(self.directory, self.models, sources, settings, control, progress)
        if result.cancelled and not result.records:
            return result, None
        progress('Preparing result views', 0, 0, 'Indexing files, duplicate groups and photo tiles')
        try:
            return result, prepare_view(result, sort_order, None if result.cancelled else control.check)
        except Cancelled:
            return replace(result, records=[], groups=[], cancelled=True), None

    def scan_finished(self, outcome):
        result, display = outcome
        self.run_state='cancelled' if result.cancelled else 'partial' if result.warnings else 'complete'
        if result.cancelled and not result.records:
            self.progress_title.setText('Scan stopped')
            self.log('Scan stopped. Start another scan to reuse completed analysis.')
            return
        self.accept_result(result, display=display)
        if self._shutdown_armed:
            self._shutdown_ready = bool(result.records) and not result.cancelled and not result.warnings
            if not self._shutdown_ready:
                self.log('Shutdown skipped because the scan was stopped, empty or had warnings.')

    def launch(self, callback, done):
        if self.busy():
            return
        if self._shutdown_deadline:
            self.cancel_shutdown()
        self.worker = Worker(callback)
        self.worker.progress.connect(self.progress)
        self.worker.finished_result.connect(done)
        self.worker.failed.connect(self.failed)
        self.worker.finished.connect(self.work_finished)
        self._task_active = True
        self.last_phase = ''
        self._progress_started = time.monotonic()
        self._progress_first = 0
        self.worker.start()
        self.intake_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.shutdown_box.setEnabled(False)
        self.add_button.setEnabled(False)
        self.remove_button.setEnabled(False)
        self.source_table.setEnabled(False)
        self.pause_button.show()
        self.pause_button.setText('Pause')
        self.stop_button.show()
        self.resultsChanged.emit()
        self.progress_title.setText('Starting…')
        self.progress_detail.show()
        self.progress_bar.show()
        self.progress_bar.setRange(0, 0)
        self.update_selection()

    def work_finished(self):
        self._task_active = False
        self.intake_button.setEnabled(True)
        self.start_button.setEnabled(True)
        self.shutdown_box.setEnabled(power.supported())
        self.add_button.setEnabled(True)
        self.remove_button.setEnabled(True)
        self.source_table.setEnabled(True)
        self.pause_button.hide()
        self.stop_button.hide()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(100)
        self.update_selection()
        self.compact_status()
        self.resultsChanged.emit()
        if self._close_after_stop:
            self.cancel_shutdown()
            QTimer.singleShot(0, self.close)
        elif self._shutdown_armed and self._shutdown_ready and not self.worker.control.cancelled.is_set():
            self._shutdown_armed = self._shutdown_ready = False
            self._shutdown_deadline = time.monotonic()+60
            self.shutdown_timer.start()
            self.shutdown_tick()
        else:
            self.clear_shutdown()

    def clear_shutdown(self):
        self._shutdown_armed = self._shutdown_ready = False
        self._shutdown_deadline = 0
        self.shutdown_timer.stop()
        self.cancel_shutdown_button.hide()
        if self._awake:
            try:
                power.keep_awake(False)
            except OSError as exc:
                self.log(f'Windows could not release the wake request: {exc}')
            self._awake = False

    def cancel_shutdown(self):
        countdown = bool(self._shutdown_deadline)
        if self._shutdown_armed or countdown:
            self.clear_shutdown()
            self.log('Automatic shutdown cancelled.')
            if countdown:
                self.progress_title.setText('Scan complete · shutdown cancelled')

    def shutdown_tick(self):
        if not self._shutdown_deadline:
            return
        remaining = max(0, int(self._shutdown_deadline-time.monotonic()+.999))
        if remaining > 0:
            self.progress_title.setText(f'Scan complete · shutting down in {remaining}s')
            return
        self.clear_shutdown()
        self.log('Scan saved. Requesting Windows shutdown.')
        try:
            power.shutdown()
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log(f'Automatic shutdown failed: {exc}')
            self.progress_title.setText('Scan complete · shutdown failed. See Activity.')

    def compact_status(self):
        self.progress_title.setToolTip(self.progress_detail.full_text)
        self.progress_detail.hide()
        self.progress_bar.hide()

    def progress(self, phase, current, total, name):
        safe_stage=phase.split(" · ")[0]
        if safe_stage in diagnostics.STAGES: self.stage_counts[safe_stage]=[int(current),int(total)]
        if self.busy() and (self.worker.control.cancelled.is_set() or not self.worker.control.running.is_set()):
            return
        now = time.monotonic()
        if phase != self.last_phase:
            self._progress_started = now
            self._progress_first = current
            if phase.startswith('Sorting photo types ·') or phase == 'Retrying scan on CPU':
                self.log(phase)
        self.last_phase = phase
        self.progress_title.setText(phase if not total else f'{phase}  ·  {current:,} / {total:,}')
        elapsed = now - self._progress_started
        rate = f'{(current-self._progress_first)/elapsed:.1f}/s · ' if elapsed >= 2 and current > self._progress_first else ''
        if phase=='Reading text in uncertain images' and elapsed>=3 and current>self._progress_first and total>current:
            eta=(total-current)*elapsed/(current-self._progress_first)
            rate += f'About {max(1,round(eta/60))} min remaining · '
        self.progress_detail.setText(rate + name[-160:])
        self.progress_detail.setToolTip(name)
        if total:
            self.progress_bar.setRange(0, 1000)
            self.progress_bar.setValue(int(current*1000/max(1, total)))
        else:
            self.progress_bar.setRange(0, 0)

    def toggle_pause(self):
        if not self.busy():
            return
        if self.worker.control.running.is_set():
            self.action_counts["pause"]+=1
            self.worker.control.running.clear()
            self.pause_button.setText('Resume')
            self.progress_title.setText('Paused · cached work is kept')
        else:
            self.action_counts["resume"]+=1
            self.worker.control.running.set()
            self.last_phase = ''
            self.pause_button.setText('Pause')

    def stop(self):
        self.action_counts["stop"]+=1
        if self.busy():
            self.cancel_shutdown()
            self.worker.control.cancel()
        self.progress_title.setText('Stopping…')

    def failed(self, message):
        self.run_state="failed"; self.action_counts["failure"]+=1
        self.problem_code=next((kind for pattern,kind in [('no saved library','library_offline'),('permission','access_denied'),('space','storage'),('unavailable','unavailable'),('already using','busy'),('stopped during','worker_exited')] if pattern in message.lower()),'task_stopped')
        self.clear_shutdown()
        self.log(message)
        self.progress_title.setText('The task stopped. See Activity for details.')
        if not self._close_after_stop:
            QMessageBox.warning(self, 'Task stopped', message.strip().splitlines()[-1])

    def accept_result(self, result, restored=False, keep_marks=False, display=None):
        view_start = time.perf_counter()
        self._category_undo = []
        self.category_undo_button.setEnabled(False)
        PIXMAPS.invalidate_pending()
        previous_marks = self.marked.copy() if keep_marks else set()
        if not keep_marks:
            self._exact_marks = frozenset()
        self.result = result
        if restored: self.run_state='restored'
        self.promote_button.hide()
        if result.settings.intake and not result.cancelled:
            with closing(Cache(self.directory)) as cache: known=set(map(norm,cache.archive_roots()))
            self.promote_button.setVisible(any(not x.protected and norm(x.path) not in known for x in result.sources))
        data = display if display is not None else prepare_view(result, self.photo_sort.currentIndex())
        self._records_by_path, self._duplicate_paths, self._duplicate_space = data.by_path, data.copies, data.space
        self._photo_order_cache = {data.sort_order: data.gallery}
        self.marked.clear()
        self.marked.update(path for path in previous_marks if path in data.by_path and not data.by_path[path].is_ref)
        self._applying_result = True
        try:
            if self.effective_sources() != result.sources:
                self.sources_changed()
            self.refresh_summary()
            self.refresh_categories(data.counts)
            self.filter_groups()
            self.filter_photos()
        finally:
            self._applying_result = False
        self.update_selection()
        state = 'Partial results' if result.cancelled else 'Scan finished with warnings' if result.warnings else 'Scan complete'
        self.progress_title.setText(('Previous scan restored · check Activity' if result.warnings else 'Previous scan restored') if restored else state)
        warning_count = len(result.warnings)
        warnings = f' · {warning_count:,} {"warning" if warning_count == 1 else "warnings"}' if warning_count else ''
        self.progress_detail.setText(f'{len(result.records):,} files · {len(result.groups):,} groups · {result.cached:,} cached · {result.elapsed:.1f}s{warnings}. Rescan after moving or changing files.')
        if result.settings.intake:
            self.progress_title.setText(('Partial comparison' if result.warnings or result.cancelled else 'Folder compared')+' · library protected')
            exact=sum(g.exact for g in result.groups)
            self.progress_detail.setText(f'{exact:,} exact groups · {len(result.groups)-exact:,} similar groups. Only copies from the new folder can be removed.'+(' Some files or folders could not be checked; see Activity.' if result.warnings else ''))
        if restored and result.restore_issues:
            self.progress_title.setText('Saved scan restored · rescan to refresh results')
            self.log_many(result.restore_issues)
        if restored and result.warnings:
            self.activity.appendPlainText('Restored scan warnings:\n'+'\n'.join(result.warnings[-4999:]))
        if not restored:
            ui_elapsed = time.perf_counter()-view_start
            self.log_many([f'{state}: {len(result.records):,} files; {len(result.groups):,} groups; {result.cached:,} cached; '
                           f'{result.elapsed:.2f}s scan and catalogue; {ui_elapsed:.3f}s to install the result view.', *result.warnings])
            if result.groups:
                self.show_page(1)
            else:
                self.show_page(2)

        self.resultsChanged.emit()

    def refresh_summary(self):
        if not self.result:
            return
        total_copies = len(self._duplicate_paths)
        for value, text in zip(self.stat_values, [f'{len(self.result.records):,}', f'{total_copies:,}', human_size(self._duplicate_space)]):
            value.setText(text)

    def reindex_duplicates(self):
        self._duplicate_paths = duplicate_paths(self.result) if self.result else set()
        self._duplicate_space = sum(self._records_by_path[path].potential_space for path in self._duplicate_paths
                                    if path in self._records_by_path)

    def set_photo_density(self):
        self.layout_photo_tiles()
        index = self.photo_grid.currentIndex()
        if index.isValid():
            self.photo_grid.scrollTo(index, QAbstractItemView.ScrollHint.PositionAtTop)
        self.save_preferences()

    def layout_photo_tiles(self):
        if not hasattr(self, 'photo_model'):
            return
        width = max(100, self.photo_grid.viewport().width()-4)
        density = self.photo_density.currentIndex()
        columns = 1 if density == 2 else max(1, width//[252, 140][density])
        cell_width = max(100, width//columns)
        height = max(175, self.photo_grid.viewport().height()-2) if density == 2 else cell_width+30
        size = QSize(cell_width, height)
        if self.photo_model.tile_size == size:
            return
        self.photo_model.tile_size = size
        self.photo_grid.setGridSize(size)
        self.photo_grid.doItemsLayout()

    def filter_groups(self):
        selected = self.group.keeper.path if self.group and self.group.members else None
        groups = self.result.groups if self.result else []
        text = self.group_search.text().casefold()
        kind = self.group_filter.currentIndex()
        visible = [g for g in groups if (kind == 0 or kind == 3 and (g.keeper_review or g.match_review)
                   or kind in (1, 2) and (kind == 1) == g.has_exact_copies)
                   and (not text or any(text in r.path.casefold() for r in g.members))]
        self._shown_duplicate_paths = {r.path for group in visible for r in group.members}
        self.group_model.beginResetModel()
        self.group_model.groups = visible
        self.group_model.endResetModel()
        if visible:
            row = next((i for i, g in enumerate(visible) if any(r.path == selected for r in g.members)), 0) if selected else 0
            self.group_list.setCurrentIndex(self.group_model.index(row, 0))
        else:
            self.group = None
            self.compared = None
            self.file_model.set_group(None)
            self.group_caption.setText('No groups match this filter.' if self.result else 'Run a scan to see duplicate groups.')
            self.set_preview(self.keep_image, None)
            self.keep_image.heading.setText('KEPT FILE')
            self.set_preview(self.copy_image, None)
            self.compare_path.clear()
            self.make_keeper.setEnabled(False)
            self.compare_button.setEnabled(False)
            self.ignore_button.setEnabled(False)
        self.update_selection()

    def select_group(self, index, previous=QModelIndex()):
        if not index.isValid() or not 0 <= index.row() < len(self.group_model.groups):
            return
        self.group = self.group_model.groups[index.row()]
        self.ignore_button.setEnabled(True)
        self.file_model.set_group(self.group)
        caption = f'{len(self.group.members)} files · {self.group.method}'
        if self.group.exact:
            caption += ' · verified exact'
        if self.group.keeper_review:
            caption += ' · Review originals'
        if self.group.keeper_reason:
            caption += ' · '+self.group.keeper_reason
        if self.group.match_review:
            caption += ' · '+self.group.match_review
        self.group_caption.setText(caption)
        self.group_caption.setToolTip(caption)
        title = ('PROTECTED FILE' if self.group.keeper.is_ref else 'YOUR CHOICE' if self.group.keeper.user_kept_at
                 else 'COMPARE ORIGINALS' if self.group.keeper_review else 'KEPT FILE')
        self.keep_image.heading.setText(title)
        self.set_preview(self.keep_image, self.group.keeper)
        if len(self.group.members) > 1:
            self.file_table.selectionModel().setCurrentIndex(self.file_model.index(1, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
            self.file_table.scrollTo(self.file_model.index(1, 0))
        self.sync_marks()

    def select_copy(self, index, previous=QModelIndex()):
        if not self.group or not index.isValid() or not 0 <= index.row() < len(self.group.members):
            return
        self.compared = self.group.members[index.row()]
        self.set_preview(self.copy_image, self.compared)
        self.compare_path.setText(self.compared.path)
        self.make_keeper.setEnabled(not self.group.keeper.is_ref and
                                    (self.compared is not self.group.keeper or self.group.keeper_review))
        self.compare_button.setEnabled(self.group.keeper.suffix in IMAGE_EXTS and self.compared.suffix in IMAGE_EXTS)

    def set_preview(self, widget, record):
        widget.clear()
        if hasattr(widget, 'record_label'):
            widget.record_label.setText(f'{record.name} · {human_size(record.size)}' if record else '')
            widget.record_label.setToolTip(record.path if record else '')
        if not record:
            widget.setText('No image selected')
            return
        pixmap = PIXMAPS.get(record.thumb, priority=True)
        if pixmap.isNull():
            widget.setText('Folder' if record.is_folder else 'Loading preview…' if PIXMAPS.is_pending(record.thumb) else 'Preview unavailable')
        else:
            orientation, turns = self.preview_orientation(record, widget is self.copy_image)
            widget.setPixmap(oriented_pixmap(pixmap, orientation, turns))

    def copy_alignment(self, record, group):
        if (not self.auto_align.isChecked() or group is None or record is group.keeper
                or effective(record) or self.result is None or group.method != 'Similar photos'):
            return None
        score, orientation, _ = picture_score(record, group.keeper, self.result.settings)
        if score is None or score < self.result.settings.threshold:
            return None
        return compose(effective(group.keeper), orientation)

    def preview_orientation(self, record, is_copy=False):
        if is_copy:
            orientation = self.copy_alignment(record, self.group)
            if orientation in ROTATIONS:
                return orientation, 0
        return record.view_orientation, record.view_rotation

    def refresh_previews(self):
        if self.group and self.group.members:
            self.set_preview(self.keep_image, self.group.keeper)
        if self.compared:
            self.set_preview(self.copy_image, self.compared)
        record = self.selected_photo()
        if record:
            self.set_preview(self.photo_preview, record)
        self.photo_grid.viewport().update()
        self.group_list.viewport().update()

    def rotate_photo(self, direction):
        record = self.selected_photo()
        if record is not None and not self.busy():
            orientation = compose(ROTATIONS[direction % 4], effective(record)) if direction else 0
            self.apply_reviewed_views([(record, orientation)])

    def change_keeper(self):
        if self.busy() or not self.group or not self.compared:
            return
        group, keeper = self.group, self.compared
        if not keeper.current():
            QMessageBox.information(self, 'File changed', 'Rescan before choosing this file as the main photo.')
            return
        previous = replace(group, members=group.members.copy())
        if not group.set_keeper(keeper):
            return
        previous_choices = {r: r.user_kept_at for r in group.members if r.user_kept_at or r is keeper}
        for record in previous_choices:
            record.user_kept_at = 0
        keeper.user_kept_at = time.time_ns()
        removed = refresh_group_scores(group, self.result.settings)
        groups = self.result.groups
        if len(group.members) < 2:
            self.result.groups = [g for g in groups if g is not group]
        if not self.persist_result(previous_choices):
            self.result.groups = groups
            group.members, group.scores = previous.members, previous.scores
            group.keeper_reason, group.keeper_review = previous.keeper_reason, previous.keeper_review
            group.crop_review = previous.crop_review
            group.invalidate()
            for record, picked_at in previous_choices.items():
                record.user_kept_at = picked_at
            QMessageBox.warning(self, 'Main photo could not be saved', 'Check Activity for the save error.')
            return
        self.marked.discard(keeper.path)
        self.marked.difference_update(r.path for r in removed)
        self.reindex_duplicates()
        self.refresh_summary()
        self.filter_groups()
        if removed:
            self.log(f'{len(removed):,} files left this group because they fall below {self.result.settings.threshold}% against the chosen original. They remain in Photo types and were unmarked.')
        self.resultsChanged.emit()

    def mark_duplicates(self, exact, suggested=False, add=False):
        if self.busy() or not self.result:
            return
        settings = self.result.settings
        category_stamp = version_for(settings.careful) if suggested and settings.classify else None
        picks = set()
        for group in self.group_model.groups:
            only_exact = exact or suggested and (
                self.result.cancelled or group.keeper_review or group.match_review or group.method != 'Similar photos')
            if not only_exact and category_stamp is not None:
                only_exact = any(r.suffix in IMAGE_EXTS and not r.override and r.class_version != category_stamp
                                 for r in group.members)
            copies = group.exact_paths() if only_exact else None
            picks.update(r.path for r in group.members[1:] if r.path in self._duplicate_paths
                         and (copies is None or r.path in copies))
        if exact and not add:
            dropped = len(self.marked-picks)
            if dropped and not self.confirm_selection_replace(
                    f'Replace the current selection with {len(picks):,} verified exact copies from shown groups? '
                    f'This unmarks {dropped:,} previously marked files, including any outside the filter.'):
                return
            self.marked.clear()
            self._exact_marks = frozenset(picks)
        self.marked.update(picks)
        self.update_selection()
        if exact and not add and not picks:
            QMessageBox.information(self, 'No exact copies', 'No files with a verified identical copy were found in these groups.')

    def clear_shown_duplicates(self):
        if not self.busy():
            self.clear_visible_marks(self._shown_duplicate_paths & self._duplicate_paths)

    def clear_visible_marks(self, affected):
        if self.busy():
            return
        visible = self.marked.intersection(affected)
        if not visible or not self.confirm_selection_replace():
            return
        self.marked.difference_update(visible)
        self.update_selection()

    def confirm_selection_replace(self, message=None):
        if message is None and len(self.marked) <= 5:
            return True
        dialog = QMessageBox(QMessageBox.Icon.Question, 'Replace the selection?',
            message or f'You have {len(self.marked):,} files selected. Replace or clear this selection?',
            QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self)
        dialog.button(QMessageBox.StandardButton.Ok).setText('Replace selection')
        dialog.button(QMessageBox.StandardButton.Cancel).setText('Keep selection')
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        return dialog.exec() == QMessageBox.StandardButton.Ok

    def clear_marks(self):
        if self.busy() or not self.confirm_selection_replace():
            return False
        self.marked.clear()
        self._exact_marks = frozenset()
        if hasattr(self, 'file_model'):
            self.update_selection()
        return True

    def view_records(self, context):
        if context == 'duplicates':
            return self.group.members if self.group else []
        return self.photo_model.records

    def selectable(self, record, context):
        return not record.is_ref and (context != 'duplicates' or record.path in self._duplicate_paths)

    def mark_rows(self, context, rows, toggle=False):
        if self.busy():
            self.sync_marks()
            return
        records = self.view_records(context)
        for row in rows:
            if 0 <= row < len(records):
                record = records[row]
                if self.selectable(record, context):
                    if toggle and record.path in self.marked:
                        self.marked.discard(record.path)
                    else:
                        self.marked.add(record.path)
        self.update_selection()

    def sync_marks(self):
        if self._applying_result:
            return
        sync_selection(self.photo_grid, [self._photo_rows[path] for path in self.marked if path in self._photo_rows])
        sync_selection(self.file_table, [i for i, r in enumerate(self.group.members) if r.path in self.marked and self.selectable(r, 'duplicates')] if self.group else [])

    def update_selection(self, sync=True):
        if self._applying_result:
            return
        if sync:
            self.sync_marks()
        marked = [self._records_by_path[path] for path in self.marked if path in self._records_by_path]
        caption = f'{len(marked):,} {"file" if len(marked)==1 else "files"} selected · {human_size(sum(r.size for r in marked))}'
        copies = [r for r in marked if r.path in self._duplicate_paths]
        hidden_copies = sum(r.path not in self._shown_duplicate_paths for r in copies)
        hidden_photos = sum(r.path not in self._photo_rows for r in marked)
        duplicate_caption = f'{len(copies):,} {"copy" if len(copies)==1 else "copies"} selected · {human_size(sum(r.size for r in copies))}'
        if hidden_copies:
            size = human_size(sum(r.size for r in copies)).replace(' ', '\u00a0')
            duplicate_caption = f'{len(copies):,} {"copy" if len(copies)==1 else "copies"} selected\n{size} · {hidden_copies:,} outside filter'
        if hidden_photos:
            size = human_size(sum(r.size for r in marked)).replace(' ', '\u00a0')
            caption = f'{len(marked):,} {"file" if len(marked)==1 else "files"} selected\n{size} · {hidden_photos:,} outside filter'
        self.duplicates_selection.setText(duplicate_caption)
        self.photos_selection.setText(caption)
        for context, count in [('duplicates', len(copies)), ('photos', len(marked))]:
            for control in self._action_buttons.get(context, []):
                control.setEnabled(bool(count) and not self.busy())
        self.file_table.viewport().update()
        self.photo_grid.viewport().update()
        self.update_photo_button()

    def filter_photos(self):
        previous = self.selected_photo()
        previous_path = previous.path if previous else None
        previous_row = max(0, self.photo_grid.currentIndex().row())
        records = self.result.records if self.result else []
        category = self.category.currentData()
        text = self.photo_search.text().casefold()
        sort_order = self.photo_sort.currentIndex()
        if sort_order not in self._photo_order_cache:
            self._photo_order_cache[sort_order] = sorted((r for r in records if not r.is_folder and not (self.result.settings.intake and r.is_ref)), key=photo_key(sort_order))
        visible = [r for r in self._photo_order_cache[sort_order] if (not category or r.kind == category) and (not text or text in r.path.casefold())]
        self._photo_rows = {r.path: i for i, r in enumerate(visible)}
        self.photo_model.beginResetModel()
        self.photo_model.records = visible
        self.photo_model.endResetModel()
        self.category_summary.setText(f'{len(visible):,} shown  ·  {human_size(sum(r.size for r in visible))}  ·  {sum(r.is_ref for r in visible):,} protected')
        if visible:
            row = self._photo_rows.get(previous_path, min(previous_row, len(visible)-1))
            self.photo_grid.selectionModel().setCurrentIndex(self.photo_model.index(row, 0), QItemSelectionModel.SelectionFlag.NoUpdate)
            self.photo_grid.scrollTo(self.photo_model.index(row, 0))
        else:
            self.photo_preview.clear()
            self.photo_name.setText('No images in this category')
            self.photo_metadata.clear()
            self.update_photo_button()
        self.update_selection()

    def refresh_categories(self, counts=None):
        self._category_counts = (counts if counts is not None else
                                 Counter(r.kind for r in self.result.records if not r.is_folder and not (self.result.settings.intake and r.is_ref)) if self.result else Counter())
        for index in range(1, self.category.count()):
            category = self.category.itemData(index)
            self.category.setItemText(index, f'{category} ({self._category_counts[category]:,})')

    def selected_photo(self):
        index = self.photo_grid.currentIndex()
        return self.photo_model.records[index.row()] if index.isValid() and index.row() < len(self.photo_model.records) else None

    def select_photo(self, index, previous=QModelIndex()):
        record = self.selected_photo()
        if not record:
            return
        self.set_preview(self.photo_preview, record)
        self.photo_name.setText(record.name)
        reason = record.error or ('Category set by you' if record.override else record.reason)
        metadata = f'{record.kind} · {human_size(record.size)}\n{record.width} × {record.height}\n\n{reason}'
        if record.is_ref:
            metadata += '\n\nProtected folder'
        if record.nlink > 1:
            metadata += f'\n\nShares data through {record.nlink} hard links. Removing this path alone does not free that data.'
        self.photo_metadata.setText(metadata)
        self.photo_metadata.setToolTip(record.path)
        self.photo_name.setToolTip(record.path)
        self.correct_category.setCurrentIndex(max(0, self.correct_category.findData(record.override)))
        self.update_photo_button()

    def update_photo_button(self):
        record = self.selected_photo()
        self.photo_mark_button.setEnabled(bool(record and not record.is_ref) and not self.busy())
        self.photo_mark_button.setText('Unmark this photo' if record and record.path in self.marked else 'Mark this photo')
        self.large_viewer_button.setEnabled(bool(record and record.suffix in IMAGE_EXTS))

    def toggle_photo_mark(self):
        self.toggle_record_mark(self.selected_photo())

    def toggle_record_mark(self, record):
        if not record or record.is_ref or self.busy():
            return
        if record.path in self.marked:
            self.marked.remove(record.path)
        else:
            self.marked.add(record.path)
        self.update_selection()

    def select_shown(self):
        if self.busy():
            return
        self.marked.update(r.path for r in self.photo_model.records if not r.is_ref)
        self.update_selection()

    def save_category(self):
        record = self.selected_photo()
        if not record or self.busy():
            return
        self.set_category(record, self.correct_category.currentData())

    def change_multiple_categories(self):
        if self.busy() or not self.photo_model.records:
            return
        dialog = CategoryBatchDialog(self, self.photo_model.records)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.category.currentData() is not None:
                self.set_categories(dialog.selection(), dialog.category.currentData(), batch=True)
        finally:
            dialog.deleteLater()

    def set_category(self, record, value):
        if record is not None:
            self.set_categories([record], value)

    def undo_category_change(self):
        if self.busy() or not self._category_undo:
            return
        snapshots = self._category_undo
        if any(self._records_by_path.get(record.path) is not record
               or any(getattr(record, field) != value for field, value in after.items())
               for record, _, after in snapshots):
            QMessageBox.warning(self, 'Cannot undo category changes', 'Some results changed. Reopen the category selection instead.')
            self._category_undo = []
            self.category_undo_button.setEnabled(False)
            return
        self.set_categories([record for record, _, _ in snapshots], '', batch=True,
                            restore={record: before for record, before, _ in snapshots})

    def set_categories(self, records, value, batch=False, restore=None):
        if self.busy() or value not in ('', *CATEGORIES):
            return False
        active = self._records_by_path
        records = list(dict.fromkeys(records))
        if any(active.get(r.path) is not r or r.is_folder for r in records):
            QMessageBox.warning(self, 'Scan changed', 'Reopen the category selection to use the current results.')
            return False
        changes = [r for r in records if restore is not None or value != r.override]
        if not changes:
            return False
        fields = ('override', 'category', 'reason', 'class_version', 'category_evidence')
        stamp = version_for(self.result.settings.careful)

        def write(control, progress):
            # All updates run in a single transaction, against complete copies
            # of the records. The gallery only changes after commit.
            replacements = {}
            try:
                with closing(Cache(self.directory)) as cache:
                    try:
                        cache.db.execute('BEGIN IMMEDIATE')
                        for i, record in enumerate(changes):
                            control.check()
                            if i % 128 == 0:
                                progress('Changing photo types', i, len(changes), record.name)
                            if not record.current():
                                raise ValueError('A file changed since scanning; rescan before changing categories')
                            proposed = replace(record, **restore[record]) if restore is not None else replace(record, override=value)
                            if restore is None and not value and not record.error and record.class_version != stamp:
                                proposed.category = 'Needs review'
                                proposed.reason = 'Automatic category enabled. Rescan to classify this photo.'
                                proposed.class_version = ''
                                proposed.category_evidence = {}
                            cache.update_metadata(proposed, fields)
                            replacements[record] = proposed
                        control.check()
                        cache.commit()
                    except Exception:
                        cache.db.rollback()
                        raise
            except Cancelled:
                return {'cancelled': True}
            except (OSError, ValueError, sqlite3.Error) as exc:
                return {'error': str(exc)}
            progress('Changing photo types', len(changes), len(changes), '')
            return {'replacements': replacements}

        def done(outcome):
            if outcome.get('cancelled'):
                self.progress_title.setText('Category change cancelled')
                return False
            if outcome.get('error'):
                self.log(f'Category change could not be saved: {outcome["error"]}')
                self.progress_title.setText('Category change not saved')
                if not self._close_after_stop:
                    QMessageBox.warning(self, 'Could not save photo types', 'Nothing changed. See Activity for the reason.')
                return False
            previous = []
            for record, proposed in outcome['replacements'].items():
                before = {name: getattr(record, name) for name in fields}
                after = {name: getattr(proposed, name) for name in fields}
                previous.append((record, before, after))
                for name, item in after.items():
                    setattr(record, name, item)
            self.action_counts["category" if restore is None else "undo_category"]+=len(previous)
            self._category_undo = previous if restore is None else []
            self.category_undo_button.setEnabled(bool(self._category_undo))
            if batch:
                # Clear removal marks only for the corrected photos, so a photo
                # moving to another category cannot be deleted inadvertently.
                self.marked.difference_update(r.path for r in records)
                action = 'Restored previous category' if restore is not None else 'Changed category'
                self.log(f'{action} for {len(changes):,} photos. Source images were left unchanged.')
                self.progress_title.setText(f'{action} for {len(changes):,} photos')
            self.refresh_categories()
            self.filter_groups()
            self.filter_photos()
            if restore is None and not value and any(r.class_version != stamp for r in changes):
                self.progress_title.setText('Automatic category enabled · rescan to classify this photo')
            self.resultsChanged.emit()
            return True

        if batch:
            self.launch(write, done)
            return True
        return done(write(Control(), lambda *_: None))

    def open_photo(self):
        record = self.selected_photo()
        if record:
            QDesktopServices.openUrl(QUrl.fromLocalFile(record.path))

    def zoom_compare(self):
        if self.group and self.compared and self.compare_button.isEnabled():
            self.zoom(self.compared, self.group)

    def browse_photo(self, direction):
        row = self.photo_grid.currentIndex().row()+direction
        if 0 <= row < len(self.photo_model.records):
            index = self.photo_model.index(row, 0)
            self.photo_grid.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            self.photo_grid.scrollTo(index)

    def open_large_viewer(self):
        record = self.selected_photo()
        if record and record.suffix in IMAGE_EXTS:
            self.zoom(record)

    def open_current_viewer(self):
        if self.pages.currentIndex() == 1:
            self.zoom_compare()
        elif self.pages.currentIndex() == 2:
            self.open_large_viewer()

    def zoom(self, record, group=None):
        from .review import PhotoBrowser
        if self.browser is not None:
            self.browser.close()
        self.browser = PhotoBrowser(self, record, group)
        self.browser.finished.connect(lambda: setattr(self, 'browser', None))
        self.browser.showMaximized()

    def delete_selected(self, context, record=None):
        if self.busy() or not self.result:
            return
        if record is not None:
            chosen = [record]
        else:
            chosen = [r for r in self.result.records if r.path in self.marked and not r.is_ref
                      and (context != 'duplicates' or r.path in self._duplicate_paths)]
        self.act('recycle', context, chosen)

    @staticmethod
    def invalidate_category_view(record):
        record.class_version = ''
        record.visual_scores.clear()
        record.category_evidence.clear()
        record.scores.clear()
        record.orientation_prediction.clear()
        if not record.override:
            record.reason = 'View changed; rescan to refresh the suggested category'

    def save_record_view(self, record, orientation):
        self.apply_reviewed_views([(record, orientation)])

    def apply_reviewed_views(self, changes):
        if self.busy():
            return
        errors, pending = [], []
        try:
            with closing(Cache(self.directory)) as cache:
                try:
                    for record, orientation in changes:
                        if effective(record) == orientation:
                            continue
                        if not record.current():
                            errors.append(record.path+': File changed; rescan before saving this view')
                            continue
                        updated = replace(record, view_orientation=orientation, view_rotation=0,
                                          visual_scores={}, category_evidence={}, scores={}, orientation_prediction={})
                        self.invalidate_category_view(updated)
                        cache.update_view(updated)
                        pending.append((record, updated))
                    cache.commit()
                except (ValueError, OSError, sqlite3.Error):
                    cache.db.rollback()
                    raise
        except (ValueError, OSError, sqlite3.Error) as exc:
            errors.insert(0, f'Could not save any views in this action: {exc}')
            pending.clear()
        for record, updated in pending:
            for field in ('view_orientation', 'view_rotation', 'class_version', 'visual_scores',
                          'category_evidence', 'scores', 'reason', 'orientation_prediction'):
                setattr(record, field, getattr(updated, field))
        if pending:
            self.refresh_previews()
            self.resultsChanged.emit()
        if errors:
            self.log_many(errors)
            QMessageBox.warning(self, 'Some views were not saved', errors[0]+'\n\nSee Activity for details.')
        self.progress_title.setText(f'{len(pending):,} reviewed views saved')

    def corrected_copies_ready(self, outcome):
        self.log_many([f"Corrected PNG copies: {len(outcome['successes']):,} saved in {outcome['folder']}", *outcome['failures']])
        self.progress_title.setText(('Stopped · ' if outcome['cancelled'] else '')+f"{len(outcome['successes']):,} corrected PNG copies saved")
        QMessageBox.information(self, 'Corrected PNG copies', f"{len(outcome['successes']):,} copies saved in:\n{outcome['folder']}"+('\nSome files were skipped. See Activity.' if outcome['failures'] else ''))

    def review_orientation(self):
        if self.busy() or not self.result:
            return
        records = [r for r in self.photo_model.records if r.suffix in IMAGE_EXTS]
        selected = [r for r in records if r.path in self.marked]
        if selected:
            menu = QMessageBox(QMessageBox.Icon.Question, 'Which images?',
                f'Check {len(selected):,} selected images or all {len(records):,} images in this filter?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No | QMessageBox.StandardButton.Cancel, self)
            menu.button(QMessageBox.StandardButton.Yes).setText('Selected images')
            menu.button(QMessageBox.StandardButton.No).setText('All shown images')
            menu.setDefaultButton(QMessageBox.StandardButton.Yes)
            answer = menu.exec()
            if answer == QMessageBox.StandardButton.Cancel:
                return
            if answer == QMessageBox.StandardButton.Yes:
                records = selected
        if not records:
            QMessageBox.information(self, 'No images to check', 'Scan images first, then choose a photo type or clear the filter.')
            return
        from .orientation import suggest
        settings = self.settings()
        self.launch(lambda c, p: suggest(records, self.result.groups, self.models, self.directory, c, p,
                                        settings.ai_device, image_workers(settings.workers)), self.orientation_ready)

    def orientation_ready(self, outcome):
        self.log_many(outcome['warnings'])
        if not outcome['proposals']:
            text = f"Checked {outcome['checked']:,} images. Found no confident orientation changes."
            text += (f"\n\nAlready aligned: {outcome['upright']:,} · Unclear: {outcome['uncertain']:,}"
                     f"\nSkipped: {outcome['skipped']:,} · Could not check: {outcome['failed']:,}")
            if outcome['cancelled']:
                text += ' The check was stopped.'
            QMessageBox.information(self, 'Orientation check', text)
            return
        # The worker has returned; wait for its finished signal before opening
        # controls that can save views or start an export.
        QTimer.singleShot(0, lambda: self.show_orientation_review(outcome))

    def show_orientation_review(self, outcome):
        if self.busy():
            QTimer.singleShot(30, lambda: self.show_orientation_review(outcome))
            return
        from .review import OrientationReview
        dialog = OrientationReview(self, outcome['proposals'], outcome)
        dialog.show()
        self.orientation_dialog = dialog

    def ignore_group(self):
        if not self.group or self.busy():
            return
        if any(r.path in self.marked for r in self.group.members) and not self.confirm_selection_replace():
            return
        cache = Cache(self.directory)
        cache.ignore_group([r.path for r in self.group.members])
        cache.close()
        for r in self.group.members:
            self.marked.discard(r.path)
        self.result.groups.remove(self.group)
        self.reindex_duplicates()
        self.refresh_summary()
        self.persist_result()
        self.filter_groups()
        self.update_selection()

    def persist_result(self, keepers=()):
        if not self.result:
            return False
        try:
            with closing(Cache(self.directory)) as cache, cache.db:
                for record in set(keepers):
                    cache.update_metadata(record, ('user_kept_at',))
                cache.save_result(self.result)
            return True
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.log(f'The change could not be saved: {exc}')
            return False

    def act(self, action, context, records=None):
        if self.busy() or not self.result:
            return
        choices = records if records is not None else (self._records_by_path[path] for path in sorted(self.marked) if path in self._records_by_path)
        records = [r for r in choices if not r.is_ref and self._records_by_path.get(r.path) is r]
        if context == 'duplicates':
            records = [r for r in records if r.path in self._duplicate_paths]
        if not records:
            QMessageBox.information(self, 'Select files first', 'Select the copies or images you want to review for removal.')
            return
        selected_paths = {r.path for r in records}
        exact_only = bool(self._exact_marks) and selected_paths.issubset(self._exact_marks)
        groups = self.result.groups if context == 'duplicates' or exact_only else None
        exact_count = operations.exact_selection_count(records, self.result.groups)
        if exact_only and exact_count != len(records):
            QMessageBox.warning(self, 'Exact selection changed', 'An identical file is no longer available to keep. Rescan and select the exact copies again.')
            return
        destination = None
        if action in {'quarantine', 'copy'}:
            path = QFileDialog.getExistingDirectory(self, 'Choose a copy destination' if action == 'copy' else 'Choose where to keep quarantined files')
            if not path:
                return
            destination = Path(path)
        size = human_size(sum(r.size for r in records))
        message = f'{len(records):,} selected files · {size}\n\n'
        if action == 'quarantine':
            message += f'Move these files into a separate folder under:\n{destination}\n\nYou can undo this from Activity. Quarantine on the same drive does not free disk space.'
        elif action == 'copy':
            message += f'Copy these files into a separate folder under:\n{destination}\n\nThe source files stay in place.'
        else:
            message += 'Send these files to the Recycle Bin? You can restore them there. This app has no permanent-delete action.'
        shown = self._shown_duplicate_paths if context == 'duplicates' else self._photo_rows
        hidden = sum(path not in shown for path in selected_paths)
        if exact_only or context == 'duplicates' or hidden or exact_count:
            message += (f'\n\nWith an identical file to keep: {exact_count:,}'
                        f'\nWithout a verified identical file: {len(records)-exact_count:,}'
                        f'\nOutside this filter: {hidden:,}')
        if exact_only:
            message += '\n\nPhotoSweep will recheck the identical kept file before acting.'
        if context == 'photos' and action != 'copy':
            kept = {r.path for r in records if r.user_kept_at}
            whole_groups = 0
            for group in self.result.groups:
                if group.keeper.path in selected_paths:
                    kept.add(group.keeper.path)
                    whole_groups += all(r.path in selected_paths for r in group.members)
            if kept:
                message += f'\n\nThis includes {len(kept):,} {"file" if len(kept) == 1 else "files"} chosen to keep.'
            if whole_groups:
                message += f'\n\nThis would remove every file in {whole_groups:,} duplicate {"group" if whole_groups == 1 else "groups"}.'
        if context == 'duplicates' and exact_count < len(records):
            message += '\n\nSome selected files are visual or metadata matches, not exact copies. Check the originals before continuing.'
        dialog = QMessageBox(QMessageBox.Icon.Question, 'Review selected files', message,
                             QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel, self)
        dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
        dialog.setDetailedText('\n'.join(r.path for r in records))
        dialog.button(QMessageBox.StandardButton.Ok).setText({'quarantine': 'Move selected files', 'copy': 'Copy selected files', 'recycle': 'Send to Recycle Bin'}[action])
        if dialog.exec() != QMessageBox.StandardButton.Ok:
            return
        sources = self.effective_sources()
        self.launch(lambda c, p: operations.apply(records, sources, self.directory, action, destination,
                    groups, c, p, exact_only=exact_only), self.action_done)

    def action_done(self, outcome):
        removed = set(outcome['successes'])
        self.action_counts[outcome['action']]+=len(removed)
        messages = [f"{outcome['action'].capitalize()}: {len(removed)} succeeded; {len(outcome['failures'])} failed.",
                    *outcome['failures'], *outcome.get('warnings', [])]
        cancelled = outcome.get('cancelled', False)
        if outcome.get('destination'):
            messages.append('Destination: '+outcome['destination'])
        self.log_many(messages)
        if outcome['action'] == 'restore':
            self.progress_title.setText(('Stopped · ' if cancelled else '')+f'{len(removed):,} files restored. Rescan to refresh the collection.')
            self.report_action_issues(outcome)
            return
        if outcome['action'] == 'copy':
            if self.result:
                for group in self.result.groups:
                    group.invalidate()
                self.filter_groups()
            self.progress_title.setText(('Stopped · ' if cancelled else '')+f'{len(removed):,} files copied. The source files stay in place.')
            self.report_action_issues(outcome)
            return
        if self.result:
            self.result.records = [r for r in self.result.records if r.path not in removed]
            kept_groups = []
            unmatched = []
            for g in self.result.groups:
                keeper = g.keeper
                member_count = len(g.members)
                g.members[:] = [r for r in g.members if r.path not in removed]
                if len(g.members) > 1:
                    if g.keeper is not keeper:
                        g.keeper_reason = ''
                        g.keeper_review = not (g.exact or g.keeper.is_ref or g.keeper.user_kept_at)
                        unmatched.extend(refresh_group_scores(g, self.result.settings))
                    elif g.crop_review and len(g.members) != member_count:
                        unmatched.extend(refresh_group_scores(g, self.result.settings))
                    else:
                        g.scores = {r.id: g.scores[r.id] for r in g.members if r.id in g.scores}
                        g.invalidate()
                    if len(g.members) > 1:
                        kept_groups.append(g)
            self.result.groups = kept_groups
            self.marked.difference_update(removed)
            self.marked.difference_update(r.path for r in unmatched)
            if unmatched:
                self.log(f'{len(unmatched):,} files no longer meet the similarity threshold against their remaining original. They remain in Photo types and were unmarked.')
            self.persist_result()
            self.accept_result(self.result, restored=True, keep_marks=True)
        self.progress_title.setText(('Stopped · ' if cancelled else '')+f"{len(removed):,} files {'quarantined' if outcome['action']=='quarantine' else 'sent to Recycle Bin'}")
        self.report_action_issues(outcome)

    def report_action_issues(self, outcome):
        issues = outcome.get('failures', [])+outcome.get('warnings', [])
        if issues and not self._close_after_stop:
            message = issues[0]+'\n\nSee Activity for the full details.'
            QMessageBox.warning(self, 'Some items need attention', message)

    def undo(self):
        if self.busy():
            return
        self.launch(lambda c, p: operations.restore_last(self.directory, c, p), self.action_done)

    def reset_ignored(self):
        if self.busy():
            return
        cache = Cache(self.directory)
        cache.db.execute('DELETE FROM ignored')
        cache.db.execute('DELETE FROM ignored_groups')
        cache.close()
        self.log('Ignored groups reset. Rescan to compare them again.')

    def export(self):
        if not self.result:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Export scan results', 'PhotoSweep_results.csv', 'CSV (*.csv)')
        if path:
            try:
                operations.export_csv(self.result, Path(path))
                self.log('Exported scan results to '+path)
            except OSError as exc:
                QMessageBox.warning(self, 'Export failed', str(exc))

    def log(self, text):
        self.log_many([text])

    def log_many(self, messages):
        if not messages:
            return
        now = datetime.now()
        stamp = now.strftime('%H:%M:%S')
        # Keep the complete record on disk and a bounded tail on screen.
        # Bulk read errors use one append, rather than opening the log once
        # per file and creating an unlimited Qt text document.
        self.activity.appendPlainText('\n'.join(f'[{stamp}] {message}' for message in messages[-5000:]))
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with (self.directory/'activity.log').open('a', encoding='utf8') as stream:
                stream.write(''.join(f'[{now.isoformat(timespec="seconds")}] {message}\n' for message in messages))
        except OSError as exc:
            self.activity.appendPlainText(f'[{stamp}] Activity could not be saved: {exc}')

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and not self.busy():
            event.acceptProposedAction()

    def dropEvent(self, event):
        if self.busy():
            return
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if path and Path(path).is_dir():
                self.add_folder(path=path)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.update_review_density()

    def closeEvent(self, event):
        self.cancel_shutdown()
        if self.busy():
            self._close_after_stop = True
            self.stop()
            self.progress_title.setText('Stopping… The app will close when the current work finishes.')
            event.ignore()
        else:
            self.save_preferences()
            event.accept()


def set_shell_identity():
    """Keep PhotoSweep's taskbar identity separate from the Python host."""
    if os.name != 'nt':
        return
    try:
        import ctypes
        setter = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        setter('Taim7.PhotoSweep.Desktop')
    except (OSError, AttributeError):
        # A shell that cannot set an ID must not prevent PhotoSweep opening.
        pass


def set_brand_icon(application):
    icon = QIcon(str(Path(__file__).resolve().parent.parent / 'app.ico'))
    if not icon.isNull():
        application.setWindowIcon(icon)
    return icon


def main():
    set_shell_identity()
    application = QApplication(sys.argv)
    icon = set_brand_icon(application)
    application.setApplicationName(APP_NAME)
    application.setOrganizationName(APP_NAME)
    lock = QLockFile(str(data_dir()/'app.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None, APP_NAME, 'PhotoSweep is already open. Check your taskbar for its window.')
        return 0
    window = MainWindow(restore_async=True)
    if not icon.isNull():
        window.setWindowIcon(icon)
    screen = application.primaryScreen()
    if screen:
        available = screen.availableGeometry()
        window.resize(max(window.minimumWidth(), min(window.width(), available.width()-32)),
                      max(window.minimumHeight(), min(window.height(), available.height()-40)))
    window.show()
    try:
        return application.exec()
    finally:
        lock.unlock()
