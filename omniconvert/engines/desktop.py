"""Desktop tools backed by optional command-line engines."""

from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from omniconvert.models import ConversionError, JobResult, ParamSpec, ToolSpec, require_valid_file, safe_out_path
from omniconvert.registry import register_many
from omniconvert.tools_external import run_cmd


def _publish(tool_id: str, generated: Path, destination: Path) -> JobResult:
    if not generated.is_file() or not generated.stat().st_size:
        raise ConversionError("INVALID_INPUT", "The conversion engine did not produce an output file.")
    generated.replace(destination)
    return JobResult(True, tool_id, [str(destination)])


def _ocr_pdf(inputs, params, out_dir):
    source = inputs[0].resolve()
    dest = safe_out_path(source, out_dir, ".pdf", "_searchable")
    with TemporaryDirectory(dir=dest.parent) as work:
        generated = Path(work).resolve() / "searchable.pdf"
        run_cmd([
            "ocrmypdf", "--skip-text", "--output-type", "pdf",
            f"--language={params['language']}", str(source), str(generated),
        ], timeout=900)
        return _publish("pdf_ocr", generated, dest)


def _office_pdf(inputs, params, out_dir):
    source = inputs[0].resolve()
    dest = safe_out_path(source, out_dir, ".pdf")
    with TemporaryDirectory(dir=dest.parent) as work:
        folder = Path(work).resolve()
        run_cmd([
            "soffice", f"-env:UserInstallation={(folder / 'profile').as_uri()}",
            "--headless", "--convert-to", "pdf", "--outdir", str(folder), str(source),
        ], timeout=300)
        return _publish("doc_office_pdf", folder / f"{source.stem}.pdf", dest)


def _transcribe(inputs, params, out_dir):
    source = inputs[0].resolve()
    extension = f".{params['format']}"
    dest = safe_out_path(source, out_dir, extension, "_transcript")
    with TemporaryDirectory(dir=dest.parent) as work:
        folder = Path(work).resolve()
        run_cmd([
            "whisper", "--model", params["model"], "--task", "transcribe",
            "--output_format", params["format"], "--output_dir", str(folder),
            "--verbose", "False", str(source),
        ], timeout=3600)
        return _publish("sub_transcribe", folder / f"{source.stem}{extension}", dest)


def _remove_background(inputs, params, out_dir):
    source = inputs[0].resolve()
    dest = safe_out_path(source, out_dir, ".png", "_transparent")
    with TemporaryDirectory(dir=dest.parent) as work:
        generated = Path(work).resolve() / "transparent.png"
        run_cmd(["rembg", "i", "-m", "u2netp", str(source), str(generated)], timeout=600)
        return _publish("img_remove_background", generated, dest)


def _ebook_metadata_args(params):
    args = [f"--{field}={params[field].strip()}" for field in ("title", "authors") if params[field].strip()]
    if params["cover"].strip():
        cover = require_valid_file(Path(params["cover"]).resolve())
        args.append(f"--cover={cover}")
    return args


def _ebook_convert(inputs, params, out_dir):
    source = inputs[0].resolve()
    extension = f".{params['format']}"
    dest = safe_out_path(source, out_dir, extension, "_converted")
    with TemporaryDirectory(dir=dest.parent) as work:
        generated = Path(work).resolve() / f"book{extension}"
        run_cmd(["ebook-convert", str(source), str(generated), *_ebook_metadata_args(params)], timeout=600)
        return _publish("ebook_convert", generated, dest)


def _ebook_metadata(inputs, params, out_dir):
    source = inputs[0].resolve()
    args = _ebook_metadata_args(params)
    if not args:
        raise ConversionError("INVALID_INPUT", "Enter a title, authors, or a local cover image path.")
    dest = safe_out_path(source, out_dir, suffix="_metadata")
    with TemporaryDirectory(dir=dest.parent) as work:
        generated = Path(work).resolve() / f"book{source.suffix}"
        copyfile(source, generated)
        run_cmd(["ebook-meta", str(generated), *args])
        return _publish("ebook_metadata", generated, dest)


_BOOK_INPUTS = ("epub", "mobi", "azw3", "fb2")
_BOOK_FORMATS = _BOOK_INPUTS + ("pdf", "txt", "docx", "html")
_BOOK_METADATA = (
    ParamSpec("title", "Title", "str", ""),
    ParamSpec("authors", "Authors", "str", "", help="Separate multiple authors with &."),
    ParamSpec("cover", "Local cover image path", "str", ""),
)

_TOOLS = [
    ToolSpec(
        "img_remove_background", "IMG", "Remove Image Background",
        "Create a transparent PNG with the local rembg model. First use may download the model.",
        "rembg", (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".tif"), (), _remove_background,
    ),
    ToolSpec(
        "pdf_ocr", "PDF", "Make PDF Searchable",
        "Add searchable text to scanned pages. Requires OCRmyPDF and its OCR dependencies.",
        "ocrmypdf", (".pdf",),
        (ParamSpec("language", "Tesseract language code", "str", "eng"),), _ocr_pdf,
    ),
    ToolSpec(
        "doc_office_pdf", "PDF", "Office to PDF",
        "Export Word, PowerPoint, or Excel files with a local LibreOffice installation.",
        "soffice", (".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx", ".odt", ".odp", ".ods"),
        (), _office_pdf,
    ),
    ToolSpec(
        "sub_transcribe", "SUB", "Transcribe Audio or Video",
        "Generate text or timed subtitles with a local Whisper installation.",
        "whisper", (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".mp4", ".mov", ".mkv", ".webm"),
        (
            ParamSpec("format", "Output", "choice", "srt", choices=("srt", "vtt", "txt")),
            ParamSpec("model", "Whisper model", "choice", "base", choices=("tiny", "base", "small", "medium", "turbo")),
        ), _transcribe,
    ),
    ToolSpec(
        "ebook_convert", "BOOK", "Convert E-book",
        "Convert unprotected e-books to EPUB, PDF, DOCX, HTML, or text, and import CBZ or CBR comics using calibre.",
        "ebook-convert", tuple(f".{fmt}" for fmt in _BOOK_INPUTS) + (".cbz", ".cbr"),
        (ParamSpec("format", "Output format", "choice", "epub", choices=_BOOK_FORMATS),) + _BOOK_METADATA,
        _ebook_convert,
    ),
    ToolSpec(
        "ebook_metadata", "BOOK", "Edit E-book Metadata",
        "Write a new title, authors, or cover to a copy of an e-book using calibre.",
        "ebook-meta", tuple(f".{fmt}" for fmt in _BOOK_INPUTS), _BOOK_METADATA, _ebook_metadata,
    ),
]


def register_desktop() -> list[ToolSpec]:
    return register_many(_TOOLS)


register_desktop()
