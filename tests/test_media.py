"""Comprehensive TDD tests for all 18 Video and Audio tools in omniconvert.engines.media."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from omniconvert import registry
from omniconvert.models import ConversionError
from omniconvert.tools_external import run_cmd
from tests import fixtures

EXPECTED_VID_IDS = [
    "vid_convert",
    "vid_compress",
    "vid_scale_fps",
    "vid_trim",
    "vid_merge",
    "vid_extract_audio",
    "vid_mute",
    "vid_to_anim",
    "vid_frames",
    "vid_transform",
]

EXPECTED_AUD_IDS = [
    "aud_convert",
    "aud_trim",
    "aud_merge",
    "aud_resample",
    "aud_normalize",
    "aud_fx",
    "aud_tags",
    "aud_visual",
]


def _ffprobe(path: Path) -> dict:
    proc = run_cmd(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    return json.loads(proc.stdout)


def _stream_types(info: dict) -> list[str]:
    return [s.get("codec_type", "") for s in info.get("streams", [])]


def _duration(info: dict) -> float:
    return float(info["format"]["duration"])


class TestMediaEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from omniconvert.engines.media import register_media

        cls.specs = register_media()

    def setUp(self) -> None:
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_obj.name)
        self.in_dir = self.tmp / "in"
        self.out_dir = self.tmp / "out"
        self.in_dir.mkdir()
        self.out_dir.mkdir()
        self.mp4 = fixtures.make_mp4(self.in_dir, "clip.mp4")
        self.wav = fixtures.make_wav(self.in_dir, "tone.wav")

    def tearDown(self) -> None:
        self.tmp_obj.cleanup()

    def test_registration_counts_and_schemas(self) -> None:
        self.assertEqual(len(self.specs), 18)
        vid = [s for s in self.specs if s.category == "VID"]
        aud = [s for s in self.specs if s.category == "AUD"]
        self.assertEqual([s.id for s in vid], EXPECTED_VID_IDS)
        self.assertEqual([s.id for s in aud], EXPECTED_AUD_IDS)

        registry.load_all_engines()
        for tid in EXPECTED_VID_IDS + EXPECTED_AUD_IDS:
            spec = registry.get_tool(tid)
            self.assertIn(spec.category, ("VID", "AUD"))
            json.dumps([p.to_dict() for p in spec.params])

    def test_vid_convert_formats_and_no_overwrite(self) -> None:
        orig_bytes = self.mp4.read_bytes()
        for fmt in ("mkv", "webm", "avi", "flv", "mov", "ts"):
            res = registry.run_tool("vid_convert", self.mp4, {"format": fmt}, self.out_dir)
            self.assertTrue(res.ok)
            self.assertEqual(len(res.outputs), 1)
            out = Path(res.outputs[0])
            self.assertEqual(out.suffix.lower(), f".{fmt}")
            self.assertTrue(out.is_file() and out.stat().st_size > 0)
            info = _ffprobe(out)
            self.assertIn("video", _stream_types(info))
        self.assertEqual(self.mp4.read_bytes(), orig_bytes)

    def test_vid_compress_crf_and_target_mb(self) -> None:
        res_crf = registry.run_tool(
            "vid_compress",
            self.mp4,
            {"mode": "crf", "crf": 32, "preset": "ultrafast", "format": "mp4"},
            self.out_dir,
        )
        self.assertTrue(res_crf.ok)
        out_crf = Path(res_crf.outputs[0])
        self.assertNotEqual(out_crf.resolve(), self.mp4.resolve())
        self.assertIn("video", _stream_types(_ffprobe(out_crf)))

        res_mb = registry.run_tool(
            "vid_compress",
            self.mp4,
            {"mode": "target_mb", "target_mb": 0.1, "preset": "ultrafast"},
            self.out_dir,
        )
        self.assertTrue(res_mb.ok)
        self.assertIn("video_bps", res_mb.data)
        self.assertIn("video", _stream_types(_ffprobe(Path(res_mb.outputs[0]))))

    def test_vid_scale_fps(self) -> None:
        res = registry.run_tool(
            "vid_scale_fps",
            self.mp4,
            {"preset": "custom", "width": 128, "height": 96, "fps": 20.0},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        info = _ffprobe(Path(res.outputs[0]))
        vstream = next(s for s in info["streams"] if s["codec_type"] == "video")
        self.assertEqual(vstream["width"], 128)
        self.assertEqual(vstream["height"], 96)
        num, den = (int(x) for x in vstream["r_frame_rate"].split("/"))
        self.assertAlmostEqual(num / den, 20.0, places=1)

    def test_vid_trim_and_invalid_bounds(self) -> None:
        res = registry.run_tool(
            "vid_trim",
            self.mp4,
            {"start": "0.1", "end": "0.35", "accurate": True},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        dur = _duration(_ffprobe(Path(res.outputs[0])))
        self.assertGreater(dur, 0.1)
        self.assertLess(dur, 0.4)

        with self.assertRaises(ConversionError) as ctx:
            registry.run_tool("vid_trim", self.mp4, {"start": "0.4", "end": "0.2"}, self.out_dir)
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_vid_merge_demux_and_heterogeneous_fallback(self) -> None:
        clip2 = fixtures.make_mp4(self.in_dir, "clip2.mp4")
        res_fast = registry.run_tool("vid_merge", [self.mp4, clip2], {"format": "mp4"}, self.out_dir)
        self.assertTrue(res_fast.ok)
        self.assertGreater(_duration(_ffprobe(Path(res_fast.outputs[0]))), 0.75)

        scaled = Path(
            registry.run_tool(
                "vid_scale_fps",
                clip2,
                {"preset": "custom", "width": 96, "height": 96, "fps": 15.0},
                self.out_dir,
            ).outputs[0]
        )
        muted = Path(registry.run_tool("vid_mute", scaled, {}, self.out_dir).outputs[0])
        res_mixed = registry.run_tool(
            "vid_merge",
            [self.mp4, muted],
            {"format": "mp4", "reencode": True},
            self.out_dir,
        )
        self.assertTrue(res_mixed.ok)
        info = _ffprobe(Path(res_mixed.outputs[0]))
        self.assertIn("video", _stream_types(info))
        self.assertGreater(_duration(info), 0.75)

    def test_vid_extract_audio_and_no_audio_error(self) -> None:
        for fmt in ("mp3", "wav", "aac", "flac", "opus"):
            res = registry.run_tool(
                "vid_extract_audio",
                self.mp4,
                {"format": fmt, "bitrate": "128k"},
                self.out_dir,
            )
            self.assertTrue(res.ok)
            out = Path(res.outputs[0])
            self.assertEqual(out.suffix.lower(), f".{fmt}")
            types = _stream_types(_ffprobe(out))
            self.assertEqual(types, ["audio"])

        muted = Path(registry.run_tool("vid_mute", self.mp4, {}, self.out_dir).outputs[0])
        with self.assertRaises(ConversionError) as ctx:
            registry.run_tool("vid_extract_audio", muted, {"format": "mp3"}, self.out_dir)
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_vid_mute(self) -> None:
        res = registry.run_tool("vid_mute", self.mp4, {}, self.out_dir)
        self.assertTrue(res.ok)
        types = _stream_types(_ffprobe(Path(res.outputs[0])))
        self.assertEqual(types, ["video"])
        self.assertIn("audio", _stream_types(_ffprobe(self.mp4)))

    def test_vid_to_anim_gif_and_webp(self) -> None:
        moving = self.in_dir / "moving.mp4"
        run_cmd(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=s=64x64:d=0.5:r=10",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(moving),
            ]
        )
        for src in (self.mp4, moving):
            for fmt in ("gif", "webp"):
                res = registry.run_tool(
                    "vid_to_anim",
                    src,
                    {"format": fmt, "fps": 10, "width": 96},
                    self.out_dir,
                )
                self.assertTrue(res.ok)
                out = Path(res.outputs[0])
                self.assertEqual(out.suffix.lower(), f".{fmt}")
                with Image.open(out) as im:
                    self.assertEqual(im.width, 96)
                    if src == moving:
                        self.assertGreaterEqual(getattr(im, "n_frames", 1), 2)

    def test_vid_frames_modes(self) -> None:
        res_int = registry.run_tool(
            "vid_frames",
            self.mp4,
            {"mode": "interval", "interval_sec": 0.2, "max_frames": 4, "image_format": "png"},
            self.out_dir,
        )
        self.assertTrue(res_int.ok)
        self.assertGreaterEqual(len(res_int.outputs), 2)
        for p in res_int.outputs:
            with Image.open(p) as im:
                self.assertEqual(im.size, (64, 64))

        res_key = registry.run_tool(
            "vid_frames",
            self.mp4,
            {"mode": "keyframes", "max_frames": 4, "image_format": "jpg"},
            self.out_dir,
        )
        self.assertTrue(res_key.ok)
        self.assertGreaterEqual(len(res_key.outputs), 1)

        res_sheet = registry.run_tool(
            "vid_frames",
            self.mp4,
            {"mode": "contact_sheet", "interval_sec": 0.2, "max_frames": 4, "cols": 2},
            self.out_dir,
        )
        self.assertTrue(res_sheet.ok)
        self.assertEqual(len(res_sheet.outputs), 1)
        with Image.open(res_sheet.outputs[0]) as im:
            self.assertGreater(im.width, 64)

    def test_vid_transform_rotate_speed_srt_and_probe(self) -> None:
        srt_dir = self.in_dir / "sub dir [1]"
        srt_dir.mkdir()
        srt_file = srt_dir / "captions'test.srt"
        srt_file.write_text("1\n00:00:00,000 --> 00:00:00,500\nOmniConvert Test\n", encoding="utf-8")

        res_tx = registry.run_tool(
            "vid_transform",
            self.mp4,
            {
                "action": "transform",
                "rotate": "90_cw",
                "flip": "horizontal",
                "speed": 2.0,
                "srt_path": str(srt_file),
            },
            self.out_dir,
        )
        self.assertTrue(res_tx.ok)
        info = _ffprobe(Path(res_tx.outputs[0]))
        self.assertIn("video", _stream_types(info))
        self.assertLess(_duration(info), 0.4)

        res_probe = registry.run_tool("vid_transform", self.mp4, {"action": "probe_json"}, self.out_dir)
        self.assertTrue(res_probe.ok)
        probe_path = Path(res_probe.outputs[0])
        self.assertEqual(probe_path.suffix, ".json")
        parsed = json.loads(probe_path.read_text(encoding="utf-8"))
        self.assertIn("streams", parsed)

    def test_aud_convert_all_formats(self) -> None:
        for fmt in ("mp3", "wav", "flac", "ogg", "aac", "m4a", "opus", "wma"):
            res = registry.run_tool("aud_convert", self.wav, {"format": fmt, "bitrate": "128k"}, self.out_dir)
            self.assertTrue(res.ok)
            out = Path(res.outputs[0])
            self.assertEqual(out.suffix.lower(), f".{fmt}")
            self.assertTrue(out.is_file() and out.stat().st_size > 0)
            self.assertIn("audio", _stream_types(_ffprobe(out)))

    def test_aud_trim(self) -> None:
        res = registry.run_tool(
            "aud_trim",
            self.wav,
            {"start": "0.02", "end": "0.14"},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        dur = _duration(_ffprobe(Path(res.outputs[0])))
        self.assertAlmostEqual(dur, 0.12, delta=0.05)

    def test_aud_merge(self) -> None:
        mp3 = Path(registry.run_tool("aud_convert", self.wav, {"format": "mp3"}, self.out_dir).outputs[0])
        res = registry.run_tool("aud_merge", [self.wav, mp3], {"format": "wav"}, self.out_dir)
        self.assertTrue(res.ok)
        dur = _duration(_ffprobe(Path(res.outputs[0])))
        self.assertGreater(dur, 0.35)

    def test_aud_resample(self) -> None:
        res = registry.run_tool(
            "aud_resample",
            self.wav,
            {"sample_rate": "48000", "channels": "stereo", "format": "wav"},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        astream = next(s for s in _ffprobe(Path(res.outputs[0]))["streams"] if s["codec_type"] == "audio")
        self.assertEqual(int(astream["sample_rate"]), 48000)
        self.assertEqual(int(astream["channels"]), 2)

    def test_aud_normalize_loudnorm_and_gain(self) -> None:
        res_ln = registry.run_tool("aud_normalize", self.wav, {"mode": "loudnorm"}, self.out_dir)
        self.assertTrue(res_ln.ok)
        self.assertIn("audio", _stream_types(_ffprobe(Path(res_ln.outputs[0]))))

        res_gain = registry.run_tool("aud_normalize", self.wav, {"mode": "gain", "gain_db": -3.0}, self.out_dir)
        self.assertTrue(res_gain.ok)
        self.assertIn("audio", _stream_types(_ffprobe(Path(res_gain.outputs[0]))))

    def test_aud_fx_fade_and_tempo(self) -> None:
        res = registry.run_tool(
            "aud_fx",
            self.wav,
            {"fade_in": 0.03, "fade_out": 0.03, "tempo": 2.0},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        dur = _duration(_ffprobe(Path(res.outputs[0])))
        self.assertLess(dur, 0.16)

    def test_aud_tags_edit_inspect_strip(self) -> None:
        mp3 = Path(registry.run_tool("aud_convert", self.wav, {"format": "mp3"}, self.out_dir).outputs[0])
        edited = Path(
            registry.run_tool(
                "aud_tags",
                mp3,
                {"action": "edit", "title": "Omni Song", "artist": "Tester", "album": "Suite"},
                self.out_dir,
            ).outputs[0]
        )
        inspected = registry.run_tool("aud_tags", edited, {"action": "inspect"}, self.out_dir)
        self.assertTrue(inspected.ok)
        tags_lower = {k.lower(): v for k, v in inspected.data["tags"].items()}
        self.assertEqual(tags_lower.get("title"), "Omni Song")
        self.assertEqual(tags_lower.get("artist"), "Tester")

        stripped = Path(registry.run_tool("aud_tags", edited, {"action": "strip"}, self.out_dir).outputs[0])
        stripped_info = registry.run_tool("aud_tags", stripped, {"action": "inspect"}, self.out_dir)
        stripped_lower = {k.lower(): v for k, v in stripped_info.data["tags"].items()}
        self.assertNotIn("title", stripped_lower)
        self.assertNotIn("artist", stripped_lower)

    def test_aud_visual_waveform_and_spectrogram(self) -> None:
        res = registry.run_tool(
            "aud_visual",
            self.wav,
            {"mode": "both", "width": 600, "height": 200},
            self.out_dir,
        )
        self.assertTrue(res.ok)
        self.assertEqual(len(res.outputs), 2)
        for out in res.outputs:
            p = Path(out)
            self.assertEqual(p.suffix, ".png")
            with Image.open(p) as im:
                self.assertEqual(im.size, (600, 200))
                self.assertGreater(len(im.getcolors(maxcolors=600 * 200) or [0, 1]), 1)

    def test_corrupt_empty_and_atomic_cleanup(self) -> None:
        empty_mp4 = fixtures.make_empty_file(self.in_dir, "empty.mp4")
        corrupt_mp4 = fixtures.make_corrupt_file(self.in_dir, "corrupt.mp4")
        corrupt_wav = fixtures.make_corrupt_file(self.in_dir, "corrupt.wav")

        for tool_id, bad_path in (
            ("vid_convert", empty_mp4),
            ("vid_convert", corrupt_mp4),
            ("aud_convert", corrupt_wav),
            ("aud_visual", corrupt_wav),
        ):
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool(tool_id, bad_path, {}, self.out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

        self.assertEqual(list(self.out_dir.iterdir()), [])

        with mock.patch("omniconvert.engines.media.find_binary", return_value=None):
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("vid_convert", self.mp4, {"format": "mkv"}, self.out_dir)
            self.assertEqual(ctx.exception.code, "MISSING_ENGINE")


if __name__ == "__main__":
    unittest.main()
