"""Large-image browsing and a separate before/after orientation review."""
from pathlib import Path

from PySide6.QtCore import Qt, QItemSelectionModel
from PySide6.QtGui import QColor, QShortcut, QKeySequence
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QSplitter, QWidget,
    QComboBox, QMessageBox, QListWidget, QListWidgetItem, QFileDialog, QLabel, QInputDialog, QMenu)

from .domain import CATEGORIES, IMAGE_EXTS, human_size
from .orientation import effective, compose, ROTATIONS, NAMES, export_copies


VIEWER_STYLE = """
QDialog#photoBrowser, QDialog#photoBrowser QWidget { background: #192434; color: #edf3fb; }
QDialog#photoBrowser QGraphicsView { border: 1px solid #37475b; border-radius: 4px; }
QDialog#photoBrowser QPushButton {
    background: #253549; border: 1px solid #435569; color: #edf3fb; border-radius: 6px; padding: 7px 10px;
}
QDialog#photoBrowser QPushButton:hover, QDialog#photoBrowser QPushButton:focus { border-color: #8dbbea; }
QDialog#photoBrowser QPushButton:checked { background: #136759; border-color: #59bbab; }
QDialog#photoBrowser QPushButton:disabled { color: #95a5b8; border-color: #35455a; }
QDialog#photoBrowser QLabel#viewerTitle { font-size: 16px; font-weight: 700; }
QDialog#photoBrowser QLabel#viewerDetail { color: #bbc9dc; }
QDialog#photoBrowser QMenu { background: #253549; border: 1px solid #435569; color: #edf3fb; }
QDialog#photoBrowser QMenu::item:selected { background: #374d66; }
QDialog#photoBrowser QMenu::item:disabled { color: #95a5b8; }
"""


