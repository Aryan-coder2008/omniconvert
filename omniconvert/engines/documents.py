"""PDF and Document conversion, inspection, security, and rendering engine (Tools 19-33)."""

from __future__ import annotations

import html
import io
import itertools
import json
import os
import re
import struct
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import docx
from bs4 import BeautifulSoup, NavigableString, Tag
from docutils.core import publish_parts
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml.table import CT_Tbl
from docx.oxml.text.paragraph import CT_P
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph
from markdown_it import MarkdownIt
import html2text
import markdownify
from PIL import Image
import pypdf
from pypdf import PdfReader, PdfWriter, Transformation
from pypdf.errors import FileNotDecryptedError, PyPdfError, WrongPasswordError
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    parse_bool,
    parse_float,
    parse_int,
    require_valid_file,
    safe_out_path,
)
from omniconvert.registry import register_many

_PDF_ERRORS = (PyPdfError, OSError, ValueError, KeyError, IndexError, struct.error, zlib.error)
_VALID_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff", ".webp", ".jp2"}
_MD = MarkdownIt("commonmark").enable(["table", "strikethrough"])

_HTML_THEMES = {
    "dark": (
        "--bg:#050507;--card:#141519;--inset:#090A0D;--fg:#F5F6F8;"
        "--muted:#C2C6D0;--accent:#1E7B3C;--bd:rgba(255,255,255,0.12);"
    ),
    "light": (
        "--bg:#F3F4F6;--card:#FFFFFF;--inset:#F1F5F9;--fg:#0F172A;"
        "--muted:#475569;--accent:#1A6ED8;--bd:rgba(15,23,42,0.14);"
    ),
}


def _overwrite_flag(params: dict[str, Any]) -> bool:
    return parse_bool(params.get("overwrite", False))


def _write_bytes_atomic(out_path: Path, data: bytes) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=out_path.parent,
            prefix=".omni_",
            suffix=out_path.suffix or ".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
        os.replace(tmp_path, out_path)
        return out_path
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _serialize_pdf(writer: PdfWriter) -> bytes:
    buf = io.BytesIO()
    try:
        writer.write(buf)
    except (WrongPasswordError, FileNotDecryptedError) as exc:
        raise ConversionError("WRONG_PASSWORD", f"PDF decryption failed: {exc}") from exc
    except _PDF_ERRORS as exc:
        raise ConversionError("INVALID_INPUT", f"Failed to write PDF: {exc}") from exc
    return buf.getvalue()


def _write_pdf_atomic(writer: PdfWriter, out_path: Path) -> Path:
    return _write_bytes_atomic(out_path, _serialize_pdf(writer))


def _open_pdf(path: Path, password: str = "") -> PdfReader:
    src = require_valid_file(path)
    try:
        reader = PdfReader(str(src))
        if reader.is_encrypted:
            res = reader.decrypt(password or "")
            if res == 0:
                msg = (
                    f"Incorrect password for PDF: {src.name}"
                    if password
                    else f"PDF is password-protected: {src.name}"
                )
                raise ConversionError("WRONG_PASSWORD", msg)
        page_count = len(reader.pages)
    except ConversionError:
        raise
    except (WrongPasswordError, FileNotDecryptedError) as exc:
        raise ConversionError("WRONG_PASSWORD", f"Incorrect password for PDF: {src.name}") from exc
    except _PDF_ERRORS as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt PDF '{src.name}': {exc}") from exc

    if page_count == 0:
        raise ConversionError("INVALID_INPUT", f"PDF has no pages: {src.name}")
    return reader


def _copy_pdf_metadata(reader: PdfReader, writer: PdfWriter) -> None:
    meta = reader.metadata
    if not meta:
        return
    clean = {str(k): str(v) for k, v in meta.items() if isinstance(k, str) and v is not None}
    if clean:
        writer.add_metadata(clean)


def _parse_page_ranges(expr: str, total_pages: int, allow_all: bool = False) -> list[int]:
    raw = (expr or "").strip()
    if not raw:
        if allow_all:
            return list(range(total_pages))
        raise ConversionError("INVALID_INPUT", "Page range expression cannot be empty")
    if raw.lower() == "all":
        return list(range(total_pages))

    indices: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            raise ConversionError("INVALID_INPUT", f"Invalid empty segment in page expression: {expr!r}")
        if "-" in token:
            pieces = token.split("-", 1)
            try:
                start = int(pieces[0].strip())
                end = int(pieces[1].strip())
            except ValueError as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid page range {token!r}") from exc
            if start < 1 or end < 1 or start > end or end > total_pages:
                raise ConversionError(
                    "INVALID_INPUT",
                    f"Page range {token!r} out of bounds for 1..{total_pages}",
                )
            indices.extend(range(start - 1, end))
        else:
            try:
                num = int(token)
            except ValueError as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid page number {token!r}") from exc
            if num < 1 or num > total_pages:
                raise ConversionError(
                    "INVALID_INPUT",
                    f"Page number {num} out of bounds for 1..{total_pages}",
                )
            indices.append(num - 1)
    if not indices:
        raise ConversionError("INVALID_INPUT", "No pages matched expression")
    return indices


def _read_text_file(path: Path) -> str:
    src = require_valid_file(path)
    raw = src.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise ConversionError("INVALID_INPUT", f"Invalid UTF-16 text in {src.name}") from exc
    else:
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:  # pragma: no cover - latin-1 accepts any byte sequence
            raise ConversionError("INVALID_INPUT", f"Cannot decode text file: {src.name}")
    if "\x00" in text:
        raise ConversionError("INVALID_INPUT", f"Input '{src.name}' appears to be binary/corrupt rather than text")
    return text


def _clean_soup(raw_html: str) -> BeautifulSoup:
    try:
        soup = BeautifulSoup(raw_html, "lxml")
    except Exception:
        soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()
    return soup


def _wrap_styled_html(body_html: str, title: str, theme: str) -> str:
    css_vars = _HTML_THEMES.get(theme, _HTML_THEMES["dark"])
    safe_title = html.escape(title or "OmniConvert Document")
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"<title>{safe_title}</title>\n"
        "<style>\n"
        f":root{{{css_vars}}}\n"
        "*{box-sizing:border-box}\n"
        'body{margin:0;padding:32px 20px;background:var(--bg);color:var(--fg);font-family:"Segoe UI Variable","Segoe UI",system-ui,sans-serif;line-height:1.6}\n'
        "main{max-width:820px;margin:0 auto;background:var(--card);border:1px solid var(--bd);border-radius:18px;padding:28px 32px}\n"
        "h1,h2,h3,h4{line-height:1.25;margin:1.2em 0 0.5em}h1:first-child{margin-top:0}\n"
        "p,ul,ol,blockquote,table,pre{margin:0.8em 0}p,li{color:var(--muted)}\n"
        "a{color:var(--accent)}code,pre{font-family:'Cascadia Code',ui-monospace,monospace;background:var(--inset);border-radius:8px}\n"
        "code{padding:2px 6px}pre{padding:14px;overflow-x:auto;border:1px solid var(--bd)}pre code{padding:0;background:none}\n"
        "blockquote{border-left:3px solid var(--accent);padding:4px 14px;margin-left:0}\n"
        "table{width:100%;border-collapse:collapse}th,td{border:1px solid var(--bd);padding:8px 10px;text-align:left}th{background:var(--inset)}\n"
        "</style>\n"
        "</head>\n"
        f"<body><main>\n{body_html}\n</main></body>\n"
        "</html>\n"
    )


