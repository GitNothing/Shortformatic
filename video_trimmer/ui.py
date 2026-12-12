"""Compact Qt desktop interface and shared playback controller."""

from __future__ import annotations

import math
from dataclasses import asdict, replace
from pathlib import Path
import sys
import uuid
import shiboken6

from PySide6.QtCore import QMimeData, QPoint, QSettings, QSignalBlocker, QSizeF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QCloseEvent, QColor, QDrag, QDragEnterEvent, QDropEvent, QIcon, QKeySequence, QPainter, QValidator
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (
    QApplication, QBoxLayout, QCheckBox, QComboBox,
    QDoubleSpinBox, QFileDialog, QFrame, QGraphicsScene, QGraphicsView,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QSlider, QSpinBox, QStackedWidget,
    QVBoxLayout, QWidget,
)

from .exporter import ExportWorker, needs_hdr_confirmation, plan_export
from .media import KeyframeWorker, ProbeWorker, ThumbnailWorker, find_tools
from .models import ExportPreset, TrimRange, VideoInfo
from .projects import PROJECT_SUFFIX, PROJECT_SUFFIXES, ProjectWorker
from .timeline import TrimTimeline


def timestamp(seconds: float) -> str:
    millis = max(0, round(seconds * 1000))
    hours, millis = divmod(millis, 3_600_000)
    minutes, millis = divmod(millis, 60_000)
    secs, millis = divmod(millis, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02}.{millis:03}"


def parse_timestamp(text: str) -> float:
    parts = text.strip().split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError("Use seconds or HH:MM:SS.mmm")
    values = [float(part) for part in parts]
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("Time must be positive and finite")
    if len(values) > 1 and (values[-1] >= 60 or (len(values) == 3 and values[-2] >= 60)):
        raise ValueError("Minutes and seconds must be below 60")
    return sum(v * 60 ** i for i, v in enumerate(reversed(values)))


def file_size(value: int | float | None) -> str:
    if value is None:
        return "Size varies with content"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return ""


class TimeEdit(QDoubleSpinBox):
    def __init__(self, maximum: float, step: float, parent=None):
        super().__init__(parent)
        self.setDecimals(3)
        self.setRange(0, maximum)
        self.setSingleStep(step)
        self.setKeyboardTracking(False)
        self.setMinimumWidth(132)
        self.setToolTip("Enter HH:MM:SS.mmm or seconds. Arrow buttons step one video frame.")

    def textFromValue(self, value):
        return timestamp(value)

    def valueFromText(self, text):
        try:
            return parse_timestamp(text)
        except ValueError:
            return self.value()

    def validate(self, text, pos):
        try:
            value = parse_timestamp(text)
            state = QValidator.State.Acceptable if self.minimum() <= value <= self.maximum() else QValidator.State.Intermediate
        except ValueError:
            state = QValidator.State.Intermediate if all(c in "0123456789:. " for c in text) else QValidator.State.Invalid
        return state, text, pos


class VideoView(QGraphicsView):
    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setBackgroundBrush(QColor("#070b0e"))
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.item = QGraphicsVideoItem()
        self.item.setSize(QSizeF(640, 360))
        self.scene().addItem(self.item)
        self.item.nativeSizeChanged.connect(self._native_size)
        self.setMinimumSize(320, 190)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

    def _native_size(self, size):
        if size.width() > 0 and size.height() > 0:
            self.item.setSize(size)
            self._fit()

    def _fit(self):
        self.scene().setSceneRect(self.item.boundingRect())
        self.fitInView(self.item, Qt.AspectRatioMode.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit()


TRIM_MIME = "application/x-shortformatic-trim"


class TrimDragHandle(QLabel):
    def __init__(self, card):
        super().__init__(card)
        self.card = card
        self.press_position = None
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip("Drag to reorder this trim")
        self.setAccessibleName("Drag to reorder trim")
        self.setFixedSize(24, 28)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#a3e6c0" if self.isEnabled() else "#647782"))
        for x in (7, 14):
            for y in (6, 13, 20):
                painter.drawEllipse(x, y, 3, 3)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.press_position = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self.press_position is not None and event.buttons() & Qt.MouseButton.LeftButton
                and (event.position().toPoint() - self.press_position).manhattanLength() >= QApplication.startDragDistance()):
            drag = QDrag(self)
            mime = QMimeData()
            mime.setData(TRIM_MIME, self.card.trim.id.encode("utf-8"))
            drag.setMimeData(mime)
            drag.setPixmap(self.card.grab().scaledToWidth(min(500, self.card.width())))
            self.press_position = None
            drag.exec(Qt.DropAction.MoveAction)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self.press_position = None
        super().mouseReleaseEvent(event)


class TrimScrollArea(QScrollArea):
    reordered = Signal(str, int)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.marker = QFrame(self.viewport())
        self.marker.setStyleSheet("background: #a3e6c0;")
        self.marker.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.marker.hide()
        self.scroll_timer = QTimer(self)
        self.scroll_timer.setInterval(30)
        self.scroll_timer.timeout.connect(self._auto_scroll)
        self.drag_position = QPoint()

    def _accepts(self, event):
        source = event.source()
        return (isinstance(source, TrimDragHandle) and source.card.isEnabled()
                and source.card.parentWidget() is self.widget() and event.mimeData().hasFormat(TRIM_MIME))

    def _insertion(self, position):
        cards = [self.widget().layout().itemAt(i).widget() for i in range(self.widget().layout().count())]
        cards = [card for card in cards if isinstance(card, TrimCard)]
        y = self.widget().mapFrom(self.viewport(), position).y()
        for index, card in enumerate(cards):
            if y < card.geometry().center().y():
                return index, card.y()
        return len(cards), cards[-1].geometry().bottom() if cards else 0

    def _show_marker(self):
        _, y = self._insertion(self.drag_position)
        y = self.widget().mapTo(self.viewport(), QPoint(0, y)).y()
        self.marker.setGeometry(0, y - 2, self.viewport().width(), 3)
        self.marker.show()
        self.marker.raise_()

    def _auto_scroll(self):
        y = self.drag_position.y()
        step = -15 if y < 40 else 15 if y > self.viewport().height() - 40 else 0
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + step)
        self._show_marker()

    def dragEnterEvent(self, event):
        if self._accepts(event):
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        if self._accepts(event):
            self.drag_position = event.position().toPoint()
            self._show_marker()
            self.scroll_timer.start()
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.scroll_timer.stop()
        self.marker.hide()
        event.accept()

    def dropEvent(self, event):
        self.scroll_timer.stop()
        self.marker.hide()
        if self._accepts(event):
            index, _ = self._insertion(event.position().toPoint())
            self.reordered.emit(bytes(event.mimeData().data(TRIM_MIME)).decode("utf-8"), index)
            event.setDropAction(Qt.DropAction.MoveAction)
            event.accept()
        else:
            event.ignore()


