"""Small, UI-independent data models shared by the preview and export workers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class ExportPreset(str, Enum):
    ORIGINAL = "Original"
    STORAGE = "High Quality – Storage"
    WEB = "Optimized for Web"


@dataclass
class VideoInfo:
    path: Path
    duration: float
    width: int
    height: int
    fps: float
    fps_text: str
    video_codec: str
    audio_codec: str
    bit_rate: int
    file_size: int
    format_name: str
    pixel_format: str
    bit_depth: int
    color_space: str
    color_transfer: str
    color_primaries: str
    color_range: str
    rotation: int
    has_audio: bool
    audio_channels: int
    keyframes: list[float] = field(default_factory=list)
    hdr_metadata: dict = field(default_factory=dict)
    video_bit_rate: int = 0
    audio_bit_rate: int = 0
    audio_sample_rate: int = 0
    sample_aspect_ratio: str = "1:1"
    start_time: float = 0.0
    video_stream_index: int = 0
    audio_stream_count: int = 1
    audio_stream_indexes: list[int] | None = None
    omitted_audio_stream_indexes: list[int] = field(default_factory=list)

    @property
    def is_hdr(self) -> bool:
        return self.color_transfer in {"smpte2084", "arib-std-b67"}

    @property
    def display_width(self) -> int:
        return self.height if self.rotation % 180 else self.width

    @property
    def display_height(self) -> int:
        return self.width if self.rotation % 180 else self.height

    @property
    def resolution(self) -> str:
        return f"{self.width} × {self.height}"


@dataclass
class TrimRange:
    id: str
    start: float
    end: float
    filename: str
    fade_in: bool = False
    fade_out: bool = False
    fade_in_duration: float = 0.5
    fade_out_duration: float = 0.5
    volume_enabled: bool = False
    volume: float = 1.0
    muted: bool = False

    @property
    def effective_volume(self) -> float:
        if self.muted:
            return 0.0
        return self.volume if self.volume_enabled else 1.0

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)
