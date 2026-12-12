"""FFprobe metadata and bounded, cancellable background media jobs.

No worker reads the source video into memory. Thumbnails are decoded one at a
time, and the UI can share the resulting images between every timeline.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from fractions import Fraction

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QImage

from .models import VideoInfo


def find_tools() -> tuple[Path, Path]:
    """Prefer the packaged toolchain; allow PATH tools during development."""
    roots = [Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))]
    if getattr(sys, "frozen", False):
        roots.insert(0, Path(sys.executable).resolve().parent)
    roots.append(Path(__file__).resolve().parent.parent)
    for root in roots:
        for directory in (root / "ffmpeg" / "bin", root / "tools", root / "tools" / "ffmpeg" / "bin", root):
            suffix = ".exe" if os.name == "nt" else ""
            ffmpeg, ffprobe = directory / f"ffmpeg{suffix}", directory / f"ffprobe{suffix}"
            if ffmpeg.is_file() and ffprobe.is_file():
                return ffmpeg, ffprobe
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ffmpeg and ffprobe:
        return Path(ffmpeg), Path(ffprobe)
    raise RuntimeError(
        "FFmpeg and FFprobe were not found. Use the complete Windows release, "
        "or run build.bat to fetch and bundle both tools. For development, put "
        "both executables in tools/ or add them to PATH."
    )


def _number(value, default: float = 0.0) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError, OverflowError):
        return default


def _integer(value, default: int = 0) -> int:
    return int(_number(value, default))


def _rational(value, default: float = 0.0) -> float:
    try:
        number = float(Fraction(str(value)))
        return number if math.isfinite(number) else default
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        return default


def _bit_depth(stream: dict) -> int:
    explicit = _integer(stream.get("bits_per_raw_sample"))
    if explicit:
        return explicit
    pixel_format = stream.get("pix_fmt", "")
    match = re.search(r"(?:p|gray|xyz|yuva?\d*)(9|10|12|14|16)(?:le|be)?$", pixel_format)
    if match:
        return int(match.group(1))
    if pixel_format.startswith(("p010", "p210", "p410")):
        return 10
    if pixel_format.startswith(("p012", "p212", "p412")):
        return 12
    if pixel_format.startswith(("p016", "p216", "p416", "rgb48", "rgba64", "gbrpf32")):
        return 16 if "f32" not in pixel_format else 32
    return 8


def parse_hdr_metadata(side_data: list[dict]) -> dict:
    """Translate static HDR metadata to the integer units used by x265."""
    result: dict = {}
    for side in side_data:
        kind = side.get("side_data_type", "").lower()
        if "mastering display" in kind:
            result["mastering_display"] = dict(side)
            chroma = ("green_x", "green_y", "blue_x", "blue_y", "red_x", "red_y", "white_point_x", "white_point_y")
            if all(key in side for key in (*chroma, "min_luminance", "max_luminance")):
                values = [round(_rational(side[key]) * 50000) for key in chroma]
                maximum = round(_rational(side["max_luminance"]) * 10000)
                minimum = round(_rational(side["min_luminance"]) * 10000)
                result["master_display"] = (
                    f"G({values[0]},{values[1]})B({values[2]},{values[3]})"
                    f"R({values[4]},{values[5]})WP({values[6]},{values[7]})L({maximum},{minimum})"
                )
        elif "content light" in kind:
            result["content_light"] = dict(side)
            maximum = side.get("max_content", side.get("max_content_light_level"))
            average = side.get("max_average", side.get("max_pic_average_light_level"))
            if maximum is not None and average is not None:
                result["max_cll"] = f"{_integer(maximum)},{_integer(average)}"
        elif "dovi" in kind or "dolby" in kind:
            result["dolby_vision"] = dict(side)
            result["dynamic_hdr"] = True
        elif "hdr dynamic" in kind or "smpte2094" in kind:
            result["dynamic_hdr"] = True
    return result


def parse_probe_data(path: Path, data: dict) -> VideoInfo:
    """Parse FFprobe JSON independently of the worker for easy validation."""
    streams = data.get("streams", [])
    video = next((stream for stream in streams if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")), None)
    if video is None:
        raise ValueError("This file does not contain a playable video stream.")
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    # Apple spatial recordings can include an APAC alternate alongside normal
    # audio. Use the normal tracks for processing; our bundled decoder cannot
    # decode APAC. Full Original stream copy can still preserve every stream.
    compatible_audio = [stream for stream in audio_streams if stream.get("codec_name") != "apple_apac"]
    selected_audio = compatible_audio or audio_streams
    audio = next(iter(selected_audio), {})
    container = data.get("format", {})
    duration = _number(container.get("duration")) or _number(video.get("duration"))
    if not duration:
        duration = _number(video.get("duration_ts")) * _rational(video.get("time_base"))
    if duration <= 0:
        raise ValueError("The video duration could not be determined. Choose a local, complete video file.")
    fps_text = video.get("avg_frame_rate", "0/0")
    fps = _rational(fps_text)
    if fps <= 0:
        fps_text = video.get("r_frame_rate", "0/0")
        fps = _rational(fps_text)
    rotation = _integer(video.get("tags", {}).get("rotate"))
    for side in video.get("side_data_list", []):
        if "rotation" in side:
            rotation = _integer(side["rotation"])
    width, height = _integer(video.get("width")), _integer(video.get("height"))
    if width <= 0 or height <= 0:
        raise ValueError("The video dimensions could not be determined.")
    size = _integer(container.get("size"))
    if not size:
        try:
            size = path.stat().st_size
        except OSError:
            pass
    bit_rate = _integer(container.get("bit_rate")) or round(size * 8 / duration)
    side_data = list(video.get("side_data_list", []))
    for frame in data.get("frames", []):
        side_data.extend(frame.get("side_data_list", []))
    return VideoInfo(
        path=Path(path), duration=duration, width=width, height=height, fps=fps,
        fps_text=str(fps_text), video_codec=video.get("codec_name", "unknown"),
        audio_codec=audio.get("codec_name", ""), bit_rate=bit_rate, file_size=size,
        format_name=container.get("format_name", path.suffix.lstrip(".")).split(",")[0],
        pixel_format=video.get("pix_fmt", ""), bit_depth=_bit_depth(video),
        color_space=video.get("color_space", ""), color_transfer=video.get("color_transfer", ""),
        color_primaries=video.get("color_primaries", ""), color_range=video.get("color_range", ""),
        rotation=rotation % 360, has_audio=bool(audio), audio_channels=_integer(audio.get("channels")),
        keyframes=[0.0, duration], hdr_metadata=parse_hdr_metadata(side_data),
        video_bit_rate=_integer(video.get("bit_rate")), audio_bit_rate=_integer(audio.get("bit_rate")),
        audio_sample_rate=_integer(audio.get("sample_rate")),
        audio_stream_count=len(selected_audio),
        audio_stream_indexes=[_integer(stream.get("index"), streams.index(stream)) for stream in selected_audio],
        omitted_audio_stream_indexes=[_integer(stream.get("index"), streams.index(stream)) for stream in audio_streams if stream not in selected_audio],
        sample_aspect_ratio=video.get("sample_aspect_ratio", "1:1"),
        start_time=_number(container.get("start_time"), _number(video.get("start_time"))),
        video_stream_index=_integer(video.get("index"), streams.index(video)),
    )


class _Cancelled(Exception):
    pass


class _ProcessWorker(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancelled = threading.Event()
        self._process_lock = threading.Lock()
        self._process: subprocess.Popen | None = None

    def cancel(self) -> None:
        self._cancelled.set()
        self.requestInterruption()
        with self._process_lock:
            if self._process is not None and self._process.poll() is None:
                try:
                    self._process.kill()
                except OSError:
                    pass

    stop = cancel

    def _start(self, command: list[str], *, stderr=subprocess.PIPE) -> subprocess.Popen:
        if self._cancelled.is_set():
            raise _Cancelled()
        with self._process_lock:
            if self._cancelled.is_set():
                raise _Cancelled()
            self._process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return self._process

    def _command(self, command: list[str], timeout: float = 60.0) -> bytes:
        process = self._start(command)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise RuntimeError("Video processing timed out. The file may be damaged or unavailable.") from None
        finally:
            with self._process_lock:
                self._process = None
        if self._cancelled.is_set():
            raise _Cancelled()
        if process.returncode:
            error = stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(error[-1500:] or "The video could not be read.")
        return stdout


class ProbeWorker(_ProcessWorker):
    ready = Signal(object)
    failed = Signal(str)

    def __init__(self, path: Path, ffprobe: Path, parent=None):
        super().__init__(parent)
        self.path, self.ffprobe = Path(path), Path(ffprobe)

    def run(self) -> None:
        try:
            raw = self._command([
                str(self.ffprobe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(self.path),
            ])
            data = json.loads(raw)
            # Static HDR metadata is often stored in the first decoded frame,
            # rather than in the stream header. Read a bounded packet interval.
            video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")), {})
            if video.get("color_transfer") in {"smpte2084", "arib-std-b67"}:
                try:
                    frame_data = self._command([
                        str(self.ffprobe), "-v", "error", "-select_streams", str(video.get("index", 0)),
                        "-read_intervals", "%+#32", "-show_frames", "-of", "json", str(self.path),
                    ], timeout=30)
                    data["frames"] = json.loads(frame_data).get("frames", [])
                except _Cancelled:
                    raise
                except (RuntimeError, ValueError):
                    pass
            if not self._cancelled.is_set():
                self.ready.emit(parse_probe_data(self.path, data))
        except _Cancelled:
            pass
        except Exception as error:
            if not self._cancelled.is_set():
                self.failed.emit(str(error))


class KeyframeWorker(_ProcessWorker):
    """Optional background scan. Preview and thumbnails never wait for this."""

    ready = Signal(list)
    failed = Signal(str)

    def __init__(self, info: VideoInfo, ffprobe: Path, parent=None):
        super().__init__(parent)
        self.info, self.ffprobe = info, Path(ffprobe)

    def run(self) -> None:
        process = None
        error_log = tempfile.TemporaryFile()
        try:
            process = self._start([
                str(self.ffprobe), "-v", "error", "-select_streams", str(self.info.video_stream_index), "-skip_frame", "nokey",
                "-show_frames", "-show_entries", "frame=best_effort_timestamp_time", "-of", "csv=p=0", str(self.info.path),
            ], stderr=error_log)
            points = {0.0, self.info.duration}
            for line in process.stdout:
                if self._cancelled.is_set():
                    raise _Cancelled()
                raw_value = _number(line.decode("utf-8", errors="replace").split(",")[0], float("nan"))
                value = raw_value - self.info.start_time
                if math.isfinite(value) and 0 <= value <= self.info.duration:
                    points.add(value)
            process.wait()
            error_log.seek(max(0, error_log.tell() - 1500))
            stderr = error_log.read(1500)
            if self._cancelled.is_set():
                raise _Cancelled()
            if process.returncode:
                raise RuntimeError(stderr.decode("utf-8", errors="replace")[-1000:])
            self.ready.emit(sorted(points))
        except _Cancelled:
            pass
        except Exception as error:
            if not self._cancelled.is_set():
                self.failed.emit(str(error))
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait()
                if process.stdout:
                    process.stdout.close()
                if process.stderr:
                    process.stderr.close()
            error_log.close()
            with self._process_lock:
                self._process = None


class ThumbnailWorker(_ProcessWorker):
    thumbnail = Signal(int, QImage)
    completed = Signal()
    failed = Signal(str)

    def __init__(self, info: VideoInfo, ffmpeg: Path, count: int = 16, parent=None):
        super().__init__(parent)
        self.info, self.ffmpeg = info, Path(ffmpeg)
        self.count = max(1, min(int(count), 64))

    def run(self) -> None:
        try:
            for index in range(self.count):
                timestamp = (index + 0.5) / self.count * self.info.duration
                thumbnail_filter = "scale=240:136:force_original_aspect_ratio=decrease:force_divisible_by=2,setsar=1,pad=240:136:(ow-iw)/2:(oh-ih)/2"
                if self.info.is_hdr:
                    thumbnail_filter = (
                        thumbnail_filter + ",zscale=t=linear:npl=100,format=gbrpf32le,"
                        "tonemap=tonemap=mobius:desat=0,"
                        "zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p"
                    )
                raw = self._command([
                    str(self.ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin",
                    "-ss", f"{timestamp:.6f}", "-i", str(self.info.path), "-map", f"0:{self.info.video_stream_index}",
                    "-frames:v", "1", "-vf", thumbnail_filter, "-an", "-sn", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1",
                ], timeout=45)
                image = QImage.fromData(raw)
                if image.isNull():
                    raise RuntimeError("A timeline thumbnail could not be decoded.")
                if self._cancelled.is_set():
                    raise _Cancelled()
                self.thumbnail.emit(index, image.copy())
            self.completed.emit()
        except _Cancelled:
            pass
        except Exception as error:
            if not self._cancelled.is_set():
                self.failed.emit(str(error))
