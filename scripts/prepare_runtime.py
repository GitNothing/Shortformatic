"""Stage self-contained FFmpeg tools and notices for development and PyInstaller.

Prefer a caller-supplied FFMPEG_DIR, the already staged tools, or a PATH install.
If none is available, download Gyan's static essentials release over HTTPS and
verify the distributor's SHA-256 before extracting. Never execute downloaded code
until verification succeeds. Only project-owned staging files are written.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TARGET = ROOT / "tools" / "ffmpeg"
DOWNLOAD_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"


def sha256(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(block)
    return result.hexdigest()


def tool_pair(folder: Path) -> tuple[Path, Path] | None:
    for candidate in (folder, folder / "bin"):
        ffmpeg, ffprobe = candidate / "ffmpeg.exe", candidate / "ffprobe.exe"
        if ffmpeg.is_file() and ffprobe.is_file():
            return ffmpeg.resolve(), ffprobe.resolve()
    return None


def discover() -> tuple[Path, Path] | None:
    override = os.environ.get("FFMPEG_DIR")
    if override:
        pair = tool_pair(Path(override))
        if not pair:
            raise RuntimeError("FFMPEG_DIR must contain ffmpeg.exe and ffprobe.exe (or a bin folder).")
        return pair
    pair = tool_pair(TARGET)
    if pair:
        return pair
    path_tool = shutil.which("ffmpeg.exe")
    if path_tool:
        return tool_pair(Path(path_tool).resolve().parent)
    return None


def download() -> tuple[Path, Path]:
    cache = ROOT / ".build-cache"
    cache.mkdir(exist_ok=True)
    archive = cache / "ffmpeg-release-essentials.zip"
    print("Downloading FFmpeg static essentials build and SHA-256 from gyan.dev...", flush=True)
    with urllib.request.urlopen(DOWNLOAD_URL + ".sha256", timeout=60) as response:
        checksum = response.read(4096).decode("ascii")
    match = re.search(r"\b[0-9a-fA-F]{64}\b", checksum)
    if not match:
        raise RuntimeError("The distributor did not return a valid SHA-256 checksum.")
    expected = match.group().lower()
    if not archive.is_file() or sha256(archive) != expected:
        partial = archive.with_suffix(".zip.part")
        with urllib.request.urlopen(DOWNLOAD_URL, timeout=120) as response, partial.open("wb") as output:
            shutil.copyfileobj(response, output, 1024 * 1024)
        if sha256(partial) != expected:
            partial.unlink(missing_ok=True)
            raise RuntimeError("FFmpeg download checksum mismatch; no tools were executed.")
        partial.replace(archive)
    extracted = cache / ("ffmpeg-" + expected[:16])
    extracted.mkdir(exist_ok=True)
    base = extracted.resolve()
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.infolist():
            destination = (base / member.filename).resolve()
            if not destination.is_relative_to(base):
                raise RuntimeError("Unsafe path in FFmpeg archive.")
        bundle.extractall(extracted)
    for ffmpeg in extracted.rglob("ffmpeg.exe"):
        pair = tool_pair(ffmpeg.parent)
        if pair:
            return pair
    raise RuntimeError("FFmpeg archive did not contain both required executables.")


def copy_if_different(source: Path, destination: Path) -> None:
    if source.resolve() != destination.resolve():
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def stage() -> None:
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise RuntimeError("Build Shortformatic with 64-bit Python on Windows.")
    ffmpeg, ffprobe = discover() or download()
    bin_dir = TARGET / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    for executable in (ffmpeg, ffprobe):
        copy_if_different(executable, bin_dir / executable.name)
    # Shared builds need their adjacent runtime libraries too; Gyan builds are static.
    for library in ffmpeg.parent.glob("*.dll"):
        copy_if_different(library, bin_dir / library.name)
    notices = TARGET / "licenses"
    notices.mkdir(exist_ok=True)
    staged_pair = ffmpeg.parent.resolve() == bin_dir.resolve()
    found_license = staged_pair and (any(notices.glob("*LICENSE*")) or any(notices.glob("*COPYING*")))
    for parent in (ffmpeg.parent, ffmpeg.parent.parent):
        for pattern in ("LICENSE*", "COPYING*", "README*"):
            for notice in parent.glob(pattern):
                if notice.is_file():
                    copy_if_different(notice, notices / notice.name)
                    found_license = found_license or notice.name.upper().startswith(("LICENSE", "COPYING"))
        source_licenses = parent / "licenses"
        if source_licenses.is_dir() and source_licenses.resolve() != notices.resolve():
            shutil.copytree(source_licenses, notices, dirs_exist_ok=True)
            found_license = True
    if not found_license:
        raise RuntimeError("FFmpeg's license was not found beside the executables. Set FFMPEG_DIR to the complete extracted distribution, including its LICENSE, and rebuild.")
    versions = {}
    for name in ("ffmpeg", "ffprobe"):
        executable = bin_dir / (name + ".exe")
        result = subprocess.run([str(executable), "-version"], capture_output=True, text=True, check=True)
        versions[name] = {"version": result.stdout.splitlines()[0], "sha256": sha256(executable)}
    (TARGET / "runtime-manifest.json").write_text(json.dumps(versions, indent=2) + "\n", encoding="utf-8")
    print("FFmpeg and FFprobe staged in tools/ffmpeg/bin.", flush=True)


if __name__ == "__main__":
    try:
        stage()
    except Exception as error:
        print(f"Runtime setup failed: {error}", file=sys.stderr)
        raise SystemExit(1)
