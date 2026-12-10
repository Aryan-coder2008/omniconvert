"""Tests for omniconvert.engines.utils (10 SEC tools)."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfReader, PdfWriter

from omniconvert import registry
from omniconvert.engines import archives_fonts, utils
from omniconvert.models import ConversionError
from omniconvert.tools_external import run_cmd
from tests import fixtures


class TestUtilsEngine(unittest.TestCase):
    def setUp(self) -> None:
        utils.register_utils()
        archives_fonts.register_archives_fonts()

    def test_all_10_sec_tools_registered(self) -> None:
        expected = {
            "util_encode",
            "util_hash",
            "util_aes",
            "util_text_encoding",
            "util_text_ops",
            "util_batch_rename",
            "util_dedup_files",
            "util_split_join",
            "util_privacy_scrub",
            "util_pipeline",
        }
        sec_tools = {t["id"] for t in registry.list_tools(category="SEC")}
        self.assertTrue(expected.issubset(sec_tools))
        self.assertEqual(len(sec_tools), 10)

    def test_util_encode_text_and_file_roundtrips(self) -> None:
        for codec in ("base64", "base32", "hex", "url"):
            enc = registry.run_tool("util_encode", [], params={"codec": codec, "mode": "encode", "text": "OmniConvert 100%!"})
            self.assertTrue(enc.ok)
            dec = registry.run_tool("util_encode", [], params={"codec": codec, "mode": "decode", "text": enc.data["result"]})
            self.assertEqual(dec.data["result"], "OmniConvert 100%!")

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "payload.bin"
            src.write_bytes(b"\x00\x01\xfe\xffhello")
            out = base / "out"
            r_enc = registry.run_tool("util_encode", [src], params={"codec": "base64", "mode": "encode"}, output_dir=out)
            r_dec = registry.run_tool("util_encode", r_enc.outputs, params={"codec": "base64", "mode": "decode"}, output_dir=out)
            self.assertEqual(Path(r_dec.outputs[0]).read_bytes(), b"\x00\x01\xfe\xffhello")

        with self.assertRaises(ConversionError) as ctx:
            registry.run_tool("util_encode", [], params={"codec": "base64", "mode": "decode", "text": "!!!not_base64!!!"})
        self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_util_hash_algorithms_and_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            f = base / "data.bin"
            payload = b"omniconvert-hash-check"
            f.write_bytes(payload)
            expected_sha = hashlib.sha256(payload).hexdigest()

            r_ok = registry.run_tool("util_hash", [f], params={"algorithm": "sha256", "expected": expected_sha.upper()})
            self.assertTrue(r_ok.ok)
            self.assertEqual(r_ok.data["digest"], expected_sha)
            self.assertTrue(r_ok.data["verified"])

            r_bad = registry.run_tool("util_hash", [f], params={"algorithm": "sha256", "expected": "0" * 64})
            self.assertFalse(r_bad.data["verified"])

            r_all = registry.run_tool("util_hash", [f], params={"algorithm": "all", "write_file": True}, output_dir=base / "out")
            for k in ("md5", "sha1", "sha256", "sha512", "crc32"):
                self.assertIn(k, r_all.data["digests"])
            self.assertTrue(Path(r_all.outputs[0]).is_file())

    def test_util_aes_encrypt_decrypt_and_wrong_password_zero_partial(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "note.txt"
            src.write_bytes(b"Confidential AES-256-GCM payload!")
            out = base / "out"

            enc = registry.run_tool("util_aes", [src], params={"mode": "encrypt", "password": "pw123", "iterations": 10000}, output_dir=out)
            self.assertTrue(enc.ok)
            enc_p = Path(enc.outputs[0])
            self.assertTrue(enc_p.is_file())
            self.assertNotIn(b"Confidential", enc_p.read_bytes())

            fail_dir = base / "fail_out"
            fail_dir.mkdir()
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("util_aes", [enc_p], params={"mode": "decrypt", "password": "wrong"}, output_dir=fail_dir)
            self.assertEqual(ctx.exception.code, "WRONG_PASSWORD")
            self.assertEqual(list(fail_dir.iterdir()), [])

            dec = registry.run_tool("util_aes", [enc_p], params={"mode": "decrypt", "password": "pw123"}, output_dir=out)
            self.assertTrue(dec.ok)
            dec_p = Path(dec.outputs[0])
            self.assertEqual(dec_p.suffix, ".txt")
            self.assertEqual(dec_p.read_bytes(), b"Confidential AES-256-GCM payload!")

    def test_util_text_encoding_bom_and_line_endings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "notes.txt"
            src.write_bytes("line1\r\nline2 café\r\n".encode("utf-8-sig"))
            out = base / "out"

            r_lf = registry.run_tool(
                "util_text_encoding",
                [src],
                params={"target_encoding": "utf-8", "line_ending": "lf"},
                output_dir=out,
            )
            self.assertTrue(r_lf.ok)
            raw = Path(r_lf.outputs[0]).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r\n", raw)
            self.assertIn("café".encode("utf-8"), raw)

            r_crlf = registry.run_tool(
                "util_text_encoding",
                [Path(r_lf.outputs[0])],
                params={"target_encoding": "utf-16", "line_ending": "crlf"},
                output_dir=out,
            )
            text_back = Path(r_crlf.outputs[0]).read_bytes().decode("utf-16")
            self.assertIn("\r\n", text_back)

    def test_util_text_ops_transforms(self) -> None:
        r = registry.run_tool(
            "util_text_ops",
            [],
            params={
                "text": "  banana  \n\napple\nbanana\ncherry_123\n",
                "find": r"_\d+",
                "replace": "",
                "use_regex": True,
                "trim_lines": True,
                "strip_blank": True,
                "dedupe_lines": True,
                "sort_lines": "asc",
                "case": "upper",
            },
        )
        self.assertTrue(r.ok)
        self.assertEqual(r.data["text"], "APPLE\nBANANA\nCHERRY")

    def test_util_batch_rename_dry_run_apply_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "files"
            d.mkdir()
            (d / "Alpha.TXT").write_text("1", encoding="utf-8")
            (d / "Beta.TXT").write_text("2", encoding="utf-8")

            # Default MUST be dry_run=True (disk untouched)
            preview = registry.run_tool(
                "util_batch_rename",
                [d],
                params={"prefix": "doc_", "lowercase": True, "counter": True},
            )
            self.assertTrue(preview.ok)
            self.assertTrue(preview.data["dry_run"])
            self.assertTrue((d / "Alpha.TXT").exists())
            self.assertFalse((d / ".omniconvert-undo.json").exists())

            # Apply with dry_run=False
            applied = registry.run_tool(
                "util_batch_rename",
                [d],
                params={"dry_run": False, "prefix": "doc_", "lowercase": True, "counter": True},
            )
            self.assertTrue(applied.ok)
            self.assertFalse(applied.data["dry_run"])
            self.assertTrue((d / "doc_alpha_001.txt").is_file())
            self.assertTrue((d / "doc_beta_002.txt").is_file())
            self.assertTrue((d / ".omniconvert-undo.json").is_file())

            # Undo rollback
            rolled = registry.run_tool("util_batch_rename", [d], params={"undo": True})
            self.assertTrue(rolled.ok)
            self.assertTrue((d / "Alpha.TXT").is_file())
            self.assertTrue((d / "Beta.TXT").is_file())
            self.assertFalse((d / "doc_alpha_001.txt").exists())

    def test_util_dedup_files_dry_run_isolate_and_undo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "repo"
            (d / "sub").mkdir(parents=True)
            (d / "a_orig.txt").write_text("duplicate-content", encoding="utf-8")
            (d / "sub" / "b_dup.txt").write_text("duplicate-content", encoding="utf-8")
            (d / "unique.txt").write_text("unique-content", encoding="utf-8")

            # Default dry_run=True -> disk untouched
            rep = registry.run_tool("util_dedup_files", [d])
            self.assertTrue(rep.ok)
            self.assertTrue(rep.data["dry_run"])
            self.assertEqual(rep.data["duplicate_count"], 1)
            self.assertTrue((d / "sub" / "b_dup.txt").is_file())
            self.assertFalse((d / "_omniconvert_duplicates").exists())

            # Apply isolation
            iso = registry.run_tool("util_dedup_files", [d], params={"dry_run": False, "isolate": True})
            self.assertTrue(iso.ok)
            self.assertTrue((d / "a_orig.txt").is_file())
            self.assertFalse((d / "sub" / "b_dup.txt").exists())
            self.assertTrue((d / "_omniconvert_duplicates" / "sub" / "b_dup.txt").is_file())
            self.assertTrue((d / ".omniconvert-undo.json").is_file())

            # Undo isolation
            undo_res = registry.run_tool("util_dedup_files", [d], params={"undo": True})
            self.assertTrue(undo_res.ok)
            self.assertTrue((d / "sub" / "b_dup.txt").is_file())
            self.assertFalse((d / "_omniconvert_duplicates" / "sub" / "b_dup.txt").exists())

    def test_util_split_join_roundtrip_and_sha256_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "blob.bin"
            payload = bytes((i * 17) % 256 for i in range(2500))
            src.write_bytes(payload)
            parts_dir = base / "parts"
            join_dir = base / "joined"

            sp = registry.run_tool("util_split_join", [src], params={"mode": "split", "chunk_bytes": 1000}, output_dir=parts_dir)
            self.assertTrue(sp.ok)
            self.assertEqual(len(sp.outputs), 3)
            sha = sp.data["sha256"]

            jn = registry.run_tool(
                "util_split_join",
                [sp.outputs[0]],
                params={"mode": "join", "expected_sha256": sha},
                output_dir=join_dir,
            )
            self.assertTrue(jn.ok)
            restored = Path(jn.outputs[0])
            self.assertEqual(restored.name, "blob.bin")
            self.assertEqual(restored.read_bytes(), payload)

            bad_dir = base / "bad_join"
            bad_dir.mkdir()
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool(
                    "util_split_join",
                    sp.outputs,
                    params={"mode": "join", "expected_sha256": "f" * 64},
                    output_dir=bad_dir,
                )
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")
            self.assertEqual(list(bad_dir.iterdir()), [])

    def test_util_privacy_scrub_across_image_pdf_audio_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out = base / "out"

            # Image with EXIF
            img_p = base / "photo.jpg"
            im = Image.new("RGB", (32, 32), (10, 20, 30))
            exif = im.getexif()
            exif[271] = "SecretCameraMake"
            exif[315] = "SecretArtist"
            im.save(img_p, format="JPEG", exif=exif)
            r_img = registry.run_tool("util_privacy_scrub", [img_p], params={"mode": "scrub"}, output_dir=out)
            self.assertTrue(r_img.ok)
            with Image.open(r_img.outputs[0]) as clean_im:
                self.assertEqual(len(clean_im.getexif()), 0)

            # Palette PNG with text chunk preserves palette while stripping PNG metadata
            from PIL import PngImagePlugin

            pal_p = base / "pal.png"
            pal_im = Image.new("RGB", (16, 16), (255, 0, 0)).convert("P")
            pnginfo = PngImagePlugin.PngInfo()
            pnginfo.add_text("Author", "SecretPngAuthor")
            pal_im.save(pal_p, format="PNG", pnginfo=pnginfo)
            r_pal = registry.run_tool("util_privacy_scrub", [pal_p], params={"mode": "scrub"}, output_dir=out)
            self.assertTrue(r_pal.ok)
            with Image.open(r_pal.outputs[0]) as clean_pal:
                self.assertEqual(clean_pal.mode, "P")
                self.assertNotIn("Author", clean_pal.info)
                self.assertEqual(clean_pal.convert("RGB").getpixel((0, 0)), (255, 0, 0))

            # PDF with /Author and /Title
            pdf_raw = fixtures.make_pdf(base)
            pdf_meta = base / "meta.pdf"
            reader = PdfReader(str(pdf_raw))
            writer = PdfWriter()
            for page in reader.pages:
                writer.add_page(page)
            writer.add_metadata({"/Author": "SecretAuthor", "/Title": "SecretDoc"})
            with pdf_meta.open("wb") as fh:
                writer.write(fh)
            r_pdf = registry.run_tool("util_privacy_scrub", [pdf_meta], params={"mode": "scrub"}, output_dir=out)
            self.assertTrue(r_pdf.ok)
            clean_pdf = PdfReader(r_pdf.outputs[0])
            self.assertFalse((clean_pdf.metadata or {}).get("/Author"))

            # Audio (WAV with tags)
            wav = fixtures.make_wav(base)
            wav_tag = base / "tagged.wav"
            run_cmd(["ffmpeg", "-y", "-i", str(wav), "-metadata", "artist=SecretMusician", "-c", "copy", str(wav_tag)])
            r_aud = registry.run_tool("util_privacy_scrub", [wav_tag], params={"mode": "scrub"}, output_dir=out)
            self.assertTrue(r_aud.ok)
            r_aud_insp = registry.run_tool("util_privacy_scrub", [r_aud.outputs[0]], params={"mode": "inspect"}, output_dir=out)
            self.assertNotIn("artist", r_aud_insp.data["metadata"].get("format_tags", {}))

            # Video (MP4 with tags)
            mp4 = fixtures.make_mp4(base)
            mp4_tag = base / "tagged.mp4"
            run_cmd(["ffmpeg", "-y", "-i", str(mp4), "-metadata", "artist=SecretDirector", "-c", "copy", str(mp4_tag)])
            r_vid = registry.run_tool("util_privacy_scrub", [mp4_tag], params={"mode": "scrub"}, output_dir=out)
            self.assertTrue(r_vid.ok)
            r_vid_insp = registry.run_tool("util_privacy_scrub", [r_vid.outputs[0]], params={"mode": "inspect"}, output_dir=out)
            self.assertNotIn("artist", r_vid_insp.data["metadata"].get("format_tags", {}))

            # Corrupt image raises ConversionError("INVALID_INPUT") with zero partial output
            corrupt_png = fixtures.make_corrupt_file(base, "corrupt.png")
            corrupt_out = base / "corrupt_out"
            corrupt_out.mkdir()
            for m in ("scrub", "inspect"):
                with self.assertRaises(ConversionError) as c_img:
                    registry.run_tool("util_privacy_scrub", [corrupt_png], params={"mode": m}, output_dir=corrupt_out)
                self.assertEqual(c_img.exception.code, "INVALID_INPUT")
            self.assertEqual(list(corrupt_out.iterdir()), [])

    def test_util_pipeline_save_list_run_and_recursive_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / "msg.txt"
            src.write_text("  hello  \n\nhello\nworld\n", encoding="utf-8")
            presets_file = base / "presets.json"
            out = base / "out"

            steps = json.dumps(
                [
                    {"tool_id": "util_text_ops", "params": {"trim_lines": True, "strip_blank": True, "dedupe_lines": True}},
                    {"tool_id": "util_encode", "params": {"codec": "base64", "mode": "encode"}},
                ]
            )
            saved = registry.run_tool(
                "util_pipeline",
                [],
                params={"action": "save_preset", "preset_name": "clean_b64", "steps": steps, "presets_path": str(presets_file)},
            )
            self.assertTrue(saved.ok)
            listed = registry.run_tool("util_pipeline", [], params={"action": "list_presets", "presets_path": str(presets_file)})
            self.assertIn("clean_b64", listed.data["presets"])

            ran = registry.run_tool(
                "util_pipeline",
                [src],
                params={"action": "run_preset", "preset_name": "clean_b64", "presets_path": str(presets_file)},
                output_dir=out,
            )
            self.assertTrue(ran.ok)
            self.assertEqual(ran.data["steps_executed"], 2)
            out_b64 = Path(ran.outputs[0]).read_text(encoding="ascii")
            import base64
            self.assertEqual(base64.b64decode(out_b64).decode("utf-8").replace("\r\n", "\n"), "hello\nworld")

            bad_steps = json.dumps([{"tool_id": "util_pipeline", "params": {}}])
            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("util_pipeline", [src], params={"action": "run", "steps": bad_steps}, output_dir=out)
            self.assertEqual(ctx.exception.code, "SAFETY_BLOCK")


if __name__ == "__main__":
    unittest.main()