class TrimCard(QFrame):
    changed = Signal(object, str)
    activated = Signal(object)
    removeRequested = Signal(object)

    def __init__(self, info: VideoInfo, trim: TrimRange, number: int, images: list):
        super().__init__()
        self.info, self.trim = info, trim
        self.setObjectName("trimCard")
        self.setProperty("active", False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 12, 16, 10)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.drag_handle = TrimDragHandle(self)
        header.addWidget(self.drag_handle)
        self.title = QLabel(f"TRIM {number:02}")
        self.title.setObjectName("eyebrow")
        header.addWidget(self.title)
        self.filename = QLineEdit(trim.filename)
        self.filename.setAccessibleName(f"Trim {number} output filename")
        self.filename.setToolTip("Output filename. Existing files are never replaced.")
        self.filename.setMaxLength(180)
        self.filename.editingFinished.connect(self._filename_changed)
        header.addWidget(self.filename, 1)
        self.segment_button = QPushButton("Preview")
        self.segment_button.setToolTip("Play only this trim, including its fades")
        header.addWidget(self.segment_button)
        self.delete_button = QPushButton("Remove")
        self.delete_button.setObjectName("quietButton")
        self.delete_button.clicked.connect(lambda: self.removeRequested.emit(self))
        header.addWidget(self.delete_button)
        layout.addLayout(header)
        self.body = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.body.setSpacing(16)
        self.timeline = TrimTimeline(info.duration, trim.start, trim.end, images, info.fps)
        self.timeline.activated.connect(lambda: self.activated.emit(self))
        self.timeline.rangeChanged.connect(self._range_changed)
        self.body.addWidget(self.timeline, 1)
        controls = QWidget()
        controls.setMinimumWidth(350)
        grid = QGridLayout(controls)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(5)
        grid.addWidget(QLabel("Start"), 0, 0)
        grid.addWidget(QLabel("End"), 0, 1)
        self.start_edit = TimeEdit(info.duration, 1 / max(info.fps, 1))
        self.end_edit = TimeEdit(info.duration, 1 / max(info.fps, 1))
        self.start_edit.setAccessibleName(f"Trim {number} start time")
        self.end_edit.setAccessibleName(f"Trim {number} end time")
        self.start_edit.setValue(trim.start)
        self.end_edit.setValue(trim.end)
        self.start_edit.valueChanged.connect(lambda value: self._time_changed("start", value))
        self.end_edit.valueChanged.connect(lambda value: self._time_changed("end", value))
        grid.addWidget(self.start_edit, 1, 0)
        grid.addWidget(self.end_edit, 1, 1)
        self.fade_in = QCheckBox("Fade in")
        self.fade_out = QCheckBox("Fade out")
        self.fade_in.setMinimumWidth(72)
        self.fade_out.setMinimumWidth(72)
        self.fade_in_time = self._fade_spin()
        self.fade_out_time = self._fade_spin()
        self.fade_in.setChecked(trim.fade_in)
        self.fade_out.setChecked(trim.fade_out)
        self.fade_in_time.setValue(trim.fade_in_duration)
        self.fade_out_time.setValue(trim.fade_out_duration)
        self.fade_in_time.setEnabled(trim.fade_in)
        self.fade_out_time.setEnabled(trim.fade_out)
        for column, checkbox, spin in ((0, self.fade_in, self.fade_in_time), (1, self.fade_out, self.fade_out_time)):
            row = QHBoxLayout()
            row.addWidget(checkbox)
            row.addWidget(spin)
            grid.addLayout(row, 2, column)
            checkbox.toggled.connect(lambda checked, s=spin: s.setEnabled(checked))
            checkbox.toggled.connect(self._effects_changed)
            spin.valueChanged.connect(self._effects_changed)
        self.volume_enabled = QCheckBox("Adjust volume")
        self.volume_enabled.setChecked(trim.volume_enabled)
        self.volume_level = QDoubleSpinBox()
        self.volume_level.setRange(0, 100)
        self.volume_level.setDecimals(0)
        self.volume_level.setSingleStep(5)
        self.volume_level.setValue(trim.volume * 100)
        self.volume_level.setSuffix(" %")
        self.volume_level.setMaximumWidth(96)
        self.volume_level.setKeyboardTracking(False)
        self.volume_level.setAccessibleName(f"Trim {number} volume percent")
        self.volume_level.setToolTip("100% keeps the original volume; 0% is silent. Audio fades still apply.")
        self.mute_trim = QCheckBox("Mute trim")
        self.mute_trim.setChecked(trim.muted)
        self.mute_trim.setToolTip("Silence this entire trim in preview and exports. Overrides its volume setting.")
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.volume_enabled)
        volume_row.addWidget(self.volume_level)
        grid.addLayout(volume_row, 3, 0)
        grid.addWidget(self.mute_trim, 3, 1)
        self.volume_enabled.toggled.connect(self._audio_changed)
        self.volume_level.valueChanged.connect(self._audio_changed)
        self.mute_trim.toggled.connect(self._audio_changed)
        self._update_audio_controls()
        self.body.addWidget(controls)
        layout.addLayout(self.body)
        footer = QHBoxLayout()
        self.duration_label = QLabel()
        self.duration_label.setObjectName("duration")
        footer.addWidget(self.duration_label)
        self.plan_label = QLabel()
        self.plan_label.setObjectName("muted")
        self.plan_label.setWordWrap(True)
        footer.addWidget(self.plan_label, 1)
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(145)
        self.progress.setFixedHeight(16)
        self.progress.hide()
        footer.addWidget(self.progress)
        layout.addLayout(footer)
        self._refresh_times()

    def _fade_spin(self):
        spin = QDoubleSpinBox()
        spin.setRange(0.01, min(3600, max(self.info.duration, 0.01)))
        spin.setDecimals(2)
        spin.setSingleStep(0.1)
        spin.setValue(0.5)
        spin.setSuffix(" s")
        spin.setMaximumWidth(96)
        spin.setEnabled(False)
        spin.setKeyboardTracking(False)
        spin.setToolTip("Video and audio fade duration, limited to the selected segment")
        return spin

    def _filename_changed(self):
        self.trim.filename = self.filename.text().strip()
        self.changed.emit(self, "filename")

    def _range_changed(self, start, end, edge):
        self.trim.start, self.trim.end = start, end
        self._refresh_times()
        self.changed.emit(self, edge)

    def _time_changed(self, edge, value):
        self.activated.emit(self)
        minimum = min(self.info.duration, 1 / max(self.info.fps, 1))
        if edge == "start":
            self.trim.start = min(value, self.trim.end - minimum)
        else:
            self.trim.end = max(value, self.trim.start + minimum)
        self._refresh_times()
        self.changed.emit(self, edge)

    def _refresh_times(self):
        with QSignalBlocker(self.start_edit), QSignalBlocker(self.end_edit):
            self.start_edit.setValue(self.trim.start)
            self.end_edit.setValue(self.trim.end)
        self.timeline.set_range(self.trim.start, self.trim.end)
        self.duration_label.setText(f"{timestamp(self.trim.duration)} selected")
        with QSignalBlocker(self.fade_in_time), QSignalBlocker(self.fade_out_time):
            self.fade_in_time.setMaximum(max(0.01, self.trim.duration))
            self.fade_out_time.setMaximum(max(0.01, self.trim.duration))
        self.trim.fade_in_duration = self.fade_in_time.value()
        self.trim.fade_out_duration = self.fade_out_time.value()

    def _effects_changed(self, *_):
        self.trim.fade_in = self.fade_in.isChecked()
        self.trim.fade_out = self.fade_out.isChecked()
        self.trim.fade_in_duration = self.fade_in_time.value()
        self.trim.fade_out_duration = self.fade_out_time.value()
        self.activated.emit(self)
        self.changed.emit(self, "effects")

    def set_active(self, active):
        self.setProperty("active", active)
        self.style().unpolish(self)
        self.style().polish(self)
        self.timeline.active = active
        self.timeline.update()

    def _update_audio_controls(self):
        self.volume_enabled.setEnabled(True)
        self.volume_level.setEnabled(self.volume_enabled.isChecked())
        self.mute_trim.setEnabled(True)
        if not self.info.has_audio:
            self.volume_enabled.setToolTip("This source has no audio track. You can set the volume, but this video will remain silent.")
            self.mute_trim.setToolTip("This source has no audio track. You can still set mute for this trim and new trims.")

    def _audio_changed(self, *_):
        self.trim.volume_enabled = self.volume_enabled.isChecked()
        self.trim.volume = self.volume_level.value() / 100
        self.trim.muted = self.mute_trim.isChecked()
        self._update_audio_controls()
        self.activated.emit(self)
        self.changed.emit(self, "audio")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        direction = QBoxLayout.Direction.TopToBottom if self.width() < 850 else QBoxLayout.Direction.LeftToRight
        self.body.setDirection(direction)