def _source_to_blocks(src: Path, text: str) -> list[tuple[str, Any]]:
    ext = src.suffix.lower()
    if ext in (".md", ".markdown"):
        return _html_to_blocks(_MD.render(text))
    if ext == ".rst":
        parts = publish_parts(
            source=text,
            writer_name="html5",
            settings_overrides={"report_level": 5, "halt_level": 6},
        )
        return _html_to_blocks(parts["html_body"])
    if ext in (".html", ".htm"):
        soup = _clean_soup(text)
        root = soup.body or soup
        return _html_to_blocks(str(root))

    blocks: list[tuple[str, Any]] = []
    for chunk in re.split(r"\r?\n\s*\r?\n", text.strip()):
        cleaned = " ".join(line.strip() for line in chunk.splitlines() if line.strip())
        if cleaned:
            blocks.append(("para", cleaned))
    return blocks or [("para", text.strip() or " ")]


def _html_to_blocks(fragment: str) -> list[tuple[str, Any]]:
    soup = _clean_soup(fragment)
    root = soup.body or soup
    blocks: list[tuple[str, Any]] = []

    def walk(node: Tag) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                txt = str(child).strip()
                if txt:
                    blocks.append(("para", txt))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
                txt = child.get_text(" ", strip=True)
                if txt:
                    blocks.append(("heading", (int(name[1]), txt)))
            elif name == "pre":
                txt = child.get_text("\n").strip("\n")
                if txt:
                    blocks.append(("code", txt))
            elif name == "blockquote":
                txt = child.get_text(" ", strip=True)
                if txt:
                    blocks.append(("quote", txt))
            elif name in ("ul", "ol"):
                for li in child.find_all("li", recursive=False):
                    txt = li.get_text(" ", strip=True)
                    if txt:
                        blocks.append(("list_item", txt))
            elif name == "table":
                rows: list[list[str]] = []
                for tr in child.find_all("tr"):
                    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                    if cells:
                        rows.append(cells)
                if rows:
                    blocks.append(("table", rows))
            elif name == "p":
                txt = child.get_text(" ", strip=True)
                if txt:
                    blocks.append(("para", txt))
            elif name in ("div", "main", "section", "article", "header", "footer"):
                walk(child)
            else:
                txt = child.get_text(" ", strip=True)
                if txt:
                    blocks.append(("para", txt))

    walk(root)
    return blocks


def _docx_to_blocks(doc: docx.document.Document) -> tuple[list[tuple[str, Any]], dict[str, int]]:
    blocks: list[tuple[str, Any]] = []
    counts = {"paragraphs": 0, "headings": 0, "tables": 0, "words": 0}
    for child in doc.element.body:
        if isinstance(child, CT_P):
            para = DocxParagraph(child, doc)
            text = para.text.strip()
            if not text:
                continue
            counts["paragraphs"] += 1
            counts["words"] += len(text.split())
            style_name = (para.style.name or "") if para.style else ""
            if style_name.startswith("Heading"):
                digits = "".join(ch for ch in style_name if ch.isdigit())
                level = max(1, min(6, int(digits) if digits else 1))
                counts["headings"] += 1
                blocks.append(("heading", (level, text)))
            elif "List" in style_name:
                blocks.append(("list_item", text))
            else:
                blocks.append(("para", text))
        elif isinstance(child, CT_Tbl):
            tbl = DocxTable(child, doc)
            rows = [[cell.text.strip() for cell in row.cells] for row in tbl.rows]
            if rows:
                counts["tables"] += 1
                counts["words"] += sum(len(cell.split()) for row in rows for cell in row)
                blocks.append(("table", rows))
    return blocks, counts


_PDF_FONT_CMAPS: dict[str, set[int]] = {}


def _font_cmap(font_path: Path) -> set[int]:
    from fontTools.ttLib import TTCollection, TTFont as FTFont

    if font_path.suffix.lower() == ".ttc":
        font = TTCollection(str(font_path)).fonts[0]
    else:
        font = FTFont(str(font_path))
    return set((font.getBestCmap() or {}).keys())


def _register_pdf_font(name: str, font_path: Path) -> bool:
    try:
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(font_path), subfontIndex=0))
        _PDF_FONT_CMAPS[name] = _font_cmap(font_path)
        return True
    except Exception:
        return False


def _pdf_font_names() -> tuple[str, str, str]:
    """Return body, bold, and mono font names that can draw non-Latin text when a system font exists."""
    primary_candidates = [
        Path(r"C:\Windows\Fonts\Nirmala.ttc"),
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/system/fonts/NotoSansDevanagari-Regular.ttf"),
        Path("/system/fonts/NotoSans-Regular.ttf"),
    ]
    fallback_candidates = [
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/system/fonts/NotoSans-Regular.ttf"),
        Path(r"C:\Windows\Fonts\Nirmala.ttc"),
    ]
    body = bold = None
    primary_path: Path | None = None
    for font_path in primary_candidates:
        if font_path.is_file() and _register_pdf_font("OmniUnicode", font_path):
            body = bold = "OmniUnicode"
            primary_path = font_path
            break
    for font_path in fallback_candidates:
        if not font_path.is_file():
            continue
        if primary_path and font_path.resolve() == primary_path.resolve():
            continue
        if _register_pdf_font("OmniFallback", font_path):
            break
    if body:
        return body, bold or body, "Courier"
    return "Helvetica", "Helvetica-Bold", "Courier"


def _pdf_text(text: str) -> str:
    """Escape text for ReportLab paragraphs and switch fonts when the primary face lacks a glyph."""
    _pdf_font_names()
    primary = "OmniUnicode" if "OmniUnicode" in _PDF_FONT_CMAPS else None
    fallback = "OmniFallback" if "OmniFallback" in _PDF_FONT_CMAPS else None
    if not primary:
        return xml_escape(text)
    primary_cmap = _PDF_FONT_CMAPS.get(primary, set())
    fallback_cmap = _PDF_FONT_CMAPS.get(fallback or "", set())
    pieces: list[str] = []
    buf: list[str] = []
    current: str | None = None

    def flush() -> None:
        if not buf:
            return
        chunk = xml_escape("".join(buf))
        pieces.append(f'<font name="{current}">{chunk}</font>' if current else chunk)
        buf.clear()

    for ch in text:
        code = ord(ch)
        chosen = None
        if code in primary_cmap or ch.isspace() or code < 128:
            chosen = None
        elif fallback and code in fallback_cmap:
            chosen = fallback
        if chosen != current:
            flush()
            current = chosen
        buf.append(ch)
    flush()
    return "".join(pieces)


