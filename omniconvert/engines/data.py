"""Data, config, spreadsheet, SQLite, diff, and schema inference engine."""

from __future__ import annotations

import configparser
import csv
import datetime as dt
import difflib
import html
import io
import json
import math
import os
import re
import sqlite3
import tempfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import lxml.etree as et
import openpyxl
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException
import sqlparse
import tomlkit
import yaml
from bs4 import BeautifulSoup

from omniconvert.models import ConversionError, JobResult, ParamSpec, ToolSpec, require_valid_file, safe_out_path
from omniconvert.registry import register_many

_EXT_ALIAS = {"yml": "yaml", "ndjson": "jsonl", "htm": "html", "sqlite": "db", "sqlite3": "db"}
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_XML_NAME_BAD_RE = re.compile(r"[^A-Za-z0-9_.-]")
_HTML_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


def _read_text(path: Path) -> str:
    require_valid_file(path)
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ConversionError("INVALID_INPUT", f"Unable to read UTF-8 text from '{path.name}': {exc}") from exc


def _write_bytes_atomic(out_path: Path, data: bytes) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=".tmp_omni_", suffix=out_path.suffix)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def _write_text_atomic(out_path: Path, text: str) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=".tmp_omni_", suffix=out_path.suffix)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def _detect_fmt(path: Path, explicit: str = "auto", allowed: tuple[str, ...] = ()) -> str:
    if explicit and explicit != "auto":
        fmt = _EXT_ALIAS.get(explicit.lower().lstrip("."), explicit.lower().lstrip("."))
    else:
        name_lo = path.name.lower()
        if name_lo == ".env" or name_lo.endswith(".env"):
            fmt = "env"
        else:
            raw_ext = path.suffix.lower().lstrip(".")
            fmt = _EXT_ALIAS.get(raw_ext, raw_ext)
    if allowed and fmt not in allowed:
        raise ConversionError("UNSUPPORTED_FORMAT", f"Format '{fmt or path.name}' not in {allowed}")
    return fmt


def _validate_sql_ident(name: str, kind: str = "identifier") -> str:
    cleaned = name.strip()
    if not cleaned or not _SQL_IDENT_RE.fullmatch(cleaned) or cleaned.lower().startswith("sqlite_"):
        raise ConversionError("INVALID_INPUT", f"Invalid SQL {kind}: {name!r}")
    return cleaned


def _sanitize_col_ident(name: str, idx: int, seen: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    if not base or base[0].isdigit():
        base = f"col_{idx}_{base}".rstrip("_")
    if base.lower().startswith("sqlite_"):
        base = f"c_{base}"
    base = base[:64]
    cand = base
    n = 1
    while cand.lower() in seen:
        suffix = f"_{n}"
        cand = f"{base[: 64 - len(suffix)]}{suffix}"
        n += 1
    seen.add(cand.lower())
    return cand


def _normalize_plain(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _normalize_plain(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_plain(v) for v in obj]
    if isinstance(obj, (dt.datetime, dt.date, dt.time)):
        return obj.isoformat()
    if isinstance(obj, (bytes, bytearray)):
        return bytes(obj).hex()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    return obj


def _strip_none_for_toml(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _strip_none_for_toml(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none_for_toml(v) for v in obj if v is not None]
    return obj


def _xml_parser() -> et._BaseParser:
    return et.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)


def _xml_tag(raw: str) -> str:
    tag = _XML_NAME_BAD_RE.sub("_", str(raw).strip()) or "item"
    if tag[0].isdigit() or tag[0] in ".-":
        tag = f"n_{tag}"
    return tag


def _parse_json(text: str) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid JSON: {exc}") from exc


def _parse_yaml(text: str) -> Any:
    if not text.strip():
        raise ConversionError("INVALID_INPUT", "YAML input is empty")
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid YAML: {exc}") from exc
    if data is None and "null" not in text.lower() and "~" not in text:
        raise ConversionError("INVALID_INPUT", "YAML contains no data")
    return _normalize_plain(data)


def _parse_toml(text: str) -> Any:
    if not text.strip():
        raise ConversionError("INVALID_INPUT", "TOML input is empty")
    try:
        return _normalize_plain(tomlkit.loads(text).unwrap())
    except Exception as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid TOML: {exc}") from exc


def _xml_elem_to_obj(elem: et._Element) -> Any:
    attrs = {f"@{k}": v for k, v in elem.attrib.items()}
    children = [c for c in elem if isinstance(c.tag, str)]
    if not children and not attrs:
        return elem.text or ""
    out: dict[str, Any] = dict(attrs)
    grouped: dict[str, list[Any]] = {}
    for child in children:
        grouped.setdefault(child.tag, []).append(_xml_elem_to_obj(child))
    for tag, vals in grouped.items():
        out[tag] = vals[0] if len(vals) == 1 else vals
    if elem.text and elem.text.strip():
        out["#text"] = elem.text.strip()
    return out


def _parse_xml_root(text: str) -> et._Element:
    if "<!ENTITY" in text.upper():
        raise ConversionError("INVALID_INPUT", "XML entity declarations are blocked for safety")
    try:
        root = et.fromstring(text.encode("utf-8"), parser=_xml_parser())
    except et.XMLSyntaxError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid XML: {exc}") from exc
    if any(isinstance(node, et._Entity) for node in root.iter()):
        raise ConversionError("INVALID_INPUT", "Unresolved XML entities are not allowed")
    return root


def _parse_xml(text: str) -> dict[str, Any]:
    root = _parse_xml_root(text)
    return {root.tag: _xml_elem_to_obj(root)}


def _fill_xml(parent: et._Element, val: Any) -> None:
    if isinstance(val, dict):
        for k, v in val.items():
            key = str(k)
            if key == "#text":
                parent.text = "" if v is None else str(v)
            elif key.startswith("@") and len(key) > 1:
                parent.set(_xml_tag(key[1:]), "" if v is None else str(v))
            elif isinstance(v, list):
                tag = _xml_tag(key)
                for item in v:
                    child = et.SubElement(parent, tag)
                    _fill_xml(child, item)
            else:
                child = et.SubElement(parent, _xml_tag(key))
                _fill_xml(child, v)
    elif isinstance(val, list):
        for item in val:
            child = et.SubElement(parent, "item")
            _fill_xml(child, item)
    else:
        parent.text = "" if val is None else str(val)


def _dump_json(data: Any, indent: int = 2, sort_keys: bool = False, **_: Any) -> str:
    ind = None if indent <= 0 else indent
    return json.dumps(_normalize_plain(data), indent=ind, sort_keys=sort_keys, ensure_ascii=False) + "\n"


def _dump_yaml(data: Any, indent: int = 2, sort_keys: bool = False, **_: Any) -> str:
    return yaml.safe_dump(
        _normalize_plain(data),
        indent=max(indent, 2) if indent else 2,
        sort_keys=sort_keys,
        allow_unicode=True,
        default_flow_style=False,
    )


def _dump_toml(data: Any, **_: Any) -> str:
    clean = _strip_none_for_toml(_normalize_plain(data))
    payload = clean if isinstance(clean, dict) else {"items": clean}
    return tomlkit.dumps(payload)


def _dump_xml(data: Any, root_tag: str = "root", indent: int = 2, **_: Any) -> str:
    if isinstance(data, dict) and len(data) == 1:
        k, v = next(iter(data.items()))
        root = et.Element(_xml_tag(k))
        _fill_xml(root, v)
    else:
        root = et.Element(_xml_tag(root_tag or "root"))
        _fill_xml(root, data)
    pretty = indent > 0
    if pretty:
        et.indent(root, space=" " * indent)
    return et.tostring(root, encoding="unicode", pretty_print=pretty, xml_declaration=False) + "\n"


_LOADERS = {"json": _parse_json, "yaml": _parse_yaml, "toml": _parse_toml, "xml": _parse_xml}
_DUMPERS = {"json": _dump_json, "yaml": _dump_yaml, "toml": _dump_toml, "xml": _dump_xml}


def _convert_structured(
    src: Path, out_dir: Path | None, src_fmt: str, dst_fmt: str, params: dict[str, Any]
) -> JobResult:
    data = _LOADERS[src_fmt](_read_text(src))
    rendered = _DUMPERS[dst_fmt](
        data,
        indent=params.get("indent", 2),
        sort_keys=params.get("sort_keys", False),
        root_tag=params.get("root_tag", "root"),
    )
    out_path = safe_out_path(src, out_dir, ext=dst_fmt, overwrite=params.get("overwrite", False))
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"source_format": src_fmt, "target_format": dst_fmt})