STYLE = """
QMainWindow { background: #10171c; }
QWidget { color: #e4ecef; font-family: 'Segoe UI'; font-size: 12px; }
QLabel { background: transparent; }
QLabel#brand { font-size: 24px; font-weight: 700; color: #b7efd0; }
QLabel#muted, QLabel#eyebrow { color: #91a3ad; }
QLabel#eyebrow { font-size: 10px; font-weight: 700; letter-spacing: 1px; }
QLabel#duration { color: #b7efd0; font-size: 11px; }
QLabel#emptyTitle { font-size: 22px; font-weight: 600; }
QFrame#previewPanel, QFrame#sourcePanel { background: #182229; border: 1px solid #2a3942; border-radius: 10px; }
QFrame#trimCard { background: #1a252d; border: 1px solid #30414c; border-radius: 8px; }
QFrame#trimCard[active="true"] { border: 1px solid #76b294; }
QPushButton { background: #293b46; border: 1px solid #3a515f; border-radius: 6px; padding: 7px 12px; font-weight: 600; }
QPushButton:hover { background: #35505b; border-color: #7bafa0; }
QPushButton:pressed { background: #182e36; }
QPushButton:disabled { color: #647782; background: #202d35; border-color: #2c3c46; }
QPushButton#primary { background: #a3e6c0; color: #132b20; border-color: #a3e6c0; }
QPushButton#primary:hover { background: #c3f7d8; }
QPushButton#primary:disabled { background: #3e6452; color: #9bb7a7; border-color: #3e6452; }
QPushButton#quietButton { background: transparent; border-color: transparent; color: #a6b7c1; }
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox { background: #101a21; border: 1px solid #354b59; border-radius: 5px; padding: 5px 7px; selection-background-color: #486e5e; }
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus { border-color: #a3e6c0; }
QLineEdit:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled { color: #617580; border-color: #2a3c46; }
QMenuBar, QMenu { background: #182229; color: #e4ecef; }
QMenuBar::item:selected, QMenu::item:selected { background: #365748; }
QComboBox QAbstractItemView { background: #18262f; selection-background-color: #365748; }
QCheckBox { spacing: 5px; }
QCheckBox::indicator { width: 13px; height: 13px; border: 1px solid #68818e; border-radius: 3px; background: #15212a; }
QCheckBox::indicator:checked { background: #a3e6c0; border-color: #a3e6c0; }
QScrollArea { background: transparent; border: none; }
QScrollBar:vertical { background: #142028; width: 10px; border-radius: 5px; }
QScrollBar::handle:vertical { background: #3e5968; min-height: 24px; border-radius: 5px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QSlider::groove:horizontal { height: 4px; background: #3a4d59; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #8dcead; border-radius: 2px; }
QSlider::handle:horizontal { background: #dbf4e5; width: 10px; margin: -4px 0; border-radius: 5px; }
QProgressBar { border: none; border-radius: 4px; background: #293b46; text-align: center; font-size: 10px; }
QProgressBar::chunk { background: #629d7e; border-radius: 4px; }
QStatusBar { color: #91a3ad; }
QMessageBox { background: #1a252d; }
"""


