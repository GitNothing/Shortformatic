"""Shared thumbnail filmstrip with an independently draggable selection."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QWidget


class TrimTimeline(QWidget):
    rangeChanged = Signal(float, float, str)
    seekRequested = Signal(float)
    activated = Signal()

    HANDLE = 13
    MARGIN = 15

    def __init__(self, duration: float, start: float, end: float,
                 images: list[QImage | None], fps: float, parent=None):
        super().__init__(parent)
        self.duration = max(duration, 0.001)
        self.start, self.end = start, end
        self.images = images
        self.minimum_range = min(self.duration, 1 / max(fps, 1))
        self.playhead = 0.0
        self.active = False
        self._drag = ""
        self._origin = 0.0
        self._original_range = (start, end)
        self.setMinimumHeight(80)
        self.setMaximumHeight(90)
        self.setMinimumWidth(170)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Trim timeline")
        self.setToolTip("Drag a handle to trim. Drag the highlighted range to move it. Click outside the range to seek.")

    def _track(self) -> QRectF:
        return QRectF(self.MARGIN, 12, max(1, self.width() - 2 * self.MARGIN), 52)

    def _x(self, value: float) -> float:
        return self._track().left() + value / self.duration * self._track().width()

    def _time(self, x: float) -> float:
        return max(0.0, min(self.duration, (x - self._track().left()) / self._track().width() * self.duration))

    def set_range(self, start: float, end: float):
        self.start, self.end = start, end
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        track = self._track()
        painter.fillRect(track, QColor("#29343d"))
        painter.save()
        painter.setClipRect(track)
        count = max(1, len(self.images))
        for i, img in enumerate(self.images):
            tile = QRectF(track.left() + i * track.width() / count, track.top(), track.width() / count + 1, track.height())
            if img is not None and not img.isNull():
                target_ratio = tile.width() / tile.height()
                source_ratio = img.width() / max(1, img.height())
                if source_ratio > target_ratio:
                    sw = img.height() * target_ratio
                    source = QRectF((img.width() - sw) / 2, 0, sw, img.height())
                else:
                    sh = img.width() / target_ratio
                    source = QRectF(0, (img.height() - sh) / 2, img.width(), sh)
                painter.drawImage(tile, img, source)
            else:
                painter.fillRect(tile.adjusted(1, 0, -1, 0), QColor("#25313a" if i % 2 else "#303d46"))
        left, right = self._x(self.start), self._x(self.end)
        painter.fillRect(QRectF(track.left(), track.top(), left - track.left(), track.height()), QColor(0, 0, 0, 155))
        painter.fillRect(QRectF(right, track.top(), track.right() - right, track.height()), QColor(0, 0, 0, 155))
        painter.restore()
        accent = QColor("#a3e6c0" if self.active else "#75ac92")
        painter.setPen(QPen(accent, 3))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(QRectF(left, track.top(), max(0.5, right - left), track.height()))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        for x in (left, right):
            painter.drawRoundedRect(QRectF(x - self.HANDLE / 2, track.top() - 2, self.HANDLE, track.height() + 4), 4, 4)
            painter.setPen(QPen(QColor("#1b3a2d"), 2))
            painter.drawLine(QPointF(x, track.center().y() - 8), QPointF(x, track.center().y() + 8))
            painter.setPen(Qt.PenStyle.NoPen)
        px = self._x(self.playhead)
        painter.setPen(QPen(QColor("#ffffff"), 1.5))
        painter.drawLine(QPointF(px, track.top() - 6), QPointF(px, track.bottom() + 6))

    def _hit(self, x: float) -> str:
        left_distance, right_distance = abs(x - self._x(self.start)), abs(x - self._x(self.end))
        if min(left_distance, right_distance) <= self.HANDLE:
            return "start" if left_distance <= right_distance else "end"
        if self._x(self.start) < x < self._x(self.end):
            return "range"
        return "seek"

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self.setFocus()
        self.activated.emit()
        self._drag = self._hit(event.position().x())
        self._origin = self._time(event.position().x())
        self._original_range = (self.start, self.end)
        if self._drag == "seek":
            self.seekRequested.emit(self._origin)
        elif self._drag == "start":
            self.seekRequested.emit(self.start)
        elif self._drag == "end":
            self.seekRequested.emit(self.end)

    def mouseMoveEvent(self, event: QMouseEvent):
        value = self._time(event.position().x())
        if not self._drag:
            hit = self._hit(event.position().x())
            cursor = Qt.CursorShape.SizeHorCursor if hit in ("start", "end") else Qt.CursorShape.OpenHandCursor if hit == "range" else Qt.CursorShape.PointingHandCursor
            self.setCursor(cursor)
            return
        if self._drag == "seek":
            self.seekRequested.emit(value)
            return
        if self._drag == "start":
            self.start = min(value, self.end - self.minimum_range)
        elif self._drag == "end":
            self.end = max(value, self.start + self.minimum_range)
        else:
            duration = self._original_range[1] - self._original_range[0]
            self.start = max(0.0, min(self.duration - duration, self._original_range[0] + value - self._origin))
            self.end = self.start + duration
        self.rangeChanged.emit(self.start, self.end, self._drag)
        self.update()

    def mouseReleaseEvent(self, event):
        self._drag = ""

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.activated.emit()
            step = self.minimum_range * (10 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1)
            delta = step if event.key() == Qt.Key.Key_Right else -step
            duration = self.end - self.start
            self.start = min(max(0, self.start + delta), self.duration - duration)
            self.end = self.start + duration
            self.rangeChanged.emit(self.start, self.end, "range")
            self.update()
        else:
            super().keyPressEvent(event)
