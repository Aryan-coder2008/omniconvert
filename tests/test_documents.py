"""Unit tests for PDF and document tools."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import docx
from PIL import Image
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream, DecodedStreamObject, NameObject
from reportlab.pdfgen import canvas

from omniconvert import registry
from omniconvert.engines import documents
from omniconvert.models import ConversionError
from tests import fixtures

EXPECTED_DOC_TOOL_IDS = (
    "pdf_merge",
    "pdf_split",
    "pdf_pages",
    "pdf_crop",
    "pdf_form_fill",
    "pdf_duplex_fix",
    "pdf_extract_text",
    "pdf_extract_images",
    "pdf_compress",
    "pdf_protect",
    "pdf_stamp",
    "pdf_metadata",
    "doc_md_html",
    "doc_rst_convert",
    "doc_html_extract",
    "doc_to_pdf",
    "docx_convert",
    "pdf_export",
    "pdf_render",
)


def _make_numbered_pdf(out_dir: Path, name: str, count: int, prefix: str = "Page") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    c = canvas.Canvas(str(path))
    for i in range(1, count + 1):
        c.drawString(72, 720, f"{prefix} {i}")
        c.showPage()
    c.save()
    return path


def _make_rich_docx(out_dir: Path, name: str = "rich.docx") -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / name
    doc = docx.Document()
    doc.add_heading("Project Report", level=1)
    doc.add_paragraph("Summary paragraph with key findings.")
    doc.add_paragraph("Bullet item one", style="List Bullet")
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "Metric"
    tbl.cell(0, 1).text = "Score"
    tbl.cell(1, 0).text = "Coverage"
    tbl.cell(1, 1).text = "100%"
    doc.save(str(path))
    return path


class TestDocumentsEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        documents.register_documents()

    def setUp(self) -> None:
        documents.register_documents()

    def test_00_registration_and_error_guards(self) -> None:
        specs = documents.register_documents()
        self.assertEqual(tuple(s.id for s in specs), EXPECTED_DOC_TOOL_IDS)
        for spec in specs:
            self.assertEqual(spec.category, "PDF")
            self.assertIn(spec.id, registry.TOOLS)

        loaded = registry.load_all_engines()
        self.assertIn("omniconvert.engines.documents", loaded)

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            corrupt = fixtures.make_corrupt_file(d, "bad.pdf")
            empty = fixtures.make_empty_file(d, "empty.pdf")

            for tid in ("pdf_merge", "pdf_split", "pdf_protect", "pdf_metadata", "pdf_compress"):
                with self.assertRaises(ConversionError) as ctx_corrupt:
                    registry.run_tool(tid, [corrupt], output_dir=d / "out")
                self.assertEqual(ctx_corrupt.exception.code, "INVALID_INPUT")

                with self.assertRaises(ConversionError) as ctx_empty:
                    registry.run_tool(tid, [empty], output_dir=d / "out")
                self.assertEqual(ctx_empty.exception.code, "INVALID_INPUT")

            for doc_tid in ("doc_md_html", "doc_rst_convert", "doc_to_pdf"):
                with self.assertRaises(ConversionError) as ctx_bin:
                    registry.run_tool(doc_tid, [corrupt], output_dir=d / "out_doc")
                self.assertEqual(ctx_bin.exception.code, "INVALID_INPUT")

    def test_01_pdf_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            p1 = fixtures.make_pdf(d, "first.pdf")
            p2 = _make_numbered_pdf(d, "second.pdf", 2, prefix="Second")
            out_dir = d / "out"

            res = registry.run_tool("pdf_merge", [p1, p2], {"bookmark_files": True}, out_dir)
            self.assertTrue(res.ok)
            self.assertEqual(len(res.outputs), 1)
            out_path = Path(res.outputs[0])
            self.assertTrue(out_path.is_file())
            self.assertNotEqual(out_path.resolve(), p1.resolve())

            reader = PdfReader(str(out_path))
            self.assertEqual(len(reader.pages), 4)
            self.assertIn("OmniConvert PDF Page 1", reader.pages[0].extract_text())
            self.assertIn("OmniConvert PDF Page 2", reader.pages[1].extract_text())
            self.assertIn("Second 1", reader.pages[2].extract_text())
            self.assertIn("Second 2", reader.pages[3].extract_text())

    def test_02_pdf_split_ranges_chunks_single(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_numbered_pdf(d, "five.pdf", 5, prefix="Item")

            res_range = registry.run_tool(
                "pdf_split", [src], {"mode": "ranges", "ranges": "1,3-4"}, d / "out_range"
            )
            self.assertTrue(res_range.ok)
            self.assertEqual(len(res_range.outputs), 1)
            r_range = PdfReader(res_range.outputs[0])
            self.assertEqual(len(r_range.pages), 3)
            self.assertIn("Item 1", r_range.pages[0].extract_text())
            self.assertIn("Item 3", r_range.pages[1].extract_text())
            self.assertIn("Item 4", r_range.pages[2].extract_text())

            res_chunks = registry.run_tool(
                "pdf_split", [src], {"mode": "chunks", "chunk_size": 2}, d / "out_chunks"
            )
            self.assertTrue(res_chunks.ok)
            self.assertEqual(len(res_chunks.outputs), 3)
            self.assertEqual([len(PdfReader(p).pages) for p in res_chunks.outputs], [2, 2, 1])

            res_single = registry.run_tool("pdf_split", [src], {"mode": "single"}, d / "out_single")
            self.assertTrue(res_single.ok)
            self.assertEqual(len(res_single.outputs), 5)

            for bad_range in ("99", "4-2", "abc", ""):
                with self.assertRaises(ConversionError) as ctx:
                    registry.run_tool("pdf_split", [src], {"mode": "ranges", "ranges": bad_range}, d / "out_bad")
                self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_03_pdf_pages_rotate_delete_reorder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_numbered_pdf(d, "three.pdf", 3, prefix="Pg")

            res_rot = registry.run_tool(
                "pdf_pages", [src], {"action": "rotate", "pages": "1", "angle": "90"}, d / "rot"
            )
            r_rot = PdfReader(res_rot.outputs[0])
            self.assertEqual(r_rot.pages[0].rotation, 90)
            self.assertEqual(r_rot.pages[1].rotation, 0)

            res_del = registry.run_tool(
                "pdf_pages", [src], {"action": "delete", "pages": "2"}, d / "del"
            )
            r_del = PdfReader(res_del.outputs[0])
            self.assertEqual(len(r_del.pages), 2)
            self.assertIn("Pg 1", r_del.pages[0].extract_text())
            self.assertIn("Pg 3", r_del.pages[1].extract_text())

            res_ord = registry.run_tool(
                "pdf_pages", [src], {"action": "reorder", "pages": "3,1,2"}, d / "ord"
            )
            r_ord = PdfReader(res_ord.outputs[0])
            self.assertEqual(len(r_ord.pages), 3)
            self.assertIn("Pg 3", r_ord.pages[0].extract_text())
            self.assertIn("Pg 1", r_ord.pages[1].extract_text())
            self.assertIn("Pg 2", r_ord.pages[2].extract_text())

            with self.assertRaises(ConversionError) as ctx:
                registry.run_tool("pdf_pages", [src], {"action": "delete", "pages": "1-3"}, d / "del_all")
            self.assertEqual(ctx.exception.code, "INVALID_INPUT")

    def test_04_pdf_duplex_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_numbered_pdf(d, "seq.pdf", 3, prefix="S")

            res_rev = registry.run_tool("pdf_duplex_fix", [src], {"mode": "reverse"}, d / "rev")
            r_rev = PdfReader(res_rev.outputs[0])
            self.assertEqual(
                [p.extract_text().strip() for p in r_rev.pages],
                ["S 3", "S 2", "S 1"],
            )

            odd = d / "odd.pdf"
            even = d / "even.pdf"
            c1 = canvas.Canvas(str(odd))
            for txt in ("Doc 1", "Doc 3"):
                c1.drawString(72, 720, txt)
                c1.showPage()
            c1.save()
            c2 = canvas.Canvas(str(even))
            for txt in ("Doc 4", "Doc 2"):
                c2.drawString(72, 720, txt)
                c2.showPage()
            c2.save()

            res_two = registry.run_tool(
                "pdf_duplex_fix", [odd, even], {"mode": "interleave_two", "reverse_even": True}, d / "two"
            )
            r_two = PdfReader(res_two.outputs[0])
            self.assertEqual(
                [p.extract_text().strip() for p in r_two.pages],
                ["Doc 1", "Doc 2", "Doc 3", "Doc 4"],
            )

            combined = d / "combined.pdf"
            cc = canvas.Canvas(str(combined))
            for txt in ("H 1", "H 3", "H 4", "H 2"):
                cc.drawString(72, 720, txt)
                cc.showPage()
            cc.save()

            res_half = registry.run_tool(
                "pdf_duplex_fix", [combined], {"mode": "interleave_half", "reverse_even": True}, d / "half"
            )
            r_half = PdfReader(res_half.outputs[0])
            self.assertEqual(
                [p.extract_text().strip() for p in r_half.pages],
                ["H 1", "H 2", "H 3", "H 4"],
            )

    def test_05_pdf_extract_text(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_pdf(d)

            res_txt = registry.run_tool("pdf_extract_text", [src], {"format": "txt"}, d / "txt")
            self.assertTrue(res_txt.ok)
            txt = Path(res_txt.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("OmniConvert PDF Page 1", txt)
            self.assertIn("OmniConvert PDF Page 2", txt)

            res_md = registry.run_tool("pdf_extract_text", [src], {"format": "md", "page_markers": True}, d / "md")
            md = Path(res_md.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("## Page 1", md)
            self.assertIn("OmniConvert PDF Page 2", md)

    def test_06_pdf_extract_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            png = fixtures.make_png(d, "embed.png")
            jpg = fixtures.make_jpg(d, "embed.jpg")
            pdf_img = d / "with_images.pdf"
            c = canvas.Canvas(str(pdf_img))
            c.drawImage(str(png), 72, 500, width=64, height=64)
            c.showPage()
            c.drawImage(str(jpg), 72, 500, width=64, height=64)
            c.showPage()
            c.save()

            res = registry.run_tool("pdf_extract_images", [pdf_img], {"pages": "all"}, d / "imgs")
            self.assertTrue(res.ok)
            self.assertEqual(len(res.outputs), 2)
            for out_p in res.outputs:
                with Image.open(out_p) as im:
                    self.assertEqual(im.size, (64, 64))

            text_only = fixtures.make_pdf(d)
            res_none = registry.run_tool("pdf_extract_images", [text_only], output_dir=d / "no_imgs")
            self.assertTrue(res_none.ok)
            self.assertEqual(res_none.outputs, [])
            self.assertEqual(res_none.data["images_extracted"], 0)

    def test_07_pdf_compress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = d / "verbose.pdf"
            c = canvas.Canvas(str(src))
            for i in range(6):
                c.drawString(72, 720 - i * 20, "Repeated OmniConvert compression test line " * 4)
            c.showPage()
            c.save()

            res = registry.run_tool("pdf_compress", [src], {"level": 9, "deduplicate": True}, d / "comp")
            self.assertTrue(res.ok)
            out_p = Path(res.outputs[0])
            self.assertTrue(out_p.is_file())
            reader = PdfReader(str(out_p))
            self.assertEqual(len(reader.pages), 1)
            self.assertIn("Repeated OmniConvert", reader.pages[0].extract_text())

    def test_08_pdf_protect_and_wrong_password_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_pdf(d)
            enc_dir = d / "enc"

            res_enc = registry.run_tool(
                "pdf_protect",
                [src],
                {"mode": "encrypt", "password": "user-secret", "owner_password": "owner-secret", "algorithm": "AES-256"},
                enc_dir,
            )
            self.assertTrue(res_enc.ok)
            enc_path = Path(res_enc.outputs[0])
            self.assertTrue(enc_path.is_file())

            enc_reader = PdfReader(str(enc_path))
            self.assertTrue(enc_reader.is_encrypted)

            wrong_dir = d / "wrong_out"
            with self.assertRaises(ConversionError) as ctx_wrong:
                registry.run_tool(
                    "pdf_protect",
                    [enc_path],
                    {"mode": "decrypt", "password": "totally-wrong-password"},
                    wrong_dir,
                )
            self.assertEqual(ctx_wrong.exception.code, "WRONG_PASSWORD")
            # CRITICAL: zero partial/corrupt files left on disk
            if wrong_dir.exists():
                self.assertEqual(list(wrong_dir.rglob("*")), [])

            dec_dir = d / "dec_out"
            res_dec = registry.run_tool(
                "pdf_protect",
                [enc_path],
                {"mode": "decrypt", "password": "user-secret"},
                dec_dir,
            )
            self.assertTrue(res_dec.ok)
            dec_reader = PdfReader(res_dec.outputs[0])
            self.assertFalse(dec_reader.is_encrypted)
            self.assertIn("OmniConvert PDF Page 1", dec_reader.pages[0].extract_text())

            res_owner = registry.run_tool(
                "pdf_protect",
                [enc_path],
                {"mode": "decrypt", "password": "owner-secret"},
                d / "dec_owner",
            )
            self.assertTrue(res_owner.ok)
            self.assertFalse(PdfReader(res_owner.outputs[0]).is_encrypted)

    def test_09_pdf_stamp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_pdf(d)
            res = registry.run_tool(
                "pdf_stamp",
                [src],
                {"text": "CONFIDENTIAL", "page_numbers": True, "opacity": 0.3, "font_size": 40},
                d / "stamp",
            )
            self.assertTrue(res.ok)
            reader = PdfReader(res.outputs[0])
            self.assertEqual(len(reader.pages), 2)
            p1_txt = reader.pages[0].extract_text()
            p2_txt = reader.pages[1].extract_text()
            self.assertIn("OmniConvert PDF Page 1", p1_txt)
            self.assertIn("CONFIDENTIAL", p1_txt)
            self.assertIn("Page 1 / 2", p1_txt)
            self.assertIn("Page 2 / 2", p2_txt)

    def test_10_pdf_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = fixtures.make_pdf(d)

            res_edit = registry.run_tool(
                "pdf_metadata",
                [src],
                {"action": "edit", "title": "My Spec", "author": "OmniUser", "subject": "Testing"},
                d / "meta_edit",
            )
            self.assertTrue(res_edit.ok)
            edited_path = Path(res_edit.outputs[0])
            r_edited = PdfReader(str(edited_path))
            self.assertEqual(r_edited.metadata.get("/Title"), "My Spec")
            self.assertEqual(r_edited.metadata.get("/Author"), "OmniUser")
            self.assertEqual(r_edited.metadata.get("/Subject"), "Testing")

            res_insp = registry.run_tool("pdf_metadata", [edited_path], {"action": "inspect"}, d / "meta_insp")
            self.assertTrue(res_insp.ok)
            self.assertEqual(res_insp.data["metadata"]["Title"], "My Spec")
            insp_json = json.loads(Path(res_insp.outputs[0]).read_text(encoding="utf-8"))
            self.assertEqual(insp_json["metadata"]["Author"], "OmniUser")

            res_scrub = registry.run_tool("pdf_metadata", [edited_path], {"action": "scrub"}, d / "meta_scrub")
            self.assertTrue(res_scrub.ok)
            r_scrub = PdfReader(res_scrub.outputs[0])
            self.assertFalse(r_scrub.metadata)
            self.assertNotIn("/Metadata", r_scrub.trailer["/Root"])

    def test_11_doc_md_html(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            md_file = d / "notes.md"
            md_file.write_text("# Heading\n\nHello **world**.\n\n| A | B |\n| - | - |\n| 1 | 2 |\n", encoding="utf-8")

            res_html = registry.run_tool("doc_md_html", [md_file], {"direction": "to_html", "theme": "dark"}, d / "out")
            self.assertTrue(res_html.ok)
            html_out = Path(res_html.outputs[0])
            html_txt = html_out.read_text(encoding="utf-8")
            self.assertIn("<h1>Heading</h1>", html_txt)
            self.assertIn("<table>", html_txt)
            self.assertIn("#050507", html_txt)
            self.assertNotIn("https://cdn", html_txt)

            txt_file = d / "plain.txt"
            txt_file.write_text("Line one.\n\nLine two <safe>.", encoding="utf-8")
            res_txt_html = registry.run_tool("doc_md_html", [txt_file], {"theme": "light"}, d / "out_txt")
            txt_html = Path(res_txt_html.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("&lt;safe&gt;", txt_html)

            res_back_md = registry.run_tool("doc_md_html", [html_out], {"direction": "auto"}, d / "out_md")
            md_back = Path(res_back_md.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("# Heading", md_back)
            self.assertIn("world", md_back)

    def test_12_doc_rst_convert(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            rst = d / "guide.rst"
            rst.write_text("User Guide\n==========\n\nWelcome to *OmniConvert*.\n\n- Item A\n- Item B\n", encoding="utf-8")

            res_html = registry.run_tool("doc_rst_convert", [rst], {"format": "html", "standalone": True}, d / "rst_html")
            self.assertTrue(res_html.ok)
            html = Path(res_html.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("User Guide", html)
            self.assertIn("<em>OmniConvert</em>", html)

            res_txt = registry.run_tool("doc_rst_convert", [rst], {"format": "txt"}, d / "rst_txt")
            self.assertTrue(res_txt.ok)
            txt = Path(res_txt.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("User Guide", txt)
            self.assertIn("Item A", txt)

    def test_13_doc_html_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            html_file = d / "page.html"
            html_file.write_text(
                "<html><head><script>alert('bad')</script><style>body{color:red}</style></head>"
                "<body><h1>Title</h1><p>Visit <a href='https://example.local'>docs</a>.</p>"
                "<ul><li>First</li><li>Second</li></ul></body></html>",
                encoding="utf-8",
            )

            res_md = registry.run_tool(
                "doc_html_extract", [html_file], {"format": "md", "extractor": "markdownify"}, d / "md"
            )
            md = Path(res_md.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("# Title", md)
            self.assertIn("docs", md)
            self.assertNotIn("alert", md)

            res_txt = registry.run_tool(
                "doc_html_extract", [html_file], {"format": "txt", "extractor": "bs4"}, d / "txt"
            )
            txt = Path(res_txt.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("Title", txt)
            self.assertIn("First", txt)
            self.assertNotIn("alert", txt)

            res_h2t = registry.run_tool(
                "doc_html_extract", [html_file], {"format": "md", "extractor": "html2text", "strip_links": True}, d / "h2t"
            )
            h2t = Path(res_h2t.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("Title", h2t)
            self.assertNotIn("https://example.local", h2t)

    def test_14_doc_to_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            txt_p = d / "long.txt"
            txt_p.write_text("\n\n".join(f"Paragraph {i}: OmniConvert PDF render check." for i in range(1, 80)), encoding="utf-8")
            md_p = d / "doc.md"
            md_p.write_text(
                "# MD Title\n\n> Quoted line\n\nParagraph with `code` and **bold**.\n\n"
                "- Bullet 1\n- Bullet 2\n\n```\nx = 1\n```\n\n| Col1 | Col2 |\n| - | - |\n| V1 | V2 |\n",
                encoding="utf-8",
            )
            html_p = d / "doc.html"
            html_p.write_text("<html><body><h1>HTML Title</h1><p>Body &amp; table.</p></body></html>", encoding="utf-8")
            rst_p = d / "doc.rst"
            rst_p.write_text("RST Title\n=========\n\nRST body text.", encoding="utf-8")

            res_txt = registry.run_tool("doc_to_pdf", [txt_p], {"page_size": "a4", "font_size": 11}, d / "pdf_txt")
            r_txt = PdfReader(res_txt.outputs[0])
            self.assertGreaterEqual(len(r_txt.pages), 2)
            self.assertIn("Paragraph 1:", r_txt.pages[0].extract_text())

            for src, marker in ((md_p, "MD Title"), (html_p, "HTML Title"), (rst_p, "RST Title")):
                res = registry.run_tool("doc_to_pdf", [src], {"page_size": "letter"}, d / f"pdf_{src.stem}")
                self.assertTrue(res.ok)
                r = PdfReader(res.outputs[0])
                self.assertGreaterEqual(len(r.pages), 1)
                self.assertIn(marker, r.pages[0].extract_text())

    def test_15_docx_convert_all_targets_and_reverse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            simple_docx = fixtures.make_docx(d)
            rich_docx = _make_rich_docx(d)

            res_insp = registry.run_tool("docx_convert", [rich_docx], {"format": "inspect"}, d / "insp")
            self.assertTrue(res_insp.ok)
            self.assertEqual(res_insp.data["tables"], 1)
            self.assertGreater(res_insp.data["words"], 5)

            res_txt = registry.run_tool("docx_convert", [rich_docx], {"format": "txt"}, d / "txt")
            txt = Path(res_txt.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("Project Report", txt)
            self.assertIn("Coverage", txt)

            res_md = registry.run_tool("docx_convert", [rich_docx], {"format": "md"}, d / "md")
            md = Path(res_md.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("# Project Report", md)
            self.assertIn("| Metric | Score |", md)

            res_html = registry.run_tool("docx_convert", [rich_docx], {"format": "html"}, d / "html")
            html = Path(res_html.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("<h1>Project Report</h1>", html)
            self.assertIn("<table>", html)

            res_pdf = registry.run_tool("docx_convert", [rich_docx], {"format": "pdf"}, d / "pdf")
            r_pdf = PdfReader(res_pdf.outputs[0])
            pdf_text = "\n".join(p.extract_text() for p in r_pdf.pages)
            self.assertIn("Project Report", pdf_text)
            self.assertIn("Summary paragraph", pdf_text)
            self.assertIn("Coverage", pdf_text)

            res_simple = registry.run_tool("docx_convert", [simple_docx], {"format": "pdf"}, d / "simple_pdf")
            self.assertIn("OmniConvert Fixture", PdfReader(res_simple.outputs[0]).pages[0].extract_text())

            # Reverse: MD & HTML -> DOCX
            md_src = d / "build.md"
            md_src.write_text("# Generated Docx\n\n- Point A\n\nConverted from markdown.", encoding="utf-8")
            res_docx = registry.run_tool("docx_convert", [md_src], {"format": "docx"}, d / "to_docx")
            built = docx.Document(res_docx.outputs[0])
            self.assertTrue(any("Generated Docx" in p.text for p in built.paragraphs))
            self.assertTrue(any("Converted from markdown." in p.text for p in built.paragraphs))

            html_src = d / "build.html"
            html_src.write_text("<html><body><h1>HTML Head</h1><table><tr><th>K</th><th>V</th></tr><tr><td>A</td><td>1</td></tr></table></body></html>", encoding="utf-8")
            res_hdocx = registry.run_tool("docx_convert", [html_src], {"format": "docx"}, d / "html_to_docx")
            hbuilt = docx.Document(res_hdocx.outputs[0])
            self.assertEqual(len(hbuilt.tables), 1)
            self.assertEqual(hbuilt.tables[0].cell(1, 0).text, "A")

            bad_docx = fixtures.make_corrupt_file(d, "bad.docx")
            with self.assertRaises(ConversionError) as ctx_bad:
                registry.run_tool("docx_convert", [bad_docx], {"format": "pdf"}, d / "bad_out")
            self.assertEqual(ctx_bad.exception.code, "INVALID_INPUT")

    def test_pdf_export_and_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = _make_numbered_pdf(d, "notes.pdf", 2, prefix="Chapter")
            md_res = registry.run_tool("pdf_export", [src], {"format": "md"}, d / "md")
            md_text = Path(md_res.outputs[0]).read_text(encoding="utf-8")
            self.assertIn("Chapter 1", md_text)
            self.assertTrue(md_res.outputs[0].endswith(".md"))

            html_res = registry.run_tool("pdf_export", [src], {"format": "html"}, d / "html")
            self.assertIn("Chapter 2", Path(html_res.outputs[0]).read_text(encoding="utf-8"))

            docx_res = registry.run_tool("pdf_export", [src], {"format": "docx"}, d / "docx")
            built = docx.Document(docx_res.outputs[0])
            self.assertTrue(any("Chapter 1" in p.text for p in built.paragraphs))

            render_res = registry.run_tool("pdf_render", [src], {"format": "png", "pages": "1", "scale": 1.0}, d / "img")
            self.assertEqual(len(render_res.outputs), 1)
            with Image.open(render_res.outputs[0]) as im:
                self.assertGreater(im.size[0], 10)
                self.assertGreater(im.size[1], 10)

    def test_dense_pdf_content_stream_within_raised_token_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = d / "dense.pdf"
            writer = PdfWriter()
            page = writer.add_blank_page(width=200, height=200)
            stream = DecodedStreamObject()
            stream.set_data(b"0 0 m\n" * 800_000)
            page[NameObject("/Contents")] = stream
            with src.open("wb") as handle:
                writer.write(handle)

            reader = PdfReader(str(src))
            parsed = ContentStream(reader.pages[0].get_contents(), reader)
            self.assertGreater(len(parsed.operations), 700_000)

            res = registry.run_tool("pdf_extract_images", [src], {"pages": "all"}, d / "images")
            self.assertTrue(res.ok)
            self.assertEqual(res.data["images_extracted"], 0)

    def test_unicode_pdf_keeps_devanagari(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src = d / "hindi.md"
            src.write_text("# नमस्ते\n\nयह एक परीक्षण है। Привет\n", encoding="utf-8")
            res = registry.run_tool("doc_to_pdf", [src], {"page_size": "a4"}, d / "pdf")
            text = "\n".join(page.extract_text() or "" for page in PdfReader(res.outputs[0]).pages)
            self.assertNotIn("■", text)
            self.assertIn("नमस्ते", text)
            self.assertIn("Привет", text)


if __name__ == "__main__":
    unittest.main()
