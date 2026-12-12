"""Metadata edge cases and a real, tiny FFmpeg worker round trip."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from video_trimmer.media import KeyframeWorker, ProbeWorker, ThumbnailWorker, find_tools, parse_hdr_metadata, parse_probe_data


def sample_metadata():
    return {
        "streams": [
            {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}},
            {"codec_type": "video", "codec_name": "hevc", "width": 1920, "height": 1080,
             "avg_frame_rate": "30000/1001", "pix_fmt": "yuv420p10le", "color_transfer": "smpte2084",
             "color_space": "bt2020nc", "color_primaries": "bt2020", "bits_per_raw_sample": "0",
             "side_data_list": [{"side_data_type": "Display Matrix", "rotation": -90}]},
            {"codec_type": "audio", "codec_name": "aac", "channels": 6, "sample_rate": "48000"},
        ],
        "format": {"duration": "120.25", "size": "12025000", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
    }


class MetadataTests(unittest.TestCase):
    def test_prefers_standard_audio_over_apple_apac_alternate(self):
        data = sample_metadata()
        data["streams"].insert(2, {"index": 2, "codec_type": "audio", "codec_name": "apple_apac", "channels": 4})
        data["streams"][3]["index"] = 3
        info = parse_probe_data(Path("spatial.mov"), data)
        self.assertEqual(info.audio_codec, "aac")
        self.assertEqual(info.audio_stream_indexes, [3])
        self.assertEqual(info.omitted_audio_stream_indexes, [2])
        self.assertEqual(info.audio_stream_count, 1)

    def test_rational_fps_rotation_hdr_audio_and_size_bitrate(self):
        info = parse_probe_data(Path("movie.mov"), sample_metadata())
        self.assertAlmostEqual(info.fps, 29.97002997)
        self.assertEqual(info.fps_text, "30000/1001")
        self.assertEqual(info.video_codec, "hevc")
        self.assertEqual(info.video_stream_index, 1)
        self.assertEqual(info.bit_depth, 10)
        self.assertTrue(info.is_hdr)
        self.assertEqual((info.display_width, info.display_height), (1080, 1920))
        self.assertEqual(info.audio_channels, 6)
        self.assertEqual(info.audio_sample_rate, 48000)
        self.assertEqual(info.bit_rate, 800000)
        self.assertEqual(info.keyframes, [0.0, 120.25])

    def test_duration_timescale_and_frame_rate_fallback(self):
        data = sample_metadata()
        data["format"]["duration"] = "N/A"
        data["streams"][1].update(duration_ts=180180, time_base="1/90000", avg_frame_rate="0/0", r_frame_rate="25/1")
        info = parse_probe_data(Path("movie.avi"), data)
        self.assertAlmostEqual(info.duration, 2.002)
        self.assertEqual(info.fps, 25.0)

    def test_rejects_audio_only_and_unknown_duration(self):
        with self.assertRaisesRegex(ValueError, "video stream"):
            parse_probe_data(Path("music.mp3"), {"streams": [{"codec_type": "audio"}]})
        data = sample_metadata()
        data["format"].pop("duration")
        with self.assertRaisesRegex(ValueError, "duration"):
            parse_probe_data(Path("broken.mp4"), data)

    def test_static_hdr_units_are_not_guessed(self):
        side = {"side_data_type": "Mastering display metadata", "red_x": "34000/50000", "red_y": "16000/50000",
                "green_x": "13250/50000", "green_y": "34500/50000", "blue_x": "7500/50000", "blue_y": "3000/50000",
                "white_point_x": "15635/50000", "white_point_y": "16450/50000",
                "min_luminance": "1/10000", "max_luminance": "10000000/10000"}
        hdr = parse_hdr_metadata([side, {"side_data_type": "Content light level metadata", "max_content": 1000, "max_average": 400}])
        self.assertEqual(hdr["master_display"], "G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)")
        self.assertEqual(hdr["max_cll"], "1000,400")
        self.assertNotIn("master_display", parse_hdr_metadata([{ "side_data_type": "Mastering display metadata"}]))

    def test_dolby_vision_is_marked_as_dynamic_hdr(self):
        hdr = parse_hdr_metadata([{"side_data_type": "DOVI configuration record", "dv_profile": 8}])
        self.assertTrue(hdr["dynamic_hdr"])
        self.assertEqual(hdr["dolby_vision"]["dv_profile"], 8)


class WorkerIntegrationTests(unittest.TestCase):
    def test_small_video_probe_keyframes_thumbnails_and_cancellation(self):
        try:
            ffmpeg, ffprobe = find_tools()
        except RuntimeError as error:
            self.skipTest(str(error))
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "test source.mp4"
            command = [str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=2",
                       "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-g", "10",
                       "-c:a", "aac", "-y", str(source)]
            result = subprocess.run(command, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if result.returncode:
                self.fail(result.stderr.decode(errors="replace"))
            information, errors = [], []
            probe = ProbeWorker(source, ffprobe)
            probe.ready.connect(information.append)
            probe.failed.connect(errors.append)
            probe.run()
            self.assertEqual(errors, [])
            self.assertEqual(len(information), 1)
            self.assertTrue(information[0].has_audio)
            self.assertAlmostEqual(information[0].duration, 2, places=1)
            keyframes = []
            scan = KeyframeWorker(information[0], ffprobe)
            scan.ready.connect(keyframes.append)
            scan.failed.connect(errors.append)
            scan.run()
            self.assertEqual(errors, [])
            self.assertTrue(any(abs(time - 1.0) < .01 for time in keyframes[0]))
            images = []
            thumbnails = ThumbnailWorker(information[0], ffmpeg, count=3)
            thumbnails.thumbnail.connect(lambda index, image: images.append((index, image)))
            thumbnails.failed.connect(errors.append)
            thumbnails.run()
            self.assertEqual(errors, [])
            self.assertEqual([index for index, _ in images], [0, 1, 2])
            self.assertTrue(all(not image.isNull() for _, image in images))
            cancelled = ThumbnailWorker(information[0], ffmpeg, count=1)
            cancelled.thumbnail.connect(lambda *_: self.fail("Cancelled workers must not emit images"))
            cancelled.cancel()
            cancelled.run()


if __name__ == "__main__":
    unittest.main()
