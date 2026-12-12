"""Offscreen interaction checks for independent trims and asynchronous loading."""

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from dataclasses import replace
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QImage
from PySide6.QtMultimedia import QMediaPlayer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from video_trimmer.media import find_tools, parse_probe_data
from video_trimmer.models import ExportPreset, TrimRange
from video_trimmer.timeline import TrimTimeline
from video_trimmer.ui import MainWindow, TrimCard, TRIM_MIME, parse_timestamp, timestamp
from video_trimmer.projects import load_project, save_project
from video_trimmer.exporter import ExportWorker


def info_for(path=Path("source.mov")):
    return parse_probe_data(path, {
        "streams": [{"codec_type": "video", "codec_name": "h264", "width": 640, "height": 360,
                     "avg_frame_rate": "25/1", "pix_fmt": "yuv420p"}],
        "format": {"duration": "10", "size": "1250000", "format_name": "mov,mp4"},
    })


class QtTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)

    def finish_widget(self, widget):
        widget.close()
        self.app.processEvents()
        widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class TimelineInteractionTests(QtTestCase):
    def test_drag_range_preserves_duration_and_handles_stay_inside_source(self):
        timeline = TrimTimeline(10, 2, 5, [None] * 16, 25)
        timeline.resize(530, 90)
        timeline.show()
        self.app.processEvents()
        try:
            QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=QPoint(round(timeline._x(3)), 36))
            QTest.mouseMove(timeline, QPoint(round(timeline._x(6)), 36))
            QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=QPoint(round(timeline._x(6)), 36))
            self.assertAlmostEqual(timeline.end - timeline.start, 3)
            self.assertAlmostEqual(timeline.start, 5, places=1)
            QTest.mousePress(timeline, Qt.MouseButton.LeftButton, pos=QPoint(round(timeline._x(timeline.start)), 36))
            QTest.mouseMove(timeline, QPoint(round(timeline._x(10)), 36))
            QTest.mouseRelease(timeline, Qt.MouseButton.LeftButton, pos=QPoint(round(timeline._x(10)), 36))
            self.assertGreaterEqual(timeline.start, 0)
            self.assertGreaterEqual(timeline.end - timeline.start + 1e-9, timeline.minimum_range)
            self.assertLessEqual(timeline.end, 10)
        finally:
            self.finish_widget(timeline)

    def test_keyboard_range_move_preserves_duration_at_boundary(self):
        timeline = TrimTimeline(10, 7, 10, [None] * 16, 25)
        try:
            QTest.keyClick(timeline, Qt.Key.Key_Right)
            self.assertAlmostEqual(timeline.start, 7)
            self.assertAlmostEqual(timeline.end, 10)
            QTest.keyClick(timeline, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
            self.assertAlmostEqual(timeline.start, 6.6)
            self.assertAlmostEqual(timeline.end - timeline.start, 3)
        finally:
            self.finish_widget(timeline)

    def test_manual_times_and_fades_are_independent_between_cards(self):
        images = [None] * 16
        first = TrimCard(info_for(), TrimRange("first", 0, 10, "one.mov"), 1, images)
        second = TrimCard(info_for(), TrimRange("second", 0, 10, "two.mov"), 2, images)
        try:
            self.assertFalse(first.trim.fade_in)
            self.assertFalse(first.trim.fade_out)
            self.assertTrue(first.volume_enabled.isEnabled())
            self.assertTrue(first.mute_trim.isEnabled())
            first.start_edit.setValue(1.24)
            first.end_edit.setValue(4.56)
            first.fade_in.setChecked(True)
            first.fade_in_time.setValue(1.1)
            first.filename.setText("custom.mov")
            first._filename_changed()
            self.assertAlmostEqual(first.trim.start, 1.24)
            self.assertAlmostEqual(first.trim.end, 4.56)
            self.assertAlmostEqual(first.trim.fade_in_duration, 1.1)
            self.assertEqual(first.trim.filename, "custom.mov")
            self.assertEqual((second.trim.start, second.trim.end), (0, 10))
            self.assertFalse(second.trim.fade_in)
            self.assertIs(first.timeline.images, second.timeline.images)
            first.start_edit.setValue(9)
            self.assertLess(first.trim.start, first.trim.end)
        finally:
            self.finish_widget(first)
            self.finish_widget(second)

    def test_drag_handle_starts_move_with_trim_identity(self):
        card = TrimCard(info_for(), TrimRange("first", 0, 10, "one.mov"), 1, [None] * 16)
        card.show()
        self.app.processEvents()
        try:
            with patch("video_trimmer.ui.QDrag") as drag:
                QTest.mousePress(card.drag_handle, Qt.MouseButton.LeftButton, pos=QPoint(5, 5))
                QTest.mouseMove(card.drag_handle, QPoint(5, 30))
                QTest.mouseRelease(card.drag_handle, Qt.MouseButton.LeftButton, pos=QPoint(5, 30))
                drag.return_value.exec.assert_called_once_with(Qt.DropAction.MoveAction)
                mime = drag.return_value.setMimeData.call_args.args[0]
                self.assertEqual(bytes(mime.data(TRIM_MIME)), b"first")
        finally:
            self.finish_widget(card)

    def test_timestamp_roundtrip_and_invalid_components(self):
        self.assertEqual(timestamp(3661.234), "01:01:01.234")
        self.assertAlmostEqual(parse_timestamp("01:01:01.234"), 3661.234)
        self.assertAlmostEqual(parse_timestamp("61.5"), 61.5)
        for value in ("00:61:00", "00:00:61", "-1", "nan", "inf", "1:2:3:4"):
            with self.assertRaises(ValueError):
                parse_timestamp(value)

    def test_audio_checkboxes_accept_mouse_clicks_while_muted_or_silent(self):
        for has_audio in (False, True):
            with self.subTest(has_audio=has_audio):
                card = TrimCard(replace(info_for(), has_audio=has_audio),
                                TrimRange("one", 0, 10, "one", muted=True), 1, [None] * 16)
                card.show()
                self.app.processEvents()
                try:
                    card.setEnabled(False)
                    card.setEnabled(True)
                    QTest.mouseClick(card.volume_enabled, Qt.MouseButton.LeftButton,
                                     pos=QPoint(7, card.volume_enabled.height() // 2))
                    self.assertTrue(card.trim.volume_enabled)
                    self.assertTrue(card.volume_level.isEnabled())
                    card.volume_level.setValue(35)
                    self.assertEqual(card.trim.effective_volume, 0)
                    QTest.mouseClick(card.mute_trim, Qt.MouseButton.LeftButton,
                                     pos=QPoint(7, card.mute_trim.height() // 2))
                    self.assertFalse(card.trim.muted)
                    self.assertEqual(card.trim.effective_volume, .35)
                finally:
                    self.finish_widget(card)


class MainWindowIntegrationTests(QtTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        try:
            cls.ffmpeg, cls.ffprobe = find_tools()
        except RuntimeError as error:
            raise unittest.SkipTest(str(error))
        cls.directory = tempfile.TemporaryDirectory()
        cls.source = Path(cls.directory.name) / "source sample.mp4"
        cls.second_source = cls.source.with_name("second sample.mp4")
        command = [str(cls.ffmpeg), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=10:duration=4",
                   "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-c:v", "libx264", "-g", "10", "-c:a", "aac", "-y", str(cls.source)]
        result = subprocess.run(command, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace"))
        cls.second_source.write_bytes(cls.source.read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def wait_until(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            QTest.qWait(20)
        self.assertTrue(predicate(), "Qt asynchronous operation did not complete before timeout")

    def setUp(self):
        warnings = patch("video_trimmer.ui.QMessageBox.warning")
        self.warning_mock = warnings.start()
        self.addCleanup(warnings.stop)
        questions = patch("video_trimmer.ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel)
        questions.start()
        self.addCleanup(questions.stop)
        self.test_directory = tempfile.TemporaryDirectory()
        settings = QSettings(str(Path(self.test_directory.name) / "settings.ini"), QSettings.Format.IniFormat)
        self.window = MainWindow(settings=settings)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window._close_approved = True
        self.window.close()
        for worker in list(self.window._workers):
            worker.cancel()
            worker.wait(5000)
        self.app.processEvents()
        self.finish_widget(self.window)
        self.test_directory.cleanup()

    def test_load_add_edit_remove_and_preset_extensions(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None and len(window.cards) == 1)
        window._add_trim()
        window._add_trim()
        self.assertEqual(len(window.cards), 3)
        first, second, third = window.cards
        self.assertEqual(first.trim.filename, "source sample_trim_01.mp4")
        self.assertEqual(second.trim.filename, "source sample_trim_02.mp4")
        first.start_edit.setValue(.4)
        first.end_edit.setValue(1.8)
        first.fade_out.setChecked(True)
        second.start_edit.setValue(1)
        second.end_edit.setValue(3)
        self.assertEqual((third.trim.start, third.trim.end), (0, 4))
        self.assertFalse(second.trim.fade_out)
        window._remove_trim(second)
        window._add_trim()
        self.assertEqual(window.cards[-1].trim.filename, "source sample_trim_04.mp4")
        self.wait_until(lambda: all(image is not None for image in window.images))
        self.assertTrue(all(card.timeline.images is window.images for card in window.cards))
        window.preset_combo.setCurrentIndex(window.preset_combo.findData(ExportPreset.WEB))
        self.assertTrue(all(card.trim.filename.endswith(".mp4") for card in window.cards))

    def test_hdr_warning_continue_and_cancel(self):
        window = self.window
        def click_button(text):
            dialog = QApplication.activeModalWidget()
            self.assertIsInstance(dialog, QMessageBox)
            self.assertEqual(dialog.defaultButton().text(), "Cancel")
            next(button for button in dialog.buttons() if button.text() == text).click()
        QTimer.singleShot(0, lambda: click_button("Cancel"))
        self.assertFalse(window._confirm_hdr_export())
        QTimer.singleShot(0, lambda: click_button("Continue Anyway"))
        self.assertTrue(window._confirm_hdr_export())

    def test_hdr_export_cancel_stops_and_continue_passes_consent_to_worker(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        window.info.hdr_metadata = {"dynamic_hdr": True}
        window.cards[0].start_edit.setValue(.2)
        with patch.object(window, "_confirm_hdr_export", return_value=False), patch("video_trimmer.ui.ExportWorker") as worker:
            window._export()
            worker.assert_not_called()
        with patch.object(window, "_confirm_hdr_export", return_value=True), patch("video_trimmer.ui.ExportWorker") as worker, patch.object(window, "_track_worker"):
            window._export(combined=True)
            self.assertTrue(worker.call_args.kwargs["allow_dynamic_hdr_loss"])
            self.assertTrue(worker.call_args.kwargs["combined"])
            window.export_worker = None

    def test_reload_rejects_stale_probe_thumbnail_and_keyframe_signals(self):
        window = self.window
        window.open_path(self.source)
        old_generation = window._generation
        window.open_path(self.second_source)
        self.wait_until(lambda: window.info is not None)
        self.assertEqual(window.info.path, self.second_source)
        info = window.info
        window._source_ready(replace(info, path=self.source), old_generation)
        self.assertIs(window.info, info)
        old_thumbnail = window.images[0]
        image = QImage(10, 10, QImage.Format.Format_RGB32)
        window._thumbnail(0, image, old_generation)
        self.assertIs(window.images[0], old_thumbnail)
        keyframes = window.info.keyframes
        window._keyframes([.5], old_generation)
        self.assertIs(window.info.keyframes, keyframes)

    def test_reorder_preserves_cards_effects_and_preview(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None and len(window.cards) == 1)
        window._add_trim()
        window._add_trim()
        first, second, third = window.cards
        first.fade_out.setChecked(True)
        window._activate(first)
        window._reorder_trim(third.trim.id, 0)
        self.assertEqual(window.cards, [third, first, second])
        self.assertEqual([window.trim_layout.itemAt(i + 1).widget() for i in range(3)], window.cards)
        self.assertIs(window.active_card, first)
        self.assertTrue(first.trim.fade_out)
        self.assertEqual(first.title.text(), "TRIM 02")
        top = third.mapTo(window.scroll.viewport(), QPoint(0, 0))
        self.assertEqual(window.scroll._insertion(top)[0], 0)
        window._reorder_trim(third.trim.id, 3)
        self.assertEqual(window.cards, [first, second, third])
        self.assertEqual(window.export_button.text(), "Export Each Trim")
        self.assertEqual(window.combined_button.text(), "Export Combined")
        self.assertTrue(window.combined_button.isEnabled())
        window.export_worker = object()
        window._update_enabled()
        self.assertFalse(window.combined_button.isEnabled())
        window._reorder_trim(first.trim.id, 3)
        self.assertEqual(window.cards, [first, second, third])
        window.export_worker = None

    def test_trim_volume_mute_preview_and_restore_are_independent(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None and len(window.cards) == 1)
        window._add_trim()
        first, second = window.cards
        self.assertFalse(first.volume_enabled.isChecked())
        self.assertFalse(first.volume_level.isEnabled())
        self.assertFalse(first.mute_trim.isChecked())
        first.volume_enabled.setChecked(True)
        first.volume_level.setValue(25)
        self.assertAlmostEqual(first.trim.effective_volume, .25)
        self.assertAlmostEqual(window.audio.volume(), .2, places=5)
        self.assertEqual(window.video.item.opacity(), 1)
        first.mute_trim.setChecked(True)
        self.assertTrue(first.volume_level.isEnabled())
        self.assertEqual(first.trim.effective_volume, 0)
        self.assertEqual(window.audio.volume(), 0)
        self.assertEqual(window.video.item.opacity(), 1)
        self.assertEqual(second.trim.effective_volume, 1)
        first.mute_trim.setChecked(False)
        self.assertTrue(first.volume_level.isEnabled())
        self.assertEqual(first.volume_level.value(), 25)
        self.assertAlmostEqual(window.audio.volume(), .2, places=5)
        first.volume_enabled.setChecked(False)
        self.assertAlmostEqual(window.audio.volume(), .8, places=5)
        window._activate(second)
        self.assertAlmostEqual(window.audio.volume(), .8, places=5)

    def save_current_project(self, name="saved.shortformatic"):
        path = (Path(self.test_directory.name) / name).resolve()
        with patch("video_trimmer.ui.QFileDialog.getSaveFileName", return_value=(str(path), "")):
            self.assertTrue(self.window._save_project())
        self.wait_until(lambda: self.window.project_worker is None)
        self.assertEqual(self.window.project_path, path)
        return path

    def test_play_loops_active_trim_and_pause_stops_loop(self):
        window = self.window
        window.info = info_for()
        window._add_trim()
        card = window.cards[0]
        card.start_edit.setValue(2)
        card.end_edit.setValue(4)
        native = window.player
        player = MagicMock()
        window.player = player
        try:
            player.position.return_value = 1000
            player.playbackState.return_value = QMediaPlayer.PlaybackState.PausedState
            window._pending_seek = 9
            window._toggle_play()
            player.setPosition.assert_called_with(2000)
            self.assertTrue(window._segment)
            self.assertIsNone(window._pending_seek)
            player.playbackState.return_value = QMediaPlayer.PlaybackState.PlayingState
            player.position.return_value = 4000
            player.setPosition.reset_mock()
            window._position_changed(4000)
            player.setPosition.assert_called_once_with(2000)
            window._media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            self.assertTrue(window._segment)
            window._toggle_play()
            self.assertFalse(window._segment)
            player.pause.assert_called_once()
            player.setPosition.reset_mock()
            window._media_status(QMediaPlayer.MediaStatus.EndOfMedia)
            player.setPosition.assert_not_called()
            player.position.return_value = 3000
            player.playbackState.return_value = QMediaPlayer.PlaybackState.PausedState
            window._toggle_play()
            player.setPosition.assert_not_called()  # Resume inside the trim.
        finally:
            window.player = native

    def test_new_project_prompts_before_reset_and_rejects_stale_source(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        previous = window.info
        generation = window._generation
        window._new_project()  # Default test answer is Cancel.
        self.assertIs(window.info, previous)
        with patch("video_trimmer.ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Discard):
            window.new_project_button.click()
        self.assertIsNone(window.info)
        self.assertIsNone(window.project_path)
        self.assertFalse(window.cards)
        self.assertFalse(window.autosave_timer.isActive())
        self.assertFalse(window.save_project_button.isEnabled())
        self.assertTrue(window.open_button.isEnabled())
        window._source_ready(previous, generation)
        self.assertIsNone(window.info)

    def test_new_trim_inherits_last_row_effects_without_sharing_settings(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        window.player.setSource(QUrl())
        first = window.cards[0]
        first.start_edit.setValue(.5)
        first.end_edit.setValue(2)
        first.fade_in.setChecked(True)
        first.fade_in_time.setValue(.2)
        first.fade_out.setChecked(True)
        first.fade_out_time.setValue(.7)
        first.volume_enabled.setChecked(True)
        first.volume_level.setValue(35)
        first.mute_trim.setChecked(True)
        window._add_trim()
        second = window.cards[-1]
        self.assertTrue(second.mute_trim.isChecked())
        self.assertTrue(second.fade_in.isChecked())
        self.assertTrue(second.fade_out.isChecked())
        self.assertEqual(second.fade_in_time.value(), .2)
        self.assertEqual(second.fade_out_time.value(), .7)
        self.assertTrue(second.volume_enabled.isChecked())
        self.assertEqual(second.volume_level.value(), 35)
        self.assertEqual((second.trim.start, second.trim.end), (0, window.info.duration))
        self.assertNotEqual(first.trim.id, second.trim.id)
        self.assertNotEqual(first.trim.filename, second.trim.filename)
        second.mute_trim.setChecked(False)
        second.volume_level.setValue(60)
        self.assertTrue(first.trim.muted)
        self.assertEqual(first.trim.volume, .35)
        window._activate(first)
        window._add_trim()
        self.assertFalse(window.cards[-1].trim.muted)
        self.assertEqual(window.cards[-1].trim.volume, .6)

    def test_project_save_reload_restores_order_effects_and_embedded_source(self):
        window = self.window
        source = Path(self.test_directory.name) / "portable.mp4"
        source.write_bytes(self.source.read_bytes())
        window.open_path(source)
        self.wait_until(lambda: window.info is not None)
        window._add_trim()
        first, second = window.cards
        first.start_edit.setValue(.4)
        first.end_edit.setValue(1.8)
        first.fade_in.setChecked(True)
        first.fade_in_time.setValue(.3)
        first.fade_out.setChecked(True)
        first.fade_out_time.setValue(.4)
        first.volume_enabled.setChecked(True)
        first.volume_level.setValue(40)
        first.filename.setText("custom.mp4")
        second.mute_trim.setChecked(True)
        window._reorder_trim(second.trim.id, 0)
        path = self.save_current_project()
        expected = window._project_state()
        self.assertFalse(window._is_dirty())
        self.assertTrue(window.autosave_timer.isActive())
        self.assertEqual(window.autosave_seconds.minimum(), 31)
        window.open_project(path)
        self.wait_until(lambda: (window.project_worker is None and window._pending_project is None and window.project_path == path) or self.warning_mock.called)
        self.assertFalse(self.warning_mock.called, self.warning_mock.call_args)
        # All playback and export now use the extracted video, independent of
        # the original source location.
        source.unlink()
        self.assertNotEqual(window.info.path, source)
        self.assertEqual(window.info.path.read_bytes(), self.source.read_bytes())
        self.assertEqual(window._project_state(), expected)
        restored = window.cards[1]
        self.assertTrue(restored.fade_in.isChecked())
        self.assertTrue(restored.fade_out.isChecked())
        self.assertEqual(restored.fade_out_time.value(), .4)
        self.assertEqual(restored.volume_level.value(), 40)
        self.assertTrue(window.cards[0].mute_trim.isChecked())
        self.assertFalse(window._is_dirty())
        worker = ExportWorker(window.info, [card.trim for card in window.cards], ExportPreset.WEB,
                              Path(self.test_directory.name) / "exported", self.ffmpeg, False, combined=True)
        completed, failed = [], []
        worker.completed.connect(completed.extend)
        worker.failed.connect(failed.append)
        worker.run()
        self.assertFalse(failed, failed)
        self.assertEqual(len(completed), 1)
        extracted_directory = window.info.path.parent
        window._close_approved = True
        window.close()
        self.app.processEvents()
        self.assertFalse(extracted_directory.exists(), (window._closing, window.statusBar().currentMessage(),
                         [(type(w).__name__, w.isRunning()) for w in window._workers], list(extracted_directory.iterdir()) if extracted_directory.exists() else []))

    def test_autosave_snapshot_keeps_edits_made_during_save_dirty(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        window.player.setSource(QUrl())
        path = self.save_current_project()
        window.cards[0].volume_enabled.setChecked(True)
        window.cards[0].volume_level.setValue(20)
        window._autosave()
        window.cards[0].volume_level.setValue(30)
        self.wait_until(lambda: window.project_worker is None)
        self.assertTrue(window._is_dirty())
        state, _, directory = load_project(path)
        directory.cleanup()
        self.assertEqual(state["trims"][0]["volume"], .2)
        window._autosave()
        self.wait_until(lambda: window.project_worker is None)
        self.assertFalse(window._is_dirty())

    def test_restore_uses_latest_modified_project_and_respects_checkbox(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        first = self.save_current_project("first.cliplet")
        second = Path(self.test_directory.name) / "second.cliplet"
        save_project(second, window.info.path, window._project_state())
        window._remember_project(second)
        timestamp = time.time() + 10
        os.utime(first, (timestamp, timestamp))
        other = MainWindow(settings=window.settings)
        try:
            with patch.object(other, "open_project") as opened:
                other.restore_last_project()
                opened.assert_not_called()
                other.restore_checkbox.setChecked(True)
                other.restore_last_project()
                opened.assert_called_once_with(first)
            self.assertTrue(window.settings.value("restore_on_load", False, type=bool))
        finally:
            self.finish_widget(other)

    def test_exit_cancel_closes_without_saving(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        with patch("video_trimmer.ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Cancel):
            window.close()
            self.wait_until(lambda: window._closing)
        self.assertFalse(window.isVisible())
        self.assertIsNone(window.project_path)

    def test_exit_cancel_save_dialog_closes_without_saving(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        with patch("video_trimmer.ui.QMessageBox.question", return_value=QMessageBox.StandardButton.Save), patch("video_trimmer.ui.QFileDialog.getSaveFileName", return_value=("", "")):
            window.close()
            self.wait_until(lambda: window._closing)
        self.assertFalse(window.isVisible())
        self.assertIsNone(window.project_path)

    def test_save_on_exit(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        path = self.save_current_project()
        window.cards[0].mute_trim.setChecked(True)
        window.save_exit_checkbox.setChecked(True)
        with patch("video_trimmer.ui.QMessageBox.question") as prompt:
            window.close()
            self.wait_until(lambda: window._closing)
            prompt.assert_not_called()
        state, _, directory = load_project(path)
        directory.cleanup()
        self.assertTrue(state["trims"][0]["muted"])

    def test_save_failure_does_not_exit_or_mark_project_clean(self):
        window = self.window
        window.open_path(self.source)
        self.wait_until(lambda: window.info is not None)
        self.save_current_project()
        window.cards[0].mute_trim.setChecked(True)
        window.save_exit_checkbox.setChecked(True)
        with patch("video_trimmer.projects.save_project", side_effect=OSError("Drive unavailable")), patch("video_trimmer.ui.QMessageBox.warning") as warning:
            window.close()
            self.wait_until(lambda: window.project_worker is None)
            warning.assert_called_once()
        self.assertFalse(window._closing)
        self.assertTrue(window._is_dirty())
        self.assertTrue(window.isVisible())

    def test_closing_during_probe_rejects_queued_source_ready(self):
        window = self.window
        window.open_path(self.source)
        pending_generation = window._generation
        window.close()
        window._source_ready(info_for(self.source), pending_generation)
        self.assertIsNone(window.info)
        self.assertFalse(window.fade_timer.isActive())
        self.assertTrue(all(not worker.isRunning() for worker in window._workers))


if __name__ == "__main__":
    unittest.main()