def _run_json_yaml(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, allowed=("json", "yaml"))
    target = params["target"]
    dst_fmt = ("yaml" if src_fmt == "json" else "json") if target == "auto" else target
    return _convert_structured(src, out_dir, src_fmt, dst_fmt, params)


def _run_json_toml(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, allowed=("json", "toml"))
    target = params["target"]
    dst_fmt = ("toml" if src_fmt == "json" else "json") if target == "auto" else target
    return _convert_structured(src, out_dir, src_fmt, dst_fmt, params)


def _run_json_xml(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, allowed=("json", "xml"))
    target = params["target"]
    dst_fmt = ("xml" if src_fmt == "json" else "json") if target == "auto" else target
    return _convert_structured(src, out_dir, src_fmt, dst_fmt, params)


def _run_yaml_toml_xml(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, allowed=("yaml", "toml", "xml"))
    return _convert_structured(src, out_dir, src_fmt, params["target"], params)


def _unique_headers(names: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    cols: list[str] = []
    for idx, name in enumerate(names, start=1):
        base = name.strip() or f"col_{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        cols.append(base if count == 1 else f"{base}_{count}")
    return cols


def _cell_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return value


def _rows_from_records(records: list[Any]) -> tuple[list[str], list[dict[str, Any]]]:
    cols: list[str] = []
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []
    for item in records:
        if not isinstance(item, dict):
            raise ConversionError("INVALID_INPUT", "Tabular JSON records must be objects")
        for k in item.keys():
            ks = str(k)
            if ks not in seen:
                seen.add(ks)
                cols.append(ks)
        rows.append({str(k): _cell_value(v) for k, v in item.items()})
    return cols, rows


def _read_tabular(path: Path, delimiter: str = "", sheet_name: str = "") -> tuple[list[str], list[dict[str, Any]], str]:
    fmt = _detect_fmt(path, allowed=("csv", "tsv", "json", "jsonl", "xlsx", "xlsm"))
    if fmt in ("csv", "tsv"):
        text = _read_text(path)
        delim = delimiter or ("\t" if fmt == "tsv" else ",")
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        if not reader.fieldnames:
            raise ConversionError("INVALID_INPUT", f"No CSV/TSV header columns found in '{path.name}'")
        raw_cols = [c for c in reader.fieldnames if c is not None]
        cols = _unique_headers(raw_cols)
        rows = []
        for idx, row in enumerate(csv.reader(io.StringIO(text), delimiter=delim)):
            if idx == 0:
                continue
            rows.append({cols[i]: (row[i] if i < len(row) else "") for i in range(len(cols))})
        return cols, rows, fmt
    if fmt == "json":
        obj = _parse_json(_read_text(path))
        records = [obj] if isinstance(obj, dict) else obj
        if not isinstance(records, list):
            raise ConversionError("INVALID_INPUT", "JSON tabular input must be an array of objects or an object")
        cols, rows = _rows_from_records(records)
        if not cols:
            raise ConversionError("INVALID_INPUT", "JSON array has no columns")
        return cols, rows, fmt
    if fmt == "jsonl":
        records = []
        for idx, line in enumerate(_read_text(path).splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                records.append(json.loads(stripped))
            except json.JSONDecodeError as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid JSONL at line {idx}: {exc}") from exc
        if not records:
            raise ConversionError("INVALID_INPUT", "JSONL input has no records")
        cols, rows = _rows_from_records(records)
        return cols, rows, fmt
    cols, rows = _read_xlsx_sheet(path, sheet_name=sheet_name)
    return cols, rows, "xlsx"


def _write_csv_text(cols: list[str], rows: list[dict[str, Any]], delimiter: str = ",") -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols, delimiter=delimiter, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({c: "" if row.get(c) is None else row.get(c) for c in cols})
    return buf.getvalue()


def _run_tabular_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    cols, rows, src_fmt = _read_tabular(src, delimiter=params.get("delimiter", ""))
    target = params["target"]
    if target == "csv":
        rendered = _write_csv_text(cols, rows, ",")
    elif target == "tsv":
        rendered = _write_csv_text(cols, rows, "\t")
    elif target == "json":
        rendered = _dump_json(rows, indent=params["indent"])
    elif target == "md":
        rendered = _render_md_table(cols, rows)
    elif target == "html":
        rendered = _render_html_table(cols, rows)
    elif target == "sql":
        table_name = (params.get("table_name") or "").strip() or re.sub(r"[^A-Za-z0-9_]", "_", src.stem) or "exported_data"
        if table_name[0].isdigit():
            table_name = f"t_{table_name}"
        rendered = _render_sql_inserts(cols, rows, table_name)
    else:
        rendered = "\n".join(json.dumps(_normalize_plain(r), ensure_ascii=False) for r in rows) + "\n"
    out_path = safe_out_path(src, out_dir, ext=target, overwrite=params["overwrite"])
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"rows": len(rows), "columns": cols, "source_format": src_fmt})


def _sanitize_sheet_title(name: str, used: set[str]) -> str:
    clean = re.sub(r"[\[\]:*?/\\]", "_", name.strip()) or "Sheet"
    clean = clean[:31]
    cand = clean
    idx = 1
    while cand.lower() in used:
        sfx = f"_{idx}"
        cand = f"{clean[: 31 - len(sfx)]}{sfx}"
        idx += 1
    used.add(cand.lower())
    return cand


def _populate_xlsx_ws(
    ws: Any,
    cols: list[str],
    rows: list[dict[str, Any]],
    bold_header: bool = True,
    auto_width: bool = True,
    freeze_header: bool = True,
) -> None:
    ws.append(cols)
    if bold_header:
        header_font = Font(bold=True)
        for col_idx in range(1, len(cols) + 1):
            ws.cell(row=1, column=col_idx).font = header_font
    if freeze_header:
        ws.freeze_panes = "A2"
    widths = [len(str(c)) for c in cols]
    for row in rows:
        vals = [_cell_value(row.get(c)) for c in cols]
        ws.append(vals)
        if auto_width:
            for i, val in enumerate(vals):
                widths[i] = max(widths[i], len("" if val is None else str(val)))
    if auto_width:
        for i, w in enumerate(widths, start=1):
            # shortcut: Excel auto-width capped at 60 chars, widen if wide multi-paragraph cells need full width
            ws.column_dimensions[get_column_letter(i)].width = min(max(w + 4, 10), 60)


def _save_wb_atomic(wb: openpyxl.Workbook, out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_path.parent, prefix=".tmp_omni_", suffix=".xlsx")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        wb.save(tmp_path)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        wb.close()
    return out_path


