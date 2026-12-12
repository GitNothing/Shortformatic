# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
import importlib.metadata
import sys
import PySide6

root = Path(SPECPATH)
qt_dir = Path(PySide6.__file__).resolve().parent
tool_dir = root / "tools" / "ffmpeg"
if not (tool_dir / "bin" / "ffmpeg.exe").is_file() or not (tool_dir / "bin" / "ffprobe.exe").is_file():
    raise SystemExit("Run scripts/prepare_runtime.py before PyInstaller, or use build.bat.")

binaries = [(str(path), "ffmpeg/bin") for path in (tool_dir / "bin").iterdir() if path.suffix.lower() in {".exe", ".dll"}]
# Qt Multimedia's FFmpeg backend loads these dynamically; keep their layout.
for pattern in ("avcodec-*.dll", "avformat-*.dll", "avutil-*.dll", "swresample-*.dll", "swscale-*.dll"):
    binaries.extend((str(path), "PySide6") for path in qt_dir.glob(pattern))
for path in (qt_dir / "plugins" / "multimedia").glob("*.dll"):
    binaries.append((str(path), "PySide6/plugins/multimedia"))

datas = [(str(root / "README.md"), "."), (str(root / "THIRD_PARTY_NOTICES.md"), "."), (str(tool_dir / "licenses"), "ffmpeg/licenses"), (str(tool_dir / "runtime-manifest.json"), "ffmpeg")]
datas.append((str(root / "assets" / "shortformatic.png"), "assets"))
if (root / "third_party" / "qt-licenses").is_dir():
    datas.append((str(root / "third_party" / "qt-licenses"), "third-party-licenses/Qt"))
python_license = Path(sys.base_prefix) / "LICENSE.txt"
if python_license.is_file():
    datas.append((str(python_license), "third-party-licenses/Python"))
for package in ("PySide6_Essentials", "PySide6_Addons", "shiboken6"):
    distribution = importlib.metadata.distribution(package)
    for entry in distribution.files or []:
        path = Path(distribution.locate_file(entry))
        if path.is_file() and "licenses" in entry.parts:
            datas.append((str(path), "third-party-licenses/" + package + "/" + "/".join(entry.parts[2:-1])))

a = Analysis(
    [str(root / "main.py")],
    pathex=[str(root)],
    binaries=binaries,
    datas=datas,
    hiddenimports=["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtOpenGL", "PySide6.QtOpenGLWidgets"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "PyQt5", "PyQt6"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Shortformatic", debug=False, bootloader_ignore_signals=False, strip=False, upx=False, console=False, disable_windowed_traceback=False, icon=str(root / "assets" / "shortformatic.ico"))
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="Shortformatic")
