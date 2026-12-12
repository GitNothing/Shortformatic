from dataclasses import replace
from array import array
import json
import math
from pathlib import Path
import shutil
import subprocess

import pytest

from video_trimmer.exporter import (
    ExportWorker, _ffmpeg_capabilities, build_command, plan_export,
    publish_without_overwrite, safe_output_name, plan_combined_export, build_combined_command,
)
from video_trimmer.models import ExportPreset, TrimRange, VideoInfo


def test_hdr_confirmation_only_for_exports_losing_dynamic_metadata(info):
    from video_trimmer.exporter import needs_hdr_confirmation
    info.hdr_metadata = {"dynamic_hdr": True}
    info.color_transfer = "smpte2084"
    info.bit_depth = 10
    full = TrimRange("one", 0, info.duration, "clip.mp4")
    cut = replace(full, start=.2)
    assert not needs_hdr_confirmation(info, [full], ExportPreset.ORIGINAL)
    assert needs_hdr_confirmation(info, [cut], ExportPreset.ORIGINAL)
    assert needs_hdr_confirmation(info, [full], ExportPreset.STORAGE)
    assert needs_hdr_confirmation(info, [full], ExportPreset.ORIGINAL, combined=True)
    assert not needs_hdr_confirmation(info, [cut], ExportPreset.WEB)


def test_hdr_export_continues_only_with_explicit_override(real_source, tmp_path):
    source = replace(real_source, hdr_metadata={"dynamic_hdr": True})
    trim = TrimRange("one", .2, 1.2, "clip.mp4")
    for consent in (False, True):
        worker = ExportWorker(source, [trim], ExportPreset.ORIGINAL, tmp_path / str(consent),
                              Path(FFMPEG), False, allow_dynamic_hdr_loss=consent)
        completed, failed = [], []
        worker.completed.connect(completed.extend)
        worker.failed.connect(failed.append)
        worker.run()
        if consent:
            assert not failed, failed
            assert len(completed) == 1
            run_media(FFMPEG, "-v", "error", "-i", completed[0], "-f", "null", "-")
        else:
            assert not completed
            assert "Continue Anyway" in failed[0]


@pytest.fixture
def info(tmp_path):
    return VideoInfo(
        path=tmp_path / "source.mp4", duration=10, width=1920, height=1080,
        fps=29.97, fps_text="30000/1001", video_codec="h264", audio_codec="aac",
        bit_rate=8_000_000, file_size=10_000_000, format_name="mov,mp4,m4a,3gp,3g2,mj2",
        pixel_format="yuv420p", bit_depth=8, color_space="bt709", color_transfer="bt709",
        color_primaries="bt709", color_range="tv", rotation=0, has_audio=True,
        audio_channels=2, keyframes=[0, 2, 4, 6, 8, 10],
    )


def test_original_copy_only_at_exact_keyframe_boundaries(info):
    trim = TrimRange("one", 2, 6, "clip.mp4")
    plan = plan_export(info, trim, ExportPreset.ORIGINAL)
    assert not plan.reencode
    assert plan.estimated_bytes == 4_000_000
    assert plan_export(info, replace(trim, start=2.001), ExportPreset.ORIGINAL).reencode
    assert plan_export(info, replace(trim, end=6.001), ExportPreset.ORIGINAL).reencode
    assert plan_export(info, replace(trim, fade_in=True), ExportPreset.ORIGINAL).reencode


@pytest.mark.parametrize("preset", list(ExportPreset))
def test_command_preserves_dimensions_and_timing(info, preset):
    trim = TrimRange("one", 2.2, 6.2, "clip.mp4")
    plan = plan_export(info, trim, preset)
    command = build_command(plan, info, trim, Path("ffmpeg.exe"), Path("temp.mp4"))
    assert "-r" not in command and "-s" not in command
    assert "-fps_mode" in command
    assert command[command.index("-fps_mode") + 1] == "passthrough"
    assert "scale=" not in command[command.index("-vf") + 1]
    assert command[command.index("-ss") + 1] == "2.2"
    assert command[command.index("-t") + 1] == "4"
    assert "-n" in command and "-y" not in command


def test_fades_use_segment_relative_time_and_keep_audio_channels(info):
    trim = TrimRange("one", 3, 8, "clip.mp4", True, True, 0.7, 1.2)
    plan = plan_export(info, trim, ExportPreset.ORIGINAL)
    command = build_command(plan, info, trim, Path("ffmpeg.exe"), Path("temp.mp4"))
    vf = command[command.index("-vf") + 1]
    af = command[command.index("-af") + 1]
    assert "fade=t=in:st=0:d=0.7" in vf
    assert "fade=t=out:st=3.8:d=1.2" in vf
    assert "afade=t=out:st=3.8:d=1.2" in af
    assert "-ac" not in command