def _run_to_xlsx(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    cols, rows, _ = _read_tabular(src)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = _sanitize_sheet_title(params["sheet_name"] or "Data", set())
    _populate_xlsx_ws(
        ws,
        cols,
        rows,
        bold_header=params["bold_header"],
        auto_width=params["auto_width"],
        freeze_header=params["freeze_header"],
    )
    out_path = safe_out_path(src, out_dir, ext="xlsx", overwrite=params["overwrite"])
    _save_wb_atomic(wb, out_path)
    return JobResult(True, "", [str(out_path)], {"rows": len(rows), "columns": cols, "sheet": ws.title})


def _open_xlsx(path: Path) -> openpyxl.Workbook:
    require_valid_file(path)
    try:
        return openpyxl.load_workbook(path, data_only=True, read_only=True)
    except (InvalidFileException, zipfile.BadZipFile, OSError, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid XLSX file '{path.name}': {exc}") from exc


def _read_xlsx_sheet(path: Path, sheet_name: str = "") -> tuple[list[str], list[dict[str, Any]]]:
    wb = _open_xlsx(path)
    try:
        if sheet_name:
            if sheet_name not in wb.sheetnames:
                raise ConversionError("INVALID_INPUT", f"Worksheet '{sheet_name}' not found in {wb.sheetnames}")
            ws = wb[sheet_name]
        else:
            ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
    finally:
        wb.close()
    if not all_rows:
        raise ConversionError("INVALID_INPUT", f"Worksheet '{ws.title}' is empty")
    raw_headers = all_rows[0]
    cols = [str(h) if h is not None and str(h).strip() != "" else f"col_{i+1}" for i, h in enumerate(raw_headers)]
    rows: list[dict[str, Any]] = []
    for raw_row in all_rows[1:]:
        row_dict = {cols[i]: (raw_row[i] if i < len(raw_row) else None) for i in range(len(cols))}
        rows.append(row_dict)
    return cols, rows


def _sql_literal(val: Any) -> str:
    if val is None or (isinstance(val, float) and not math.isfinite(val)):
        return "NULL"
    if isinstance(val, bool):
        return "1" if val else "0"
    if isinstance(val, (int, float)):
        return str(val)
    return "'" + str(val).replace("'", "''") + "'"


def _render_html_table(cols: list[str], rows: list[dict[str, Any]]) -> str:
    ths = "".join(f"<th>{html.escape(str(c))}</th>" for c in cols)
    trs = []
    for row in rows:
        tds = "".join(f"<td>{html.escape('' if row.get(c) is None else str(row.get(c)))}</td>" for c in cols)
        trs.append(f"<tr>{tds}</tr>")
    body = "\n".join(trs)
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head><meta charset=\"utf-8\"><title>Table Export</title></head>\n"
        f"<body>\n<table>\n<thead><tr>{ths}</tr></thead>\n<tbody>\n{body}\n</tbody>\n</table>\n</body>\n</html>\n"
    )


def _render_md_table(cols: list[str], rows: list[dict[str, Any]]) -> str:
    esc = lambda v: ("" if v is None else str(v)).replace("|", "\\|").replace("\n", " ")
    lines = [
        "| " + " | ".join(esc(c) for c in cols) + " |",
        "| " + " | ".join("---" for _ in cols) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(esc(row.get(c)) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def _render_sql_inserts(cols: list[str], rows: list[dict[str, Any]], table_name: str) -> str:
    tbl = _validate_sql_ident(table_name, "table name")
    seen: set[str] = set()
    sql_cols = [_sanitize_col_ident(c, i + 1, seen) for i, c in enumerate(cols)]
    col_sql = ", ".join(f'"{c}"' for c in sql_cols)
    stmts = [
        f'INSERT INTO "{tbl}" ({col_sql}) VALUES ({", ".join(_sql_literal(row.get(c)) for c in cols)});'
        for row in rows
    ]
    return "\n".join(stmts) + ("\n" if stmts else "")


def _run_xlsx_export(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    target = params["target"]
    if target == "sql":
        _validate_sql_ident(params["table_name"], "table name")
    cols, rows = _read_xlsx_sheet(src, sheet_name=params["sheet_name"])
    if target == "csv":
        rendered = _write_csv_text(cols, rows)
    elif target == "json":
        rendered = _dump_json(rows, indent=2)
    elif target == "html":
        rendered = _render_html_table(cols, rows)
    elif target == "md":
        rendered = _render_md_table(cols, rows)
    else:
        rendered = _render_sql_inserts(cols, rows, params["table_name"])
    out_path = safe_out_path(src, out_dir, ext=target, overwrite=params["overwrite"])
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"rows": len(rows), "columns": cols, "target_format": target})


def _run_xlsx_sheets(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    mode = params["mode"]
    first_ext = _detect_fmt(inputs[0], allowed=("csv", "tsv", "xlsx", "xlsm"))
    if mode == "auto":
        mode = "split" if first_ext in ("xlsx", "xlsm") else "merge"

    if mode == "merge":
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        used: set[str] = set()
        for p in inputs:
            cols, rows, _ = _read_tabular(p)
            title = _sanitize_sheet_title(p.stem, used)
            ws = wb.create_sheet(title=title)
            _populate_xlsx_ws(
                ws, cols, rows, bold_header=params["bold_header"], auto_width=params["auto_width"], freeze_header=True
            )
        sheets = list(wb.sheetnames)
        out_path = safe_out_path(inputs[0], out_dir, ext="xlsx", suffix="_merged", overwrite=params["overwrite"])
        _save_wb_atomic(wb, out_path)
        return JobResult(True, "", [str(out_path)], {"mode": "merge", "sheets": sheets})

    if len(inputs) != 1:
        raise ConversionError("INVALID_INPUT", "Split mode expects exactly one XLSX file")
    src = inputs[0]
    wb = _open_xlsx(src)
    outputs: list[str] = []
    sheets = list(wb.sheetnames)
    try:
        for sname in sheets:
            ws = wb[sname]
            all_rows = list(ws.iter_rows(values_only=True))
            if not all_rows:
                continue
            cols = [
                str(h) if h is not None and str(h).strip() != "" else f"col_{i+1}" for i, h in enumerate(all_rows[0])
            ]
            rows = [{cols[i]: (r[i] if i < len(r) else None) for i in range(len(cols))} for r in all_rows[1:]]
            safe_slug = re.sub(r"[^A-Za-z0-9_-]", "_", sname).strip("_") or "sheet"
            out_csv = safe_out_path(src, out_dir, ext="csv", suffix=f"_{safe_slug}", overwrite=params["overwrite"])
            _write_text_atomic(out_csv, _write_csv_text(cols, rows))
            outputs.append(str(out_csv))
    finally:
        wb.close()
    if not outputs:
        raise ConversionError("INVALID_INPUT", "Workbook contained no non-empty worksheets to split")
    return JobResult(True, "", outputs, {"mode": "split", "sheets": sheets, "files": len(outputs)})


def _parse_kv_lines(text: str, is_properties: bool = False) -> dict[str, str]:
    result: dict[str, str] = {}
    for idx, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";") or (is_properties and line.startswith("!")):
            continue
        if not is_properties and line.startswith("export "):
            line = line[7:].strip()
        sep_idx = line.find("=")
        if is_properties and (sep_idx == -1 or (0 <= line.find(":") < sep_idx)):
            colon_idx = line.find(":")
            if colon_idx != -1:
                sep_idx = colon_idx
        if sep_idx <= 0:
            raise ConversionError("INVALID_INPUT", f"Malformed key-value line {idx}: {raw!r}")
        key = line[:sep_idx].strip()
        val = line[sep_idx + 1 :].strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        result[key] = val
    return result


def _parse_ini(text: str) -> dict[str, dict[str, str]]:
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # type: ignore[assignment]
    try:
        cp.read_string(text)
    except configparser.Error as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid INI syntax: {exc}") from exc
    out: dict[str, dict[str, str]] = {}
    if cp.defaults():
        out["DEFAULT"] = dict(cp.defaults())
    for sec in cp.sections():
        out[sec] = {k: v for k, v in cp.items(sec) if k not in cp.defaults()}
    if not out:
        raise ConversionError("INVALID_INPUT", "INI file contains no sections or keys")
    return out


def _flatten_kv(data: Any, sep: str) -> dict[str, str]:
    if not isinstance(data, dict):
        raise ConversionError("INVALID_INPUT", "JSON input must be an object for INI/.env/.properties conversion")
    flat: dict[str, str] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            for sk, sv in v.items():
                flat[f"{k}{sep}{sk}"] = "" if sv is None else str(sv)
        else:
            flat[str(k)] = "" if v is None else str(v)
    return flat


def _dump_env_or_props(data: Any, is_properties: bool = False) -> str:
    flat = _flatten_kv(data, "." if is_properties else "_")
    lines: list[str] = []
    for k, v in flat.items():
        if not is_properties and any(ch in v for ch in (" ", "\t", "#", '"', "'")):
            escaped = v.replace('"', '\\"')
            lines.append(f'{k}="{escaped}"')
        else:
            lines.append(f"{k}={v}")
    return "\n".join(lines) + ("\n" if lines else "")


def _dump_ini(data: Any) -> str:
    if not isinstance(data, dict):
        raise ConversionError("INVALID_INPUT", "JSON input must be an object for INI conversion")
    cp = configparser.ConfigParser(interpolation=None)
    cp.optionxform = str  # type: ignore[assignment]
    flat_top: dict[str, str] = {}
    for k, v in data.items():
        if isinstance(v, dict):
            sec = str(k)
            if sec == "DEFAULT":
                for sk, sv in v.items():
                    cp["DEFAULT"][str(sk)] = "" if sv is None else str(sv)
            else:
                cp[sec] = {str(sk): ("" if sv is None else str(sv)) for sk, sv in v.items()}
        else:
            flat_top[str(k)] = "" if v is None else str(v)
    if flat_top:
        cp["main"] = flat_top
    buf = io.StringIO()
    cp.write(buf)
    return buf.getvalue()


def _run_env_ini(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, explicit=params["source_format"], allowed=("ini", "cfg", "conf", "env", "properties", "json"))
    if src_fmt in ("cfg", "conf"):
        src_fmt = "ini"
    text = _read_text(src)
    if src_fmt == "ini":
        parsed: Any = _parse_ini(text)
    elif src_fmt == "env":
        parsed = _parse_kv_lines(text, is_properties=False)
    elif src_fmt == "properties":
        parsed = _parse_kv_lines(text, is_properties=True)
    else:
        parsed = _parse_json(text)

    target = params["target"]
    if target == "auto":
        if src_fmt != "json":
            target = "json"
        elif isinstance(parsed, dict) and any(isinstance(v, dict) for v in parsed.values()):
            target = "ini"
        else:
            target = "env"

    if target == "json":
        rendered = _dump_json(parsed, indent=params["indent"])
    elif target == "ini":
        rendered = _dump_ini(parsed)
    elif target == "env":
        rendered = _dump_env_or_props(parsed, is_properties=False)
    else:
        rendered = _dump_env_or_props(parsed, is_properties=True)

    out_path = safe_out_path(src, out_dir, ext=target, overwrite=params["overwrite"])
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"source_format": src_fmt, "target_format": target})