class PhotoBrowser(QDialog):
    def __init__(self, main, opened, group=None):
        from .ui import ZoomView, FilenameLabel, button, label
        super().__init__(main)
        self.main, self.group, self.current = main, group, opened
        self.context = 'duplicates' if group else 'photos'
        self._group_position = 0
        self._group_source = None
        self._group_cache = []
        self._linking = False
        self._same_frame = False
        self._expected_orientation = None
        self.records = list(group.members if group else main.photo_model.records)
        self.records = [r for r in self.records if r.suffix in IMAGE_EXTS]
        self.position = self.records.index(opened)
        self.setObjectName('photoBrowser')
        self.setStyleSheet(VIEWER_STYLE)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setWindowTitle('PhotoSweep · Large viewer')
        self.resize(1280, 820)
        self.setMinimumSize(720, 420)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 10)
        box.setSpacing(10)
        header = QHBoxLayout()
        header.setSpacing(8)
        self.previous_button = button('‹ Previous', lambda: self.move(-1))
        self.next_button = button('Next ›', lambda: self.move(1))
        header.addWidget(self.previous_button)
        self.counter = label('', 'viewerDetail')
        self.counter.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.counter.setMinimumWidth(65)
        header.addWidget(self.counter)
        header.addWidget(self.next_button)
        self.title = FilenameLabel('')
        self.title.setObjectName('viewerTitle')
        header.addWidget(self.title, 1)
        self.mark_button = button('Mark photo', self.toggle_mark)
        self.mark_button.setCheckable(True)
        self.mark_button.setToolTip('Mark or unmark this photo · M')
        header.addWidget(self.mark_button)
        self.screen_button = button('Full screen', self.fullscreen)
        self.screen_button.setToolTip('Full screen on or off · F11')
        header.addWidget(self.screen_button)
        header.addWidget(button('Close', self.accept))
        box.addLayout(header)
        if self.group:
            groups = QHBoxLayout()
            self.previous_group = button('‹ Previous group', lambda: self.move_group(-1))
            self.next_group = button('Next group ›', lambda: self.move_group(1))
            self.group_counter = label('', 'viewerDetail')
            groups.addWidget(self.previous_group)
            groups.addWidget(self.group_counter, 1)
            groups.addWidget(self.next_group)
            box.addLayout(groups)
            self._group_position = self.review_groups().index(self.group) if self.group in self.review_groups() else 0

        stage = QSplitter()
        stage.setChildrenCollapsible(False)
        stage.setHandleWidth(10)
        box.addWidget(stage, 1)
        self.reference = None
        if self.group:
            self.reference_panel = QWidget()
            panel = QVBoxLayout(self.reference_panel)
            panel.setContentsMargins(0, 0, 0, 0)
            self.reference_name = FilenameLabel('')
            self.reference_name.setObjectName('viewerDetail')
            panel.addWidget(self.reference_name)
            self.reference = ZoomView()
            panel.addWidget(self.reference, 1)
            stage.addWidget(self.reference_panel)
        current_panel = QWidget()
        panel = QVBoxLayout(current_panel)
        panel.setContentsMargins(0, 0, 0, 0)
        self.details = FilenameLabel('')
        self.details.setObjectName('viewerDetail')
        panel.addWidget(self.details)
        self.view = ZoomView()
        panel.addWidget(self.view, 1)
        stage.addWidget(current_panel)
        for view in self.views():
            view.setBackgroundBrush(QColor('#101923'))
        if self.group:
            stage.setSizes([600, 600])

        footer = QHBoxLayout()
        footer.setSpacing(7)
        footer.addWidget(button('−', lambda: self.zoom(-1)))
        footer.addWidget(button('+', lambda: self.zoom(1)))
        footer.addWidget(button('Fit', lambda: self.zoom(0)))
        self.actual_button = button('100%', self.actual)
        footer.addWidget(self.actual_button)
        self.zoom_label = label('', 'viewerDetail')
        footer.addWidget(self.zoom_label, 1)
        if self.group:
            compare_tools = QHBoxLayout()
            compare_tools.addStretch(1)
            self.compare_button = button('Side by side', self.toggle_compare)
            self.compare_button.setCheckable(True)
            self.compare_button.setChecked(True)
            compare_tools.addWidget(self.compare_button)
            self.link_button = button('Link views', self.toggle_link)
            self.link_button.setCheckable(True)
            self.link_button.setChecked(True)
            self.link_button.setToolTip('Zoom and pan matching full-size images together')
            compare_tools.addWidget(self.link_button)
            self.mirror_match = button('Mirror match', lambda _: self.show_record())
            self.mirror_match.setCheckable(True)
            self.mirror_match.setToolTip('Temporarily mirror this preview to match the kept file. This is not a saved edit.')
            compare_tools.addWidget(self.mirror_match)
            self.keep_button = button('Keep this file', self.keep)
            compare_tools.addWidget(self.keep_button)
        else:
            self.marked_only = button('Marked only', self.toggle_marked_only)
            self.marked_only.setCheckable(True)
            footer.addWidget(self.marked_only)
        tools = button('Tools')
        menu = QMenu(tools)
        for text, callback in (
            ('Rotate left', lambda: self.manual_transform(-1)), ('Rotate right', lambda: self.manual_transform(1)),
            ('Mirror', lambda: self.manual_transform(None)), ('Save app view', self.save_orientation),
            ('Reset saved view', self.reset_orientation), ('Change photo type…', self.save_category),
        ):
            menu.addAction(text, callback)
        menu.addSeparator()
        self.recycle_action = menu.addAction('Recycle this file…', self.recycle)
        tools.setMenu(menu)
        footer.addWidget(tools)
        self.stop_button = button('Stop task', main.stop)
        self.stop_button.hide()
        footer.addWidget(self.stop_button)
        box.addLayout(footer)
        if self.group:
            box.addLayout(compare_tools)

        for sequence, callback in (
            ('Left', lambda: self.move(-1)), ('Right', lambda: self.move(1)),
            ('Home', lambda: self.go(0)), ('End', lambda: self.go(len(self.records)-1)),
            ('F11', self.fullscreen), ('M', self.toggle_mark), ('Space', self.toggle_mark),
            ('Delete', self.recycle),
        ):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setAutoRepeat(sequence in ('Left', 'Right'))
            shortcut.activated.connect(callback)
        self.view.changed.connect(self.zoom_status)
        if self.reference:
            self.view.interacted.connect(lambda: self.sync_view(self.view))
            self.reference.interacted.connect(lambda: self.sync_view(self.reference))
            self.reference.changed.connect(self.update_link)
            self.view.changed.connect(self.update_link)
            for sequence, delta in (('Ctrl+Left', -1), ('Ctrl+Right', 1)):
                shortcut = QShortcut(QKeySequence(sequence), self)
                shortcut.setAutoRepeat(False)
                shortcut.activated.connect(lambda d=delta: self.move_group(d))
        main.resultsChanged.connect(self.refresh)
        self.finished.connect(self.cleanup)
        self.show_record()
        self.view.setFocus()

    def views(self):
        return [self.view] if self.reference is None else [self.reference, self.view]

    def refresh(self):
        if not self.main.result:
            self.close()
            return
        self._group_source = None
        if self.context == 'duplicates' and self.group not in self.review_groups():
            available = self.review_groups()
            if available:
                self.open_group(available[min(self._group_position, len(available)-1)])
            else:
                self.close()
            return
        active = self.main._records_by_path
        records = self.group.members if self.group else self.main.photo_model.records
        self.records = [active[r.path] for r in records if r.path in active and r.suffix in IMAGE_EXTS
                        and (self.group or not self.marked_only.isChecked() or r.path in self.main.marked)]
        if not self.records and not self.group and self.marked_only.isChecked():
            self.marked_only.setChecked(False)
            self.refresh()
            return
        if not self.records:
            self.close()
            return
        self.position = next((i for i, r in enumerate(self.records) if r.path == self.current.path),
                             min(self.position, len(self.records)-1))
        self.show_record()

    def show_record(self):
        from .ui import PIXMAPS
        self.current = self.records[self.position]
        self._same_frame = False
        self._expected_orientation = None
        orientation, turns = self.current.view_orientation, self.current.view_rotation
        if self.group:
            alignment = self.main.copy_alignment(self.current, self.group)
            mirrored = alignment is not None and alignment not in ROTATIONS
            self.mirror_match.setEnabled(mirrored)
            if not mirrored:
                self.mirror_match.setChecked(False)
            if alignment in ROTATIONS or mirrored and self.mirror_match.isChecked():
                orientation, turns = alignment, 0
        self.view.set_path(self.current.path, orientation, turns, PIXMAPS.get(self.current.thumb, priority=True))
        if self.reference and self.compare_button.isChecked():
            keeper = self.group.keeper
            self.reference_name.setText(('Choose original · ' if self.group.keeper_review else 'Kept file · ')+keeper.name)
            self.reference_name.setToolTip(keeper.path)
            self.reference.set_path(keeper.path, keeper.view_orientation, keeper.view_rotation, PIXMAPS.get(keeper.thumb))
            from .matching import picture_score
            if self.current is keeper or self.group.exact:
                self._expected_orientation = effective(keeper)
            elif self.group.method == 'Similar photos':
                score, alignment, crop = picture_score(self.current, keeper, self.main.result.settings)
                if not crop and score is not None:
                    self._expected_orientation = compose(effective(keeper), alignment)
        self.title.setText(self.current.name)
        self.title.setToolTip(self.current.path)
        prefix = ('Choose original · ' if self.group.keeper_review else 'Kept file · ') if self.group and self.current is self.group.keeper else ''
        self.details.setText(prefix+f'{self.current.kind} · {self.current.width} × {self.current.height} · {human_size(self.current.size)}')
        self.details.setToolTip(self.current.path)
        self.counter.setText(f'{self.position+1:,} / {len(self.records):,}')
        self.previous_button.setEnabled(self.position > 0)
        self.next_button.setEnabled(self.position+1 < len(self.records))
        self.controls()
        self.zoom_status()
        if self.group:
            self.update_group_controls()
            self.update_link()

    def review_groups(self):
        source = self.main.group_model.groups
        if source is not self._group_source:
            self._group_source = source
            self._group_cache = [g for g in source if g.keeper.suffix in IMAGE_EXTS
                                 and sum(r.suffix in IMAGE_EXTS for r in g.members) >= 2]
        return self._group_cache

    def update_group_controls(self):
        groups = self.review_groups()
        if self.group in groups:
            self._group_position = groups.index(self.group)
            self.group_counter.setText(f'Group {self._group_position+1:,} / {len(groups):,}')
            self.previous_group.setEnabled(self._group_position > 0 and not self.main.busy())
            self.next_group.setEnabled(self._group_position+1 < len(groups) and not self.main.busy())
        else:
            self.previous_group.setEnabled(False)
            self.next_group.setEnabled(False)

    def move_group(self, delta):
        if self.main.busy():
            return
        groups = self.review_groups()
        if self.group in groups:
            position = groups.index(self.group)+delta
            if 0 <= position < len(groups):
                self.open_group(groups[position])

    def open_group(self, group):
        self.group = group
        self.records = [r for r in group.members if r.suffix in IMAGE_EXTS]
        self.position = next((i for i, r in enumerate(self.records) if r is not group.keeper), 0)
        row = self.main.group_model.groups.index(group)
        index = self.main.group_model.index(row, 0)
        self.main.group_list.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
        self.main.group_list.scrollTo(index)
        if self.main.group is not group:
            self.main.select_group(index)
        self.show_record()

    def update_link(self):
        if not self.reference:
            return
        displayed = compose(ROTATIONS[self.view.turns % 4], self.view.orientation)
        self._same_frame = self._expected_orientation is not None and displayed == self._expected_orientation
        ready = (self.compare_button.isChecked() and self._same_frame
                 and self.view.linked_state() is not None and self.reference.linked_state() is not None)
        self.link_button.setEnabled(ready)
        self.link_button.setToolTip('Zoom and pan matching full-size images together' if ready else
                                    'Linking requires both full-size images and matching, uncropped framing')

    def toggle_link(self, checked):
        if checked:
            self.sync_view(self.view)

    def sync_view(self, source):
        if self._linking or not self.link_button.isEnabled() or not self.link_button.isChecked():
            return
        other = self.reference if source is self.view else self.view
        self._linking = True
        try:
            other.set_linked_state(source.linked_state())
        finally:
            self._linking = False

    def controls(self):
        busy = self.main.busy()
        eligible = self.main.selectable(self.current, self.context)
        marked = self.current.path in self.main.marked
        self.mark_button.setChecked(marked)
        self.mark_button.setText('Marked ✓' if marked else 'Mark photo')
        self.mark_button.setEnabled(eligible and not busy)
        self.recycle_action.setEnabled(eligible and not busy)
        if not self.group:
            hidden = sum(path not in self.main._photo_rows for path in self.main.marked)
            self.marked_only.setToolTip(f'{hidden:,} marks outside the gallery filter' if hidden else 'Show marked photos in the current gallery filter')
        if self.group:
            choice = self.current is not self.group.keeper or self.group.keeper_review
            self.keep_button.setEnabled(choice and not self.group.keeper.is_ref and not busy)
        self.stop_button.setVisible(busy)

    def zoom_status(self):
        ready = self.view.item is not None and not self.view.item_is_preview
        self.actual_button.setEnabled(ready)
        if ready:
            level = round(self.view.transform().m11()*100)
            self.zoom_label.setText(f'{level}% · Scroll to zoom · Drag to pan')
        else:
            self.zoom_label.setText('Loading original…' if self.view.request or self.view.item_is_preview else '')

    def manual_transform(self, rotation):
        self.view.mirror() if rotation is None else self.view.rotate(rotation)
        self.update_link()

    def zoom(self, steps):
        if self.reference and self.link_button.isEnabled() and self.link_button.isChecked():
            if steps:
                self.view.zoom_steps(steps)
                self.sync_view(self.view)
            else:
                self.view.fit()
                self.reference.fit()
            return
        for view in self.views():
            if view.isVisible():
                view.zoom_steps(steps) if steps else view.fit()

    def actual(self):
        for view in self.views():
            if view.isVisible():
                view.actual()

    def move(self, delta):
        self.go(self.position+delta)

    def go(self, position):
        if 0 <= position < len(self.records) and position != self.position:
            self.position = position
            self.show_record()

    def toggle_compare(self, checked):
        self.reference_panel.setVisible(checked)
        self.show_record()

    def toggle_marked_only(self, checked):
        self.refresh()

    def toggle_mark(self):
        if not self.mark_button.isEnabled():
            return
        self.main.toggle_record_mark(self.current)
        if not self.group and self.marked_only.isChecked():
            self.refresh()
        else:
            self.controls()

    def recycle(self):
        if self.recycle_action.isEnabled():
            self.main.delete_selected(self.context, self.current)

    def keep(self):
        if self.keep_button.isEnabled():
            self.main.group, self.main.compared = self.group, self.current
            self.main.change_keeper()

    def save_orientation(self):
        if not self.main.busy():
            if self.group and self.mirror_match.isChecked():
                QMessageBox.information(self, 'Temporary mirror preview', 'Turn off Mirror match before saving a view. Use Tools > Mirror to choose and save a manual flip.')
                return
            orientation = compose(ROTATIONS[self.view.turns % 4], self.view.orientation)
            self.main.save_record_view(self.current, orientation)

    def reset_orientation(self):
        if not self.main.busy():
            self.main.save_record_view(self.current, 0)
            self.show_record()

    def save_category(self):
        if self.main.busy():
            return
        automatic = 'Use automatic category'
        categories = [automatic, *CATEGORIES]
        selected = self.current.override or automatic
        value, accepted = QInputDialog.getItem(self, 'Photo type', 'Choose a category', categories,
                                                categories.index(selected) if selected in categories else 0, False)
        if accepted:
            self.main.set_category(self.current, '' if value == automatic else value)

    def fullscreen(self):
        if self.isFullScreen():
            self.showMaximized()
            self.screen_button.setText('Full screen')
        else:
            self.showFullScreen()
            self.screen_button.setText('Exit full screen')

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape and self.isFullScreen():
            self.fullscreen()
            event.accept()
        else:
            super().keyPressEvent(event)

    def cleanup(self):
        try:
            self.main.resultsChanged.disconnect(self.refresh)
        except (RuntimeError, TypeError):
            pass
        if self.group and self.main.group is self.group:
            row = next((i for i, r in enumerate(self.group.members) if r.path == self.current.path), -1)
            view, model = self.main.file_table, self.main.file_model
        elif not self.group:
            row = self.main._photo_rows.get(self.current.path, -1)
            view, model = self.main.photo_grid, self.main.photo_model
        else:
            row = -1
        if row >= 0:
            index = model.index(row, 0)
            view.selectionModel().setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            view.scrollTo(index)
        for view in self.views():
            view.cancel_load()
            view.scene().clear()
            view.item = None
            view.source = type(view.source)()