def test_apple_apac_alternate_excluded_only_when_processing_audio_or_video(info):
    spatial = replace(info, audio_stream_indexes=[2], omitted_audio_stream_indexes=[1])
    trim = TrimRange("one", 2, 6, "clip", fade_in=True)
    plan = plan_export(spatial, trim, ExportPreset.ORIGINAL)
    assert "APAC" in plan.explanation
    command = build_command(plan, spatial, trim, Path("ffmpeg"), Path("out.mov"))
    maps = [command[i + 1] for i, value in enumerate(command) if value == "-map"]
    assert "0:2" in maps and "0:a?" not in maps and "0:1" not in maps
    combined = build_combined_command(plan_combined_export(spatial, [trim], ExportPreset.ORIGINAL), spatial, [trim], Path("ffmpeg"), Path("out.mov"))
    assert "[0:2]asetpts" in combined[combined.index("-filter_complex") + 1]
    volume_only = replace(trim, fade_in=False, volume_enabled=True, volume=.5)
    command = build_command(plan_export(spatial, volume_only, ExportPreset.ORIGINAL), spatial, volume_only, Path("ffmpeg"), Path("out.mov"))
    assert "-0:1" in command
    untouched = replace(trim, fade_in=False)
    command = build_command(plan_export(spatial, untouched, ExportPreset.ORIGINAL), spatial, untouched, Path("ffmpeg"), Path("out.mov"))
    assert "-0:1" not in command and "-af" not in command


def test_apac_only_reports_actionable_error_instead_of_exporting_silence(info):
    source = replace(info, audio_codec="apple_apac", audio_stream_indexes=[1])
    trim = TrimRange("one", 0, 2, "clip", fade_in=True)
    with pytest.raises(ValueError, match="only contains Apple APAC"):
        build_command(plan_export(source, trim, ExportPreset.ORIGINAL), source, trim, Path("ffmpeg"), Path("out.mov"))


@pytest.mark.parametrize("preset", list(ExportPreset))
def test_audio_settings_plan_filters_and_mute_override(info, preset):
    trim = TrimRange("one", 2, 6, "clip", volume_enabled=True, volume=.3)
    plan = plan_export(info, trim, preset)
    assert plan.audio_encoder != "copy"
    command = build_command(plan, info, trim, Path("ffmpeg"), Path("output.mp4"))
    assert "volume=0.3" in command[command.index("-af") + 1]
    if preset == ExportPreset.ORIGINAL:
        assert not plan.reencode
        assert command[command.index("-c") + 1] == "copy"
    muted = replace(trim, muted=True, fade_out=True)
    command = build_command(plan_export(info, muted, preset), info, muted, Path("ffmpeg"), Path("output.mp4"))
    assert "volume=0," in command[command.index("-af") + 1]
    assert "afade=t=out" in command[command.index("-af") + 1]
    restored = plan_export(info, replace(trim, volume_enabled=False), preset)
    if preset != ExportPreset.WEB:
        assert restored.audio_encoder == "copy"


@pytest.mark.parametrize("volume", [-.1, 1.1, float("nan"), float("inf")])
def test_invalid_enabled_volume_rejected(info, volume):
    with pytest.raises(ValueError, match="volume"):
        plan_export(info, TrimRange("one", 0, 2, "clip", volume_enabled=True, volume=volume), ExportPreset.ORIGINAL)


def test_hdr_storage_metadata_and_web_tonemap(info):
    hdr = replace(info, video_codec="hevc", bit_depth=10, pixel_format="yuv420p10le", color_transfer="smpte2084", color_space="bt2020nc", color_primaries="bt2020", hdr_metadata={"master_display": "G(1,2)B(3,4)R(5,6)WP(7,8)L(10000000,50)", "max_cll": "1000,400"})
    trim = TrimRange("one", 1, 5, "clip.mp4")
    storage = build_command(plan_export(hdr, trim, ExportPreset.STORAGE), hdr, trim, Path("ffmpeg.exe"), Path("temp.mp4"))
    assert storage[storage.index("-pix_fmt") + 1] == "yuv420p10le"
    assert "master-display=G(1,2)" in storage[storage.index("-x265-params") + 1]
    web = build_command(plan_export(hdr, trim, ExportPreset.WEB), hdr, trim, Path("ffmpeg.exe"), Path("temp.mp4"))
    assert "tonemap=tonemap=hable" in web[web.index("-vf") + 1]
    assert "sidedata=mode=delete:type=MASTERING_DISPLAY_METADATA" in web[web.index("-vf") + 1]
    assert web[web.index("-color_trc") + 1] == "bt709"