class _StrictHTMLValidator(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.tag_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag_count += 1
        t = tag.lower()
        optional_close = {
            "li": {"li"},
            "p": {"p"},
            "dt": {"dt", "dd"},
            "dd": {"dt", "dd"},
            "tr": {"tr", "td", "th"},
            "td": {"td", "th"},
            "th": {"td", "th"},
            "option": {"option"},
        }
        while self.stack and self.stack[-1] in optional_close.get(t, ()):
            self.stack.pop()
        if t not in _HTML_VOID_TAGS:
            self.stack.append(t)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag_count += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in _HTML_VOID_TAGS:
            return
        optional = {"li", "p", "dt", "dd", "tr", "td", "th", "option", "thead", "tbody", "tfoot", "optgroup"}
        while self.stack and self.stack[-1] != t and self.stack[-1] in optional:
            self.stack.pop()
        if not self.stack or self.stack[-1] != t:
            raise ConversionError("INVALID_INPUT", f"Mismatched HTML closing tag </{tag}>")
        self.stack.pop()


def _validate_html_and_render(text: str, mode: str, indent: int) -> str:
    if re.search(r"<[^>\n]*$", text.strip()):
        raise ConversionError("INVALID_INPUT", "Unclosed '<' tag in HTML")
    parser = _StrictHTMLValidator()
    parser.feed(text)
    parser.close()
    optional = {"li", "p", "dt", "dd", "tr", "td", "th", "option", "thead", "tbody", "tfoot", "optgroup"}
    while parser.stack and parser.stack[-1] in optional:
        parser.stack.pop()
    if parser.stack:
        raise ConversionError("INVALID_INPUT", f"Unclosed HTML tag <{parser.stack[-1]}>")
    if parser.tag_count == 0:
        raise ConversionError("INVALID_INPUT", "No valid HTML tags found")
    if mode == "pretty":
        soup = BeautifulSoup(text, "html.parser")
        return soup.prettify()
    if mode == "minify":
        parts = re.split(r"(<pre\b[^>]*>.*?</pre>|<textarea\b[^>]*>.*?</textarea>)", text, flags=re.I | re.S)
        rendered = []
        for idx, part in enumerate(parts):
            if idx % 2:
                rendered.append(part)
            else:
                rendered.append(re.sub(r">\s+<", "> <", re.sub(r"[ \t]*\n[ \t]*", " ", part)))
        return "".join(rendered).strip() + "\n"
    return text


def _minify_css_rules(text: str) -> str:
    out: list[str] = []
    depth = 0
    in_str: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch in ('"', "'"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            depth += 1
            while out and out[-1] == " ":
                out.pop()
            out.append("{")
            i += 1
            continue
        if ch == "}":
            depth = max(0, depth - 1)
            while out and out[-1] == " ":
                out.pop()
            if out and out[-1] == ";":
                out.pop()
            out.append("}")
            i += 1
            continue
        if ch == ";" and depth:
            while out and out[-1] == " ":
                out.pop()
            out.append(";")
            i += 1
            continue
        if ch == ":" and depth:
            while out and out[-1] == " ":
                out.pop()
            out.append(":")
            i += 1
            while i < len(text) and text[i] == " ":
                i += 1
            continue
        if ch.isspace():
            if out and out[-1] not in " {;:\t\n" and out[-1] != " ":
                out.append(" ")
            i += 1
            continue
        if ch == " " and out and out[-1] in "{;:":
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _validate_css_and_render(text: str, mode: str, indent: int) -> str:
    i, n, depth = 0, len(text), 0
    in_str: str | None = None
    in_comment = False
    stripped_parts: list[str] = []
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_comment:
            if ch == "*" and nxt == "/":
                in_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            stripped_parts.append(ch)
            if ch == "\\" and i + 1 < n:
                stripped_parts.append(nxt)
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue
        if ch == "/" and nxt == "*":
            in_comment = True
            i += 2
            continue
        if ch in ('"', "'"):
            in_str = ch
            stripped_parts.append(ch)
            i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                raise ConversionError("INVALID_INPUT", "Unmatched '}' in CSS")
        stripped_parts.append(ch)
        i += 1
    if in_comment:
        raise ConversionError("INVALID_INPUT", "Unclosed '/*' comment in CSS")
    if in_str:
        raise ConversionError("INVALID_INPUT", f"Unclosed {in_str} string in CSS")
    if depth != 0:
        raise ConversionError("INVALID_INPUT", "Unclosed '{' block in CSS")
    no_comments = "".join(stripped_parts)
    if not no_comments.strip():
        raise ConversionError("INVALID_INPUT", "CSS input is empty")
    if "{" not in no_comments and not no_comments.lstrip().startswith("@"):
        raise ConversionError("INVALID_INPUT", "Invalid CSS: missing rule block '{...}'")
    if mode == "validate":
        return text
    minified = _minify_css_rules(no_comments)
    if mode == "minify":
        return minified + "\n"
    pad = " " * max(indent, 2)
    pretty_lines: list[str] = []
    lvl = 0
    buf = ""
    for ch in minified:
        if ch == "{":
            pretty_lines.append(f"{pad * lvl}{buf.strip()} {{")
            lvl += 1
            buf = ""
        elif ch == ";":
            if buf.strip():
                pretty_lines.append(f"{pad * lvl}{buf.strip()};")
            buf = ""
        elif ch == "}":
            if buf.strip():
                pretty_lines.append(f"{pad * lvl}{buf.strip()};")
            lvl -= 1
            pretty_lines.append(f"{pad * lvl}}}")
            buf = ""
        else:
            buf += ch
    return "\n".join(pretty_lines) + "\n"


def _collapse_sql_whitespace(text: str) -> str:
    out: list[str] = []
    in_str: str | None = None
    i = 0
    while i < len(text):
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == in_str:
                if i + 1 < len(text) and text[i + 1] == in_str:
                    out.append(text[i + 1])
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
            out.append(ch)
            i += 1
            continue
        if ch.isspace():
            if out and out[-1] != " ":
                out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out).strip()


def _validate_sql_and_render(text: str, mode: str, indent: int) -> str:
    i, n, paren_depth = 0, len(text), 0
    in_str: str | None = None
    in_block_cmt = False
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if in_block_cmt:
            if ch == "*" and nxt == "/":
                in_block_cmt = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if ch == in_str:
                if nxt == in_str:
                    i += 2
                    continue
                in_str = None
            i += 1
            continue
        if ch == "-" and nxt == "-":
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "*":
            in_block_cmt = True
            i += 2
            continue
        if ch in ("'", '"', "`"):
            in_str = ch
        elif ch == "(":
            paren_depth += 1
        elif ch == ")":
            paren_depth -= 1
            if paren_depth < 0:
                raise ConversionError("INVALID_INPUT", "Unmatched ')' in SQL")
        i += 1
    if in_block_cmt:
        raise ConversionError("INVALID_INPUT", "Unclosed '/*' comment in SQL")
    if in_str:
        raise ConversionError("INVALID_INPUT", f"Unclosed {in_str} literal in SQL")
    if paren_depth != 0:
        raise ConversionError("INVALID_INPUT", "Unclosed '(' in SQL")
    parsed = sqlparse.parse(text)
    tokens = [tok for stmt in parsed for tok in stmt.flatten() if not tok.is_whitespace]
    if not tokens:
        raise ConversionError("INVALID_INPUT", "SQL input contains no statements")
    if any(tok.ttype in sqlparse.tokens.Error for tok in tokens):
        raise ConversionError("INVALID_INPUT", "SQL syntax error detected by sqlparse")
    if mode == "pretty":
        return sqlparse.format(text, reindent=True, indent_width=max(indent, 1), keyword_case="upper")
    if mode == "minify":
        no_cmt = sqlparse.format(text, strip_comments=True, reindent=False)
        return _collapse_sql_whitespace(no_cmt) + "\n"
    return text


def _run_format_lint(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    fmt = _detect_fmt(src, explicit=params["format"], allowed=("json", "yaml", "xml", "html", "css", "sql"))
    mode = params["mode"]
    indent = params["indent"]
    text = _read_text(src)

    if fmt == "json":
        obj = _parse_json(text)
        if mode == "minify":
            rendered = json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"
        else:
            rendered = json.dumps(obj, indent=max(indent, 1), ensure_ascii=False) + "\n"
    elif fmt == "yaml":
        obj = _parse_yaml(text)
        if mode == "minify":
            rendered = yaml.safe_dump(obj, default_flow_style=True, width=10_000, allow_unicode=True)
        else:
            rendered = _dump_yaml(obj, indent=indent)
    elif fmt == "xml":
        root = _parse_xml_root(text)
        if mode == "minify":
            for el in root.iter():
                if el.text and not el.text.strip():
                    el.text = None
                if el.tail and not el.tail.strip():
                    el.tail = None
            rendered = et.tostring(root, encoding="unicode", pretty_print=False) + "\n"
        else:
            et.indent(root, space=" " * max(indent, 1))
            rendered = et.tostring(root, encoding="unicode", pretty_print=True) + "\n"
    elif fmt == "html":
        rendered = _validate_html_and_render(text, mode, indent)
    elif fmt == "css":
        rendered = _validate_css_and_render(text, mode, indent)
    else:
        rendered = _validate_sql_and_render(text, mode, indent)

    if mode == "validate":
        return JobResult(True, "", [], {"valid": True, "format": fmt})
    out_path = safe_out_path(src, out_dir, ext=fmt, suffix=f"_{mode}", overwrite=params["overwrite"])
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"valid": True, "format": fmt, "mode": mode})


