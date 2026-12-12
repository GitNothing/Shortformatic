"""Desktop entry point (also used by the packaged application)."""

import os
import sys

# Qt's FFmpeg backend keeps playback support consistent on Windows.
os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from video_trimmer.ui import MainWindow


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Shortformatic")
    app.setOrganizationName("Shortformatic")
    app.setStyle("Fusion")
    window = MainWindow()
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--smoke-test":
        # Release validation uses exactly the packaged imports and tool lookup.
        import json
        from pathlib import Path
        import subprocess
        from video_trimmer.media import find_tools

        result = {"ok": False}
        finished = False

        def finish(error=None):
            nonlocal finished
            if finished:
                return
            finished = True
            result["ok"] = error is None
            if error:
                result["error"] = str(error)
            Path(sys.argv[2]).write_text(json.dumps(result, indent=2), encoding="utf-8")
            window.close()
            app.exit(0 if result["ok"] else 1)

        def frame_ready(frame):
            if frame.isValid():
                result["decoded_frame"] = [frame.width(), frame.height()]
                finish()

        def check_bundle():
            try:
                ffmpeg, ffprobe = find_tools()
                versions = {}
                for tool in (ffmpeg, ffprobe):
                    process = subprocess.run([str(tool), "-version"], capture_output=True,
                                             text=True, timeout=15,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    process.check_returncode()
                    versions[tool.stem] = process.stdout.splitlines()[0]
                result.update(tools=versions,
                              multimedia=window.player.metaObject().className())
                if len(sys.argv) == 4:
                    from dataclasses import asdict
                    from video_trimmer.models import ExportPreset, TrimRange
                    from video_trimmer.projects import save_project, load_project
                    sample = Path(sys.argv[3]).resolve()
                    project = Path(sys.argv[2]).resolve().parent / "bundle-smoke-project.shortformatic"
                    state = {"version": 1, "source_name": sample.name,
                             "preset": ExportPreset.ORIGINAL.value,
                             "trims": [asdict(TrimRange("smoke", 0, .5, "smoke"))]}
                    save_project(project, sample, state)
                    restored, extracted, directory = load_project(project)
                    try:
                        if restored != state or extracted.read_bytes() != sample.read_bytes():
                            raise RuntimeError("Packaged project storage did not preserve the video and trims.")
                        result["project_roundtrip"] = True
                    finally:
                        directory.cleanup()
                        project.unlink(missing_ok=True)
                    from PySide6.QtCore import QUrl
                    window.audio.setMuted(True)
                    window.video.item.videoSink().videoFrameChanged.connect(frame_ready)
                    window.player.setSource(QUrl.fromLocalFile(str(Path(sys.argv[3]).resolve())))
                    window.player.play()
                    QTimer.singleShot(15000, lambda: finish("Qt could not decode a video frame within 15 seconds."))
                else:
                    finish()
            except Exception as exc:
                finish(exc)

        QTimer.singleShot(100, check_bundle)
        return app.exec()
    window.show()
    if len(sys.argv) > 1:
        window.open_path(sys.argv[1])
    else:
        QTimer.singleShot(0, window.restore_last_project)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