def _blocks_to_pdf_bytes(
    blocks: list[tuple[str, Any]],
    page_size: str = "letter",
    font_size: int = 10,
    title: str = "",
) -> bytes:
    ps = A4 if page_size == "a4" else LETTER
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=ps,
        leftMargin=0.75 * inch,
        rightMargin=0.75 * inch,
        topMargin=0.75 * inch,
        bottomMargin=0.75 * inch,
        title=title or "OmniConvert Document",
    )
    body_font, bold_font, mono_font = _pdf_font_names()
    styles = getSampleStyleSheet()
    body_style = ParagraphStyle(
        "OmniBody",
        parent=styles["Normal"],
        fontName=body_font,
        fontSize=font_size,
        leading=round(font_size * 1.4, 1),
        spaceAfter=6,
    )
    quote_style = ParagraphStyle(
        "OmniQuote",
        parent=body_style,
        leftIndent=14,
        textColor=colors.HexColor("#334155"),
    )
    code_style = ParagraphStyle(
        "OmniCode",
        parent=styles["Code"],
        fontName=mono_font,
        fontSize=max(8, font_size - 1),
        leading=round(max(8, font_size - 1) * 1.35, 1),
        leftIndent=8,
        backColor=colors.HexColor("#F1F5F9"),
        spaceAfter=8,
    )
    heading_styles = {
        lvl: ParagraphStyle(
            f"OmniH{lvl}",
            parent=body_style,
            fontName=bold_font,
            fontSize=max(font_size + 1, font_size + 10 - (lvl * 2)),
            leading=max(font_size + 4, font_size + 13 - (lvl * 2)),
            spaceBefore=10,
            spaceAfter=6,
        )
        for lvl in range(1, 7)
    }

    story: list[Any] = []
    if title:
        story.append(Paragraph(_pdf_text(title), heading_styles[1]))
    for kind, payload in blocks:
        if kind == "heading":
            lvl, text = payload
            story.append(Paragraph(_pdf_text(text), heading_styles.get(lvl, heading_styles[3])))
        elif kind == "list_item":
            story.append(Paragraph(f"&bull; {_pdf_text(payload)}", body_style))
        elif kind == "quote":
            story.append(Paragraph(_pdf_text(payload), quote_style))
        elif kind == "code":
            story.append(Preformatted(payload, code_style))
        elif kind == "table":
            rows = payload
            cols = max((len(r) for r in rows), default=0)
            if not cols:
                continue
            norm = [
                [Paragraph(_pdf_text(cell), body_style) for cell in (r + [""] * (cols - len(r)))]
                for r in rows
            ]
            col_w = [doc.width / cols] * cols
            tbl = Table(norm, colWidths=col_w, repeatRows=1)
            tbl.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#94A3B8")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("PADDING", (0, 0), (-1, -1), 5),
                    ]
                )
            )
            story.append(tbl)
            story.append(Spacer(1, 8))
        else:
            story.append(Paragraph(_pdf_text(str(payload)), body_style))

    if not story:
        story.append(Spacer(1, 12))
    doc.build(story)
    return buf.getvalue()


def _blocks_to_docx_bytes(blocks: list[tuple[str, Any]]) -> bytes:
    doc = docx.Document()
    for kind, payload in blocks:
        if kind == "heading":
            lvl, text = payload
            doc.add_heading(text, level=max(1, min(4, lvl)))
        elif kind == "list_item":
            doc.add_paragraph(payload, style="List Bullet")
        elif kind == "table":
            rows = payload
            cols = max((len(r) for r in rows), default=0)
            if not cols:
                continue
            tbl = doc.add_table(rows=len(rows), cols=cols)
            for r_idx, row in enumerate(rows):
                for c_idx in range(cols):
                    tbl.cell(r_idx, c_idx).text = row[c_idx] if c_idx < len(row) else ""
        else:
            doc.add_paragraph(str(payload))
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# --- Tool Runners (19-33) ---