def _coerce_sort_val(val: Any) -> tuple[int, float | str]:
    if val is None or str(val).strip() == "":
        return (2, "")
    s = str(val).strip()
    try:
        return (0, float(s))
    except ValueError:
        return (1, s.lower())


def _apply_filter(rows: list[dict[str, Any]], cols: list[str], expr: str) -> list[dict[str, Any]]:
    m = re.match(r"^\s*([A-Za-z0-9_.\- ]+?)\s*(!=|>=|<=|=|>|<|~)\s*(.+?)\s*$", expr)
    if not m:
        raise ConversionError("INVALID_INPUT", f"Invalid filter_expr: {expr!r}. Use col=val, col!=val, col>=num, etc.")
    col, op, rhs = m.group(1).strip(), m.group(2), m.group(3).strip()
    if col not in cols:
        raise ConversionError("INVALID_INPUT", f"Unknown filter column {col!r}; available: {cols}")

    def _matches(cell: Any) -> bool:
        s_cell = "" if cell is None else str(cell)
        if op == "=":
            return s_cell == rhs
        if op == "!=":
            return s_cell != rhs
        if op == "~":
            return rhs.lower() in s_cell.lower()
        try:
            a, b = float(s_cell), float(rhs)
        except ValueError:
            a, b = s_cell, rhs  # type: ignore[assignment]
        if op == ">":
            return a > b
        if op == "<":
            return a < b
        if op == ">=":
            return a >= b
        return a <= b

    return [r for r in rows if _matches(r.get(col))]


