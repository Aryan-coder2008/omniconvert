"""Core safety, external tool runner, registry, and fixture tests."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import wave
import zipfile
from dataclasses import FrozenInstanceError
from pathlib import Path
from unittest import mock

import docx
import openpyxl
from fontTools.ttLib import TTFont
from PIL import Image
from pypdf import PdfReader

from omniconvert import registry
from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    ensure_inside,
    parse_bool,
    parse_float,
    parse_int,
    require_valid_file,
    safe_out_path,
)
from omniconvert.tools_external import find_binary, run_cmd
from tests import fixtures


class TestModelsAndSafety(unittest.TestCase):
    def test_conversion_error_fields(self) -> None:
        err = ConversionError("SAFETY_BLOCK", "blocked traversal")
        self.assertEqual(err.code, "SAFETY_BLOCK")
        self.assertEqual(err.message, "blocked traversal")
        self.assertIn("blocked traversal", str(err))

    def test_dataclasses_and_param_to_dict(self) -> None:
        param = ParamSpec(
            name="quality",
            label="Quality",
            kind="int",
            default=85,
            min_val=1,
            max_val=100,
            help="Output quality",
        )
        as_dict = param.to_dict()
        self.assertEqual(
            as_dict,
            {
                "name": "quality",
                "label": "Quality",
                "kind": "int",
                "default": 85,
                "choices": [],
                "min_val": 1,
                "max_val": 100,
                "help": "Output quality",
            },
        )
        json.dumps(as_dict)
        with self.assertRaises(FrozenInstanceError):
            param.default = 50  # type: ignore[misc]

        spec = ToolSpec(
            id="img.test",
            category="image",
            name="Test",
            description="Desc",
            engine="pillow",
            accepts=(".png",),
            params=(param,),
            runner=lambda inputs, params, out_dir: JobResult(True, "img.test", [], {}, 0),
        )
        self.assertFalse(spec.multi_input)
        with self.assertRaises(FrozenInstanceError):
            spec.id = "other"  # type: ignore[misc]

    def test_ensure_inside_allows_nested_and_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "sandbox"
            root.mkdir()
            nested = ensure_inside(root, root / "sub" / "file.txt")
            self.assertEqual(nested, (root / "sub" / "file.txt").resolve(strict=False))
            self.assertEqual(ensure_inside(root, root), root.resolve(strict=False))

    def test_ensure_inside_blocks_dotdot_and_prefix_sibling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "out"
            root.mkdir()
            with self.assertRaises(ConversionError) as ctx1:
                ensure_inside(root, root / ".." / "evil.txt")
            self.assertEqual(ctx1.exception.code, "SAFETY_BLOCK")

            sibling = base / "out_evil" / "evil.txt"
            with self.assertRaises(ConversionError) as ctx2:
                ensure_inside(root, sibling)
            self.assertEqual(ctx2.exception.code, "SAFETY_BLOCK")

    def test_ensure_inside_blocks_symlink_and_dir_symlink_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            outside = base / "outside"
            root.mkdir()
            outside.mkdir()
            secret = outside / "secret.txt"
            secret.write_text("topsecret", encoding="utf-8")

            file_link = root / "leak.txt"
            dir_link = root / "escape_dir"
            try:
                os.symlink(secret, file_link)
                os.symlink(outside, dir_link, target_is_directory=True)
            except OSError as exc:
                self.skipTest(f"OS symlink creation unavailable: {exc}")

            with self.assertRaises(ConversionError) as ctx1:
                ensure_inside(root, file_link)
            self.assertEqual(ctx1.exception.code, "SAFETY_BLOCK")

            with self.assertRaises(ConversionError) as ctx2:
                ensure_inside(root, dir_link / "new.txt")
            self.assertEqual(ctx2.exception.code, "SAFETY_BLOCK")

    def test_safe_out_path_defaults_and_zero_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "photo.png"
            src.write_bytes(b"PNGDATA")

            default_out = safe_out_path(src, None)
            self.assertTrue((Path(tmp) / "omniconvert_out").is_dir())
            self.assertEqual(default_out, (Path(tmp) / "omniconvert_out" / "photo.png").resolve())

            no_overwrite = safe_out_path(src, Path(tmp), overwrite=False)
            self.assertNotEqual(no_overwrite, src.resolve())
            self.assertEqual(no_overwrite.name, "photo_1.png")

            # Even if src does not exist yet on disk, never return src when overwrite=False.
            ghost_src = Path(tmp) / "ghost.png"
            ghost_out = safe_out_path(ghost_src, Path(tmp), overwrite=False)
            self.assertNotEqual(ghost_out, ghost_src.resolve(strict=False))
            self.assertEqual(ghost_out.name, "ghost_1.png")

            allowed_overwrite = safe_out_path(src, Path(tmp), overwrite=True)
            self.assertEqual(allowed_overwrite, src.resolve())

    def test_safe_out_path_collision_suffixes_ext_and_traversal_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "doc.txt"
            src.write_text("hi", encoding="utf-8")
            out_dir = base / "out"
            out_dir.mkdir()
            (out_dir / "doc_clean.md").write_text("0", encoding="utf-8")
            (out_dir / "doc_clean_1.md").write_text("1", encoding="utf-8")

            nxt = safe_out_path(src, out_dir, ext="md", suffix="_clean")
            self.assertEqual(nxt.name, "doc_clean_2.md")

            for bad_suffix in ("/../evil", "/../../evil"):
                with self.assertRaises(ConversionError) as ctx:
                    safe_out_path(src, out_dir, suffix=bad_suffix)
                self.assertEqual(ctx.exception.code, "SAFETY_BLOCK")

            outside = base / "outside.txt"
            outside.write_text("secret", encoding="utf-8")
            out_link = out_dir / "doc_trap.txt"
            try:
                os.symlink(outside, out_link)
            except OSError:
                pass
            else:
                with self.assertRaises(ConversionError) as ctx_link:
                    safe_out_path(src, out_dir, suffix="_trap")
                self.assertEqual(ctx_link.exception.code, "SAFETY_BLOCK")

    def test_require_valid_file_rejects_missing_dir_and_empty(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            missing = base / "missing.txt"
            with self.assertRaises(ConversionError) as c1:
                require_valid_file(missing)
            self.assertEqual(c1.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c2:
                require_valid_file(base)
            self.assertEqual(c2.exception.code, "INVALID_INPUT")

            empty = fixtures.make_empty_file(base)
            with self.assertRaises(ConversionError) as c3:
                require_valid_file(empty)
            self.assertEqual(c3.exception.code, "INVALID_INPUT")

            valid = base / "ok.txt"
            valid.write_text("ok", encoding="utf-8")
            self.assertEqual(require_valid_file(valid), valid)

    def test_param_parsers(self) -> None:
        for truthy in (True, 1, "true", "TRUE", "1", "yes", "on"):
            self.assertTrue(parse_bool(truthy))
        for falsy in (False, 0, "false", "0", "no", "off"):
            self.assertFalse(parse_bool(falsy))
        for bad_bool in ("maybe", 2, None, []):
            with self.assertRaises(ConversionError) as ctx:
                parse_bool(bad_bool)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

        self.assertEqual(parse_int(" 10 ", "q", lo=1, hi=10), 10)
        self.assertEqual(parse_int(1.0, "q", lo=1, hi=10), 1)
        for bad_int in (True, False, "1.5", 1.5, "abc", None, 0, 11):
            with self.assertRaises(ConversionError) as ctx:
                parse_int(bad_int, "q", lo=1, hi=10)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

        self.assertAlmostEqual(parse_float("2.5", "scale", lo=0.5, hi=2.5), 2.5)
        self.assertAlmostEqual(parse_float(1, "scale", lo=0.5, hi=2.5), 1.0)
        for bad_float in (True, False, "nan", "inf", float("nan"), float("inf"), "x", 0.4, 2.6):
            with self.assertRaises(ConversionError) as ctx:
                parse_float(bad_float, "scale", lo=0.5, hi=2.5)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")


class TestToolsExternal(unittest.TestCase):
    def test_find_binary_ffmpeg_7z_and_missing(self) -> None:
        ffmpeg_path = find_binary("ffmpeg")
        sevenz_path = find_binary("7z")
        self.assertIsNotNone(ffmpeg_path)
        self.assertIsNotNone(sevenz_path)
        self.assertTrue(Path(ffmpeg_path).is_file())
        self.assertTrue(Path(sevenz_path).is_file())
        self.assertIsNone(find_binary("definitely_missing_binary_omniconvert_xyz"))

    def test_find_binary_prefers_local_bin_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            fake_exe = bin_dir / "customtool.exe"
            fake_exe.write_bytes(b"MZ")
            prev_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                found = find_binary("customtool")
            finally:
                os.chdir(prev_cwd)
            self.assertIsNotNone(found)
            self.assertEqual(Path(found).resolve(), fake_exe.resolve())

    def test_run_cmd_success_error_timeout_missing_and_flags(self) -> None:
        proc = run_cmd([sys.executable, "-c", "print('ok')"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("ok", proc.stdout)

        with self.assertRaises(ConversionError) as c_missing:
            run_cmd(["definitely_missing_binary_omniconvert_xyz", "--help"])
        self.assertEqual(c_missing.exception.code, "MISSING_ENGINE")

        with self.assertRaises(ConversionError) as c_fail:
            run_cmd([sys.executable, "-c", "import sys; sys.stderr.write('bad-arg'); sys.exit(3)"])
        self.assertEqual(c_fail.exception.code, "INVALID_INPUT")
        self.assertIn("bad-arg", c_fail.exception.message)

        with self.assertRaises(ConversionError) as c_timeout:
            run_cmd([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.1)  # type: ignore[arg-type]
        self.assertEqual(c_timeout.exception.code, "INVALID_INPUT")

        if sys.platform == "win32":
            with mock.patch("subprocess.run") as mocked_run:
                mocked_run.return_value = subprocess.CompletedProcess([sys.executable], 0, "", "")
                run_cmd([sys.executable, "-V"])
                kwargs = mocked_run.call_args.kwargs
                self.assertEqual(kwargs.get("creationflags"), subprocess.CREATE_NO_WINDOW)


class TestRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self._saved_tools = dict(registry.TOOLS)
        registry.TOOLS.clear()

    def tearDown(self) -> None:
        registry.TOOLS.clear()
        registry.TOOLS.update(self._saved_tools)

    def _register_sample_tools(self) -> None:
        def echo_runner(inputs: list[Path], params: dict, out_dir: Path | None) -> JobResult:
            time.sleep(0.015)
            return JobResult(True, "img.echo", [str(inputs[0])], {"params": dict(params)}, 0)

        def gen_runner(inputs: list[Path], params: dict, out_dir: Path | None) -> JobResult:
            return JobResult(True, "util.gen", [], {"len": params["length"], "secret": params["secret"]}, 0)

        t1 = ToolSpec(
            id="img.echo",
            category="image",
            name="Image Echo",
            description="Resize or echo PNG images",
            engine="pillow",
            accepts=(".png", ".jpg"),
            params=(
                ParamSpec("quality", "Quality", "int", 85, min_val=1, max_val=100),
                ParamSpec("strip", "Strip EXIF", "bool", False),
                ParamSpec("fmt", "Format", "choice", "png", choices=("png", "jpg")),
            ),
            runner=echo_runner,
            multi_input=False,
        )
        t2 = ToolSpec(
            id="util.gen",
            category="crypto",
            name="Token Generator",
            description="Generates random token without input file",
            engine="stdlib",
            accepts=(),
            params=(
                ParamSpec("length", "Length", "int", 16, min_val=4, max_val=64),
                ParamSpec("secret", "Secret", "password", ""),
            ),
            runner=gen_runner,
            multi_input=True,
        )
        registry.register_many([t1, t2])

    def test_register_lookup_and_filter(self) -> None:
        self._register_sample_tools()
        self.assertEqual(registry.get_tool("img.echo").name, "Image Echo")

        with self.assertRaises(ConversionError) as ctx:
            registry.get_tool("missing.tool")
        self.assertEqual(ctx.exception.code, "UNSUPPORTED_FORMAT")

        all_tools = registry.list_tools()
        self.assertEqual(len(all_tools), 2)
        json.dumps(all_tools)
        self.assertEqual(len(registry.list_tools(category="image")), 1)
        self.assertEqual(registry.list_tools(query="resize")[0]["id"], "img.echo")
        self.assertEqual(registry.list_tools(query=".jpg")[0]["id"], "img.echo")
        self.assertEqual(registry.list_tools(query="token")[0]["id"], "util.gen")

    def test_run_tool_validation_defaults_and_duration(self) -> None:
        self._register_sample_tools()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            empty = fixtures.make_empty_file(base)
            png = fixtures.make_png(base)

            with self.assertRaises(ConversionError) as c_empty_in:
                registry.run_tool("img.echo", [])
            self.assertEqual(c_empty_in.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c_zero:
                registry.run_tool("img.echo", [empty])
            self.assertEqual(c_zero.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c_multi:
                registry.run_tool("img.echo", [png, png])
            self.assertEqual(c_multi.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c_bad_param:
                registry.run_tool("img.echo", [png], params={"quality": 500})
            self.assertEqual(c_bad_param.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c_bad_choice:
                registry.run_tool("img.echo", [png], params={"fmt": "bmp"})
            self.assertEqual(c_bad_choice.exception.code, "INVALID_INPUT")

            res = registry.run_tool("img.echo", [png], params={"quality": "90", "strip": "true"})
            self.assertTrue(res.ok)
            self.assertEqual(res.tool_id, "img.echo")
            self.assertGreaterEqual(res.duration_ms, 10)
            self.assertEqual(res.data["params"], {"quality": 90, "strip": True, "fmt": "png"})

            gen_res = registry.run_tool("util.gen", [], params={"secret": None})
            self.assertTrue(gen_res.ok)
            self.assertEqual(gen_res.data["len"], 16)
            self.assertEqual(gen_res.data["secret"], "")

    def test_run_tool_directory_accepts_contract(self) -> None:
        dir_only = ToolSpec(
            id="util.dir_only",
            category="security",
            name="Dir Only",
            description="Accepts directories",
            engine="stdlib",
            accepts=("dir",),
            params=(),
            runner=lambda inputs, params, out_dir: JobResult(True, "util.dir_only", [], {"dir": str(inputs[0])}, 0),
        )
        dir_or_file = ToolSpec(
            id="arc.mixed",
            category="archive",
            name="Dir or File",
            description="Accepts files and directories",
            engine="stdlib",
            accepts=("*", "dir"),
            params=(),
            runner=lambda inputs, params, out_dir: JobResult(True, "arc.mixed", [], {"n": len(inputs)}, 0),
            multi_input=True,
        )
        registry.register_many([dir_only, dir_or_file])
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            png = fixtures.make_png(base)
            empty = fixtures.make_empty_file(base)

            res_dir = registry.run_tool("util.dir_only", [base])
            self.assertTrue(res_dir.ok)
            self.assertEqual(res_dir.data["dir"], str(base))

            with self.assertRaises(ConversionError) as c_file_to_dir:
                registry.run_tool("util.dir_only", [png])
            self.assertEqual(c_file_to_dir.exception.code, "INVALID_INPUT")

            for blank_in in ("", [""], ["   "]):
                with self.assertRaises(ConversionError) as c_blank:
                    registry.run_tool("util.dir_only", blank_in)
                self.assertEqual(c_blank.exception.code, "INVALID_INPUT")

            with self.assertRaises(ConversionError) as c_missing:
                registry.run_tool("util.dir_only", [base / "missing"])
            self.assertEqual(c_missing.exception.code, "INVALID_INPUT")

            res_mix = registry.run_tool("arc.mixed", [base, png])
            self.assertEqual(res_mix.data["n"], 2)

            with self.assertRaises(ConversionError) as c_zero:
                registry.run_tool("arc.mixed", [base, empty])
            self.assertEqual(c_zero.exception.code, "INVALID_INPUT")

    def test_load_all_engines_clean_without_engines_package(self) -> None:
        loaded = registry.load_all_engines()
        self.assertIsInstance(loaded, list)


class TestFixtures(unittest.TestCase):
    def test_all_fixture_generators(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)

            png = fixtures.make_png(d)
            with Image.open(png) as im:
                self.assertEqual(im.format, "PNG")

            jpg = fixtures.make_jpg(d)
            with Image.open(jpg) as im:
                self.assertEqual(im.format, "JPEG")

            gif = fixtures.make_gif(d)
            with Image.open(gif) as im:
                self.assertEqual(im.format, "GIF")
                self.assertGreaterEqual(getattr(im, "n_frames", 1), 2)

            pdf = fixtures.make_pdf(d)
            reader = PdfReader(str(pdf))
            self.assertGreaterEqual(len(reader.pages), 2)

            doc_p = fixtures.make_docx(d)
            doc_obj = docx.Document(str(doc_p))
            self.assertTrue(any(p.text.strip() for p in doc_obj.paragraphs))

            xlsx_p = fixtures.make_xlsx(d)
            wb = openpyxl.load_workbook(str(xlsx_p))
            self.assertGreaterEqual(wb.active.max_row, 2)

            db_p = fixtures.make_sqlite(d)
            conn = sqlite3.connect(str(db_p))
            try:
                rows = conn.execute("SELECT COUNT(*) FROM items").fetchone()
                self.assertGreaterEqual(rows[0], 1)
            finally:
                conn.close()

            wav_p = fixtures.make_wav(d)
            with wave.open(str(wav_p), "rb") as wf:
                self.assertGreater(wf.getnframes(), 0)

            mp4_p = fixtures.make_mp4(d)
            self.assertGreater(mp4_p.stat().st_size, 0)
            self.assertIn(b"ftyp", mp4_p.read_bytes()[:64])

            ttf_p = fixtures.make_ttf(d)
            font = TTFont(str(ttf_p))
            self.assertIn("glyf", font)
            font.close()

            zip_p = fixtures.make_zip(d)
            with zipfile.ZipFile(zip_p, "r") as zf:
                self.assertGreaterEqual(len(zf.namelist()), 1)

            tgz_p = fixtures.make_tar_gz(d)
            with tarfile.open(tgz_p, "r:gz") as tf:
                self.assertGreaterEqual(len(tf.getnames()), 1)

            slip_p = fixtures.make_zipslip_zip(d)
            with zipfile.ZipFile(slip_p, "r") as zf:
                self.assertIn("../evil.txt", zf.namelist())

            empty_p = fixtures.make_empty_file(d)
            self.assertTrue(empty_p.is_file())
            self.assertEqual(empty_p.stat().st_size, 0)

            corrupt_p = fixtures.make_corrupt_file(d)
            self.assertGreater(corrupt_p.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()