def test_map_actual_video_stream_and_preserve_rotation(info):
    rotated = replace(info, rotation=270, video_stream_index=2)
    trim = TrimRange("one", 1, 5, "clip.mp4")
    command = build_command(plan_export(rotated, trim, ExportPreset.WEB), rotated, trim, Path("ffmpeg.exe"), Path("temp.mp4"))
    assert command[command.index("-map") + 1] == "0:2"
    assert "-noautorotate" in command
    assert "rotate=270" in command


@pytest.mark.parametrize("filename", ["../clip.mp4", "C:\\clip.mp4", "foo/bar.mp4", "clip?.mp4", "CON.mp4", "nul", "LPT1.mkv", "clip.mp4."])
def test_invalid_windows_filenames(filename):
    with pytest.raises(ValueError):
        safe_output_name(filename, ".mp4")


def test_safe_suffix_and_no_overwrite(tmp_path):
    assert safe_output_name("clip.mov", ".mp4") == "clip.mp4"
    assert safe_output_name("clip", ".mp4") == "clip.mp4"
    existing = tmp_path / "source.mp4"
    existing.write_bytes(b"keep")
    temporary = tmp_path / "temporary.mp4"
    temporary.write_bytes(b"new")
    result = publish_without_overwrite(temporary, existing)
    assert existing.read_bytes() == b"keep"
    assert result.name == "source_2.mp4"
    assert result.read_bytes() == b"new"
    assert not temporary.exists()