def _run_table_clean(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    cols, rows, src_fmt = _read_tabular(src)
    rows_before = len(rows)

    if params["trim"]:
        new_cols = [c.strip() for c in cols]
        rows = [{new_cols[i]: (r[cols[i]].strip() if isinstance(r[cols[i]], str) else r[cols[i]]) for i in range(len(cols))} for r in rows]
        cols = new_cols

    if params["drop_empty"]:
        rows = [r for r in rows if any(r.get(c) is not None and str(r.get(c)).strip() != "" for c in cols)]

    if params["dedup"]:
        subset_raw = params["dedup_subset"].strip()
        if subset_raw:
            subset = [c.strip() for c in subset_raw.split(",") if c.strip()]
            missing = [c for c in subset if c not in cols]
            if missing:
                raise ConversionError("INVALID_INPUT", f"Unknown dedup columns: {missing}")
        else:
            subset = cols
        seen_keys: set[tuple[Any, ...]] = set()
        deduped: list[dict[str, Any]] = []
        for r in rows:
            key = tuple(json.dumps(r.get(c), sort_keys=True, default=str) for c in subset)
            if key not in seen_keys:
                seen_keys.add(key)
                deduped.append(r)
        rows = deduped

    if params["filter_expr"].strip():
        rows = _apply_filter(rows, cols, params["filter_expr"])

    sort_raw = params["sort_by"].strip()
    if sort_raw:
        desc = sort_raw.startswith("-")
        sort_col = sort_raw[1:] if desc else sort_raw
        if sort_col not in cols:
            raise ConversionError("INVALID_INPUT", f"Unknown sort_by column {sort_col!r}")
        rows = sorted(rows, key=lambda r: _coerce_sort_val(r.get(sort_col)), reverse=desc)

    select_raw = params["select_cols"].strip()
    if select_raw:
        wanted = [c.strip() for c in select_raw.split(",") if c.strip()]
        missing = [c for c in wanted if c not in cols]
        if missing:
            raise ConversionError("INVALID_INPUT", f"Unknown select_cols: {missing}")
        cols = wanted
        rows = [{c: r.get(c) for c in cols} for r in rows]

    rename_raw = params["rename_cols"].strip()
    if rename_raw:
        mapping: dict[str, str] = {}
        for pair in rename_raw.split(","):
            if ":" not in pair:
                raise ConversionError("INVALID_INPUT", f"Invalid rename pair {pair!r}; expected old:new")
            old_c, new_c = [p.strip() for p in pair.split(":", 1)]
            if old_c not in cols:
                raise ConversionError("INVALID_INPUT", f"Unknown column to rename: {old_c!r}")
            mapping[old_c] = new_c
        cols = [mapping.get(c, c) for c in cols]
        rows = [{mapping.get(k, k): v for k, v in r.items()} for r in rows]

    target = src_fmt if params["target"] == "auto" else params["target"]
    if target not in ("csv", "tsv", "xlsx", "json"):
        target = "csv"
    out_path = safe_out_path(src, out_dir, ext=target, suffix="_clean", overwrite=params["overwrite"])
    if target == "xlsx":
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Cleaned"
        _populate_xlsx_ws(ws, cols, rows)
        _save_wb_atomic(wb, out_path)
    elif target == "json":
        _write_text_atomic(out_path, _dump_json(rows, indent=2))
    else:
        _write_text_atomic(out_path, _write_csv_text(cols, rows, "\t" if target == "tsv" else ","))

    return JobResult(
        True,
        "",
        [str(out_path)],
        {"rows_before": rows_before, "rows_after": len(rows), "removed": rows_before - len(rows), "columns": cols},
    )


def _open_sqlite_ro(path: Path) -> sqlite3.Connection:
    require_valid_file(path)
    with path.open("rb") as fh:
        header = fh.read(16)
    if header != b"SQLite format 3\x00":
        raise ConversionError("INVALID_INPUT", f"File '{path.name}' is not a valid SQLite 3 database")
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
        conn.execute("PRAGMA schema_version").fetchone()
        return conn
    except sqlite3.Error as exc:
        raise ConversionError("INVALID_INPUT", f"Corrupt SQLite database '{path.name}': {exc}") from exc


def _infer_sql_col_type(values: list[Any]) -> str:
    non_empty = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_empty:
        return "TEXT"
    is_int = True
    is_float = True
    for v in non_empty:
        if isinstance(v, bool):
            is_int = is_float = False
            break
        s = str(v).strip()
        if re.fullmatch(r"-?0\d+", s):
            is_int = False
            is_float = False
            continue
        try:
            int(s)
        except ValueError:
            is_int = False
        try:
            float(s)
        except ValueError:
            is_float = False
    if is_int:
        return "INTEGER"
    if is_float:
        return "REAL"
    return "TEXT"


def _coerce_sql_val(val: Any, sql_type: str) -> Any:
    if val is None or (isinstance(val, str) and val.strip() == ""):
        return None
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    if sql_type == "INTEGER":
        return int(val) if not isinstance(val, int) else val
    if sql_type == "REAL":
        return float(val) if not isinstance(val, float) else val
    return str(val)


def _run_sqlite(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_fmt = _detect_fmt(src, allowed=("db", "csv", "tsv", "json"))
    mode = params["mode"]
    raw_table = params["table"].strip()
    if mode == "auto":
        mode = ("inspect" if not raw_table else "export_csv") if src_fmt == "db" else "import"

    if mode == "import":
        if src_fmt == "db":
            raise ConversionError("INVALID_INPUT", "Import mode requires a CSV, TSV, or JSON input file")
        if raw_table:
            tbl = _validate_sql_ident(raw_table, "table name")
        else:
            tbl = _sanitize_col_ident(src.stem, 1, set())
        cols, rows, _ = _read_tabular(src)
        seen_cols: set[str] = set()
        sql_cols = [_sanitize_col_ident(c, i + 1, seen_cols) for i, c in enumerate(cols)]
        col_types = [_infer_sql_col_type([r.get(c) for r in rows]) for c in cols]

        out_db = safe_out_path(src, out_dir, ext="db", overwrite=params["overwrite"])
        out_db.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=out_db.parent, prefix=".tmp_omni_", suffix=".db")
        os.close(fd)
        tmp_db = Path(tmp_name)
        try:
            conn = sqlite3.connect(str(tmp_db))
            try:
                col_defs = ", ".join(f'"{sc}" {tp}' for sc, tp in zip(sql_cols, col_types))
                conn.execute(f'CREATE TABLE "{tbl}" ({col_defs})')
                placeholders = ", ".join("?" for _ in sql_cols)
                quoted_cols = ", ".join(f'"{sc}"' for sc in sql_cols)
                payload = [
                    tuple(_coerce_sql_val(r.get(c), tp) for c, tp in zip(cols, col_types))
                    for r in rows
                ]
                conn.executemany(f'INSERT INTO "{tbl}" ({quoted_cols}) VALUES ({placeholders})', payload)
                conn.commit()
            finally:
                conn.close()
            os.replace(tmp_db, out_db)
        except Exception:
            tmp_db.unlink(missing_ok=True)
            raise
        return JobResult(True, "", [str(out_db)], {"mode": "import", "table": tbl, "rows": len(rows), "columns": sql_cols})

    if src_fmt != "db":
        raise ConversionError("INVALID_INPUT", f"Mode '{mode}' requires a SQLite (.db/.sqlite/.sqlite3) file")

    conn = _open_sqlite_ro(src)
    try:
        table_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_names = [r[0] for r in table_rows]

        if mode == "inspect":
            tables_info: dict[str, Any] = {}
            for tname in table_names:
                q_t = tname.replace('"', '""')
                pragma_rows = conn.execute(f'PRAGMA table_info("{q_t}")').fetchall()
                cnt = conn.execute(f'SELECT COUNT(*) FROM "{q_t}"').fetchone()[0]
                tables_info[tname] = {
                    "row_count": cnt,
                    "columns": [
                        {"cid": pr[0], "name": pr[1], "type": pr[2], "notnull": bool(pr[3]), "pk": bool(pr[5])}
                        for pr in pragma_rows
                    ],
                }
            out_json = safe_out_path(src, out_dir, ext="json", suffix="_schema", overwrite=params["overwrite"])
            _write_text_atomic(out_json, _dump_json({"table_names": table_names, "tables": tables_info}, indent=2))
            return JobResult(True, "", [str(out_json)], {"mode": "inspect", "table_names": table_names, "tables": tables_info})

        if raw_table:
            target_tbl = _validate_sql_ident(raw_table, "table name")
        elif table_names:
            target_tbl = _validate_sql_ident(table_names[0], "table name")
        else:
            raise ConversionError("INVALID_INPUT", "Database has no user tables to export")

        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table', 'view') AND name = ?", (target_tbl,)
        ).fetchone()
        if not exists:
            raise ConversionError("INVALID_INPUT", f"Table '{target_tbl}' not found in {table_names}")

        cur = conn.execute(f'SELECT * FROM "{target_tbl}"')
        cols = [desc[0] for desc in cur.description or ()]
        records = [dict(zip(cols, row)) for row in cur.fetchall()]
    finally:
        conn.close()

    ext = "csv" if mode == "export_csv" else "json"
    out_path = safe_out_path(src, out_dir, ext=ext, suffix=f"_{target_tbl}", overwrite=params["overwrite"])
    rendered = _write_csv_text(cols, records) if ext == "csv" else _dump_json(records, indent=2)
    _write_text_atomic(out_path, rendered)
    return JobResult(True, "", [str(out_path)], {"mode": mode, "table": target_tbl, "rows": len(records), "columns": cols})


def _canonical_lines(path: Path, canonical: bool) -> list[str]:
    text = _read_text(path)
    if canonical:
        fmt = _detect_fmt(path)
        if fmt in _LOADERS:
            data = _LOADERS[fmt](text)
            if fmt in ("json", "yaml"):
                text = _DUMPERS[fmt](data, indent=2, sort_keys=True)
            else:
                text = _DUMPERS[fmt](data, indent=2)
    return text.splitlines(keepends=True)