class OrientationReview(QDialog):
    def __init__(self, main, proposals, outcome):
        from .ui import ZoomView, FilenameLabel, button, label
        super().__init__(main)
        self.main, self.proposals = main, proposals
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.setWindowTitle('PhotoSweep · Review orientation')
        self.resize(1280, 820)
        self.setMinimumSize(880, 540)
        box = QVBoxLayout(self)
        box.addWidget(label('Review each change before applying it', 'sectionTitle'))
        box.addWidget(label(('Partial check · ' if outcome['cancelled'] else '')
                            + f"{len(proposals):,} proposed · {outcome['upright']:,} already aligned · {outcome['uncertain']:,} unclear · "
                            + f"{outcome['skipped']:,} skipped · {outcome['failed']:,} could not check. Original files stay in place.",
                            'muted', True))
        split = QSplitter()
        self.list = QListWidget()
        self.list.setMinimumWidth(190)
        self.list.setMaximumWidth(330)
        for proposal in proposals:
            item = QListWidgetItem(proposal.record.name)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Unchecked)
            item.setToolTip(proposal.record.path+'\n'+proposal.reason)
            self.list.addItem(item)
        self.list.currentRowChanged.connect(self.select)
        split.addWidget(self.list)
        previews = QWidget()
        previews_box = QVBoxLayout(previews)
        self.filename = FilenameLabel('')
        previews_box.addWidget(self.filename)
        pair = QHBoxLayout()
        self.before = ZoomView(proposals[0].record.path)
        self.after = ZoomView(proposals[0].record.path)
        for title, view in [('Current view', self.before), ('Proposed view', self.after)]:
            column = QVBoxLayout()
            column.addWidget(label(title,'eyebrow'))
            column.addWidget(view, 1)
            pair.addLayout(column, 1)
        previews_box.addLayout(pair, 1)
        self.reason = label('', 'muted', True)
        previews_box.addWidget(self.reason)
        self.transform = QComboBox()
        self.transform.addItems(NAMES)
        self.transform.currentIndexChanged.connect(self.adjust)
        previews_box.addWidget(self.transform)
        split.addWidget(previews)
        split.setStretchFactor(1, 1)
        box.addWidget(split, 1)
        box.addWidget(label('Apply selected views saves orientation inside PhotoSweep. Save corrected PNG copies creates new files for other apps; PNG files can be larger.', 'muted', True))
        controls = QHBoxLayout()
        controls.addWidget(button('Select all', lambda: self.check_all(Qt.CheckState.Checked)))
        controls.addWidget(button('Select none', lambda: self.check_all(Qt.CheckState.Unchecked)))
        controls.addStretch()
        controls.addWidget(button('Apply selected views', self.apply_views, True))
        controls.addWidget(button('Save corrected PNG copies…', self.save_copies))
        controls.addWidget(button('Close', self.reject))
        box.addLayout(controls)
        self.finished.connect(lambda: [v.cancel_load() for v in [self.before,self.after]])
        self.list.setCurrentRow(0)

    def select(self, row):
        if row < 0:
            return
        proposal = self.proposals[row]
        self.filename.setText(proposal.record.name)
        self.before.set_path(proposal.record.path, effective(proposal.record), 0)
        self.after.set_path(proposal.record.path, proposal.orientation, 0)
        self.reason.setText(proposal.reason)
        self.transform.blockSignals(True)
        self.transform.setCurrentIndex(proposal.orientation)
        self.transform.blockSignals(False)

    def adjust(self, orientation):
        row = self.list.currentRow()
        if row >= 0:
            self.proposals[row].orientation = orientation
            self.after.set_path(self.proposals[row].record.path, orientation, 0)

    def check_all(self, state):
        for row in range(self.list.count()):
            self.list.item(row).setCheckState(state)

    def chosen(self):
        return [p for i,p in enumerate(self.proposals) if self.list.item(i).checkState() == Qt.CheckState.Checked
                and p.orientation != effective(p.record)]

    def confirm(self, title, text):
        return QMessageBox.question(self, title, text, QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
                                   QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Ok

    def apply_views(self):
        proposals = self.chosen()
        if not proposals or self.main.busy():
            return
        if not self.confirm('Apply reviewed views?', f'Save {len(proposals):,} reviewed changes in PhotoSweep? Original files stay unchanged.'):
            return
        self.main.apply_reviewed_views([(p.record,p.orientation) for p in proposals])
        self.accept()

    def save_copies(self):
        proposals = self.chosen()
        if not proposals or self.main.busy():
            return
        folder = QFileDialog.getExistingDirectory(self, 'Choose a folder for corrected PNG copies')
        if not folder:
            return
        if not self.confirm('Save corrected copies?', f'Create {len(proposals):,} corrected PNG copies in a new folder? Original files stay unchanged. PNG files can be larger.'):
            return
        self.main.launch(lambda c,p: export_copies(proposals, folder, c, p), self.main.corrected_copies_ready)
        self.accept()