def _run_pdf_merge(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    bookmark = parse_bool(params["bookmark_files"])
    writer = PdfWriter()
    for src in inputs:
        reader = _open_pdf(src)
        start_idx = len(writer.pages)
        for page in reader.pages:
            writer.add_page(page)
        if bookmark:
            writer.add_outline_item(src.stem, start_idx)
    out_path = safe_out_path(inputs[0], out_dir, ext=".pdf", suffix="_merged", overwrite=_overwrite_flag(params))
    _write_pdf_atomic(writer, out_path)
    return JobResult(True, "pdf_merge", [str(out_path)], {"pages": len(writer.pages), "files": len(inputs)})


def _run_pdf_split(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    total = len(reader.pages)
    mode = params["mode"]
    overwrite = _overwrite_flag(params)

    groups: list[tuple[str, list[int]]] = []
    if mode == "ranges":
        groups.append(("_split", _parse_page_ranges(params["ranges"], total, allow_all=False)))
    elif mode == "chunks":
        chunk = parse_int(params["chunk_size"], "chunk_size", 1, 1000)
        for idx, start in enumerate(range(0, total, chunk), start=1):
            groups.append((f"_part{idx:03d}", list(range(start, min(start + chunk, total)))))
    else:
        for i in range(total):
            groups.append((f"_p{i + 1:03d}", [i]))

    outputs: list[str] = []
    created: list[Path] = []
    try:
        for suffix, page_indices in groups:
            writer = PdfWriter()
            for idx in page_indices:
                writer.add_page(reader.pages[idx])
            out_path = safe_out_path(src, out_dir, ext=".pdf", suffix=suffix, overwrite=overwrite)
            _write_pdf_atomic(writer, out_path)
            created.append(out_path)
            outputs.append(str(out_path))
    except Exception:
        for p in created:
            p.unlink(missing_ok=True)
        raise

    return JobResult(True, "pdf_split", outputs, {"mode": mode, "total_pages": total, "parts": len(outputs)})


def _run_pdf_pages(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    total = len(reader.pages)
    action = params["action"]
    angle = parse_int(params["angle"], "angle")
    writer = PdfWriter()
    _copy_pdf_metadata(reader, writer)

    if action == "rotate":
        targets = set(_parse_page_ranges(params["pages"], total, allow_all=True))
        for idx, page in enumerate(reader.pages):
            dst_page = writer.add_page(page)
            if idx in targets and angle:
                dst_page.rotate(angle)
    elif action == "delete":
        to_delete = set(_parse_page_ranges(params["pages"], total, allow_all=False))
        kept = [i for i in range(total) if i not in to_delete]
        if not kept:
            raise ConversionError("INVALID_INPUT", "Cannot delete all pages from PDF")
        for idx in kept:
            writer.add_page(reader.pages[idx])
    else:
        order = _parse_page_ranges(params["pages"], total, allow_all=False)
        for idx in order:
            writer.add_page(reader.pages[idx])

    out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_edited", overwrite=_overwrite_flag(params))
    _write_pdf_atomic(writer, out_path)
    return JobResult(True, "pdf_pages", [str(out_path)], {"action": action, "pages_out": len(writer.pages), "angle": angle})


def _run_pdf_crop(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    writer = PdfWriter(clone_from=_open_pdf(src))
    targets = _parse_page_ranges(params["pages"], len(writer.pages), allow_all=True)
    for index in set(targets):
        box = writer.pages[index].cropbox
        left = float(box.left) + params["left"]
        bottom = float(box.bottom) + params["bottom"]
        right = float(box.right) - params["right"]
        top = float(box.top) - params["top"]
        if left >= right or bottom >= top:
            raise ConversionError("INVALID_INPUT", f"The margins leave no visible area on page {index + 1}.")
        box.lower_left = left, bottom
        box.upper_right = right, top
    dest = safe_out_path(src, out_dir, ".pdf", "_cropped")
    _write_pdf_atomic(writer, dest)
    return JobResult(True, "pdf_crop", [str(dest)])


def _run_pdf_form_fill(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    fields = reader.get_fields() or {}
    if not fields:
        raise ConversionError("INVALID_INPUT", "This PDF has no interactive AcroForm fields.")
    try:
        values = json.loads(params["values"])
    except json.JSONDecodeError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid JSON for form values: {exc.msg}") from exc
    if not isinstance(values, dict) or not values or not all(isinstance(value, str) for value in values.values()):
        raise ConversionError("INVALID_INPUT", "Provide a JSON object with field names and string values.")
    for name in values:
        if name not in fields:
            names = ", ".join(fields)[:400]
            raise ConversionError("INVALID_INPUT", f"Unknown field '{name}'. Available fields: {names}")
        if fields[name].get("/FT") not in ("/Tx", "/Ch"):
            raise ConversionError("INVALID_INPUT", f"Field '{name}' is not a text or choice field.")

    writer = PdfWriter(clone_from=reader)
    writer.update_page_form_field_values(None, values, auto_regenerate=False)
    dest = safe_out_path(src, out_dir, ".pdf", "_filled")
    _write_pdf_atomic(writer, dest)
    return JobResult(True, "pdf_form_fill", [str(dest)], {"fields_updated": list(values)})


def _run_pdf_duplex_fix(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    mode = params["mode"]
    rev_even = parse_bool(params["reverse_even"])
    writer = PdfWriter()

    if mode == "reverse":
        if len(inputs) != 1:
            raise ConversionError("INVALID_INPUT", "Reverse mode accepts exactly 1 PDF")
        reader = _open_pdf(inputs[0])
        for page in reversed(list(reader.pages)):
            writer.add_page(page)
    elif mode == "interleave_two":
        if len(inputs) != 2:
            raise ConversionError("INVALID_INPUT", "interleave_two requires 2 PDFs (odd pages, even pages)")
        odds = list(_open_pdf(inputs[0]).pages)
        evens = list(_open_pdf(inputs[1]).pages)
        if rev_even:
            evens.reverse()
        for o_pg, e_pg in itertools.zip_longest(odds, evens):
            if o_pg is not None:
                writer.add_page(o_pg)
            if e_pg is not None:
                writer.add_page(e_pg)
    else:
        if len(inputs) != 1:
            raise ConversionError("INVALID_INPUT", "interleave_half requires 1 combined PDF")
        pages = list(_open_pdf(inputs[0]).pages)
        mid = (len(pages) + 1) // 2
        odds = pages[:mid]
        evens = pages[mid:]
        if rev_even:
            evens.reverse()
        for o_pg, e_pg in itertools.zip_longest(odds, evens):
            if o_pg is not None:
                writer.add_page(o_pg)
            if e_pg is not None:
                writer.add_page(e_pg)

    out_path = safe_out_path(inputs[0], out_dir, ext=".pdf", suffix="_duplex", overwrite=_overwrite_flag(params))
    _write_pdf_atomic(writer, out_path)
    return JobResult(True, "pdf_duplex_fix", [str(out_path)], {"mode": mode, "pages": len(writer.pages)})


def _pdf_page_texts(reader: PdfReader) -> list[str]:
    return [(page.extract_text() or "").strip() for page in reader.pages]


def _run_pdf_export(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src, password=str(params.get("password") or ""))
    fmt = params["format"]
    pages = _pdf_page_texts(reader)
    title = src.stem
    if fmt == "md":
        chunks = [f"# {title}", ""]
        for idx, text in enumerate(pages, start=1):
            chunks.extend([f"## Page {idx}", "", text or "_No extractable text on this page._", ""])
        payload = "\n".join(chunks).strip() + "\n"
        out_path = safe_out_path(src, out_dir, ext=".md", suffix="_export", overwrite=_overwrite_flag(params))
        _write_bytes_atomic(out_path, payload.encode("utf-8"))
    elif fmt == "html":
        body = [f"<h1>{html.escape(title)}</h1>"]
        for idx, text in enumerate(pages, start=1):
            body.append(f"<h2>Page {idx}</h2>")
            paras = [f"<p>{html.escape(line)}</p>" for line in text.splitlines() if line.strip()]
            body.extend(paras or ["<p><em>No extractable text on this page.</em></p>"])
        payload = _wrap_styled_html("\n".join(body), title, "light")
        out_path = safe_out_path(src, out_dir, ext=".html", suffix="_export", overwrite=_overwrite_flag(params))
        _write_bytes_atomic(out_path, payload.encode("utf-8"))
    elif fmt == "docx":
        blocks: list[tuple[str, Any]] = [("heading", (1, title))]
        for idx, text in enumerate(pages, start=1):
            blocks.append(("heading", (2, f"Page {idx}")))
            for line in text.splitlines():
                if line.strip():
                    blocks.append(("para", line.strip()))
        out_path = safe_out_path(src, out_dir, ext=".docx", suffix="_export", overwrite=_overwrite_flag(params))
        _write_bytes_atomic(out_path, _blocks_to_docx_bytes(blocks))
    else:
        payload = "\n\n".join(pages).strip() + "\n"
        out_path = safe_out_path(src, out_dir, ext=".txt", suffix="_export", overwrite=_overwrite_flag(params))
        _write_bytes_atomic(out_path, payload.encode("utf-8"))
    return JobResult(True, "pdf_export", [str(out_path)], {"format": fmt, "pages": len(pages)})


def _run_pdf_render(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ConversionError("MISSING_ENGINE", "PDF page rendering requires the pypdfium2 package.") from exc

    src = inputs[0]
    reader = _open_pdf(src, password=str(params.get("password") or ""))
    selected = _parse_page_ranges(params["pages"], len(reader.pages), allow_all=True)
    scale = parse_float(params["scale"], "scale", 0.5, 4.0)
    fmt = params["format"]
    ext = ".jpg" if fmt == "jpg" else ".png"
    outputs: list[str] = []
    password = str(params.get("password") or "")
    pdf = pdfium.PdfDocument(str(src), password=password or None)
    try:
        for page_idx in selected:
            page = pdf[page_idx]
            bitmap = page.render(scale=scale)
            image = bitmap.to_pil()
            if fmt == "jpg":
                image = image.convert("RGB")
            out_path = safe_out_path(src, out_dir, ext=ext, suffix=f"_page_{page_idx + 1}", overwrite=_overwrite_flag(params))
            buf = io.BytesIO()
            image.save(buf, format="JPEG" if fmt == "jpg" else "PNG", quality=90)
            _write_bytes_atomic(out_path, buf.getvalue())
            outputs.append(str(out_path))
    finally:
        pdf.close()
    return JobResult(True, "pdf_render", outputs, {"pages": len(outputs), "format": fmt, "scale": scale})


def _run_pdf_extract_text(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    fmt = params["format"]
    markers = parse_bool(params["page_markers"])
    chunks: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if markers:
            header = f"## Page {idx}\n\n" if fmt == "md" else f"--- Page {idx} ---\n"
            chunks.append(f"{header}{txt}")
        else:
            chunks.append(txt)
    content = "\n\n".join(chunks).strip() + "\n"
    out_path = safe_out_path(src, out_dir, ext=f".{fmt}", suffix="_text", overwrite=_overwrite_flag(params))
    _write_bytes_atomic(out_path, content.encode("utf-8"))
    return JobResult(
        True,
        "pdf_extract_text",
        [str(out_path)],
        {"pages": len(reader.pages), "chars": len(content), "format": fmt},
    )


def _detect_image_ext(name: str, data: bytes) -> str:
    ext = Path(name).suffix.lower()
    if ext in _VALID_IMAGE_EXTS:
        return ext
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format:
                return f".{im.format.lower()}"
    except Exception:
        pass
    return ".bin"


def _run_pdf_extract_images(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    selected = _parse_page_ranges(params["pages"], len(reader.pages), allow_all=True)
    overwrite = _overwrite_flag(params)

    outputs: list[str] = []
    created: list[Path] = []
    try:
        for page_idx in selected:
            page = reader.pages[page_idx]
            for img_idx, img in enumerate(page.images, start=1):
                ext = _detect_image_ext(img.name, img.data)
                out_path = safe_out_path(
                    src,
                    out_dir,
                    ext=ext,
                    suffix=f"_p{page_idx + 1}_img{img_idx}",
                    overwrite=overwrite,
                )
                _write_bytes_atomic(out_path, img.data)
                created.append(out_path)
                outputs.append(str(out_path))
    except Exception:
        for p in created:
            p.unlink(missing_ok=True)
        raise

    return JobResult(
        True,
        "pdf_extract_images",
        outputs,
        {"pages": len(selected), "images_extracted": len(outputs)},
    )


def _run_pdf_compress(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    level = parse_int(params["level"], "level", 1, 9)
    dedup = parse_bool(params["deduplicate"])

    writer = PdfWriter()
    _copy_pdf_metadata(reader, writer)
    for page in reader.pages:
        writer.add_page(page)
    for page in writer.pages:
        page.compress_content_streams(level=level)
    if dedup:
        writer.compress_identical_objects(remove_duplicates=True, remove_unreferenced=True)

    payload = _serialize_pdf(writer)
    out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_compressed", overwrite=_overwrite_flag(params))
    _write_bytes_atomic(out_path, payload)
    orig_size = src.stat().st_size
    out_size = len(payload)
    return JobResult(
        True,
        "pdf_compress",
        [str(out_path)],
        {
            "original_bytes": orig_size,
            "compressed_bytes": out_size,
            "saved_bytes": orig_size - out_size,
            "pages": len(writer.pages),
        },
    )


def _run_pdf_protect(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    mode = params["mode"]
    password = params["password"] or ""
    owner_password = params["owner_password"] or ""
    algorithm = params["algorithm"]
    overwrite = _overwrite_flag(params)

    if mode == "encrypt":
        if not password:
            raise ConversionError("INVALID_INPUT", "Password cannot be empty when encrypting a PDF")
        reader = _open_pdf(src)
        writer = PdfWriter()
        _copy_pdf_metadata(reader, writer)
        for page in reader.pages:
            writer.add_page(page)
        writer.encrypt(
            user_password=password,
            owner_password=owner_password or password,
            algorithm=algorithm,
        )
        payload = _serialize_pdf(writer)
        out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_protected", overwrite=overwrite)
        _write_bytes_atomic(out_path, payload)
        return JobResult(
            True,
            "pdf_protect",
            [str(out_path)],
            {"mode": mode, "algorithm": algorithm, "pages": len(writer.pages)},
        )

    # Decrypt mode: fully unlock and serialize in memory BEFORE touching out_dir/disk.
    reader = _open_pdf(src, password=password)
    writer = PdfWriter()
    _copy_pdf_metadata(reader, writer)
    try:
        for page in reader.pages:
            writer.add_page(page)
    except (WrongPasswordError, FileNotDecryptedError) as exc:
        raise ConversionError("WRONG_PASSWORD", f"Incorrect password for PDF: {src.name}") from exc
    payload = _serialize_pdf(writer)

    out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_decrypted", overwrite=overwrite)
    _write_bytes_atomic(out_path, payload)
    return JobResult(
        True,
        "pdf_protect",
        [str(out_path)],
        {"mode": mode, "algorithm": "none", "pages": len(writer.pages)},
    )


def _run_pdf_stamp(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    text = (params["text"] or "").strip()
    page_numbers = parse_bool(params["page_numbers"])
    opacity = parse_float(params["opacity"], "opacity", 0.05, 1.0)
    font_size = parse_int(params["font_size"], "font_size", 12, 120)
    if not text and not page_numbers:
        raise ConversionError("INVALID_INPUT", "Provide watermark text or enable page_numbers")

    reader = _open_pdf(src)
    total = len(reader.pages)
    writer = PdfWriter()
    _copy_pdf_metadata(reader, writer)

    for idx, page in enumerate(reader.pages, start=1):
        w = float(page.mediabox.width)
        h = float(page.mediabox.height)
        x0 = float(page.mediabox.left)
        y0 = float(page.mediabox.bottom)
        ov_buf = io.BytesIO()
        c = canvas.Canvas(ov_buf, pagesize=(w, h))
        if text:
            c.saveState()
            c.setFillColorRGB(0.45, 0.45, 0.45)
            c.setFillAlpha(opacity)
            c.translate(w / 2.0, h / 2.0)
            c.rotate(45)
            stamp_font, _, _ = _pdf_font_names()
            fallback = "OmniFallback" if "OmniFallback" in pdfmetrics.getRegisteredFontNames() else stamp_font
            primary_cmap = _PDF_FONT_CMAPS.get(stamp_font, set())
            if any(ord(ch) not in primary_cmap and not ch.isspace() and ord(ch) >= 128 for ch in text):
                stamp_font = fallback
            c.setFont(stamp_font, font_size)
            c.drawCentredString(0, 0, text)
            c.restoreState()
        if page_numbers:
            c.saveState()
            c.setFillColorRGB(0.25, 0.25, 0.25)
            c.setFillAlpha(0.8)
            c.setFont("Helvetica", 10)
            c.drawCentredString(w / 2.0, 22, f"Page {idx} / {total}")
            c.restoreState()
        c.save()

        ov_page = PdfReader(io.BytesIO(ov_buf.getvalue())).pages[0]
        dst_page = writer.add_page(page)
        if x0 or y0:
            dst_page.merge_transformed_page(ov_page, Transformation().translate(x0, y0))
        else:
            dst_page.merge_page(ov_page)

    out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_stamped", overwrite=_overwrite_flag(params))
    _write_pdf_atomic(writer, out_path)
    return JobResult(
        True,
        "pdf_stamp",
        [str(out_path)],
        {"pages": total, "watermark": text, "page_numbers": page_numbers},
    )


def _run_pdf_metadata(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    reader = _open_pdf(src)
    action = params["action"]
    overwrite = _overwrite_flag(params)
    existing = {str(k).lstrip("/"): str(v) for k, v in (reader.metadata or {}).items() if v is not None}

    if action == "inspect":
        report = {"file": src.name, "pages": len(reader.pages), "metadata": existing}
        out_path = safe_out_path(src, out_dir, ext=".json", suffix="_metadata", overwrite=overwrite)
        _write_bytes_atomic(out_path, json.dumps(report, indent=2).encode("utf-8"))
        return JobResult(True, "pdf_metadata", [str(out_path)], report)

    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)

    if action == "scrub":
        writer._info = None
        if "/Metadata" in writer._root_object:
            del writer._root_object["/Metadata"]
        out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_scrubbed", overwrite=overwrite)
        _write_pdf_atomic(writer, out_path)
        return JobResult(True, "pdf_metadata", [str(out_path)], {"action": "scrub", "metadata": {}, "pages": len(writer.pages)})

    _copy_pdf_metadata(reader, writer)
    updates: dict[str, str] = {}
    for key, pdf_key in (("title", "/Title"), ("author", "/Author"), ("subject", "/Subject")):
        val = (params.get(key) or "").strip()
        if val:
            updates[pdf_key] = val
    if updates:
        writer.add_metadata(updates)
    out_path = safe_out_path(src, out_dir, ext=".pdf", suffix="_meta", overwrite=overwrite)
    _write_pdf_atomic(writer, out_path)
    merged = {**existing, **{k.lstrip("/"): v for k, v in updates.items()}}
    return JobResult(True, "pdf_metadata", [str(out_path)], {"action": "edit", "metadata": merged, "pages": len(writer.pages)})


def _run_doc_md_html(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    text = _read_text_file(src)
    direction = params["direction"]
    theme = params["theme"]
    title = (params["title"] or "").strip() or src.stem
    overwrite = _overwrite_flag(params)

    resolved = ("to_md" if src.suffix.lower() in (".html", ".htm") else "to_html") if direction == "auto" else direction
    if resolved == "to_md":
        soup = _clean_soup(text)
        root = soup.body or soup
        md_text = markdownify.markdownify(str(root), heading_style="ATX").strip() + "\n"
        out_path = safe_out_path(src, out_dir, ext=".md", overwrite=overwrite)
        payload = md_text.encode("utf-8")
    else:
        if src.suffix.lower() == ".txt":
            paras = [
                f"<p>{html.escape(p).replace(chr(10), '<br>')}</p>"
                for p in re.split(r"\r?\n\s*\r?\n", text.strip())
                if p.strip()
            ]
            body = "\n".join(paras) or f"<p>{html.escape(text)}</p>"
        else:
            body = _MD.render(text)
        full_html = _wrap_styled_html(body, title, theme)
        out_path = safe_out_path(src, out_dir, ext=".html", overwrite=overwrite)
        payload = full_html.encode("utf-8")

    _write_bytes_atomic(out_path, payload)
    return JobResult(True, "doc_md_html", [str(out_path)], {"direction": resolved, "theme": theme, "bytes": len(payload)})


def _run_doc_rst_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    text = _read_text_file(src)
    fmt = params["format"]
    standalone = parse_bool(params["standalone"])
    overwrite = _overwrite_flag(params)

    try:
        parts = publish_parts(
            source=text,
            writer_name="html5",
            settings_overrides={"report_level": 5, "halt_level": 6},
        )
    except Exception as exc:
        raise ConversionError("INVALID_INPUT", f"Failed to parse RST '{src.name}': {exc}") from exc

    if fmt == "html":
        content = parts["whole"] if standalone else parts["html_body"]
        out_path = safe_out_path(src, out_dir, ext=".html", overwrite=overwrite)
    else:
        soup = _clean_soup(parts["html_body"])
        content = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True)) + "\n"
        out_path = safe_out_path(src, out_dir, ext=".txt", overwrite=overwrite)

    _write_bytes_atomic(out_path, content.encode("utf-8"))
    return JobResult(True, "doc_rst_convert", [str(out_path)], {"format": fmt, "standalone": standalone})


def _run_doc_html_extract(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    raw_html = _read_text_file(src)
    fmt = params["format"]
    extractor = params["extractor"]
    strip_links = parse_bool(params["strip_links"])
    soup = _clean_soup(raw_html)
    cleaned_html = str(soup.body or soup)

    if fmt == "md":
        if extractor == "html2text":
            conv = html2text.HTML2Text()
            conv.ignore_links = strip_links
            conv.body_width = 0
            text = conv.handle(cleaned_html).strip() + "\n"
        else:
            strip_tags = ["a"] if strip_links else None
            text = markdownify.markdownify(cleaned_html, heading_style="ATX", strip=strip_tags).strip() + "\n"
        out_path = safe_out_path(src, out_dir, ext=".md", overwrite=_overwrite_flag(params))
    else:
        if extractor == "html2text":
            conv = html2text.HTML2Text()
            conv.ignore_links = True
            conv.ignore_emphasis = True
            conv.body_width = 0
            text = conv.handle(cleaned_html).strip() + "\n"
        else:
            text = re.sub(r"\n{3,}", "\n\n", (soup.body or soup).get_text("\n", strip=True)) + "\n"
        out_path = safe_out_path(src, out_dir, ext=".txt", overwrite=_overwrite_flag(params))

    _write_bytes_atomic(out_path, text.encode("utf-8"))
    return JobResult(True, "doc_html_extract", [str(out_path)], {"format": fmt, "extractor": extractor, "chars": len(text)})


def _run_doc_to_pdf(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    text = _read_text_file(src)
    page_size = params["page_size"]
    font_size = parse_int(params["font_size"], "font_size", 8, 20)
    title = (params["title"] or "").strip()

    blocks = _source_to_blocks(src, text)
    pdf_bytes = _blocks_to_pdf_bytes(blocks, page_size=page_size, font_size=font_size, title=title)
    out_path = safe_out_path(src, out_dir, ext=".pdf", overwrite=_overwrite_flag(params))
    _write_bytes_atomic(out_path, pdf_bytes)
    pages = len(PdfReader(io.BytesIO(pdf_bytes)).pages)
    return JobResult(True, "doc_to_pdf", [str(out_path)], {"pages": pages, "page_size": page_size})


def _blocks_to_markdown(blocks: list[tuple[str, Any]]) -> str:
    lines: list[str] = []
    for kind, payload in blocks:
        if kind == "heading":
            lvl, text = payload
            lines.append(f"{'#' * lvl} {text}")
        elif kind == "list_item":
            lines.append(f"- {payload}")
        elif kind == "quote":
            lines.append(f"> {payload}")
        elif kind == "code":
            lines.append(f"```\n{payload}\n```")
        elif kind == "table":
            rows = payload
            cols = max((len(r) for r in rows), default=0)
            if not cols:
                continue
            norm = [r + [""] * (cols - len(r)) for r in rows]
            lines.append("| " + " | ".join(norm[0]) + " |")
            lines.append("| " + " | ".join(["---"] * cols) + " |")
            for row in norm[1:]:
                lines.append("| " + " | ".join(row) + " |")
        else:
            lines.append(str(payload))
    return "\n\n".join(lines).strip() + "\n"


def _blocks_to_html_body(blocks: list[tuple[str, Any]]) -> str:
    parts: list[str] = []
    for kind, payload in blocks:
        if kind == "heading":
            lvl, text = payload
            parts.append(f"<h{lvl}>{html.escape(text)}</h{lvl}>")
        elif kind == "list_item":
            parts.append(f"<ul><li>{html.escape(payload)}</li></ul>")
        elif kind == "quote":
            parts.append(f"<blockquote>{html.escape(payload)}</blockquote>")
        elif kind == "code":
            parts.append(f"<pre><code>{html.escape(payload)}</code></pre>")
        elif kind == "table":
            rows_html = []
            for r_idx, row in enumerate(payload):
                tag = "th" if r_idx == 0 else "td"
                cells = "".join(f"<{tag}>{html.escape(cell)}</{tag}>" for cell in row)
                rows_html.append(f"<tr>{cells}</tr>")
            parts.append(f"<table>{''.join(rows_html)}</table>")
        else:
            parts.append(f"<p>{html.escape(str(payload))}</p>")
    return "\n".join(parts)


def _blocks_to_txt(blocks: list[tuple[str, Any]]) -> str:
    lines: list[str] = []
    for kind, payload in blocks:
        if kind == "heading":
            _, text = payload
            lines.append(text)
        elif kind == "list_item":
            lines.append(f"- {payload}")
        elif kind == "table":
            for row in payload:
                lines.append("\t".join(row))
        else:
            lines.append(str(payload))
    return "\n\n".join(lines).strip() + "\n"


def _run_docx_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    fmt = params["format"]
    page_size = params["page_size"]
    overwrite = _overwrite_flag(params)

    if src.suffix.lower() in (".txt", ".md", ".markdown", ".html", ".htm"):
        if fmt != "docx":
            raise ConversionError(
                "INVALID_INPUT",
                f"Use format='docx' to convert '{src.name}' into DOCX, or use doc_to_pdf/doc_md_html",
            )
        blocks = _source_to_blocks(src, _read_text_file(src))
        out_path = safe_out_path(src, out_dir, ext=".docx", overwrite=overwrite)
        payload = _blocks_to_docx_bytes(blocks)
        _write_bytes_atomic(out_path, payload)
        return JobResult(True, "docx_convert", [str(out_path)], {"format": "docx", "blocks": len(blocks)})

    try:
        doc = docx.Document(str(src))
    except (PackageNotFoundError, zipfile.BadZipFile, OSError, ValueError, KeyError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt DOCX '{src.name}': {exc}") from exc

    blocks, counts = _docx_to_blocks(doc)
    if fmt == "inspect":
        props = doc.core_properties
        info = {
            "file": src.name,
            **counts,
            "title": props.title or "",
            "author": props.author or "",
        }
        out_path = safe_out_path(src, out_dir, ext=".json", suffix="_inspect", overwrite=overwrite)
        _write_bytes_atomic(out_path, json.dumps(info, indent=2).encode("utf-8"))
        return JobResult(True, "docx_convert", [str(out_path)], info)

    if fmt == "docx":
        out_path = safe_out_path(src, out_dir, ext=".docx", suffix="_copy", overwrite=overwrite)
        _write_bytes_atomic(out_path, _blocks_to_docx_bytes(blocks))
        return JobResult(True, "docx_convert", [str(out_path)], {"format": "docx", **counts})

    if fmt == "pdf":
        pdf_bytes = _blocks_to_pdf_bytes(blocks, page_size=page_size, font_size=10, title=doc.core_properties.title or "")
        out_path = safe_out_path(src, out_dir, ext=".pdf", overwrite=overwrite)
        _write_bytes_atomic(out_path, pdf_bytes)
        pages = len(PdfReader(io.BytesIO(pdf_bytes)).pages)
        return JobResult(True, "docx_convert", [str(out_path)], {"format": "pdf", "pages": pages, **counts})

    if fmt == "md":
        text = _blocks_to_markdown(blocks)
    elif fmt == "html":
        text = _wrap_styled_html(_blocks_to_html_body(blocks), doc.core_properties.title or src.stem, "light")
    else:
        text = _blocks_to_txt(blocks)

    out_path = safe_out_path(src, out_dir, ext=f".{fmt}", overwrite=overwrite)
    _write_bytes_atomic(out_path, text.encode("utf-8"))
    return JobResult(True, "docx_convert", [str(out_path)], {"format": fmt, **counts})


# --- Declarative Tool Registry (Tools 19-33) ---

DOCUMENT_TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        id="pdf_merge",
        category="PDF",
        name="Merge PDFs",
        description="Combine multiple PDF files in order",
        engine="pypdf",
        accepts=(".pdf",),
        params=(ParamSpec("bookmark_files", "Filename Bookmarks", "bool", True),),
        runner=_run_pdf_merge,
        multi_input=True,
    ),
    ToolSpec(
        id="pdf_split",
        category="PDF",
        name="Split PDF Pages",
        description="Page ranges, chunks, or single pages",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("mode", "Split Mode", "choice", "ranges", choices=("ranges", "chunks", "single")),
            ParamSpec("ranges", "Page Ranges", "str", "1", help="1-based pages or ranges, e.g. 1-3,5"),
            ParamSpec("chunk_size", "Pages Per Chunk", "int", 1, min_val=1, max_val=1000),
        ),
        runner=_run_pdf_split,
    ),
    ToolSpec(
        id="pdf_pages",
        category="PDF",
        name="Reorder / Rotate PDF",
        description="Modify page selection and orientation",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("action", "Page Action", "choice", "rotate", choices=("rotate", "delete", "reorder")),
            ParamSpec("pages", "Target Pages / Order", "str", "all"),
            ParamSpec("angle", "Rotation Angle", "choice", "90", choices=("0", "90", "180", "270")),
        ),
        runner=_run_pdf_pages,
    ),
    ToolSpec(
        id="pdf_crop",
        category="PDF",
        name="Crop PDF Pages",
        description="Trim the visible page area by margins in PDF points, measured before any page rotation.",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("pages", "Target pages", "str", "all"),
            *(ParamSpec(side, f"{side.title()} margin (points)", "float", 18, min_val=0, max_val=10000)
              for side in ("left", "right", "top", "bottom")),
        ),
        runner=_run_pdf_crop,
    ),
    ToolSpec(
        id="pdf_form_fill",
        category="PDF",
        name="Fill PDF Form",
        description="Fill text and choice fields in an interactive PDF form and save a copy.",
        engine="pypdf",
        accepts=(".pdf",),
        params=(ParamSpec("values", "Form values (JSON)", "str", "{}",
                          help='Use the form field name as the key, such as {"FullName":"Alex"}.'),),
        runner=_run_pdf_form_fill,
    ),
    ToolSpec(
        id="pdf_duplex_fix",
        category="PDF",
        name="Reverse / Duplex Fix",
        description="Reverse or interleave duplex scans",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("mode", "Duplex Mode", "choice", "reverse", choices=("reverse", "interleave_two", "interleave_half")),
            ParamSpec("reverse_even", "Even Pages Are Reversed", "bool", True),
        ),
        runner=_run_pdf_duplex_fix,
        multi_input=True,
    ),
    ToolSpec(
        id="pdf_extract_text",
        category="PDF",
        name="Extract PDF Text",
        description="Export PDF text to TXT or Markdown",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("format", "Output Format", "choice", "txt", choices=("txt", "md")),
            ParamSpec("page_markers", "Include Page Headers", "bool", True),
        ),
        runner=_run_pdf_extract_text,
    ),
    ToolSpec(
        id="pdf_extract_images",
        category="PDF",
        name="Extract PDF Images",
        description="Dump embedded images from PDF",
        engine="pypdf",
        accepts=(".pdf",),
        params=(ParamSpec("pages", "Pages", "str", "all"),),
        runner=_run_pdf_extract_images,
    ),
    ToolSpec(
        id="pdf_compress",
        category="PDF",
        name="Compress PDF Streams",
        description="Lossless stream compaction",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("level", "Deflate Level", "int", 6, min_val=1, max_val=9),
            ParamSpec("deduplicate", "Deduplicate Objects", "bool", True),
        ),
        runner=_run_pdf_compress,
    ),
    ToolSpec(
        id="pdf_protect",
        category="PDF",
        name="Encrypt / Decrypt PDF",
        description="Add or remove password protection",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("mode", "Mode", "choice", "encrypt", choices=("encrypt", "decrypt")),
            ParamSpec("password", "Open Password", "password", ""),
            ParamSpec("owner_password", "Owner Password", "password", ""),
            ParamSpec("algorithm", "Encryption", "choice", "AES-256", choices=("AES-256", "AES-128", "RC4-128")),
        ),
        runner=_run_pdf_protect,
    ),
    ToolSpec(
        id="pdf_stamp",
        category="PDF",
        name="Watermark & Page Numbers",
        description="Diagonal stamp and footer numbers",
        engine="pypdf+reportlab",
        accepts=(".pdf",),
        params=(
            ParamSpec("text", "Watermark Text", "str", "CONFIDENTIAL"),
            ParamSpec("page_numbers", "Add Page Numbers", "bool", True),
            ParamSpec("opacity", "Stamp Opacity", "float", 0.25, min_val=0.05, max_val=1.0),
            ParamSpec("font_size", "Watermark Size", "int", 42, min_val=12, max_val=120),
        ),
        runner=_run_pdf_stamp,
    ),
    ToolSpec(
        id="pdf_metadata",
        category="PDF",
        name="PDF Metadata Editor",
        description="Inspect, edit, or scrub metadata",
        engine="pypdf",
        accepts=(".pdf",),
        params=(
            ParamSpec("action", "Action", "choice", "inspect", choices=("inspect", "edit", "scrub")),
            ParamSpec("title", "Title", "str", ""),
            ParamSpec("author", "Author", "str", ""),
            ParamSpec("subject", "Subject", "str", ""),
        ),
        runner=_run_pdf_metadata,
    ),
    ToolSpec(
        id="doc_md_html",
        category="PDF",
        name="TXT / MD to Styled HTML",
        description="Offline HTML export",
        engine="markdown-it-py",
        accepts=(".md", ".markdown", ".txt", ".html", ".htm"),
        params=(
            ParamSpec("direction", "Direction", "choice", "auto", choices=("auto", "to_html", "to_md")),
            ParamSpec("theme", "HTML Theme", "choice", "dark", choices=("dark", "light")),
            ParamSpec("title", "Document Title", "str", ""),
        ),
        runner=_run_doc_md_html,
    ),
    ToolSpec(
        id="doc_rst_convert",
        category="PDF",
        name="RST to HTML / TXT",
        description="Compile .rst documentation offline",
        engine="docutils",
        accepts=(".rst", ".txt"),
        params=(
            ParamSpec("format", "Output Format", "choice", "html", choices=("html", "txt")),
            ParamSpec("standalone", "Standalone HTML", "bool", True),
        ),
        runner=_run_doc_rst_convert,
    ),
    ToolSpec(
        id="doc_html_extract",
        category="PDF",
        name="HTML to MD / Text",
        description="Extract clean Markdown or text",
        engine="markdownify+bs4",
        accepts=(".html", ".htm"),
        params=(
            ParamSpec("format", "Output Format", "choice", "md", choices=("md", "txt")),
            ParamSpec("extractor", "Parser Engine", "choice", "auto", choices=("auto", "markdownify", "html2text", "bs4")),
            ParamSpec("strip_links", "Strip Hyperlinks", "bool", False),
        ),
        runner=_run_doc_html_extract,
    ),
    ToolSpec(
        id="doc_to_pdf",
        category="PDF",
        name="TXT / MD / HTML to PDF",
        description="Generate paginated PDF via ReportLab",
        engine="reportlab",
        accepts=(".txt", ".md", ".markdown", ".html", ".htm", ".rst"),
        params=(
            ParamSpec("page_size", "Page Size", "choice", "letter", choices=("letter", "a4")),
            ParamSpec("font_size", "Body Font Size", "int", 10, min_val=8, max_val=20),
            ParamSpec("title", "PDF Title", "str", ""),
        ),
        runner=_run_doc_to_pdf,
    ),
    ToolSpec(
        id="docx_convert",
        category="PDF",
        name="DOCX Convert",
        description="Extract TXT/MD/HTML or render PDF",
        engine="python-docx+reportlab",
        accepts=(".docx", ".txt", ".md", ".markdown", ".html", ".htm"),
        params=(
            ParamSpec("format", "Target Format", "choice", "pdf", choices=("pdf", "md", "txt", "html", "docx", "inspect")),
            ParamSpec("page_size", "PDF Page Size", "choice", "letter", choices=("letter", "a4")),
        ),
        runner=_run_docx_convert,
    ),
    ToolSpec(
        id="pdf_export",
        category="PDF",
        name="PDF to Markdown / HTML / DOCX",
        description="Convert a PDF into Markdown, HTML, DOCX, or plain text.",
        engine="pypdf+python-docx",
        accepts=(".pdf",),
        params=(
            ParamSpec("format", "Output Format", "choice", "md", choices=("md", "html", "docx", "txt")),
            ParamSpec("password", "PDF Password", "password", ""),
        ),
        runner=_run_pdf_export,
    ),
    ToolSpec(
        id="pdf_render",
        category="PDF",
        name="PDF Pages to Images",
        description="Render PDF pages to PNG or JPG images.",
        engine="pypdfium2",
        accepts=(".pdf",),
        params=(
            ParamSpec("format", "Image Format", "choice", "png", choices=("png", "jpg")),
            ParamSpec("pages", "Pages", "str", "all"),
            ParamSpec("scale", "Render Scale", "float", 2.0, min_val=0.5, max_val=4.0),
            ParamSpec("password", "PDF Password", "password", ""),
        ),
        runner=_run_pdf_render,
    ),
)


def register_documents() -> list[ToolSpec]:
    """Register PDF and document tools in the central registry."""
    return register_many(DOCUMENT_TOOLS)


register_documents()