def _run_diff(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    if len(inputs) != 2:
        raise ConversionError("INVALID_INPUT", "data_diff requires exactly 2 input files")
    left_p, right_p = inputs[0], inputs[1]
    left_lines = _canonical_lines(left_p, params["canonical"])
    right_lines = _canonical_lines(right_p, params["canonical"])
    identical = left_lines == right_lines

    out_fmt = params["output_format"]
    if out_fmt == "html":
        report = difflib.HtmlDiff(wrapcolumn=100).make_file(
            left_lines, right_lines, fromdesc=left_p.name, todesc=right_p.name, context=True, numlines=params["context_lines"]
        )
    else:
        diff_lines = list(
            difflib.unified_diff(
                left_lines, right_lines, fromfile=left_p.name, tofile=right_p.name, n=params["context_lines"]
            )
        )
        report = "".join(diff_lines) if diff_lines else f"Files '{left_p.name}' and '{right_p.name}' are identical.\n"

    out_path = safe_out_path(left_p, out_dir, ext=out_fmt, suffix="_diff", overwrite=params["overwrite"])
    _write_text_atomic(out_path, report)
    return JobResult(True, "", [str(out_path)], {"identical": identical, "output_format": out_fmt})


def _infer_csv_cell(raw: Any) -> Any:
    if raw is None or not isinstance(raw, str):
        return raw
    s = raw.strip()
    if s == "":
        return None
    lo = s.lower()
    if lo == "true":
        return True
    if lo == "false":
        return False
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    if re.fullmatch(r"-?\d+\.\d+", s):
        return float(s)
    return s


def _merge_type_names(types: list[str]) -> str | list[str]:
    unique = sorted(set(types))
    if "number" in unique and "integer" in unique:
        unique.remove("integer")
    return unique[0] if len(unique) == 1 else unique


def _infer_string_format(values: list[str]) -> str | None:
    non_empty = [v for v in values if v]
    if not non_empty:
        return None
    if all(_EMAIL_RE.fullmatch(v) for v in non_empty):
        return "email"
    if all(_UUID_RE.fullmatch(v) for v in non_empty):
        return "uuid"
    if all(_DATE_RE.fullmatch(v) for v in non_empty):
        return "date"
    if all(_DATETIME_RE.match(v) for v in non_empty):
        return "date-time"
    if all(v.startswith(("http://", "https://")) for v in non_empty):
        return "uri"
    return None


def _infer_schema_from_samples(samples: list[Any], req_threshold: float) -> dict[str, Any]:
    if not samples:
        return {}
    non_null = [s for s in samples if s is not None]
    has_null = len(non_null) < len(samples)
    if not non_null:
        return {"type": "null"}

    if all(isinstance(s, dict) for s in non_null):
        key_samples: dict[str, list[Any]] = {}
        key_counts: dict[str, int] = {}
        for rec in non_null:
            for k, v in rec.items():
                ks = str(k)
                key_counts[ks] = key_counts.get(ks, 0) + 1
                key_samples.setdefault(ks, []).append(v)
        props = {k: _infer_schema_from_samples(vals, req_threshold) for k, vals in key_samples.items()}
        required = [k for k, cnt in key_counts.items() if (cnt / len(non_null)) >= req_threshold]
        schema: dict[str, Any] = {"type": ["object", "null"] if has_null else "object", "properties": props}
        if required:
            schema["required"] = required
        return schema

    if all(isinstance(s, list) for s in non_null):
        flat_items = [item for arr in non_null for item in arr]
        schema = {"type": ["array", "null"] if has_null else "array"}
        if flat_items:
            schema["items"] = _infer_schema_from_samples(flat_items, req_threshold)
        return schema

    type_names: list[str] = []
    str_vals: list[str] = []
    for s in non_null:
        if isinstance(s, bool):
            type_names.append("boolean")
        elif isinstance(s, int):
            type_names.append("integer")
        elif isinstance(s, float):
            type_names.append("number")
        elif isinstance(s, str):
            type_names.append("string")
            str_vals.append(s)
        elif isinstance(s, dict):
            type_names.append("object")
        elif isinstance(s, list):
            type_names.append("array")
    if has_null:
        type_names.append("null")
    schema = {"type": _merge_type_names(type_names)}
    if set(type_names) - {"null"} == {"string"}:
        fmt = _infer_string_format(str_vals)
        if fmt:
            schema["format"] = fmt
    return schema


def _collect_dict_rows(schema: dict[str, Any], prefix: str = "", req_set: set[str] | None = None) -> list[tuple[str, str, str, str]]:
    rows: list[tuple[str, str, str, str]] = []
    t = schema.get("type", "any")
    t_str = "/".join(t) if isinstance(t, list) else str(t)
    if "properties" in schema:
        req = set(schema.get("required", ()))
        for k, sub in schema["properties"].items():
            path = f"{prefix}.{k}" if prefix else k
            sub_t = sub.get("type", "any")
            sub_t_str = "/".join(sub_t) if isinstance(sub_t, list) else str(sub_t)
            fmt = sub.get("format", "-")
            rows.append((path, sub_t_str, "yes" if k in req else "no", str(fmt)))
            if "properties" in sub or "items" in sub:
                rows.extend(_collect_dict_rows(sub, path, req))
    elif "items" in schema:
        item_path = f"{prefix}[]" if prefix else "[]"
        rows.extend(_collect_dict_rows(schema["items"], item_path, req_set))
    elif prefix:
        rows.append((prefix, t_str, "-", str(schema.get("format", "-"))))
    return rows


def _run_table_pdf(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, LETTER, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

    src = inputs[0]
    cols, rows, _ = _read_tabular(src)
    page = landscape(A4 if params["page_size"] == "a4" else LETTER)
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=page, title=src.stem)
    from omniconvert.engines.documents import _pdf_font_names
    from reportlab.lib.styles import ParagraphStyle

    body_font, bold_font, _mono = _pdf_font_names()
    styles = getSampleStyleSheet()
    header_style = ParagraphStyle("OmniTableHead", parent=styles["Heading5"], fontName=bold_font)
    cell_style = ParagraphStyle("OmniTableCell", parent=styles["BodyText"], fontName=body_font)
    from omniconvert.engines.documents import _pdf_text

    header = [Paragraph(_pdf_text(str(c)), header_style) for c in cols]
    body = [[Paragraph(_pdf_text("" if row.get(c) is None else str(row.get(c))), cell_style) for c in cols] for row in rows]
    table = Table([header, *body], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E2E8F0")),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#94A3B8")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    doc.build([table])
    out_path = safe_out_path(src, out_dir, ext="pdf", suffix="_table", overwrite=params["overwrite"])
    _write_bytes_atomic(out_path, buf.getvalue())
    return JobResult(True, "data_table_pdf", [str(out_path)], {"rows": len(rows), "columns": cols})


def _run_schema_infer(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    fmt = _detect_fmt(src, allowed=("json", "jsonl", "csv", "tsv"))
    if fmt == "json":
        obj = _parse_json(_read_text(src))
        schema = _infer_schema_from_samples([obj], params["required_threshold"])
    elif fmt == "jsonl":
        _, rows, _ = _read_tabular(src)
        schema = _infer_schema_from_samples([rows], params["required_threshold"])
    else:
        cols, rows, _ = _read_tabular(src)
        typed_rows = [{c: _infer_csv_cell(r.get(c)) for c in cols} for r in rows]
        schema = _infer_schema_from_samples([typed_rows], params["required_threshold"])

    full_schema: dict[str, Any] = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": params["title"].strip() or src.stem,
        **schema,
    }
    dict_rows = _collect_dict_rows(full_schema)
    md_lines = [
        f"# Data Dictionary: {full_schema['title']}",
        "",
        "| Field Path | Type | Required | Format |",
        "| --- | --- | --- | --- |",
        *[f"| {p} | {t} | {req} | {fmt_s} |" for p, t, req, fmt_s in dict_rows],
        "",
    ]

    outputs: list[str] = []
    out_fmt = params["output_format"]
    if out_fmt in ("both", "schema"):
        p_json = safe_out_path(src, out_dir, ext="json", suffix="_schema", overwrite=params["overwrite"])
        _write_text_atomic(p_json, _dump_json(full_schema, indent=2))
        outputs.append(str(p_json))
    if out_fmt in ("both", "markdown"):
        p_md = safe_out_path(src, out_dir, ext="md", suffix="_dictionary", overwrite=params["overwrite"])
        _write_text_atomic(p_md, "\n".join(md_lines))
        outputs.append(str(p_md))

    return JobResult(True, "", outputs, {"schema": full_schema, "fields": len(dict_rows)})


def register_data() -> list[ToolSpec]:
    """Register all 14 DATA tools in the central registry and return their specs."""
    specs = [
        ToolSpec(
            id="data_json_yaml",
            category="DATA",
            name="JSON <-> YAML",
            description="Convert bidirectionally between JSON and YAML.",
            engine="PyYAML",
            accepts=(".json", ".yaml", ".yml"),
            params=(
                ParamSpec("target", "Target Format", "choice", "auto", choices=("auto", "yaml", "json")),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("sort_keys", "Sort Keys", "bool", False),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_json_yaml,
        ),
        ToolSpec(
            id="data_json_toml",
            category="DATA",
            name="JSON <-> TOML",
            description="Convert bidirectionally between JSON and TOML.",
            engine="tomlkit",
            accepts=(".json", ".toml"),
            params=(
                ParamSpec("target", "Target Format", "choice", "auto", choices=("auto", "toml", "json")),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_json_toml,
        ),
        ToolSpec(
            id="data_json_xml",
            category="DATA",
            name="JSON <-> XML",
            description="Convert bidirectionally between JSON and XML safely.",
            engine="lxml",
            accepts=(".json", ".xml"),
            params=(
                ParamSpec("target", "Target Format", "choice", "auto", choices=("auto", "xml", "json")),
                ParamSpec("root_tag", "XML Root Tag", "str", "root"),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_json_xml,
        ),
        ToolSpec(
            id="data_yaml_toml_xml",
            category="DATA",
            name="YAML <-> TOML / XML",
            description="Cross-convert between YAML, TOML, and XML.",
            engine="PyYAML/tomlkit/lxml",
            accepts=(".yaml", ".yml", ".toml", ".xml"),
            params=(
                ParamSpec("target", "Target Format", "choice", "toml", choices=("toml", "xml", "yaml")),
                ParamSpec("root_tag", "XML Root Tag", "str", "root"),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_yaml_toml_xml,
        ),
        ToolSpec(
            id="data_tabular_convert",
            category="DATA",
            name="CSV / TSV / JSON / JSONL",
            description="Convert between CSV, TSV, JSON, JSONL, Markdown, HTML, and SQL INSERT statements.",
            engine="stdlib-csv/json",
            accepts=(".csv", ".tsv", ".json", ".jsonl", ".ndjson"),
            params=(
                ParamSpec("target", "Target Format", "choice", "json", choices=("csv", "tsv", "json", "jsonl", "md", "html", "sql")),
                ParamSpec("delimiter", "Custom Delimiter", "str", ""),
                ParamSpec("table_name", "SQL Table Name", "str", ""),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_tabular_convert,
        ),
        ToolSpec(
            id="data_to_xlsx",
            category="DATA",
            name="CSV / JSON to XLSX",
            description="Convert CSV, TSV, or JSON array to styled Excel workbook.",
            engine="openpyxl",
            accepts=(".csv", ".tsv", ".json", ".jsonl", ".ndjson"),
            params=(
                ParamSpec("sheet_name", "Sheet Name", "str", "Data"),
                ParamSpec("auto_width", "Auto Column Width", "bool", True),
                ParamSpec("bold_header", "Bold Header Row", "bool", True),
                ParamSpec("freeze_header", "Freeze Header Row", "bool", True),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_to_xlsx,
        ),
        ToolSpec(
            id="data_xlsx_export",
            category="DATA",
            name="XLSX Export",
            description="Export XLSX sheet to CSV, JSON, HTML table, Markdown table, or SQL INSERT script.",
            engine="openpyxl",
            accepts=(".xlsx", ".xlsm"),
            params=(
                ParamSpec("target", "Export Format", "choice", "csv", choices=("csv", "json", "html", "md", "sql")),
                ParamSpec("sheet_name", "Worksheet Name", "str", ""),
                ParamSpec("table_name", "SQL Table Name", "str", "exported_data"),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_xlsx_export,
        ),
        ToolSpec(
            id="data_xlsx_sheets",
            category="DATA",
            name="XLSX Merge / Split",
            description="Merge multiple CSVs into multi-sheet XLSX or split XLSX sheets into CSVs.",
            engine="openpyxl",
            accepts=(".csv", ".tsv", ".xlsx", ".xlsm"),
            multi_input=True,
            params=(
                ParamSpec("mode", "Operation Mode", "choice", "auto", choices=("auto", "merge", "split")),
                ParamSpec("auto_width", "Auto Column Width", "bool", True),
                ParamSpec("bold_header", "Bold Header Row", "bool", True),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_xlsx_sheets,
        ),
        ToolSpec(
            id="data_env_ini",
            category="DATA",
            name="INI / .env <-> JSON",
            description="Convert bidirectionally between INI, .env, .properties, and JSON.",
            engine="configparser",
            accepts=(".ini", ".env", ".properties", ".cfg", ".conf", ".json"),
            params=(
                ParamSpec("target", "Target Format", "choice", "auto", choices=("auto", "json", "ini", "env", "properties")),
                ParamSpec("source_format", "Source Format", "choice", "auto", choices=("auto", "ini", "env", "properties", "json")),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_env_ini,
        ),
        ToolSpec(
            id="data_format_lint",
            category="DATA",
            name="Pretty / Minify / Validate",
            description="Pretty-print, minify, and syntax-validate JSON, YAML, XML, HTML, CSS, or SQL.",
            engine="sqlparse/lxml/PyYAML",
            accepts=(".json", ".yaml", ".yml", ".xml", ".html", ".htm", ".css", ".sql"),
            params=(
                ParamSpec("format", "Syntax Format", "choice", "auto", choices=("auto", "json", "yaml", "xml", "html", "css", "sql")),
                ParamSpec("mode", "Action", "choice", "pretty", choices=("pretty", "minify", "validate")),
                ParamSpec("indent", "Indent Spaces", "int", 2, min_val=0, max_val=8),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_format_lint,
        ),
        ToolSpec(
            id="data_table_clean",
            category="DATA",
            name="Tabular Clean & Dedup",
            description="Deduplicate, trim, drop empty rows, filter, sort, or select/rename columns.",
            engine="openpyxl/csv",
            accepts=(".csv", ".tsv", ".xlsx", ".xlsm", ".json"),
            params=(
                ParamSpec("trim", "Trim Whitespace", "bool", True),
                ParamSpec("drop_empty", "Drop Empty Rows", "bool", True),
                ParamSpec("dedup", "Deduplicate Rows", "bool", True),
                ParamSpec("dedup_subset", "Dedup Columns", "str", ""),
                ParamSpec("filter_expr", "Filter Expression", "str", ""),
                ParamSpec("sort_by", "Sort Column", "str", ""),
                ParamSpec("select_cols", "Select Columns", "str", ""),
                ParamSpec("rename_cols", "Rename Columns", "str", ""),
                ParamSpec("target", "Output Format", "choice", "auto", choices=("auto", "csv", "tsv", "xlsx", "json")),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_table_clean,
        ),
        ToolSpec(
            id="data_sqlite",
            category="DATA",
            name="SQLite <-> CSV / JSON",
            description="Inspect SQLite schema/tables, export to CSV/JSON, or import CSV/JSON into SQLite.",
            engine="sqlite3",
            accepts=(".db", ".sqlite", ".sqlite3", ".csv", ".tsv", ".json"),
            params=(
                ParamSpec("mode", "Operation Mode", "choice", "auto", choices=("auto", "inspect", "export_csv", "export_json", "import")),
                ParamSpec("table", "Table Name", "str", ""),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_sqlite,
        ),
        ToolSpec(
            id="data_diff",
            category="DATA",
            name="Structured Diff",
            description="Compare two JSON, YAML, CSV, or TXT files and output TXT or HTML diff report.",
            engine="difflib/PyYAML",
            accepts=(".json", ".yaml", ".yml", ".csv", ".tsv", ".txt", ".xml", ".toml", ".ini", ".env"),
            multi_input=True,
            params=(
                ParamSpec("output_format", "Report Format", "choice", "txt", choices=("txt", "html")),
                ParamSpec("context_lines", "Context Lines", "int", 3, min_val=0, max_val=20),
                ParamSpec("canonical", "Canonicalize Structured", "bool", True),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_diff,
        ),
        ToolSpec(
            id="data_schema_infer",
            category="DATA",
            name="Infer JSON Schema",
            description="Infer JSON Schema (draft-07) and Markdown data dictionary from JSON or CSV.",
            engine="stdlib-json",
            accepts=(".json", ".jsonl", ".ndjson", ".csv", ".tsv"),
            params=(
                ParamSpec("output_format", "Output Format", "choice", "both", choices=("both", "schema", "markdown")),
                ParamSpec("title", "Schema Title", "str", ""),
                ParamSpec("required_threshold", "Required Threshold", "float", 1.0, min_val=0.0, max_val=1.0),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_schema_infer,
        ),
        ToolSpec(
            id="data_table_pdf",
            category="DATA",
            name="Table to PDF",
            description="Convert CSV, TSV, JSON, JSONL, or XLSX tables into a PDF.",
            engine="reportlab",
            accepts=(".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xlsx", ".xlsm"),
            params=(
                ParamSpec("page_size", "Page Size", "choice", "a4", choices=("a4", "letter")),
                ParamSpec("overwrite", "Overwrite Input", "bool", False),
            ),
            runner=_run_table_pdf,
        ),
    ]
    return register_many(specs)


register_data()
