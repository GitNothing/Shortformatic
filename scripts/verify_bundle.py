"""Run the packaged application's hidden self-check without development PATHs."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main(bundle_dir: Path | None = None) -> None:
    executable = (bundle_dir or ROOT / "dist" / "Shortformatic").resolve() / "Shortformatic.exe"
    if not executable.is_file():
        raise RuntimeError("Build dist/Shortformatic/Shortformatic.exe first.")
    report = ROOT / "build" / "bundle-smoke.json"
    report.parent.mkdir(exist_ok=True)
    report.unlink(missing_ok=True)
    sample = report.parent / "bundle-smoke-source.mp4"
    environment = dict(os.environ)
    system_root = Path(environment.get("SystemRoot", r"C:\Windows"))
    environment["PATH"] = os.pathsep.join((str(system_root / "System32"), str(system_root)))
    for key in ("PYTHONHOME", "PYTHONPATH", "QT_PLUGIN_PATH", "QML2_IMPORT_PATH"):
        environment.pop(key, None)
    ffmpeg = executable.parent / "_internal" / "ffmpeg" / "bin" / "ffmpeg.exe"
    # Use the packaged encoder to produce a small video + audio fixture, then
    # require a decoded Qt frame using only the packaged playback libraries.
    generated = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
         "-f", "lavfi", "-i", "testsrc=size=160x90:rate=24",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
         "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
         "-shortest", str(sample)],
        env=environment, capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if generated.returncode:
        raise RuntimeError(f"Bundled FFmpeg could not create test media: {generated.stderr[-3000:]}")
    result = subprocess.run(
        [str(executable), "--smoke-test", str(report), str(sample)], cwd=executable.parent,
        env=environment, timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode or not report.is_file():
        raise RuntimeError(f"Packaged application self-check failed (exit {result.returncode}).")
    data = json.loads(report.read_text(encoding="utf-8"))
    if not data.get("ok"):
        raise RuntimeError(f"Packaged application self-check failed: {data}")
    if data.get("decoded_frame") != [160, 90]:
        raise RuntimeError(f"Packaged Qt Multimedia did not decode the test video: {data}")
    if not data.get("project_roundtrip"):
        raise RuntimeError(f"Packaged project save/load did not pass: {data}")
    print("Packaged Qt decoded H.264 media and both bundled FFmpeg tools passed the isolated PATH check.")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"Bundle verification failed: {error}", file=sys.stderr)
        raise SystemExit(1)
