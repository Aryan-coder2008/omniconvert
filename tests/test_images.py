"""TDD tests for all 18 OmniConvert image tools (IMG)."""

from __future__ import annotations

import importlib
import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image
from pypdf import PdfReader

from omniconvert import registry
from omniconvert.engines import images as img_engine
from omniconvert.models import ConversionError
from tests import fixtures

EXPECTED_TOOL_IDS = (
    "img_convert",
    "img_resize",
    "img_compress",
    "img_crop_pad",
    "img_rotate_flip",
    "img_tone",
    "img_filter",
    "img_cv_fx",
    "img_watermark",
    "img_frame",
    "img_contact_sheet",
    "img_exif",
    "img_ico_bundle",
    "img_to_pdf",
    "img_anim_frames",
    "img_palette",
    "img_alpha",
    "img_stitch_diff",
)


def _make_noisy_png(out_dir: Path, name: str = "noisy.png", size: tuple[int, int] = (256, 256)) -> Path:
    rng = np.random.default_rng(42)
    arr = rng.integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)
    p = out_dir / name
    Image.fromarray(arr, mode="RGB").save(p, format="PNG")
    return p


def _make_patterned_png(out_dir: Path, name: str = "pattern.png", size: tuple[int, int] = (96, 64)) -> Path:
    w, h = size
    arr = np.zeros((h, w, 3), dtype=np.uint8)
    arr[:, : w // 2] = (30, 144, 255)
    arr[:, w // 2 :] = (240, 200, 40)
    arr[h // 4 : 3 * h // 4, w // 4 : 3 * w // 4] = (200, 40, 90)
    p = out_dir / name
    Image.fromarray(arr, mode="RGB").save(p, format="PNG")
    return p


def _make_rgba_png(out_dir: Path, name: str = "rgba.png", size: tuple[int, int] = (64, 64)) -> Path:
    w, h = size
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    arr[:, :, :3] = (20, 120, 220)
    arr[:, :, 3] = 255
    arr[: h // 2, : w // 2, 3] = 0
    p = out_dir / name
    Image.fromarray(arr, mode="RGBA").save(p, format="PNG")
    return p


class TestImagesEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._saved_tools = dict(registry.TOOLS)

    @classmethod
    def tearDownClass(cls) -> None:
        registry.TOOLS.clear()
        registry.TOOLS.update(cls._saved_tools)

    def setUp(self) -> None:
        registry.TOOLS.clear()
        img_engine.register_images()

    def test_00_registration_and_metadata(self) -> None:
        specs = img_engine.register_images()
        self.assertEqual(len(specs), 18)
        self.assertEqual(tuple(s.id for s in specs), EXPECTED_TOOL_IDS)
        listed = registry.list_tools(category="IMG")
        self.assertEqual(len(listed), 18)
        json.dumps(listed)

        registry.TOOLS.clear()
        loaded = registry.load_all_engines()
        self.assertIn("omniconvert.engines.images", loaded)
        importlib.reload(img_engine)
        for tid in EXPECTED_TOOL_IDS:
            self.assertIn(tid, registry.TOOLS)

    def test_01_img_convert_all_formats_and_rgba_to_jpg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rgba = _make_rgba_png(d)
            out_dir = d / "out"
            expected_formats = {
                "PNG": "PNG",
                "JPG": "JPEG",
                "WEBP": "WEBP",
                "BMP": "BMP",
                "TIFF": "TIFF",
                "GIF": "GIF",
                "ICO": "ICO",
                "PPM": "PPM",
                "TGA": "TGA",
            }
            for fmt, pil_fmt in expected_formats.items():
                res = registry.run_tool("img_convert", rgba, {"format": fmt, "bg_color": "#FFFFFF"}, out_dir)
                self.assertTrue(res.ok)
                out_path = Path(res.outputs[0])
                self.assertTrue(out_path.is_file())
                with Image.open(out_path) as im:
                    self.assertEqual(im.format, pil_fmt)
                    if fmt == "JPG":
                        self.assertEqual(im.mode, "RGB")
                        self.assertEqual(im.getpixel((4, 4)), (255, 255, 255))

    def test_02_img_resize_modes_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_patterned_png(d, size=(120, 60))
            out_dir = d / "out"

            r_exact = registry.run_tool(
                "img_resize", src, {"mode": "exact", "width": 50, "height": 50}, out_dir
            )
            with Image.open(r_exact.outputs[0]) as im:
                self.assertEqual(im.size, (50, 50))

            r_fit = registry.run_tool(
                "img_resize", src, {"mode": "fit", "width": 60, "height": 60}, out_dir
            )
            with Image.open(r_fit.outputs[0]) as im:
                self.assertEqual(im.size, (60, 30))

            r_scale = registry.run_tool(
                "img_resize", src, {"mode": "scale", "scale_percent": 50.0}, out_dir
            )
            with Image.open(r_scale.outputs[0]) as im:
                self.assertEqual(im.size, (60, 30))

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("img_resize", src, {"mode": "exact", "width": 0, "height": 0}, out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_03_img_compress_quality_and_target_kb_ceiling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            noisy = _make_noisy_png(d, size=(256, 256))
            out_dir = d / "out"

            r_q = registry.run_tool("img_compress", noisy, {"format": "JPG", "quality": 40}, out_dir)
            self.assertTrue(Path(r_q.outputs[0]).is_file())
            self.assertLess(Path(r_q.outputs[0]).stat().st_size, noisy.stat().st_size)

            # Target KB reachable via binary search (JPG & WEBP)
            r_kb = registry.run_tool("img_compress", noisy, {"format": "JPG", "target_kb": 18}, out_dir)
            out_kb = Path(r_kb.outputs[0])
            self.assertTrue(r_kb.data["target_reached"])
            self.assertLessEqual(out_kb.stat().st_size, 18 * 1024)

            r_webp_kb = registry.run_tool("img_compress", noisy, {"format": "WEBP", "target_kb": 20}, out_dir)
            self.assertTrue(r_webp_kb.data["target_reached"])
            self.assertLessEqual(Path(r_webp_kb.outputs[0]).stat().st_size, 20 * 1024)

            # Target KB unreachable ceiling (even quality=1 exceeds 1 KB on 256x256 random noise)
            r_ceil = registry.run_tool("img_compress", noisy, {"format": "JPG", "target_kb": 1}, out_dir)
            self.assertTrue(Path(r_ceil.outputs[0]).is_file())
            self.assertFalse(r_ceil.data["target_reached"])
            self.assertEqual(r_ceil.data["quality_used"], 1)

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("img_compress", noisy, {"format": "PNG", "target_kb": 10}, out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_04_img_crop_pad_modes_and_bounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_patterned_png(d, size=(120, 60))
            out_dir = d / "out"

            r_crop = registry.run_tool("img_crop_pad", src, {"mode": "aspect_crop", "aspect": "1:1"}, out_dir)
            with Image.open(r_crop.outputs[0]) as im:
                self.assertEqual(im.size, (60, 60))

            r_pad = registry.run_tool(
                "img_crop_pad", src, {"mode": "aspect_pad", "aspect": "1:1", "pad_color": "#112233"}, out_dir
            )
            with Image.open(r_pad.outputs[0]) as im:
                self.assertEqual(im.size, (120, 120))
                self.assertEqual(im.convert("RGB").getpixel((5, 5)), (0x11, 0x22, 0x33))

            r_px = registry.run_tool(
                "img_crop_pad",
                src,
                {"mode": "rect_px", "x": 10, "y": 10, "width": 40, "height": 20},
                out_dir,
            )
            with Image.open(r_px.outputs[0]) as im:
                self.assertEqual(im.size, (40, 20))

            r_norm = registry.run_tool(
                "img_crop_pad",
                src,
                {"mode": "rect_norm", "x": 0.25, "y": 0.25, "width": 0.5, "height": 0.5},
                out_dir,
            )
            with Image.open(r_norm.outputs[0]) as im:
                self.assertEqual(im.size, (60, 30))

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool(
                    "img_crop_pad",
                    src,
                    {"mode": "rect_px", "x": 100, "y": 0, "width": 50, "height": 20},
                    out_dir,
                )
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_05_img_rotate_flip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_patterned_png(d, size=(80, 40))
            out_dir = d / "out"

            r90 = registry.run_tool("img_rotate_flip", src, {"angle": 90, "flip": "none"}, out_dir)
            with Image.open(r90.outputs[0]) as im:
                self.assertEqual(im.size, (40, 80))

            r_flip = registry.run_tool("img_rotate_flip", src, {"angle": 0, "flip": "horizontal"}, out_dir)
            with Image.open(r_flip.outputs[0]) as im:
                self.assertEqual(im.convert("RGB").getpixel((2, 2)), (240, 200, 40))

            r45 = registry.run_tool("img_rotate_flip", src, {"angle": 45, "expand": True}, out_dir)
            with Image.open(r45.outputs[0]) as im:
                self.assertGreater(im.width, 80)

    def test_06_img_tone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rgba = _make_rgba_png(d)
            out_dir = d / "out"
            res = registry.run_tool(
                "img_tone",
                rgba,
                {"brightness": 1.5, "contrast": 1.2, "saturation": 0.8, "sharpness": 1.5},
                out_dir,
            )
            with Image.open(res.outputs[0]) as im:
                self.assertEqual(im.mode, "RGBA")
                self.assertEqual(im.getpixel((4, 4))[3], 0)
                self.assertGreater(im.getpixel((48, 48))[0], 20)

    def test_07_img_filter_all_studio_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_png(d)
            out_dir = d / "out"

            for flt in ("grayscale", "sepia", "invert", "blur", "sharpen", "emboss"):
                res = registry.run_tool("img_filter", src, {"filter": flt, "strength": 1.5}, out_dir)
                out_p = Path(res.outputs[0])
                self.assertTrue(out_p.is_file())
                with Image.open(out_p) as im:
                    self.assertEqual(im.size, (64, 64))
                    if flt == "invert":
                        self.assertEqual(im.convert("RGB").getpixel((10, 10)), (225, 111, 0))
                    elif flt == "grayscale":
                        r, g, b = im.convert("RGB").getpixel((10, 10))
                        self.assertEqual((r, g), (g, b))

    def test_08_img_cv_fx_all_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_patterned_png(d, size=(80, 80))
            out_dir = d / "out"

            for fx in ("pencil_sketch", "canny_edges", "adaptive_threshold", "denoise"):
                res = registry.run_tool("img_cv_fx", src, {"effect": fx}, out_dir)
                out_p = Path(res.outputs[0])
                self.assertTrue(out_p.is_file())
                with Image.open(out_p) as im:
                    self.assertEqual(im.size, (80, 80))
                    if fx == "canny_edges":
                        arr = np.asarray(im.convert("L"))
                        self.assertGreater(int(np.max(arr)), 0)

    def test_09_img_watermark_text_and_logo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            base = fixtures.make_png(d, "base.png")
            logo = _make_patterned_png(d, "logo.png", size=(32, 32))
            out_dir = d / "out"

            r_txt = registry.run_tool(
                "img_watermark",
                base,
                {"text": "OMNI", "opacity": 0.9, "anchor": "center", "color": "#FFFFFF"},
                out_dir,
            )
            with Image.open(base) as orig, Image.open(r_txt.outputs[0]) as wm:
                diff = np.abs(np.asarray(orig, dtype=np.int16) - np.asarray(wm.convert("RGB"), dtype=np.int16))
                self.assertGreater(int(diff.sum()), 0)

            r_logo = registry.run_tool(
                "img_watermark",
                base,
                {"text": "", "logo_path": str(logo), "opacity": 0.8, "scale": 0.5, "anchor": "top_left"},
                out_dir,
            )
            with Image.open(r_logo.outputs[0]) as wm_logo:
                self.assertEqual(wm_logo.size, (64, 64))
                self.assertNotEqual(wm_logo.convert("RGB").getpixel((14, 14)), (30, 144, 255))

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("img_watermark", base, {"text": "", "logo_path": ""}, out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_10_img_frame(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_png(d)
            out_dir = d / "out"
            res = registry.run_tool(
                "img_frame",
                src,
                {"radius": 12, "border_px": 4, "border_color": "#FFFFFF", "shadow_px": 10},
                out_dir,
            )
            with Image.open(res.outputs[0]) as im:
                self.assertEqual(im.mode, "RGBA")
                self.assertGreater(im.width, 64)
                self.assertGreater(im.height, 64)
                self.assertEqual(im.getpixel((0, 0))[3], 0)

    def test_11_img_contact_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            a = fixtures.make_png(d, "a.png")
            b = fixtures.make_jpg(d, "b.jpg")
            c = _make_patterned_png(d, "c.png")
            out_dir = d / "out"

            res = registry.run_tool(
                "img_contact_sheet",
                [a, b, c],
                {"cols": 2, "thumb_size": 64, "gap": 8, "labels": True},
                out_dir,
            )
            with Image.open(res.outputs[0]) as im:
                self.assertGreaterEqual(im.width, 2 * 64 + 3 * 8)
                self.assertGreaterEqual(im.height, 2 * 64 + 3 * 8)

    def test_12_img_exif_inspect_and_strip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = d / "with_exif.jpg"
            im = Image.new("RGB", (48, 48), (100, 150, 200))
            exif = Image.Exif()
            exif[0x010F] = "OmniCam"
            exif[0x0110] = "ModelZ"
            im.save(src, format="JPEG", exif=exif)
            out_dir = d / "out"

            r_insp = registry.run_tool("img_exif", src, {"action": "inspect"}, out_dir)
            payload = json.loads(Path(r_insp.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(payload.get("Make"), "OmniCam")
            self.assertEqual(r_insp.data["exif"].get("Model"), "ModelZ")

            r_strip = registry.run_tool("img_exif", src, {"action": "strip"}, out_dir)
            with Image.open(r_strip.outputs[0]) as clean:
                self.assertEqual(len(clean.getexif()), 0)

    def test_13_img_ico_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_patterned_png(d, size=(256, 256))
            out_dir = d / "out"

            res = registry.run_tool("img_ico_bundle", src, {"sizes": "16,32,48,64,128,256"}, out_dir)
            out_ico = Path(res.outputs[0])
            self.assertEqual(out_ico.suffix.lower(), ".ico")
            with Image.open(out_ico) as ico:
                self.assertEqual(ico.format, "ICO")
                sizes = ico.info.get("sizes", set())
                self.assertTrue({(16, 16), (32, 32), (256, 256)}.issubset(sizes))

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("img_ico_bundle", src, {"sizes": "bad,999"}, out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_14_img_to_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            a = fixtures.make_png(d, "p1.png")
            b = fixtures.make_jpg(d, "p2.jpg")
            out_dir = d / "out"

            for ps in ("image", "A4", "Letter"):
                res = registry.run_tool("img_to_pdf", [a, b], {"page_size": ps}, out_dir)
                pdf_path = Path(res.outputs[0])
                self.assertEqual(pdf_path.suffix.lower(), ".pdf")
                reader = PdfReader(str(pdf_path))
                self.assertEqual(len(reader.pages), 2)

    def test_15_img_anim_frames_extract_and_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            gif = fixtures.make_gif(d)
            out_dir = d / "out"

            r_ext = registry.run_tool("img_anim_frames", gif, {"mode": "extract"}, out_dir)
            self.assertGreaterEqual(len(r_ext.outputs), 2)
            for p in r_ext.outputs:
                with Image.open(p) as frame:
                    self.assertEqual(frame.format, "PNG")

            f1 = fixtures.make_png(d, "f1.png")
            f2 = _make_patterned_png(d, "f2.png", size=(80, 50))
            for fmt in ("GIF", "WEBP"):
                r_bld = registry.run_tool(
                    "img_anim_frames", [f1, f2], {"mode": "build", "format": fmt, "duration_ms": 80}, out_dir
                )
                anim_p = Path(r_bld.outputs[0])
                with Image.open(anim_p) as anim:
                    self.assertEqual(getattr(anim, "n_frames", 1), 2)
                if fmt == "WEBP":
                    r_ext_w = registry.run_tool("img_anim_frames", anim_p, {"mode": "extract"}, out_dir)
                    self.assertEqual(len(r_ext_w.outputs), 2)

    def test_16_img_palette(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            pat = _make_patterned_png(d)
            solid = fixtures.make_png(d)
            out_dir = d / "out"

            res = registry.run_tool("img_palette", pat, {"colors": 3, "output_format": "both"}, out_dir)
            exts = {Path(p).suffix.lower() for p in res.outputs}
            self.assertEqual(exts, {".png", ".json", ".css"})
            self.assertEqual(len(res.data["colors"]), 3)
            css_p = next(Path(p) for p in res.outputs if p.endswith(".css"))
            self.assertIn("--color-1:", css_p.read_text(encoding="utf-8"))

            res_solid = registry.run_tool("img_palette", solid, {"colors": 5, "output_format": "json"}, out_dir)
            self.assertGreaterEqual(len(res_solid.data["colors"]), 1)

    def test_17_img_alpha_colorkey_and_flatten(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            blue = fixtures.make_png(d)
            out_dir = d / "out"

            r_key = registry.run_tool(
                "img_alpha", blue, {"mode": "colorkey", "color": "#1E90FF", "tolerance": 15}, out_dir
            )
            with Image.open(r_key.outputs[0]) as keyed:
                self.assertEqual(keyed.mode, "RGBA")
                self.assertEqual(keyed.getpixel((10, 10))[3], 0)

            r_flat = registry.run_tool(
                "img_alpha", r_key.outputs[0], {"mode": "flatten", "color": "#FF0000"}, out_dir
            )
            with Image.open(r_flat.outputs[0]) as flat:
                self.assertEqual(flat.mode, "RGB")
                self.assertEqual(flat.getpixel((10, 10)), (255, 0, 0))

    def test_18_img_stitch_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            a = fixtures.make_png(d, "a.png")
            b = fixtures.make_jpg(d, "b.jpg")
            out_dir = d / "out"

            r_h = registry.run_tool("img_stitch_diff", [a, b], {"mode": "horizontal", "gap": 10}, out_dir)
            with Image.open(r_h.outputs[0]) as im:
                self.assertEqual(im.size, (64 + 10 + 64, 64))

            r_v = registry.run_tool("img_stitch_diff", [a, b], {"mode": "vertical", "gap": 4}, out_dir)
            with Image.open(r_v.outputs[0]) as im:
                self.assertEqual(im.size, (64, 64 + 4 + 64))

            r_diff = registry.run_tool("img_stitch_diff", [a, b], {"mode": "diff", "threshold": 5}, out_dir)
            self.assertGreater(r_diff.data["diff_pixels"], 0)
            self.assertTrue(Path(r_diff.outputs[0]).is_file())

            r_same = registry.run_tool("img_stitch_diff", [a, a], {"mode": "diff", "threshold": 5}, out_dir)
            self.assertEqual(r_same.data["diff_pixels"], 0)

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("img_stitch_diff", [a], {"mode": "horizontal"}, out_dir)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_19_errors_zero_byte_corrupt_and_zero_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            out_dir = d / "out"
            out_dir.mkdir()

            empty_png = fixtures.make_empty_file(d, "empty.png")
            with self.assertRaises(ConversionError) as c_empty:
                registry.run_tool("img_convert", empty_png, {"format": "WEBP"}, out_dir)
            self.assertEqual(c_empty.exception.code, "INVALID_INPUT")

            corrupt_png = fixtures.make_corrupt_file(d, "corrupt.png")
            with self.assertRaises(ConversionError) as c_corrupt:
                registry.run_tool("img_convert", corrupt_png, {"format": "WEBP"}, out_dir)
            self.assertEqual(c_corrupt.exception.code, "INVALID_INPUT")

            trunc_png = d / "trunc.png"
            trunc_png.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00")
            with self.assertRaises(ConversionError) as c_trunc:
                registry.run_tool("img_resize", trunc_png, {"mode": "scale", "scale_percent": 50}, out_dir)
            self.assertEqual(c_trunc.exception.code, "INVALID_INPUT")
            self.assertEqual(list(out_dir.iterdir()), [])

            # Zero-overwrite default & overwrite=True behavior
            src = fixtures.make_png(d, "orig.png")
            orig_bytes = src.read_bytes()
            r1 = registry.run_tool("img_convert", src, {"format": "PNG", "overwrite": False}, d)
            self.assertNotEqual(Path(r1.outputs[0]).resolve(), src.resolve())
            self.assertEqual(src.read_bytes(), orig_bytes)

            r2 = registry.run_tool("img_convert", src, {"format": "PNG", "overwrite": True}, d)
            self.assertEqual(Path(r2.outputs[0]).resolve(), src.resolve())

            with self.assertRaises(ConversionError) as c_multi:
                registry.run_tool("img_convert", [src, src], {"format": "WEBP"}, out_dir)
            self.assertEqual(c_multi.exception.code, "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