def test_cancel_before_start_creates_no_outputs(info, tmp_path):
    worker = ExportWorker(info, [TrimRange("one", 0, 10, "out.mp4")], ExportPreset.ORIGINAL, tmp_path / "output", Path("missing-ffmpeg"))
    cancelled = []
    failures = []
    worker.cancelled.connect(lambda: cancelled.append(True))
    worker.failed.connect(failures.append)
    worker.cancel()
    worker.run()
    assert cancelled == [True]
    assert not failures
    assert not list((tmp_path / "output").iterdir())


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def run_media(*args):
    result = subprocess.run(list(map(str, args)), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    assert result.returncode == 0, result.stderr
    return result.stdout


def probe(path):
    return json.loads(run_media(FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", path))


@pytest.fixture(scope="module")
def real_source(tmp_path_factory):
    if not FFMPEG or not FFPROBE:
        pytest.skip("FFmpeg/FFprobe unavailable")
    from video_trimmer.media import parse_probe_data
    folder = tmp_path_factory.mktemp("export-media")
    source = folder / "source.mp4"
    run_media(FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=30:d=3", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:v", "libx264", "-g", "30", "-bf", "2", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", source)
    info = parse_probe_data(source, probe(source))
    info.keyframes = [0, 1, 2, 3]
    return info


@pytest.mark.parametrize("preset, start, end, fades", [(ExportPreset.ORIGINAL, 0, 3, False), (ExportPreset.ORIGINAL, 1, 2, False), (ExportPreset.ORIGINAL, 0.2, 1.7, False), (ExportPreset.WEB, 0.2, 1.7, True), (ExportPreset.STORAGE, 0.2, 1.7, False)])
def test_real_ffmpeg_exports(real_source, tmp_path, preset, start, end, fades):
    trim = TrimRange("clip", start, end, "clip.mp4", fades, fades, .2, .3)
    plan = plan_export(real_source, trim, preset)
    output = tmp_path / ("output" + plan.extension)
    run_media(*build_command(plan, real_source, trim, Path(FFMPEG), output))
    data = probe(output)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    assert (video["width"], video["height"]) == (320, 180)
    assert video["avg_frame_rate"] == "30/1"
    assert abs(float(video["duration"]) - (end - start)) < 1 / 30 + .01
    assert int(video["nb_frames"]) == round((end - start) * 30)
    assert float(video["start_time"]) == 0
    run_media(FFMPEG, "-v", "error", "-i", output, "-f", "null", "-")


def test_actual_filter_capabilities():
    if not FFMPEG:
        pytest.skip("FFmpeg unavailable")
    encoders, filters = _ffmpeg_capabilities(FFMPEG)
    assert "libx264" in encoders
    assert {"zscale", "tonemap", "sidedata"}.issubset(filters)


@pytest.mark.parametrize("combined", [False, True])
@pytest.mark.parametrize("preset", list(ExportPreset))
def test_real_trim_volume_and_mute(real_source, tmp_path, combined, preset):
    trims = [TrimRange("quiet", 0, 1, "quiet", volume_enabled=True, volume=.25),
             TrimRange("muted", 1, 2, "muted", volume_enabled=True, volume=.75, muted=True)]
    worker = ExportWorker(real_source, trims, preset, tmp_path, Path(FFMPEG), False, combined=combined)
    results, failures = [], []
    worker.completed.connect(results.extend)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert len(results) == (1 if combined else 2)

    def rms(path, start):
        result = subprocess.run([FFMPEG, "-v", "error", "-i", str(path), "-ss", str(start),
                                 "-t", "0.5", "-map", "0:a:0", "-f", "f32le", "-"], capture_output=True)
        assert result.returncode == 0, result.stderr
        samples = array("f", result.stdout)
        assert samples
        return math.sqrt(sum(sample * sample for sample in samples) / len(samples))

    assert rms(results[0], .2) / rms(real_source.path, .2) == pytest.approx(.25, abs=.025)
    assert rms(results[0] if combined else results[1], 1.2 if combined else .2) < 1e-5
    assert abs(float(probe(results[0])["format"]["duration"]) - (2 if combined else 1)) < .06


def test_combined_filters_keep_per_trim_fades_and_order(info):
    trims = [TrimRange("late", 6, 8, "late", False, True, .5, .7),
             TrimRange("early", 0, 1, "early", True, False, .2, .5)]
    plan = plan_combined_export(info, trims, ExportPreset.ORIGINAL)
    assert plan.reencode and plan.audio_encoder != "copy"
    command = build_combined_command(plan, info, trims, Path("ffmpeg"), Path("out.mp4"))
    assert [command[i + 1] for i, arg in enumerate(command) if arg == "-ss"] == ["6", "0"]
    graph = command[command.index("-filter_complex") + 1]
    assert "fade=t=out:st=1.3:d=0.7[v0]" in graph
    assert "fade=t=in:st=0:d=0.2[v1]" in graph
    assert "afade=t=out:st=1.3:d=0.7" in graph
    assert "[v0][a0_0][v1][a1_0]concat=n=2:v=1:a=1" in graph


@pytest.mark.parametrize("audio", [True, False])
def test_real_combined_export_order_fades_and_duration(real_source, tmp_path, audio):
    source = real_source
    if not audio:
        from video_trimmer.media import parse_probe_data
        silent = tmp_path / "silent.mp4"
        run_media(FFMPEG, "-v", "error", "-i", real_source.path, "-an", "-c:v", "copy", silent)
        source = parse_probe_data(silent, probe(silent))
    trims = [TrimRange("late", 2, 3, "late", False, True, .2, .3),
             TrimRange("early", 0, .5, "early", True, False, .2, .3)]
    worker = ExportWorker(source, trims, ExportPreset.ORIGINAL, tmp_path, Path(FFMPEG), False, combined=True)
    results, failures = [], []
    worker.completed.connect(results.extend)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert len(results) == 1
    output = Path(results[0])
    video = next(s for s in probe(output)["streams"] if s["codec_type"] == "video")
    assert int(video["nb_frames"]) == 45
    assert abs(float(video["duration"]) - 1.5) < .034
    assert len([s for s in probe(output)["streams"] if s["codec_type"] == "audio"]) == int(audio)
    # Compare the unfaded opening frame with a direct decode of the last source
    # second. Reversed chronological rows must remain reversed in the output.
    def frame(path, seek):
        result = subprocess.run([FFMPEG, "-v", "error", "-ss", str(seek), "-i", str(path), "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"], capture_output=True)
        assert result.returncode == 0, result.stderr
        return result.stdout
    expected, actual = frame(source.path, 2), frame(output, 0)
    assert len(actual) == len(expected)
    assert sum(abs(a - b) for a, b in zip(actual, expected)) / len(actual) < 5
    faded = frame(output, 1)
    assert sum(faded) / len(faded) < 5
    run_media(FFMPEG, "-v", "error", "-i", output, "-f", "null", "-")
    assert not list(tmp_path.glob(".video-trimmer-*"))


def test_worker_exports_separate_files_without_overwriting(real_source, tmp_path):
    original = tmp_path / "clip.mp4"
    original.write_bytes(b"existing")
    trims = [TrimRange("one", 0, 1, "clip.mp4"), TrimRange("two", 1, 2, "clip.mp4")]
    worker = ExportWorker(real_source, trims, ExportPreset.ORIGINAL, tmp_path, Path(FFMPEG), False)
    results, failures = [], []
    worker.completed.connect(results.extend)
    worker.failed.connect(failures.append)
    worker.run()
    assert not failures
    assert len(results) == 2
    assert {Path(path).name for path in results} == {"clip_2.mp4", "clip_3.mp4"}
    assert original.read_bytes() == b"existing"
    assert not list(tmp_path.glob(".video-trimmer-*"))


def test_real_rotated_export_preserves_display_matrix(real_source, tmp_path):
    from video_trimmer.media import parse_probe_data
    rotated = tmp_path / "rotated.mp4"
    run_media(FFMPEG, "-v", "error", "-display_rotation", "90", "-i", real_source.path, "-c", "copy", rotated)
    info = parse_probe_data(rotated, probe(rotated))
    assert info.rotation
    trim = TrimRange("one", .2, 1.2, "out.mp4")
    output = tmp_path / "out.mp4"
    run_media(*build_command(plan_export(info, trim, ExportPreset.WEB), info, trim, Path(FFMPEG), output))
    result = parse_probe_data(output, probe(output))
    assert (result.width, result.height) == (info.width, info.height)
    assert result.rotation == info.rotation


def test_combined_preserves_rotation_and_multiple_audio_tracks(real_source, tmp_path):
    from video_trimmer.media import parse_probe_data
    source = tmp_path / "rotated-multitrack.mp4"
    run_media(FFMPEG, "-v", "error", "-display_rotation", "90", "-i", real_source.path,
              "-map", "0:v:0", "-map", "0:a:0", "-map", "0:a:0", "-c", "copy", source)
    info = parse_probe_data(source, probe(source))
    assert info.audio_stream_count == 2
    trims = [TrimRange("last", 2, 2.5, "unused"), TrimRange("first", 0, .5, "unused", True, True, .1, .1)]
    plan = plan_combined_export(info, trims, ExportPreset.WEB)
    output = tmp_path / "combined.mp4"
    run_media(*build_combined_command(plan, info, trims, Path(FFMPEG), output))
    data = probe(output)
    result = parse_probe_data(output, data)
    assert (result.width, result.height, result.rotation) == (info.width, info.height, info.rotation)
    assert len([s for s in data["streams"] if s["codec_type"] == "audio"]) == 2
    assert abs(result.duration - 1) < .05


def test_real_hdr_storage_and_web_tonemap(tmp_path):
    if not FFMPEG or not FFPROBE:
        pytest.skip("FFmpeg/FFprobe unavailable")
    from video_trimmer.media import parse_probe_data
    source = tmp_path / "hdr.mp4"
    mastering = "G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50)"
    run_media(FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x72:r=24:d=1", "-vf", "format=yuv420p10le", "-c:v", "libx265", "-preset", "ultrafast", "-x265-params", f"master-display={mastering}:max-cll=1000,400:hdr10=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc", "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc", "-tag:v", "hvc1", source)
    info = parse_probe_data(source, probe(source))
    info.hdr_metadata = {"master_display": mastering, "max_cll": "1000,400"}
    trim = TrimRange("one", .125, .875, "out.mp4")
    for preset in (ExportPreset.STORAGE, ExportPreset.WEB):
        output = tmp_path / (preset.name + ".mp4")
        run_media(*build_command(plan_export(info, trim, preset), info, trim, Path(FFMPEG), output))
        result = parse_probe_data(output, probe(output))
        assert (result.width, result.height, result.fps) == (128, 72, 24)
        if preset == ExportPreset.STORAGE:
            assert result.bit_depth == 10
            assert result.color_transfer == "smpte2084"
            frames = json.loads(run_media(FFPROBE, "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1", "-show_frames", "-of", "json", output))
            sides = frames["frames"][0]["side_data_list"]
            assert any(side["side_data_type"] == "Mastering display metadata" for side in sides)
            assert any(side["side_data_type"] == "Content light level metadata" for side in sides)
        else:
            assert result.bit_depth == 8
            assert result.color_transfer == "bt709"
        run_media(FFMPEG, "-v", "error", "-i", output, "-f", "null", "-")
