"""Export planning and background FFmpeg execution.

All FFmpeg writes go into a private temporary directory. Finished clips are
published with exclusive creation, so a source or existing file is never replaced.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
import errno
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
from typing import Iterable

from PySide6.QtCore import QThread, Signal

from .models import ExportPreset, TrimRange, VideoInfo


CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
_ORIGINAL_ENCODERS = {
    "h264": "libx264", "hevc": "libx265", "mpeg4": "mpeg4",
    "mpeg2video": "mpeg2video", "prores": "prores_ks", "ffv1": "ffv1",
    "vp9": "libvpx-vp9", "vp8": "libvpx", "av1": "libsvtav1",
    "mjpeg": "mjpeg", "huffyuv": "huffyuv", "dnxhd": "dnxhd",
}
_FADE_AUDIO_ENCODERS = {
    "aac": "aac", "mp3": "libmp3lame", "opus": "libopus",
    "vorbis": "libvorbis", "flac": "flac", "alac": "alac",
    "ac3": "ac3", "eac3": "eac3", "pcm_s16le": "pcm_s16le",
    "pcm_s24le": "pcm_s24le", "pcm_s32le": "pcm_s32le",
    "pcm_f32le": "pcm_f32le", "pcm_f64le": "pcm_f64le",
}


@dataclass(frozen=True)
class ExportPlan:
    extension: str
    reencode: bool
    explanation: str
    estimated_bytes: int | None
    preset: ExportPreset
    video_encoder: str
    audio_encoder: str
    tone_map: bool = False


def _is_hdr(info: VideoInfo) -> bool:
    return info.color_transfer in _HDR_TRANSFERS


def _at_keyframe(info: VideoInfo, timestamp: float) -> bool:
    # A generous half-frame tolerance can shift a cut by a frame. Only accept
    # timestamp rounding noise; every other requested boundary is re-encoded.
    tolerance = 0.00005
    if abs(timestamp) <= tolerance or abs(timestamp - info.duration) <= tolerance:
        return True
    return any(abs(timestamp - key) <= tolerance for key in info.keyframes)


def _source_extension(info: VideoInfo) -> str:
    suffix = info.path.suffix.lower()
    if suffix in {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".ts", ".m2ts"}:
        return suffix
    return {"matroska": ".mkv", "avi": ".avi", "mpegts": ".ts", "webm": ".webm"}.get(
        info.format_name.split(",")[0], ".mp4"
    )


def _plan_export(
    info: VideoInfo,
    trim: TrimRange,
    preset: ExportPreset,
    ffmpeg: Path | None = None,
    prefer_hardware: bool = True,
) -> ExportPlan:
    """Cheap, side-effect-free plan suitable for live UI updates.

    Encoder/filter support and actual hardware availability are checked by the
    worker, never from the GUI thread.
    """
    if trim.start < 0 or trim.end > info.duration + 0.001 or trim.duration <= 0:
        raise ValueError("Trim times must describe a positive range within the source video.")
    if (trim.fade_in and trim.fade_in_duration <= 0) or (trim.fade_out and trim.fade_out_duration <= 0):
        raise ValueError("Enabled fades must have a positive duration.")
    fades = trim.fade_in or trim.fade_out
    if trim.volume_enabled and (not math.isfinite(trim.volume) or not 0 <= trim.volume <= 1):
        raise ValueError("Trim volume must be between 0% and 100%.")
    audio_effects = info.has_audio and (fades or trim.effective_volume != 1)
    if preset == ExportPreset.ORIGINAL:
        extension = _source_extension(info)
        copy = not fades and _at_keyframe(info, trim.start) and _at_keyframe(info, trim.end)
        estimate = int((info.bit_rate / 8 if info.bit_rate else info.file_size / max(info.duration, 0.001)) * trim.duration)
        if copy:
            if audio_effects:
                audio = _FADE_AUDIO_ENCODERS.get(info.audio_codec, "aac")
                return ExportPlan(extension, False, "Stream copy video · audio re-encoded for trim volume/mute", estimate, preset, "copy", audio)
            return ExportPlan(extension, False, "Stream copy · original streams, no quality loss", estimate, preset, "copy", "copy")
        encoder = _ORIGINAL_ENCODERS.get(info.video_codec, "libx265" if _is_hdr(info) else "libx264")
        audio = _FADE_AUDIO_ENCODERS.get(info.audio_codec, "aac") if audio_effects else "copy"
        reasons = "Fade effects" if fades else "Frame-accurate boundaries"
        note = f"{reasons} require re-encoding · source resolution and timing preserved"
        if info.video_codec not in _ORIGINAL_ENCODERS:
            note += " · source codec unavailable; " + ("HEVC" if _is_hdr(info) else "H.264") + " used"
        if audio_effects and info.audio_codec not in _FADE_AUDIO_ENCODERS:
            note += " · audio converted to AAC"
        # Encoding bitrate is quality driven; an exact estimate would mislead.
        return ExportPlan(extension, True, note, None, preset, encoder, audio)
    if preset == ExportPreset.STORAGE:
        return ExportPlan(".mp4", True, "Re-encode · HEVC, near-lossless quality, slow compression", None, preset, "libx265", "copy" if info.audio_codec in {"aac", "alac"} and not audio_effects else "aac")
    if preset == ExportPreset.WEB:
        note = "Re-encode · H.264 + AAC, MP4 fast start"
        if _is_hdr(info):
            note += " · HDR tone-mapped to SDR"
        return ExportPlan(".mp4", True, note, None, preset, "libx264", "aac", _is_hdr(info))
    raise ValueError(f"Unknown export preset: {preset}")


def plan_export(info: VideoInfo, trim: TrimRange, preset: ExportPreset,
                ffmpeg: Path | None = None, prefer_hardware: bool = True) -> ExportPlan:
    plan = _plan_export(info, trim, preset, ffmpeg, prefer_hardware)
    if info.omitted_audio_stream_indexes and (plan.reencode or plan.audio_encoder != "copy"):
        plan = replace(plan, explanation=plan.explanation + " · standard audio retained; Apple APAC spatial alternate omitted")
    return plan


def _audio_maps(info: VideoInfo) -> list[str]:
    if info.audio_stream_indexes is None:
        return ["-map", "0:a?"]
    return [item for index in info.audio_stream_indexes for item in ("-map", f"0:{index}")]


def _number(value: float) -> str:
    return f"{value:.9f}".rstrip("0").rstrip(".") or "0"


def _color_args(info: VideoInfo, tone_map: bool) -> list[str]:
    if tone_map:
        return ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    args: list[str] = []
    for flag, value in (("-color_primaries", info.color_primaries), ("-color_trc", info.color_transfer), ("-colorspace", info.color_space), ("-color_range", info.color_range)):
        if value and value not in {"unknown", "unspecified", "reserved", "N/A"}:
            args += [flag, value]
    return args


def _x265_hdr_params(info: VideoInfo) -> list[str]:
    """Only pass measured source metadata; never invent mastering luminance."""
    metadata = getattr(info, "hdr_metadata", {}) or {}
    params: list[str] = []
    for key, value in (("colorprim", info.color_primaries), ("transfer", info.color_transfer), ("colormatrix", info.color_space)):
        if value and value not in {"unknown", "unspecified", "reserved", "N/A"}:
            params.append(f"{key}={value}")
    # The probe supplies ready-to-use x265 metadata strings, if present.
    if metadata.get("master_display"):
        params.append(f"master-display={metadata['master_display']}")
    if metadata.get("max_cll"):
        params.append(f"max-cll={metadata['max_cll']}")
    if info.color_transfer == "smpte2084":
        params += ["hdr10=1", "repeat-headers=1"]
    return params


def _video_encoding_args(plan: ExportPlan, info: VideoInfo, encoder: str) -> list[str]:
    args = ["-c:v", encoder]
    if encoder == "libx264":
        args += ["-preset", "medium" if plan.preset == ExportPreset.WEB else "slow", "-crf", "25" if plan.preset == ExportPreset.WEB else "15"]
    elif encoder == "libx265":
        args += ["-preset", "slow", "-crf", "16" if plan.preset == ExportPreset.ORIGINAL else "18"]
        params = _x265_hdr_params(info)
        if params:
            args += ["-x265-params", ":".join(params)]
        if plan.extension in {".mp4", ".mov", ".m4v"}:
            args += ["-tag:v", "hvc1"]
    elif encoder == "h264_nvenc":
        args += ["-preset", "p6", "-rc", "vbr", "-cq", "25", "-b:v", "0"]
    elif encoder == "h264_qsv":
        args += ["-preset", "slow", "-global_quality", "25"]
    elif encoder == "h264_amf":
        args += ["-quality", "quality", "-rc", "cqp", "-qp_i", "23", "-qp_p", "25"]
    elif encoder in {"libvpx-vp9", "libvpx"}:
        args += ["-crf", "15", "-b:v", "0"]
    elif encoder == "libsvtav1":
        args += ["-preset", "4", "-crf", "16"]
    elif encoder == "prores_ks":
        args += ["-profile:v", "4" if "444" in info.pixel_format else "3"]
    elif encoder in {"mpeg4", "mpeg2video", "mjpeg"}:
        args += ["-q:v", "2"]
    elif encoder == "dnxhd" and info.bit_rate:
        args += ["-b:v", str(info.bit_rate)]
    if plan.preset == ExportPreset.WEB:
        args += ["-pix_fmt", "yuv420p"]
    elif info.pixel_format and info.pixel_format != "unknown":
        args += ["-pix_fmt", info.pixel_format]
    elif info.bit_depth > 8:
        args += ["-pix_fmt", "yuv420p10le"]
    return args


def _audio_filters(trim: TrimRange) -> str:
    filters = ["asetpts=PTS-STARTPTS"]
    if trim.effective_volume != 1:
        filters.append(f"volume={_number(trim.effective_volume)}")
    if trim.fade_in:
        filters.append(f"afade=t=in:st=0:d={_number(min(trim.fade_in_duration, trim.duration))}")
    if trim.fade_out:
        duration = min(trim.fade_out_duration, trim.duration)
        filters.append(f"afade=t=out:st={_number(trim.duration - duration)}:d={_number(duration)}")
    return ",".join(filters)


def _audio_quality_args(plan: ExportPlan, info: VideoInfo) -> list[str]:
    if plan.audio_encoder == "aac":
        return ["-b:a", str(max(192000 if plan.preset == ExportPreset.WEB else 256000, info.audio_channels * 64000))]
    if plan.audio_encoder == "libmp3lame":
        return ["-q:a", "0"]
    if plan.audio_encoder == "libopus":
        return ["-b:a", str(max(192000, info.audio_channels * 64000))]
    return []


def build_command(
    plan: ExportPlan,
    info: VideoInfo,
    trim: TrimRange,
    ffmpeg: Path,
    output_path: Path,
    encoder_override: str | None = None,
) -> list[str]:
    """Build a precise trim without scaling, frame-rate conversion, or shell use."""
    if info.has_audio and info.audio_codec == "apple_apac" and plan.audio_encoder != "copy":
        raise ValueError("This video only contains Apple APAC audio, which the bundled FFmpeg cannot decode. Use Original with keyframe cuts and no audio effects for stream copy, or convert the audio to AAC in an editor that supports this recording first.")
    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "warning", "-n"]
    if not plan.reencode:
        args += ["-ss", _number(trim.start), "-i", str(info.path), "-t", _number(trim.duration), "-map", "0", "-c", "copy", "-map_metadata", "0"]
        # -t alone cuts by decode time and can retain trailing B frames whose
        # presentation times are beyond the range. The noise bitstream filter's
        # default amount=0 passes payloads unchanged and drops only those packets.
        # Keep negative decode timestamps: MP4 edit lists then place video at 0
        # instead of delaying its presentation by the B-frame reorder interval.
        args += ["-bsf:v", f"noise=drop=gte(pts*tb\\,{_number(trim.duration)})"]
        if info.has_audio and plan.audio_encoder != "copy":
            for index in info.omitted_audio_stream_indexes:
                args += ["-map", f"-0:{index}"]
            args += ["-c:a", plan.audio_encoder, "-af", _audio_filters(trim)]
            args += _audio_quality_args(plan, info)
    else:
        # Disabling autorotate preserves the encoded resolution and display matrix.
        # Accurate input seeking decodes/discards the leading GOP before encoding.
        args += ["-ss", _number(trim.start), "-noautorotate", "-i", str(info.path), "-t", _number(trim.duration), "-map", f"0:{info.video_stream_index}"]
        args += _audio_maps(info)
        args += ["-map_metadata", "0", "-map_chapters", "-1"]
        video_filters = ["setpts=PTS-STARTPTS"]
        if plan.tone_map:
            # Linear-light conversion plus Hable tone mapping; no dimension change.
            video_filters += ["zscale=t=linear:npl=100", "format=gbrpf32le", "zscale=p=bt709", "tonemap=tonemap=hable:desat=0", "zscale=t=bt709:m=bt709:r=tv", "format=yuv420p"]
            video_filters += [f"sidedata=mode=delete:type={kind}" for kind in ("MASTERING_DISPLAY_METADATA", "CONTENT_LIGHT_LEVEL", "DYNAMIC_HDR_PLUS", "DOVI_RPU_BUFFER", "DOVI_METADATA")]
        elif info.hdr_metadata.get("dynamic_hdr"):
            # Dynamic instructions describe the original encoded frames and
            # must not be attached to newly encoded video. Keep static HDR.
            video_filters += [f"sidedata=mode=delete:type={kind}" for kind in ("DYNAMIC_HDR_PLUS", "DOVI_RPU_BUFFER", "DOVI_METADATA")]
        if trim.fade_in:
            video_filters.append(f"fade=t=in:st=0:d={_number(min(trim.fade_in_duration, trim.duration))}")
        if trim.fade_out:
            duration = min(trim.fade_out_duration, trim.duration)
            video_filters.append(f"fade=t=out:st={_number(trim.duration - duration)}:d={_number(duration)}")
        args += ["-vf", ",".join(video_filters)]
        args += _video_encoding_args(plan, info, encoder_override or plan.video_encoder)
        args += _color_args(info, plan.tone_map)
        args += ["-fps_mode", "passthrough"]
        if info.rotation:
            # -noautorotate carries the original display matrix through the
            # encoder; its matrix also preserves flips that a rotate tag cannot.
            args += ["-metadata:s:v:0", f"rotate={info.rotation}"]
        args += ["-c:a", plan.audio_encoder]
        if plan.audio_encoder != "copy" and info.has_audio:
            args += _audio_quality_args(plan, info)
            args += ["-af", _audio_filters(trim)]
        if plan.extension in {".mp4", ".mov", ".m4v"}:
            args += ["-movflags", "+faststart+use_metadata_tags"]
    args += ["-progress", "pipe:1", "-stats_period", "0.2", "-nostats", str(output_path)]
    return args


def plan_combined_export(info: VideoInfo, trims: list[TrimRange], preset: ExportPreset) -> ExportPlan:
    if not trims:
        raise ValueError("Add at least one trim before exporting.")
    for trim in trims:
        plan_export(info, trim, preset)
    # Concatenation filters require compatible encoded video and audio, even
    # when individual Original ranges would permit stream copying.
    plan = plan_export(info, replace(trims[0], fade_in=True, fade_in_duration=0.5), preset)
    note = "Combined in row order · re-encode with each trim's fades, volume and mute settings"
    if info.omitted_audio_stream_indexes:
        note += " · standard audio retained; Apple APAC spatial alternate omitted"
    return replace(plan, explanation=note, estimated_bytes=None)


def needs_hdr_confirmation(info: VideoInfo, trims: list[TrimRange], preset: ExportPreset, combined: bool = False) -> bool:
    if not info.hdr_metadata.get("dynamic_hdr"):
        return False
    plans = [plan_combined_export(info, trims, preset)] if combined else [plan_export(info, trim, preset) for trim in trims]
    return any(plan.reencode and not plan.tone_map for plan in plans)


def build_combined_command(
    plan: ExportPlan, info: VideoInfo, trims: list[TrimRange], ffmpeg: Path,
    output_path: Path, encoder_override: str | None = None,
) -> list[str]:
    """Reset each segment's timestamps, apply its effects, then concatenate.

    Each audio track follows its matching video segment. Pad short audio so
    every join uses the selected video duration rather than audio packet tails.
    """
    if not trims:
        raise ValueError("Add at least one trim before exporting.")
    args = [str(ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "warning", "-n"]
    filters, inputs = [], []
    audio_count = info.audio_stream_count if info.has_audio else 0
    for index, trim in enumerate(trims):
        args += ["-ss", _number(trim.start), "-t", _number(trim.duration), "-noautorotate", "-i", str(info.path)]
        segment = build_command(plan, info, trim, ffmpeg, output_path, encoder_override)
        video = segment[segment.index("-vf") + 1]
        filters.append(f"[{index}:{info.video_stream_index}]trim=duration={_number(trim.duration)},{video}[v{index}]")
        inputs.append(f"[v{index}]")
        for track in range(audio_count):
            audio = segment[segment.index("-af") + 1]
            stream = str(info.audio_stream_indexes[track]) if info.audio_stream_indexes is not None else f"a:{track}"
            filters.append(f"[{index}:{stream}]asetpts=PTS-STARTPTS,apad,atrim=duration={_number(trim.duration)},{audio}[a{index}_{track}]")
            inputs.append(f"[a{index}_{track}]")
    outputs = "[video]" + "".join(f"[audio{track}]" for track in range(audio_count))
    filters.append("".join(inputs) + f"concat=n={len(trims)}:v=1:a={audio_count}" + outputs)
    args += ["-filter_complex", ";".join(filters), "-map", "[video]"]
    for track in range(audio_count):
        args += ["-map", f"[audio{track}]"]
    args += ["-map_metadata", "0", "-map_chapters", "-1"]
    # Reuse the preset's encoding, color, orientation and output options.
    tail = segment[segment.index("-c:v"):]
    if "-af" in tail:
        offset = tail.index("-af")
        del tail[offset:offset + 2]
    return args + tail


def safe_output_name(filename: str, extension: str) -> str:
    """Validate Windows names even when tests/development run on another OS."""
    filename = filename.strip()
    if not filename or filename in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', filename):
        raise ValueError("Output names must be plain filenames without folders or Windows reserved characters.")
    if filename.endswith((".", " ")):
        raise ValueError("Output names cannot end with a dot or space.")
    stem = Path(filename).stem if Path(filename).suffix else filename
    if stem.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        raise ValueError("This output filename is reserved by Windows.")
    if len(stem) > 180:
        raise ValueError("Output filenames must contain at most 180 characters before the extension.")
    return stem + extension


def publish_without_overwrite(source: Path, destination: Path) -> Path:
    """Atomically add a finished file, choosing a suffix on any name collision."""
    candidate = destination
    number = 2
    while True:
        try:
            if os.name == "nt":
                # Unlike POSIX rename, Windows rename fails if target exists.
                # Same-volume move is atomic and also works on FAT/exFAT.
                os.rename(source, candidate)
                return candidate
            try:
                os.link(source, candidate)
            except OSError as exc:
                if exc.errno == errno.EEXIST or candidate.exists():
                    raise FileExistsError from exc
                # FAT/exFAT/network drives may not support hard links. Exclusive
                # creation still protects every existing file on those volumes.
                created = False
                try:
                    with candidate.open("xb") as target, source.open("rb") as data:
                        created = True
                        shutil.copyfileobj(data, target, 1024 * 1024)
                except BaseException:
                    if created:
                        candidate.unlink(missing_ok=True)
                    raise
            source.unlink()
            return candidate
        except FileExistsError:
            candidate = destination.with_name(f"{destination.stem}_{number}{destination.suffix}")
            number += 1


@lru_cache(maxsize=4)
def _ffmpeg_capabilities(ffmpeg: str) -> tuple[frozenset[str], frozenset[str]]:
    def query(option: str) -> str:
        result = subprocess.run([ffmpeg, "-hide_banner", option], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, creationflags=CREATE_NO_WINDOW)
        if result.returncode:
            raise RuntimeError("Unable to query the bundled FFmpeg installation.")
        return result.stdout
    encoders = frozenset(re.findall(r"^\s*[VAS][A-Z.]{5}\s+(\S+)", query("-encoders"), re.MULTILINE))
    # FFmpeg 9 removed the command-support column; earlier builds use 3 flags.
    filters = frozenset(re.findall(r"^\s*[TSC.]{2,3}\s+(\w+)\s", query("-filters"), re.MULTILINE))
    return encoders, filters


class ExportWorker(QThread):
    progress = Signal(str, float)
    overall_progress = Signal(float)
    status = Signal(str, str)
    completed = Signal(list)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, info: VideoInfo, trims: Iterable[TrimRange], preset: ExportPreset, output_dir: Path, ffmpeg: Path, prefer_hardware: bool = True, parent=None, combined: bool = False, allow_dynamic_hdr_loss: bool = False):
        super().__init__(parent)
        self.info = info
        self.trims = [replace(trim) for trim in trims]
        self.combined = combined
        self.allow_dynamic_hdr_loss = allow_dynamic_hdr_loss
        self.preset = preset
        self.output_dir = Path(output_dir)
        self.ffmpeg = Path(ffmpeg)
        self.prefer_hardware = prefer_hardware
        self._cancel = threading.Event()
        self._process: subprocess.Popen | None = None
        self._process_lock = threading.Lock()

    def cancel(self) -> None:
        self._cancel.set()
        with self._process_lock:
            process = self._process
            if process is not None and process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass

    def _run_process(self, args: list[str], duration: float, clip_id: str, completed_duration: float, total_duration: float, log_path: Path) -> tuple[int, str]:
        if self._cancel.is_set():
            return -1, "Cancelled"
        with log_path.open("w+", encoding="utf-8", errors="replace") as errors:
            with self._process_lock:
                if self._cancel.is_set():
                    return -1, "Cancelled"
                self._process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors, text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
                process = self._process
            try:
                assert process.stdout is not None
                for line in process.stdout:
                    if line.startswith("out_time_us="):
                        try:
                            current = max(0.0, min(duration, float(line.partition("=")[2]) / 1_000_000))
                        except ValueError:
                            continue
                        self.progress.emit(clip_id, current / duration)
                        self.overall_progress.emit((completed_duration + current) / total_duration)
                code = process.wait()
                errors.flush()
                errors.seek(max(0, errors.tell() - 12000))
                details = errors.read()
                return code, details
            finally:
                process.stdout.close()
                if process.poll() is None:
                    process.kill()
                    process.wait()
                with self._process_lock:
                    self._process = None

    def _hardware_encoder(self, encoders: frozenset[str], working_dir: Path) -> str | None:
        # Only Web trades compression efficiency for speed. Original and Storage
        # retain CPU CRF controls and x265 mastering metadata support.
        for encoder in ("h264_nvenc", "h264_qsv", "h264_amf"):
            if self._cancel.is_set():
                return None
            if encoder not in encoders:
                continue
            args = [str(self.ffmpeg), "-hide_banner", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=128x128:d=0.04", "-frames:v", "1", "-c:v", encoder, "-pix_fmt", "yuv420p", "-f", "null", "-"]
            try:
                # A real encode detects missing drivers/devices, unlike -encoders.
                with self._process_lock:
                    if self._cancel.is_set():
                        return None
                    self._process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
                    process = self._process
                if process.wait(timeout=8) == 0:
                    return encoder
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            finally:
                with self._process_lock:
                    self._process = None
        return None

    def run(self) -> None:
        completed: list[str] = []
        try:
            if not self.trims:
                raise ValueError("Add at least one trim before exporting.")
            self.output_dir.mkdir(parents=True, exist_ok=True)
            jobs = self.trims
            if self.combined:
                plans = [plan_combined_export(self.info, self.trims, self.preset)]
                names = [safe_output_name(self.info.path.stem + "_combined", plans[0].extension)]
                jobs = [TrimRange("combined", 0, sum(trim.duration for trim in self.trims), names[0])]
            else:
                plans = [plan_export(self.info, trim, self.preset, self.ffmpeg, self.prefer_hardware) for trim in self.trims]
                names = [safe_output_name(trim.filename, plan.extension) for trim, plan in zip(self.trims, plans)]
            if self._cancel.is_set():
                self.cancelled.emit()
                return
            encoders, filters = _ffmpeg_capabilities(str(self.ffmpeg))
            for plan in plans:
                if plan.reencode and plan.video_encoder not in encoders:
                    raise RuntimeError(f"This FFmpeg build does not include the required {plan.video_encoder} encoder.")
                if self.info.has_audio and plan.audio_encoder != "copy" and plan.audio_encoder not in encoders:
                    raise RuntimeError(f"This FFmpeg build does not include the required {plan.audio_encoder} audio encoder.")
                if plan.tone_map and not {"zscale", "tonemap", "sidedata"}.issubset(filters):
                    raise RuntimeError("HDR Web export needs FFmpeg's zscale and tonemap filters. Use the bundled full FFmpeg build.")
                if plan.preset == ExportPreset.WEB and (self.info.width % 2 or self.info.height % 2):
                    raise RuntimeError("Web-compatible H.264 needs even pixel dimensions. This source has odd dimensions; choose Original or Storage to preserve its resolution.")
                if plan.reencode and _is_hdr(self.info) and self.info.bit_depth < 10:
                    raise RuntimeError("HDR source bit depth could not be established safely. Use a stream-copy Original range or inspect the source.")
                # The GUI obtains consent before allowing dynamic metadata loss.
                dynamic_hdr = (getattr(self.info, "hdr_metadata", {}) or {}).get("dynamic_hdr")
                if plan.reencode and dynamic_hdr and not plan.tone_map and not self.allow_dynamic_hdr_loss:
                    raise RuntimeError("This source contains dynamic HDR metadata. Confirm Continue Anyway in the export warning to export without that metadata, or choose Original stream copy or Optimized for Web.")
            total = sum(trim.duration for trim in self.trims)
            done = 0.0
            with tempfile.TemporaryDirectory(prefix=".video-trimmer-", dir=self.output_dir) as directory:
                work = Path(directory)
                hardware = self._hardware_encoder(encoders, work) if self.prefer_hardware and self.preset == ExportPreset.WEB else None
                for index, (trim, plan, name) in enumerate(zip(jobs, plans, names)):
                    if self._cancel.is_set():
                        self.cancelled.emit()
                        return
                    self.status.emit(trim.id, plan.explanation + (f" · {hardware}" if hardware else ""))
                    temporary = work / f"clip_{index}{plan.extension}"
                    def command_for(encoder=None):
                        if self.combined:
                            return build_combined_command(plan, self.info, self.trims, self.ffmpeg, temporary, encoder)
                        return build_command(plan, self.info, trim, self.ffmpeg, temporary, encoder)
                    command = command_for(hardware)
                    code, error = self._run_process(command, trim.duration, trim.id, done, total, work / "ffmpeg.log")
                    if self._cancel.is_set():
                        self.cancelled.emit()
                        return
                    if code and hardware:
                        self.status.emit(trim.id, "Hardware encoding unavailable for this video · retrying with CPU")
                        temporary.unlink(missing_ok=True)
                        hardware = None
                        code, error = self._run_process(command_for(), trim.duration, trim.id, done, total, work / "ffmpeg.log")
                    if self._cancel.is_set():
                        self.cancelled.emit()
                        return
                    if code:
                        raise RuntimeError(f"Export failed for {name}.\n{error.strip() or 'FFmpeg exited without diagnostic output.'}")
                    if not temporary.exists() or temporary.stat().st_size == 0:
                        raise RuntimeError(f"FFmpeg did not create a valid file for {name}.")
                    final = publish_without_overwrite(temporary, self.output_dir / name)
                    completed.append(str(final))
                    self.status.emit(trim.id, f"Saved · {final.name}")
                    self.progress.emit(trim.id, 1.0)
                    done += trim.duration
                    self.overall_progress.emit(done / total)
            self.completed.emit(completed)
        except Exception as exc:
            if self._cancel.is_set():
                self.cancelled.emit()
            else:
                suffix = f"\n{len(completed)} completed clip(s) remain in the output folder." if completed else ""
                self.failed.emit(str(exc) + suffix)
