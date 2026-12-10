"""Tests for omniconvert.engines.archives_fonts (7 ARC tools)."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import stat
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from fontTools.ttLib import TTFont

from omniconvert import registry
from omniconvert.engines import archives_fonts
from omniconvert.models import ConversionError
from tests import fixtures


class TestArchivesAndFonts(unittest.TestCase):
    def setUp(self) -> None:
        archives_fonts.register_archives_fonts()

    def test_all_7_arc_tools_registered(self) -> None:
        expected = {
            "arc_create",
            "arc_extract",
            "arc_repack",
            "arc_protect",
            "arc_inspect",
            "font_convert",
            "font_subset",
        }
        arc_tools = {t["id"] for t in registry.list_tools(category="ARC")}
        self.assertTrue(expected.issubset(arc_tools))
        self.assertEqual(len(arc_tools), 7)

    def test_arc_create_formats_and_directory_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / "bundle"
            (folder / "nested").mkdir(parents=True)
            (folder / "a.txt").write_text("alpha", encoding="utf-8")
            (folder / "nested" / "b.txt").write_text("beta", encoding="utf-8")
            extra = base / "extra.txt"
            extra.write_text("gamma", encoding="utf-8")
            out_dir = base / "out"

            for fmt in ("zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz"):
                res = registry.run_tool(
                    "arc_create",
                    [folder, extra],
                    params={"format": fmt, "archive_name": f"pkg_{fmt.replace('.', '_')}"},
                    output_dir=out_dir,
                )
                self.assertTrue(res.ok, f"Failed format {fmt}")
                self.assertEqual(len(res.outputs), 1)
                arc_p = Path(res.outputs[0])
                self.assertTrue(arc_p.is_file())
                self.assertGreater(arc_p.stat().st_size, 0)
                self.assertTrue(arc_p.name.endswith(f".{fmt}"))

                insp = registry.run_tool("arc_inspect", [arc_p], params={"write_report": False})
                names = [e["path"] for e in insp.data["entries"]]
                self.assertTrue(any(n.endswith("a.txt") for n in names))
                self.assertTrue(any(n.endswith("b.txt") for n in names))
                self.assertTrue(any(n.endswith("extra.txt") for n in names))

    def test_arc_create_blocks_traversal_in_archive_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            f = base / "hello.txt"
            f.write_text("hello", encoding="utf-8")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("arc_create", [f], params={"archive_name": "../evil"}, output_dir=base / "out")
            self.assertEqual(ctx.exception.code, "SAFETY_BLOCK")

    def test_arc_extract_zip_tar_7z_and_zero_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            z = fixtures.make_zip(base)
            tgz = fixtures.make_tar_gz(base)
            out = base / "out"

            r1 = registry.run_tool("arc_extract", [z], output_dir=out)
            self.assertTrue(r1.ok)
            self.assertTrue((out / "sample" / "hello.txt").is_file())
            self.assertTrue((out / "sample" / "sub" / "data.json").is_file())

            # Zero overwrite: extracting again creates collision-safe folder
            r2 = registry.run_tool("arc_extract", [z], output_dir=out)
            self.assertTrue(r2.ok)
            self.assertTrue((out / "sample_1" / "hello.txt").is_file())

            # Tar.gz extraction strips .tar.gz cleanly
            r3 = registry.run_tool("arc_extract", [tgz], output_dir=out)
            self.assertTrue(r3.ok)
            self.assertTrue((out / "sample_2" / "hello.txt").is_file())

            # 7z extraction
            src_f = base / "in.txt"
            src_f.write_text("sevenz payload", encoding="utf-8")
            arc7 = Path(registry.run_tool("arc_create", [src_f], {"format": "7z"}, output_dir=out).outputs[0])
            r4 = registry.run_tool("arc_extract", [arc7], output_dir=out)
            self.assertTrue(r4.ok)
            self.assertTrue((out / "in_1" / "in.txt").exists() or any(Path(p).name == "in.txt" for p in r4.outputs))

    def test_arc_extract_blocks_zipslip_leading_slash_drive_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "out"
            out.mkdir()

            # 1. fixtures.make_zipslip_zip (../evil.txt)
            slip_zip = fixtures.make_zipslip_zip(base)
            with self.assertRaises(ConversionError) as c1:
                registry.run_tool("arc_extract", [slip_zip], output_dir=out)
            self.assertEqual(c1.exception.code, "SAFETY_BLOCK")
            self.assertFalse((base / "evil.txt").exists())
            self.assertEqual(list(out.iterdir()), [])

            # 2. Leading slash & drive letter in ZIP
            abs_zip = base / "abs.zip"
            with zipfile.ZipFile(abs_zip, "w") as zf:
                zf.writestr("/etc/passwd", "x")
            with self.assertRaises(ConversionError) as c2:
                registry.run_tool("arc_extract", [abs_zip], output_dir=out)
            self.assertEqual(c2.exception.code, "SAFETY_BLOCK")

            drv_zip = base / "drv.zip"
            with zipfile.ZipFile(drv_zip, "w") as zf:
                zf.writestr("C:\\Windows\\evil.txt", "x")
            with self.assertRaises(ConversionError) as c3:
                registry.run_tool("arc_extract", [drv_zip], output_dir=out)
            self.assertEqual(c3.exception.code, "SAFETY_BLOCK")

            # 3. Symlink inside ZIP (POSIX mode S_IFLNK)
            sym_zip = base / "sym.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                zi = zipfile.ZipInfo("link.txt")
                zi.create_system = 3
                zi.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(zi, "../outside.txt")
            with self.assertRaises(ConversionError) as c4:
                registry.run_tool("arc_extract", [sym_zip], output_dir=out)
            self.assertEqual(c4.exception.code, "SAFETY_BLOCK")

            # 4. Symlink & traversal inside TAR
            sym_tar = base / "sym.tar"
            with tarfile.open(sym_tar, "w") as tf:
                ti = tarfile.TarInfo("leak")
                ti.type = tarfile.SYMTYPE
                ti.linkname = "/etc/passwd"
                tf.addfile(ti)
            with self.assertRaises(ConversionError) as c5:
                registry.run_tool("arc_extract", [sym_tar], output_dir=out)
            self.assertEqual(c5.exception.code, "SAFETY_BLOCK")

            trav_tar = base / "trav.tar"
            with tarfile.open(trav_tar, "w") as tf:
                ti = tarfile.TarInfo("../escape.txt")
                data = b"nope"
                ti.size = len(data)
                tf.addfile(ti, io.BytesIO(data))
            with self.assertRaises(ConversionError) as c6:
                registry.run_tool("arc_extract", [trav_tar], output_dir=out)
            self.assertEqual(c6.exception.code, "SAFETY_BLOCK")
            self.assertEqual(list(out.iterdir()), [])

    def test_arc_extract_corrupt_archive_raises_invalid_input(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            corrupt = fixtures.make_corrupt_file(base, "bad.zip")
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("arc_extract", [corrupt], output_dir=base / "out")
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_arc_repack_zip_to_7z_and_tar_gz_to_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            z = fixtures.make_zip(base)
            tgz = fixtures.make_tar_gz(base)
            out = base / "out"

            r1 = registry.run_tool("arc_repack", [z], params={"target": "7z"}, output_dir=out)
            self.assertTrue(r1.ok)
            arc7 = Path(r1.outputs[0])
            self.assertTrue(arc7.name.endswith(".7z"))
            insp = registry.run_tool("arc_inspect", [arc7], {"write_report": False})
            self.assertTrue(any(e["path"].endswith("hello.txt") for e in insp.data["entries"]))

            r2 = registry.run_tool("arc_repack", [tgz], params={"target": "zip"}, output_dir=out)
            self.assertTrue(r2.ok)
            z2 = Path(r2.outputs[0])
            self.assertEqual(z2.name, "sample.zip")
            with zipfile.ZipFile(z2, "r") as zf:
                self.assertIn("hello.txt", zf.namelist())

            # Zipslip archive repack MUST also block
            slip = fixtures.make_zipslip_zip(base)
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("arc_repack", [slip], params={"target": "7z"}, output_dir=out)
            self.assertEqual(ctx.exception.code, "SAFETY_BLOCK")

    def test_arc_protect_encrypt_decrypt_and_wrong_password_zero_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            secret = base / "secret.txt"
            secret.write_text("top-secret-archive-content", encoding="utf-8")
            out = base / "out"

            for fmt in ("7z", "zip"):
                enc_res = registry.run_tool(
                    "arc_protect",
                    [secret],
                    params={"mode": "encrypt", "format": fmt, "password": "correct-horse-password"},
                    output_dir=out,
                )
                self.assertTrue(enc_res.ok)
                enc_path = Path(enc_res.outputs[0])
                self.assertTrue(enc_path.is_file())

                dec_fail_dir = base / f"fail_{fmt}"
                dec_fail_dir.mkdir()
                with self.assertRaises(ConversionError) as ctx:
                    registry.run_tool(
                        "arc_protect",
                        [enc_path],
                        params={"mode": "decrypt", "password": "wrong-password"},
                        output_dir=dec_fail_dir,
                    )
                self.assertEqual(ctx.exception.code, "WRONG_PASSWORD")
                self.assertNotIn("wrong-password", ctx.exception.message)
                self.assertEqual(list(dec_fail_dir.iterdir()), [])

                dec_ok_dir = base / f"ok_{fmt}"
                dec_res = registry.run_tool(
                    "arc_protect",
                    [enc_path],
                    params={"mode": "decrypt", "password": "correct-horse-password"},
                    output_dir=dec_ok_dir,
                )
                self.assertTrue(dec_res.ok)
                extracted = [Path(p) for p in dec_res.outputs]
                self.assertTrue(any(p.name == "secret.txt" and p.read_text(encoding="utf-8") == "top-secret-archive-content" for p in extracted))

                dec_zip_res = registry.run_tool(
                    "arc_protect",
                    [enc_path],
                    params={"mode": "decrypt", "decrypt_output": "zip", "password": "correct-horse-password"},
                    output_dir=dec_ok_dir,
                )
                self.assertTrue(dec_zip_res.ok)
                self.assertTrue(Path(dec_zip_res.outputs[0]).name.endswith(".zip"))

    def test_arc_inspect_lists_entries_and_tree_without_extracting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            z = fixtures.make_zip(base)
            tgz = fixtures.make_tar_gz(base)
            out = base / "out"

            r_zip = registry.run_tool("arc_inspect", [z], output_dir=out)
            self.assertTrue(r_zip.ok)
            self.assertEqual(r_zip.data["total_files"], 2)
            self.assertIn("hello.txt", r_zip.data["tree"])
            self.assertTrue(Path(r_zip.outputs[0]).is_file())
            report = json.loads(Path(r_zip.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(report["total_files"], 2)

            r_tgz = registry.run_tool("arc_inspect", [tgz], params={"write_report": False})
            self.assertTrue(r_tgz.ok)
            self.assertEqual(r_tgz.data["total_files"], 2)

    def test_font_convert_ttf_otf_woff_inspect_and_woff2_missing_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ttf = fixtures.make_ttf(base)
            out = base / "out"

            # Inspect
            r_info = registry.run_tool("font_convert", [ttf], params={"target": "inspect"}, output_dir=out)
            self.assertTrue(r_info.ok)
            self.assertEqual(r_info.data["family"], "OmniTest")
            self.assertEqual(r_info.data["glyph_count"], 2)
            self.assertTrue(Path(r_info.outputs[0]).is_file())

            # TTF -> OTF
            r_otf = registry.run_tool("font_convert", [ttf], params={"target": "otf"}, output_dir=out)
            self.assertTrue(r_otf.ok)
            otf_p = Path(r_otf.outputs[0])
            with TTFont(str(otf_p)) as f:
                self.assertIn("CFF ", f)
                self.assertEqual(f.sfntVersion, "OTTO")

            # OTF -> WOFF
            r_woff = registry.run_tool("font_convert", [otf_p], params={"target": "woff"}, output_dir=out)
            self.assertTrue(r_woff.ok)
            woff_p = Path(r_woff.outputs[0])
            with TTFont(str(woff_p)) as f:
                self.assertEqual(f.flavor, "woff")

            # WOFF -> TTF
            r_ttf = registry.run_tool("font_convert", [woff_p], params={"target": "ttf"}, output_dir=out)
            self.assertTrue(r_ttf.ok)
            ttf_back = Path(r_ttf.outputs[0])
            with TTFont(str(ttf_back)) as f:
                self.assertIn("glyf", f)
                self.assertIsNone(f.flavor)

            # WOFF2 when brotli is absent
            if importlib.util.find_spec("brotli") is None:
                with self.assertRaises(ConversionError) as ctx:
                    registry.run_tool("font_convert", [ttf], params={"target": "woff2"}, output_dir=out)
                self.assertEqual(ctx.exception.code, "MISSING_ENGINE")

            # Corrupt font
            bad_font = fixtures.make_corrupt_file(base, "bad.ttf")
            with self.assertRaises(ConversionError) as c_bad:
                registry.run_tool("font_convert", [bad_font], params={"target": "woff"}, output_dir=out)
            self.assertEqual(c_bad.exception.code, "INVALID_INPUT")

    def test_font_subset_ascii_latin1_and_custom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ttf = fixtures.make_ttf(base)
            out = base / "out"

            r_ascii = registry.run_tool("font_subset", [ttf], params={"preset": "ascii"}, output_dir=out)
            self.assertTrue(r_ascii.ok)
            sub_p = Path(r_ascii.outputs[0])
            with TTFont(str(sub_p)) as f:
                self.assertIn("A", f.getGlyphOrder())

            r_lat1 = registry.run_tool("font_subset", [ttf], params={"preset": "latin1"}, output_dir=out)
            self.assertTrue(r_lat1.ok)
            with TTFont(str(r_lat1.outputs[0])) as f:
                self.assertIn("A", f.getGlyphOrder())

            r_custom = registry.run_tool(
                "font_subset",
                [ttf],
                params={"preset": "custom", "text": "B", "flavor": "woff"},
                output_dir=out,
            )
            self.assertTrue(r_custom.ok)
            sub_w = Path(r_custom.outputs[0])
            with TTFont(str(sub_w)) as f:
                self.assertEqual(f.flavor, "woff")
                self.assertNotIn("A", f.getGlyphOrder())

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("font_subset", [ttf], params={"preset": "custom", "text": ""}, output_dir=out)
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")


if __name__ == "__main__":
    unittest.main()