class MainWindow(QMainWindow):
    def __init__(self, settings=None):
        super().__init__()
        self.settings = settings if settings is not None else QSettings("Shortformatic", "Shortformatic")
        if settings is None and not self.settings.value("legacy_settings_migrated", False, type=bool):
            legacy = QSettings("Cliplet", "Cliplet")
            for key in legacy.allKeys():
                if not self.settings.contains(key):
                    self.settings.setValue(key, legacy.value(key))
            self.settings.setValue("legacy_settings_migrated", True)
            self.settings.sync()
        self.project_path: Path | None = None
        self.project_worker = None
        self._saved_state = None
        self._pending_project = None
        self._project_directories = []
        self._close_approved = False
        self._save_after = None
        self.setWindowTitle("Shortformatic — Video Trimmer")
        resources = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        self.setWindowIcon(QIcon(str(resources / "assets" / "shortformatic.png")))
        self.resize(1120, 900)
        self.setMinimumSize(820, 680)
        self.setAcceptDrops(True)
        self.setStyleSheet(STYLE)
        self.info: VideoInfo | None = None
        self.cards: list[TrimCard] = []
        self.images: list = [None] * 16
        self.active_card: TrimCard | None = None
        self._sequence = 0
        self._generation = 0
        self._closing = False
        self._workers: set = set()
        self._source_workers: set = set()
        self.export_worker = None
        self._segment = False
        self._pending_seek: float | None = None
        self._tools_error = ""
        self.ffmpeg = self.ffprobe = None
        try:
            self.ffmpeg, self.ffprobe = find_tools()
        except RuntimeError as exc:
            self._tools_error = str(exc)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.8)
        self.player.setAudioOutput(self.audio)
        self._build_ui()
        self.player.setVideoOutput(self.video.item)
        self.player.positionChanged.connect(self._position_changed)
        self.player.playbackStateChanged.connect(self._play_state)
        self.player.errorOccurred.connect(self._playback_error)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.seek_timer = QTimer(self)
        self.seek_timer.setInterval(30)
        self.seek_timer.timeout.connect(self._flush_seek)
        self.fade_timer = QTimer(self)
        self.fade_timer.setInterval(30)
        self.fade_timer.timeout.connect(self._apply_fades)
        self.fade_timer.start()
        self.autosave_timer = QTimer(self)
        self.autosave_timer.timeout.connect(self._autosave)
        self._configure_autosave()
        self.statusBar().showMessage(self._tools_error or "Open a video to begin. Your source file is always kept intact.")

    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(24, 18, 24, 10)
        layout.setSpacing(12)
        header = QHBoxLayout()
        brand = QLabel("Shortformatic")
        brand.setObjectName("brand")
        header.addWidget(brand)
        subtitle = QLabel("A few good moments. Each in its own clip.")
        subtitle.setObjectName("muted")
        header.addWidget(subtitle, 1)
        self.open_button = QPushButton("Open video…")
        self.open_button.clicked.connect(self._browse_source)
        header.addWidget(self.open_button)
        layout.addLayout(header)

        project_row = QHBoxLayout()
        self.new_project_button = QPushButton("New Project")
        self.new_project_button.clicked.connect(self._new_project)
        project_row.addWidget(self.new_project_button)
        self.open_project_button = QPushButton("Open Project…")
        self.open_project_button.clicked.connect(self._browse_project)
        project_row.addWidget(self.open_project_button)
        self.save_project_button = QPushButton("Save Project")
        self.save_project_button.clicked.connect(lambda: self._save_project())
        project_row.addWidget(self.save_project_button)
        self.project_label = QLabel("Unsaved project")
        self.project_label.setObjectName("muted")
        project_row.addWidget(self.project_label, 1)
        self.restore_checkbox = QCheckBox("Restore on load")
        self.restore_checkbox.setChecked(self.settings.value("restore_on_load", False, type=bool))
        self.restore_checkbox.setToolTip("At startup, open the most recently modified known project.")
        self.restore_checkbox.toggled.connect(lambda value: self.settings.setValue("restore_on_load", value))
        project_row.addWidget(self.restore_checkbox)
        self.save_exit_checkbox = QCheckBox("Save on exit")
        self.save_exit_checkbox.setChecked(self.settings.value("save_on_exit", False, type=bool))
        self.save_exit_checkbox.setToolTip("Save changes when exiting. Otherwise, ask before discarding unsaved changes.")
        self.save_exit_checkbox.toggled.connect(lambda value: self.settings.setValue("save_on_exit", value))
        project_row.addWidget(self.save_exit_checkbox)
        layout.addLayout(project_row)

        save_row = QHBoxLayout()
        self.autosave_checkbox = QCheckBox("Save per seconds")
        self.autosave_checkbox.setChecked(True)
        self.autosave_seconds = QSpinBox()
        self.autosave_seconds.setRange(31, 86400)
        self.autosave_seconds.setValue(60)
        self.autosave_seconds.setSuffix(" s")
        self.autosave_seconds.setKeyboardTracking(False)
        self.autosave_seconds.setAccessibleName("Autosave interval in seconds")
        self.autosave_checkbox.setToolTip("Automatically save changes at this interval after saving or opening a project.")
        self.autosave_seconds.setToolTip("Must be greater than 30 seconds. Defaults to 60 seconds.")
        self.autosave_checkbox.toggled.connect(self._configure_autosave)
        self.autosave_seconds.valueChanged.connect(self._configure_autosave)
        save_row.addWidget(self.autosave_checkbox)
        save_row.addWidget(self.autosave_seconds)
        self.autosave_hint = QLabel("Save a project to enable autosave. The source video is included.")
        self.autosave_hint.setObjectName("muted")
        save_row.addWidget(self.autosave_hint, 1)
        layout.addLayout(save_row)

        file_menu = self.menuBar().addMenu("File")
        for title, shortcut, callback in (
            ("New Project", QKeySequence.StandardKey.New, self._new_project),
            ("Open Project…", QKeySequence.StandardKey.Open, self._browse_project),
            ("Save Project", QKeySequence.StandardKey.Save, lambda: self._save_project()),
            ("Save Project As…", QKeySequence.StandardKey.SaveAs, lambda: self._save_project(save_as=True)),
        ):
            action = QAction(title, self)
            action.setShortcut(shortcut)
            action.triggered.connect(callback)
            file_menu.addAction(action)

        top = QHBoxLayout()
        top.setSpacing(12)
        panel = QFrame()
        panel.setObjectName("previewPanel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(10, 10, 10, 8)
        self.preview_stack = QStackedWidget()
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        empty_title = QLabel("Drop a video here")
        empty_title.setObjectName("emptyTitle")
        empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(empty_title)
        hint = QLabel("or choose Open video above\nMP4 · MOV · MKV · AVI and more")
        hint.setObjectName("muted")
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout.addWidget(hint)
        empty_layout.addStretch()
        self.preview_stack.addWidget(empty)
        self.video = VideoView()
        self.preview_stack.addWidget(self.video)
        self.preview_stack.setMinimumHeight(190)
        self.preview_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        panel_layout.addWidget(self.preview_stack, 1)
        self.preview_error = QLabel()
        self.preview_error.setObjectName("muted")
        self.preview_error.setWordWrap(True)
        self.preview_error.hide()
        panel_layout.addWidget(self.preview_error)
        controls = QHBoxLayout()
        self.play_button = QPushButton("Play")
        self.play_button.setFixedWidth(64)
        self.play_button.setAccessibleName("Play or pause video")
        self.play_button.clicked.connect(self._toggle_play)
        controls.addWidget(self.play_button)
        self.position_label = QLabel("00:00:00.000")
        self.position_label.setMinimumWidth(94)
        controls.addWidget(self.position_label)
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1_000_000)
        self.seek_slider.setAccessibleName("Seek source video")
        self.seek_slider.sliderMoved.connect(self._slider_seek)
        self.seek_slider.valueChanged.connect(self._slider_value)
        controls.addWidget(self.seek_slider, 1)
        self.total_label = QLabel("00:00:00.000")
        controls.addWidget(self.total_label)
        self.mute_button = QPushButton("Sound on")
        self.mute_button.setCheckable(True)
        self.mute_button.toggled.connect(self._mute)
        controls.addWidget(self.mute_button)
        panel_layout.addLayout(controls)
        top.addWidget(panel, 1)

        source_panel = QFrame()
        source_panel.setObjectName("sourcePanel")
        source_panel.setFixedWidth(246)
        source_layout = QVBoxLayout(source_panel)
        source_layout.setContentsMargins(16, 16, 16, 16)
        label = QLabel("SOURCE VIDEO")
        label.setObjectName("eyebrow")
        source_layout.addWidget(label)
        self.source_name = QLabel("No video selected")
        self.source_name.setWordWrap(True)
        self.source_name.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        source_layout.addWidget(self.source_name)
        self.metadata_label = QLabel("Open one video, then choose as many\nindependent ranges as you need.")
        self.metadata_label.setObjectName("muted")
        self.metadata_label.setWordWrap(True)
        self.metadata_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        source_layout.addWidget(self.metadata_label)
        source_layout.addStretch()
        self.active_label = QLabel("No active trim")
        self.active_label.setObjectName("duration")
        source_layout.addWidget(self.active_label)
        self.preview_segment = QPushButton("Play selected trim")
        self.preview_segment.clicked.connect(lambda: self._play_segment(self.active_card))
        source_layout.addWidget(self.preview_segment)
        top.addWidget(source_panel)
        layout.addLayout(top, 2)

        trim_header = QHBoxLayout()
        self.trim_count = QLabel("YOUR CLIPS  ·  0")
        self.trim_count.setObjectName("eyebrow")
        trim_header.addWidget(self.trim_count)
        helper = QLabel("Drag the handle to reorder · Drag edges to trim")
        helper.setObjectName("muted")
        trim_header.addWidget(helper, 1)
        self.add_button = QPushButton("+ Add Trim")
        self.add_button.clicked.connect(self._add_trim)
        trim_header.addWidget(self.add_button)
        layout.addLayout(trim_header)
        self.scroll = TrimScrollArea()
        self.scroll.reordered.connect(self._reorder_trim)
        self.scroll.setMinimumHeight(180)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.trim_container = QWidget()
        self.trim_container.setStyleSheet("background: transparent;")
        self.trim_layout = QVBoxLayout(self.trim_container)
        self.trim_layout.setContentsMargins(0, 0, 10, 0)
        self.trim_layout.setSpacing(10)
        self.empty_trims = QLabel("Your trim ranges will appear here.")
        self.empty_trims.setObjectName("muted")
        self.empty_trims.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.trim_layout.addWidget(self.empty_trims)
        self.trim_layout.addStretch()
        self.scroll.setWidget(self.trim_container)
        layout.addWidget(self.scroll, 3)

        output_row = QHBoxLayout()
        output_row.addWidget(QLabel("Save to"))
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("Choose an output folder…")
        self.output_edit.setAccessibleName("Output folder")
        output_row.addWidget(self.output_edit, 1)
        self.output_button = QPushButton("Browse…")
        self.output_button.clicked.connect(self._browse_output)
        output_row.addWidget(self.output_button)
        output_row.addSpacing(12)
        output_row.addWidget(QLabel("Quality"))
        self.preset_combo = QComboBox()
        for preset in ExportPreset:
            self.preset_combo.addItem(preset.value, preset)
        self.preset_combo.setMinimumWidth(192)
        self.preset_combo.currentIndexChanged.connect(self._preset_changed)
        self.preset_combo.setToolTip("All presets keep the original resolution and frame rate.")
        output_row.addWidget(self.preset_combo)
        layout.addLayout(output_row)
        bottom = QHBoxLayout()
        self.export_note = QLabel("Original · Stream copy when possible. Precise cuts and fades may require encoding.")
        self.export_note.setObjectName("muted")
        self.export_note.setWordWrap(True)
        bottom.addWidget(self.export_note, 1)
        self.overall_progress = QProgressBar()
        self.overall_progress.setMaximumWidth(190)
        self.overall_progress.hide()
        bottom.addWidget(self.overall_progress)
        self.cancel_button = QPushButton("Cancel export")
        self.cancel_button.clicked.connect(self._cancel_export)
        self.cancel_button.hide()
        bottom.addWidget(self.cancel_button)
        self.export_button = QPushButton("Export Each Trim")
        self.export_button.setObjectName("primary")
        self.export_button.setMinimumWidth(135)
        self.export_button.clicked.connect(lambda: self._export())
        bottom.addWidget(self.export_button)
        self.combined_button = QPushButton("Export Combined")
        self.combined_button.setObjectName("primary")
        self.combined_button.setToolTip("Export one video in top-to-bottom order with each trim's fades, volume and mute settings. Requires re-encoding.")
        self.combined_button.clicked.connect(lambda: self._export(combined=True))
        bottom.addWidget(self.combined_button)
        layout.addLayout(bottom)
        self._update_enabled()

    def _project_state(self):
        if not self.info:
            return None
        rows = []
        for card in self.cards:
            row = asdict(card.trim)
            row["filename"] = card.filename.text().strip()
            rows.append(row)
        return {
            "version": 1, "source_name": self.info.path.name,
            "trims": rows, "preset": self._preset().value,
            "output_dir": self.output_edit.text().strip(),
            "autosave_enabled": self.autosave_checkbox.isChecked(),
            "autosave_seconds": self.autosave_seconds.value(),
            "sequence": self._sequence,
            "active_trim": self.active_card.trim.id if self.active_card else None,
        }

    def _commit_project_edits(self):
        for card in self.cards:
            for spin in (card.start_edit, card.end_edit, card.fade_in_time, card.fade_out_time, card.volume_level):
                spin.interpretText()
            card.trim.filename = card.filename.text().strip()
        self.autosave_seconds.interpretText()

    def _is_dirty(self):
        state = self._project_state()
        if state is None:
            return False
        if self._saved_state is None:
            return True
        # Merely selecting another preview row is not an unsaved edit.
        return {k: v for k, v in state.items() if k != "active_trim"} != {
            k: v for k, v in self._saved_state.items() if k != "active_trim"
        }

    def _project_title(self):
        if self.project_path:
            self.project_label.setText(self.project_path.name)
            self.project_label.setToolTip(str(self.project_path))
            self.setWindowTitle(f"{self.project_path.name} — Shortformatic")

    def _remember_project(self, path):
        paths = self.settings.value("recent_projects", [], type=list)
        value = str(Path(path).resolve())
        self.settings.setValue("recent_projects", [value] + [p for p in paths if p != value][:49])
        self.settings.sync()

    def restore_last_project(self):
        if not self.restore_checkbox.isChecked() or self.info or self.project_worker:
            return
        candidates = []
        for path in self.settings.value("recent_projects", [], type=list):
            try:
                candidate = Path(path)
                if candidate.is_file():
                    candidates.append((candidate.stat().st_mtime_ns, candidate))
            except OSError:
                pass
        if candidates:
            self.open_project(max(candidates, key=lambda item: item[0])[1])
        else:
            self.statusBar().showMessage("No saved project is available to restore. Open a video or project to begin.")

    def _configure_autosave(self, *_):
        available = self.project_path is not None and self.info is not None
        self.autosave_checkbox.setEnabled(available)
        self.autosave_seconds.setEnabled(available and self.autosave_checkbox.isChecked())
        self.autosave_hint.setText("Autosave writes changes to this project." if available else "Save a project to enable autosave. The source video is included.")
        if not hasattr(self, "autosave_timer"):
            return
        self.autosave_timer.stop()
        if available and self.autosave_checkbox.isChecked() and not self._closing:
            self.autosave_timer.start(self.autosave_seconds.value() * 1000)

    def _autosave(self):
        if self.project_path and not self.project_worker and not self._closing and self._is_dirty():
            self._save_project(automatic=True)

    def _save_project(self, save_as=False, automatic=False, after=None, cancel_after=None):
        if not self.info or self.project_worker or self._pending_project:
            return False
        self._commit_project_edits()
        path = self.project_path
        if save_as or path is None:
            if automatic:
                return False
            suggestion = (path or self.info.path).with_suffix(PROJECT_SUFFIX)
            filename, _ = QFileDialog.getSaveFileName(self, "Save self-contained project", str(suggestion), "Shortformatic project (*.shortformatic)")
            if not filename:
                if cancel_after:
                    cancel_after()
                return False
            path = Path(filename)
            if path.suffix.lower() not in PROJECT_SUFFIXES:
                path = path.with_name(path.name + PROJECT_SUFFIX)
        path = Path(path).resolve()
        if path == self.info.path.resolve():
            QMessageBox.warning(self, "Project not saved", "Choose a project path different from the source video.")
            return False
        state = self._project_state()
        worker = ProjectWorker(path, self.info.path, state, update=self.project_path is not None and path == self.project_path.resolve())
        self.project_worker = worker
        self._save_after = after
        worker.saved.connect(self._project_saved)
        worker.failed.connect(lambda message: self._project_error(message, automatic))
        worker.finished.connect(self._project_finished)
        self.project_label.setText("Saving project…")
        self.statusBar().showMessage("Saving project… The first save includes a copy of the source video.")
        self._update_enabled()
        self._track_worker(worker)
        return True

    def _project_saved(self, path, state):
        if self._closing:
            return
        self.project_path = Path(path)
        self._saved_state = state
        self._remember_project(path)
        self._project_title()
        self._configure_autosave()
        self.statusBar().showMessage(f"Project saved · {path}")

    def _project_error(self, message, automatic=False):
        self._save_after = None
        self._pending_project = None
        self._project_title()
        self.statusBar().showMessage("Project could not be saved or opened. " + message)
        if automatic:
            # Avoid repeated modal interruptions if an external drive disappears.
            self.autosave_checkbox.setChecked(False)
            QMessageBox.warning(self, "Autosave stopped", message + "\n\nAutosave is disabled. Your edits remain open; use Save Project As to save elsewhere.")
        else:
            QMessageBox.warning(self, "Project could not be saved or opened", message)

    def _project_finished(self):
        self.project_worker = None
        self._update_enabled()
        after, self._save_after = self._save_after, None
        if after and not self._closing:
            after()

    def _browse_project(self):
        if self.project_worker or self.export_worker:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open project", str(self.project_path.parent) if self.project_path else "", "Shortformatic project (*.shortformatic *.cliplet)")
        if path:
            self.open_project(path)

    def open_project(self, path):
        if self.project_worker or self._pending_project or self.export_worker or self._closing:
            return
        self._maybe_leave(lambda: self._load_project(Path(path).resolve()))

    def _load_project(self, path):
        if not self.ffprobe:
            QMessageBox.warning(self, "Video tools unavailable", self._tools_error)
            return
        worker = ProjectWorker(path)
        self.project_worker = worker
        worker.loaded.connect(self._project_loaded)
        worker.failed.connect(self._project_error)
        worker.finished.connect(self._project_finished)
        self.statusBar().showMessage("Opening project and reading its embedded video…")
        self._update_enabled()
        self._track_worker(worker)

    def _project_loaded(self, path, state, source, directory):
        if self._closing:
            directory.cleanup()
            return
        self._project_directories.append(directory)
        self._start_video(source, project=(path, state))

    def _maybe_leave(self, action, exiting=False):
        self._commit_project_edits()
        if not self._is_dirty():
            action()
            return
        if exiting and self.save_exit_checkbox.isChecked():
            self._save_project(after=lambda: self._maybe_leave(action, exiting=True), cancel_after=action)
            return
        choice = QMessageBox.question(self, "Save project changes?", "Save this project and its source video before continuing?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if choice == QMessageBox.StandardButton.Save:
            self._save_project(after=lambda: self._maybe_leave(action, exiting=exiting), cancel_after=action if exiting else None)
        elif choice == QMessageBox.StandardButton.Discard or (exiting and choice == QMessageBox.StandardButton.Cancel):
            action()

    def _track_worker(self, worker, source=False):
        self._workers.add(worker)
        if source:
            self._source_workers.add(worker)
        def finished():
            self._workers.discard(worker)
            self._source_workers.discard(worker)
            worker.deleteLater()
        worker.finished.connect(finished)
        worker.start()

    def _new_project(self):
        if self.export_worker or self.project_worker or self._pending_project or self._closing:
            return
        self._maybe_leave(self._reset_project)

    def _reset_project(self):
        self._generation += 1
        for worker in list(self._source_workers):
            worker.cancel()
        self.player.stop()
        self.player.setSource(QUrl())
        self.info = None
        self.project_path = None
        self._saved_state = None
        self._pending_project = None
        self._segment = False
        self._pending_seek = None
        self.seek_timer.stop()
        self._clear_cards()
        self.images = [None] * 16
        self.project_label.setText("Unsaved project")
        self.project_label.setToolTip("")
        self.setWindowTitle("Shortformatic — Video Trimmer")
        self.source_name.setText("No video selected")
        self.source_name.setToolTip("")
        self.metadata_label.setText("Open a video to begin.")
        self.output_edit.clear()
        self.preset_combo.setCurrentIndex(0)
        self.autosave_checkbox.setChecked(True)
        self.autosave_seconds.setValue(60)
        self.position_label.setText(timestamp(0))
        self.total_label.setText(timestamp(0))
        self.seek_slider.setValue(0)
        self.preview_stack.setCurrentIndex(0)
        self.preview_error.hide()
        self.overall_progress.hide()
        self._apply_fades()
        self._configure_autosave()
        self._update_enabled()
        self.statusBar().showMessage("New project. Open a video to begin.")

    def _browse_source(self):
        path, _ = QFileDialog.getOpenFileName(self, "Open a video", "", "Video files (*.mp4 *.mov *.mkv *.avi *.m4v *.webm *.mts *.m2ts *.wmv);;All files (*)")
        if path:
            self.open_path(path)

    def open_path(self, path):
        if Path(path).suffix.lower() in PROJECT_SUFFIXES:
            self.open_project(path)
            return
        if self.export_worker or self.project_worker or self._pending_project or self._closing:
            return
        self._maybe_leave(lambda: self._start_video(path))

    def _start_video(self, path, project=None):
        if self.export_worker or self._closing:
            return
        if not self.ffprobe:
            QMessageBox.warning(self, "Video tools unavailable", self._tools_error)
            return
        path = Path(path)
        if not path.is_file():
            self.statusBar().showMessage("Choose an existing video file.")
            return
        self.project_path = None
        self._saved_state = None
        self._pending_project = project
        self.project_label.setText("Loading project…" if project else "Unsaved project")
        self._configure_autosave()
        self._generation += 1
        generation = self._generation
        for worker in list(self._source_workers):
            if hasattr(worker, "cancel"):
                worker.cancel()
        self.player.stop()
        self.player.setSource(QUrl())
        self.info = None
        self._segment = False
        self._pending_seek = None
        self.seek_timer.stop()
        self._clear_cards()
        self.images = [None] * 16
        self.source_name.setText(path.name)
        self.metadata_label.setText("Reading video information…")
        self.preview_stack.setCurrentIndex(0)
        self.preview_error.hide()
        self.statusBar().showMessage("Reading video information…")
        self._update_enabled()
        worker = ProbeWorker(path, self.ffprobe)
        worker.ready.connect(lambda info: self._source_ready(info, generation))
        worker.failed.connect(lambda message: self._source_failed(message, generation))
        self._track_worker(worker, source=True)

    def _source_ready(self, info, generation):
        if generation != self._generation or self._closing:
            return
        project = self._pending_project
        if project:
            try:
                for row in project[1]["trims"]:
                    plan_export(info, TrimRange(**row), ExportPreset(project[1]["preset"]))
            except (ValueError, TypeError) as exc:
                self._source_failed(str(exc), generation)
                return
        self.info = info
        self.setWindowTitle(f"{info.path.name} — Shortformatic")
        self.source_name.setText(info.path.name)
        self.source_name.setToolTip(str(info.path))
        rotation = f" · {info.rotation}° rotation" if info.rotation else ""
        hdr = f" · {info.bit_depth}-bit HDR" if info.color_transfer in ("smpte2084", "arib-std-b67") else f" · {info.bit_depth}-bit"
        bitrate = f"{info.bit_rate / 1_000_000:.2f} Mb/s" if info.bit_rate else "Bitrate unknown"
        self.metadata_label.setText(
            f"{timestamp(info.duration)}\n{info.width} × {info.height}{rotation}\n"
            f"{info.fps:.3f} fps · {info.video_codec.upper()}{hdr}\n"
            f"{bitrate} · {file_size(info.file_size)}\n{info.path.suffix.lstrip('.').upper()} · {info.format_name}\n"
            + (f"{info.audio_codec.upper()} · {info.audio_channels} audio channels" if info.has_audio else "No audio track")
        )
        self.total_label.setText(timestamp(info.duration))
        if project:
            path, state = project
            self.project_path = Path(path)
            with QSignalBlocker(self.preset_combo), QSignalBlocker(self.autosave_checkbox), QSignalBlocker(self.autosave_seconds):
                self.preset_combo.setCurrentIndex(self.preset_combo.findData(ExportPreset(state["preset"])))
                self.autosave_checkbox.setChecked(state.get("autosave_enabled", True))
                self.autosave_seconds.setValue(state.get("autosave_seconds", 60))
            self.output_edit.setText(state.get("output_dir") or str(self.project_path.parent / "Clips"))
        elif not self.output_edit.text():
            self.output_edit.setText(str(info.path.parent / "Clips"))
        self.preview_stack.setCurrentIndex(1)
        self.player.setSource(QUrl.fromLocalFile(str(info.path)))
        if project:
            for row in state["trims"]:
                self._add_trim(TrimRange(**row))
            self._sequence = max(len(self.cards), state.get("sequence", len(self.cards)))
            selected = next((card for card in self.cards if card.trim.id == state.get("active_trim")), None)
            if selected:
                self._activate(selected)
            self._saved_state = self._project_state()
            self._pending_project = None
            self._remember_project(self.project_path)
            self._project_title()
        else:
            self._add_trim()
        self._configure_autosave()
        self._update_enabled()
        thumbnails = ThumbnailWorker(info, self.ffmpeg, count=len(self.images))
        thumbnails.thumbnail.connect(lambda index, image: self._thumbnail(index, image, generation))
        thumbnails.failed.connect(lambda message: self._background_message("Some thumbnails are unavailable: " + message, generation))
        self._track_worker(thumbnails, source=True)
        keyframes = KeyframeWorker(info, self.ffprobe)
        keyframes.ready.connect(lambda values: self._keyframes(values, generation))
        keyframes.failed.connect(lambda message: self._background_message("Keyframe scan unavailable; precise cuts will use encoding.", generation))
        self._track_worker(keyframes, source=True)
        self.statusBar().showMessage("Ready. Thumbnails and lossless cut points are loading in the background.")

    def _source_failed(self, message, generation):
        if generation != self._generation:
            return
        self.metadata_label.setText("This video could not be opened.")
        self._pending_project = None
        self._update_enabled()
        self.statusBar().showMessage("Could not open video.")
        QMessageBox.warning(self, "Could not open video", message)

    def _background_message(self, message, generation):
        if generation == self._generation:
            self.statusBar().showMessage(message, 12000)

    def _thumbnail(self, index, image, generation):
        if generation == self._generation and 0 <= index < len(self.images):
            self.images[index] = image
            for card in self.cards:
                card.timeline.update()

    def _keyframes(self, values, generation):
        if generation == self._generation and self.info:
            self.info.keyframes = values
            self._refresh_plans()
            self.statusBar().showMessage("Ready. Lossless cut points analyzed.", 6000)

    def _clear_cards(self):
        for card in self.cards:
            self.trim_layout.removeWidget(card)
            card.deleteLater()
        self.cards.clear()
        self.active_card = None
        self._sequence = 0
        self.empty_trims.show()
        self.trim_count.setText("YOUR CLIPS  ·  0")
        self.active_label.setText("No active trim")

    def _add_trim(self, trim=None):
        if not self.info or self.export_worker:
            return
        self._sequence += 1
        if trim is None or isinstance(trim, bool):
            template = self.cards[-1].trim if self.cards else TrimRange("", 0, self.info.duration, "")
            trim = replace(template, id=str(uuid.uuid4()), start=0, end=self.info.duration,
                           filename=f"{self.info.path.stem}_trim_{self._sequence:02}.mp4")
            extension = plan_export(self.info, trim, self._preset(), self.ffmpeg).extension
            trim.filename = str(Path(trim.filename).with_suffix(extension if extension.startswith('.') else '.' + extension))
        card = TrimCard(self.info, trim, self._sequence, self.images)
        card.changed.connect(self._card_changed)
        card.activated.connect(self._activate)
        card.removeRequested.connect(self._remove_trim)
        card.timeline.seekRequested.connect(self._request_seek)
        card.segment_button.clicked.connect(lambda: self._play_segment(card))
        self.cards.append(card)
        self.trim_layout.insertWidget(self.trim_layout.count() - 1, card)
        self._renumber_cards()
        self.empty_trims.hide()
        self.trim_count.setText(f"YOUR CLIPS  ·  {len(self.cards)}")
        self._activate(card)
        self._refresh_plans()
        self._update_enabled()
        QTimer.singleShot(0, lambda: self.scroll.ensureWidgetVisible(card))

    def _remove_trim(self, card):
        if self.export_worker:
            return
        self.cards.remove(card)
        self.trim_layout.removeWidget(card)
        card.deleteLater()
        if self.active_card is card:
            self._segment = False
            self.active_card = None
            if self.cards:
                self._activate(self.cards[-1])
            else:
                self.active_label.setText("No active trim")
                self._apply_fades()
        self.trim_count.setText(f"YOUR CLIPS  ·  {len(self.cards)}")
        self.empty_trims.setVisible(not self.cards)
        self._renumber_cards()
        self._update_enabled()

    def _reorder_trim(self, trim_id, insertion_index):
        if self.export_worker:
            return
        card = next((card for card in self.cards if card.trim.id == trim_id), None)
        if card is None:
            return
        previous = self.cards.index(card)
        self.cards.pop(previous)
        index = max(0, min(len(self.cards), insertion_index - (previous < insertion_index)))
        self.cards.insert(index, card)
        self.trim_layout.removeWidget(card)
        self.trim_layout.insertWidget(index + 1, card)  # Hidden empty-state label is first.
        self._renumber_cards()
        self.statusBar().showMessage("Trim order updated. Combined export follows top-to-bottom order.")

    def _renumber_cards(self):
        for number, item in enumerate(self.cards, 1):
            item.title.setText(f"TRIM {number:02}")
            item.filename.setAccessibleName(f"Trim {number} output filename")
            item.start_edit.setAccessibleName(f"Trim {number} start time")
            item.end_edit.setAccessibleName(f"Trim {number} end time")
            item.volume_level.setAccessibleName(f"Trim {number} volume percent")
        if self.active_card:
            self.active_label.setText(f"Previewing {self.active_card.title.text().lower()}")

    def _activate(self, card):
        resume_loop = self._segment and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState and card is not self.active_card
        if card is not self.active_card:
            self._segment = False
        self.active_card = card
        for other in self.cards:
            other.set_active(other is card)
        self.active_label.setText(f"Previewing {card.title.text().lower()}")
        self._apply_fades()
        if resume_loop:
            self._segment = True
            self._restart_trim()

    def _card_changed(self, card, edge):
        self._refresh_plans()
        if edge in ("start", "end", "range"):
            self._activate(card)
            self.player.pause()
            self._segment = False
            self._request_seek(card.trim.end if edge == "end" else card.trim.start)
        self._apply_fades()

    def _preset(self):
        return ExportPreset(self.preset_combo.currentData() or ExportPreset.ORIGINAL)

    def _preset_changed(self, *_):
        if not self.info:
            return
        for card in self.cards:
            plan = plan_export(self.info, card.trim, self._preset(), self.ffmpeg)
            extension = plan.extension if plan.extension.startswith('.') else '.' + plan.extension
            filename = card.filename.text().strip()
            if filename:
                filename = str(Path(filename).with_suffix(extension))
                card.trim.filename = filename
                card.filename.setText(filename)
        self._refresh_plans()

    def _refresh_plans(self):
        if not self.info:
            return
        encoded = 0
        for card in self.cards:
            try:
                plan = plan_export(self.info, card.trim, self._preset(), self.ffmpeg)
                audio_encoded = self.info.has_audio and plan.audio_encoder != "copy"
                encoded += int(plan.reencode or audio_encoded)
                method = "Re-encode" if plan.reencode else "Video copy · audio re-encode" if audio_encoded else "Lossless copy"
                card.plan_label.setText(method + " · " + ("≈ " + file_size(plan.estimated_bytes) if plan.estimated_bytes else "Size varies"))
                card.plan_label.setToolTip(plan.explanation)
            except (ValueError, RuntimeError) as exc:
                card.plan_label.setText(str(exc))
        if self._preset() == ExportPreset.ORIGINAL:
            self.export_note.setText(f"Original · {encoded} of {len(self.cards)} clips require re-encoding for precise cuts or effects. Hover a clip’s estimate for details.")
        elif self._preset() == ExportPreset.STORAGE:
            self.export_note.setText("HEVC · Near-lossless quality, slower encoding. Original resolution, frame rate and color retained where supported.")
        else:
            self.export_note.setText("H.264 + AAC · Smaller, fast-start MP4. HDR is tone mapped to SDR. Original resolution and frame rate.")

    def _request_seek(self, value):
        if not self.info:
            return
        self._pending_seek = max(0, min(self.info.duration, value))
        if not self.seek_timer.isActive():
            self._flush_seek()
            self.seek_timer.start()

    def _flush_seek(self):
        if self._pending_seek is None:
            self.seek_timer.stop()
            return
        value, self._pending_seek = self._pending_seek, None
        # The last media timestamp is commonly exclusive; show its final frame.
        limit = max(0, self.info.duration - 1 / max(self.info.fps, 1)) if self.info else value
        self.player.setPosition(round(min(value, limit) * 1000))

    def _slider_seek(self, value):
        if self.info:
            position = value / 1_000_000 * self.info.duration
            if self._segment and self.active_card:
                trim = self.active_card.trim
                if not trim.start <= position < trim.end:
                    position = trim.start
            self._request_seek(position)

    def _slider_value(self, value):
        if self.seek_slider.hasFocus() and not self.seek_slider.isSliderDown():
            self._slider_seek(value)

    def _position_changed(self, millis):
        if self._closing:
            return
        seconds = millis / 1000
        self.position_label.setText(timestamp(seconds))
        if self.info and not self.seek_slider.isSliderDown():
            with QSignalBlocker(self.seek_slider):
                self.seek_slider.setValue(round(seconds / self.info.duration * 1_000_000))
        for card in self.cards:
            card.timeline.playhead = seconds
            card.timeline.update()
        if self._segment and self.active_card and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            trim = self.active_card.trim
            if seconds < trim.start or seconds >= trim.end:
                self._restart_trim()
        self._apply_fades()

    def _toggle_play(self):
        if not self.info or not self.active_card:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self._segment = False
            self.player.pause()
        else:
            self.seek_timer.stop()
            self._pending_seek = None
            self._segment = True
            trim = self.active_card.trim
            if not trim.start <= self.player.position() / 1000 < trim.end:
                self.player.setPosition(round(trim.start * 1000))
            self.player.play()

    def _restart_trim(self):
        if not self.active_card or self._closing:
            return
        self.seek_timer.stop()
        self._pending_seek = None
        self.player.setPosition(round(self.active_card.trim.start * 1000))
        self.player.play()

    def _play_segment(self, card):
        if not card:
            return
        self._activate(card)
        self._segment = True
        self._restart_trim()

    def _play_state(self, state):
        self.play_button.setText("Pause" if state == QMediaPlayer.PlaybackState.PlayingState else "Play")

    def _apply_fades(self):
        if self._closing:
            return
        gain = 1.0
        audio_gain = 1.0
        if self.active_card:
            trim = self.active_card.trim
            pos = self.player.position() / 1000
            if trim.start <= pos <= trim.end:
                audio_gain = trim.effective_volume
                if trim.fade_in:
                    gain *= min(1, max(0, (pos - trim.start) / max(0.01, min(trim.fade_in_duration, trim.duration))))
                if trim.fade_out:
                    gain *= min(1, max(0, (trim.end - pos) / max(0.01, min(trim.fade_out_duration, trim.duration))))
        self.video.item.setOpacity(gain)
        self.audio.setVolume(0.8 * gain * audio_gain)

    def _mute(self, muted):
        self.audio.setMuted(muted)
        self.mute_button.setText("Muted" if muted else "Sound on")

    def _playback_error(self, error, message):
        if error != QMediaPlayer.Error.NoError:
            self.preview_error.setText("Preview: " + message + " FFmpeg export remains available.")
            self.preview_error.show()

    def _media_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._segment and not self._closing:
            self._restart_trim()

    def _browse_output(self):
        path = QFileDialog.getExistingDirectory(self, "Choose output folder", self.output_edit.text())
        if path:
            self.output_edit.setText(path)

    def _confirm_hdr_export(self):
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Dynamic HDR metadata")
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText("This export cannot preserve the video's dynamic HDR metadata.")
        dialog.setInformativeText(
            "Continuing will export using the selected preset without Dolby Vision/HDR10+ dynamic metadata. "
            "Supported HDR color and static metadata will be retained, but brightness and colors may look different.\n\n"
            "Your source video will remain unchanged. Continue anyway?"
        )
        proceed = dialog.addButton("Continue Anyway", QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        return dialog.clickedButton() is proceed

    def _export(self, combined=False):
        if not self.info or not self.cards or self.export_worker:
            return
        if not self.output_edit.text().strip():
            self._browse_output()
            if not self.output_edit.text().strip():
                return
        # Commit edits before taking an immutable export snapshot in the worker.
        for card in self.cards:
            card.trim.filename = card.filename.text().strip()
        allow_hdr_loss = False
        try:
            requires_confirmation = needs_hdr_confirmation(self.info, [card.trim for card in self.cards], self._preset(), combined)
        except (ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, "Export could not finish", str(exc))
            return
        if requires_confirmation:
            if not self._confirm_hdr_export():
                return
            allow_hdr_loss = True
        self.player.pause()
        self._segment = False
        self.export_worker = ExportWorker(self.info, [card.trim for card in self.cards], self._preset(), Path(self.output_edit.text().strip()), self.ffmpeg, combined=combined, allow_dynamic_hdr_loss=allow_hdr_loss)
        worker = self.export_worker
        worker.progress.connect(self._export_progress)
        worker.overall_progress.connect(lambda value: self.overall_progress.setValue(round(value * 100)))
        worker.status.connect(self._export_status)
        worker.completed.connect(self._export_completed)
        worker.failed.connect(self._export_failed)
        worker.cancelled.connect(self._export_cancelled)
        worker.finished.connect(self._export_finished)
        for card in self.cards:
            card.progress.setValue(0)
            card.progress.show()
        self.overall_progress.setValue(0)
        self.overall_progress.show()
        self.cancel_button.show()
        self.cancel_button.setEnabled(True)
        self._update_enabled()
        self.statusBar().showMessage("Preparing export…")
        self._track_worker(worker)

    def _export_progress(self, trim_id, value):
        if trim_id == "combined":
            total = sum(card.trim.duration for card in self.cards)
            elapsed = value * total
            for card in self.cards:
                card.progress.setValue(round(max(0, min(1, elapsed / card.trim.duration)) * 100))
                elapsed -= card.trim.duration
            return
        for card in self.cards:
            if card.trim.id == trim_id:
                card.progress.setValue(round(value * 100))

    def _export_status(self, trim_id, message):
        self.statusBar().showMessage(message)
        for card in self.cards:
            if trim_id == "combined" or card.trim.id == trim_id:
                card.plan_label.setToolTip(message)

    def _cancel_export(self):
        if self.export_worker:
            self.export_worker.cancel()
            self.cancel_button.setEnabled(False)
            self.statusBar().showMessage("Cancelling export… Completed clips will be kept.")

    def _export_completed(self, paths):
        self.overall_progress.setValue(100)
        if self.export_worker and self.export_worker.combined:
            for card in self.cards:
                card.progress.setValue(100)
            self.statusBar().showMessage(f"Exported combined video to {paths[0]}")
            QMessageBox.information(self, "Combined video exported", f"Saved one combined video.\n\n{paths[0]}")
            return
        self.statusBar().showMessage(f"Exported {len(paths)} clips to {self.output_edit.text()}")
        QMessageBox.information(self, "Clips exported", f"Saved {len(paths)} separate clips.\n\n{self.output_edit.text()}")

    def _export_failed(self, message):
        self.statusBar().showMessage("Export stopped. Completed clips were kept.")
        QMessageBox.warning(self, "Export could not finish", message)

    def _export_cancelled(self):
        self.statusBar().showMessage("Export cancelled. Completed clips were kept; unfinished output was removed.")

    def _export_finished(self):
        self.export_worker = None
        self.cancel_button.hide()
        self._update_enabled()

    def _update_enabled(self):
        has_source = self.info is not None
        exporting = self.export_worker is not None
        project_busy = self.project_worker is not None or self._pending_project is not None
        loading_project = self._pending_project is not None or (self.project_worker is not None and self.project_worker.source is None)
        self.open_button.setEnabled(not exporting and not project_busy)
        self.open_project_button.setEnabled(not exporting and not project_busy)
        self.new_project_button.setEnabled(not exporting and not project_busy)
        self.save_project_button.setEnabled(has_source and not project_busy)
        self.add_button.setEnabled(has_source and not exporting and not loading_project)
        self.export_button.setEnabled(has_source and bool(self.cards) and not exporting and not loading_project)
        self.combined_button.setEnabled(has_source and bool(self.cards) and not exporting and not loading_project)
        self.output_edit.setEnabled(not exporting)
        self.output_button.setEnabled(not exporting)
        self.preset_combo.setEnabled(not exporting)
        for card in self.cards:
            card.setEnabled(not exporting and not loading_project)
        self.play_button.setEnabled(has_source)
        self.seek_slider.setEnabled(has_source)
        self.preview_segment.setEnabled(has_source and bool(self.cards) and not exporting)

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() and not self.export_worker and not self.project_worker and any(url.isLocalFile() for url in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths and not self.export_worker:
            self.open_path(paths[0])
            event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent):
        if self._closing:
            event.accept()
            return
        if self.project_worker:
            self._save_after = self.close
            self.statusBar().showMessage("Finishing the project operation before exiting…")
            event.ignore()
            return
        if not self._close_approved:
            self._commit_project_edits()
            if self._is_dirty():
                event.ignore()
                self._maybe_leave(self._approve_close, exiting=True)
                return
        self._closing = True
        self._generation += 1
        self.player.stop()
        self.player.setSource(QUrl())
        self.seek_timer.stop()
        self.fade_timer.stop()
        self.autosave_timer.stop()
        for worker in list(self._workers):
            if hasattr(worker, "cancel"):
                worker.cancel()
        # Every worker uses cancellable subprocesses; retain QThreads until stopped.
        for worker in list(self._workers):
            if not worker.wait(3000):
                self.statusBar().showMessage("Waiting for video processing to stop…")
                self._closing = False
                self._close_approved = False
                self.fade_timer.start()
                self._configure_autosave()
                event.ignore()
                return
        # Qt's FFmpeg backend can retain a file handle after stop/setSource.
        # Destroy playback before removing embedded videos on Windows.
        shiboken6.delete(self.player)
        for directory in self._project_directories:
            try:
                directory.cleanup()
            except OSError:
                pass
        self._project_directories.clear()
        self.settings.sync()
        event.accept()

    def _approve_close(self):
        self._close_approved = True
        QTimer.singleShot(0, self.close)
