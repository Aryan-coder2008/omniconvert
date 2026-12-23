"""Archives and Fonts conversion engine (ARC: 7 tools)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import stat
import struct
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from fontTools import subset
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.qu2cuPen import Qu2CuPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, TTLibError

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    ensure_inside,
    safe_out_path,
)
from omniconvert.registry import register_many
from omniconvert.tools_external import run_cmd

_ARCHIVE_ACCEPTS = (".zip", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz", ".rar")
_FONT_ACCEPTS = (".ttf", ".otf", ".woff", ".woff2")
_TAR_MODES = {
    "tar": "w",
    "tar.gz": "w:gz",
    "tar.bz2": "w:bz2",
    "tar.xz": "w:xz",
}
_TAR_SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz", ".tar")


def _strip_archive_ext(path: Path) -> Path:
    name_low = path.name.lower()
    for ext in _TAR_SUFFIXES + (".zip", ".7z", ".rar"):
        if name_low.endswith(ext):
            stem = path.name[: len(path.name) - len(ext)] or "archive"
            return path.with_name(stem)
    return path.with_name(path.stem or "archive")


def _default_out_dir(ref: Path, out_dir: Path | None) -> Path:
    d = Path(out_dir) if out_dir is not None else ref.parent / "omniconvert_out"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_dir_path(base_dir: Path, name: str, overwrite: bool = False) -> Path:
    if not name or any(sep in name for sep in ("/", "\\", "\x00")) or name in (".", ".."):
        raise ConversionError("SAFETY_BLOCK", f"Unsafe directory name: {name!r}")
    base_dir.mkdir(parents=True, exist_ok=True)
    cand = ensure_inside(base_dir, base_dir / name)
    if overwrite or not (cand.exists() or cand.is_symlink()):
        return cand
    for i in range(1, 10_000):  # shortcut: 9999 directory collision suffixes, switch to uuid suffix if exceeded
        cand = ensure_inside(base_dir, base_dir / f"{name}_{i}")
        if not (cand.exists() or cand.is_symlink()):
            return cand
    raise ConversionError("INVALID_INPUT", f"Too many directory collisions in {base_dir}")


def _validate_archive_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in ("/", "\\", ":", "\x00")) or ".." in cleaned:
        raise ConversionError("SAFETY_BLOCK", f"Unsafe archive name: {name!r}")
    return cleaned


def _validate_member_name(name: str, root: Path, *, is_symlink: bool = False) -> Path:
    if is_symlink:
        raise ConversionError("SAFETY_BLOCK", f"Archive contains forbidden symlink entry: {name}")
    if not name or "\x00" in name:
        raise ConversionError("SAFETY_BLOCK", f"Invalid archive entry name: {name!r}")
    if name.startswith(("/", "\\")):
        raise ConversionError("SAFETY_BLOCK", f"Archive entry has leading path separator: {name}")
    if len(name) >= 2 and name[1] == ":" or ":" in name.split("/")[0].split("\\")[0]:
        raise ConversionError("SAFETY_BLOCK", f"Archive entry contains drive or stream prefix: {name}")
    parts = [p for p in re.split(r"[\\/]+", name) if p and p != "."]
    if ".." in parts:
        raise ConversionError("SAFETY_BLOCK", f"Archive path traversal detected: {name}")
    if not parts:
        return ensure_inside(root, root)
    return ensure_inside(root, root.joinpath(*parts))


def _archive_kind(path: Path) -> str:
    low = path.name.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith(_TAR_SUFFIXES):
        return "tar"
    if low.endswith(".7z"):
        return "7z"
    if low.endswith(".rar"):
        return "rar"
    if zipfile.is_zipfile(path):
        return "zip"
    if tarfile.is_tarfile(path):
        return "tar"
    return "7z"


def _is_wrong_password_msg(msg: str) -> bool:
    low = msg.lower()
    return any(
        needle in low
        for needle in (
            "wrong password",
            "cannot open encrypted archive",
            "headers error",
            "data error in encrypted",
            "bad password",
        )
    )


def _run_7z_safe(args: list[str], password: str = "") -> str:
    try:
        proc = run_cmd(["7z", *args])
        return proc.stdout
    except ConversionError as exc:
        if exc.code == "MISSING_ENGINE":
            raise
        sanitized = exc.message.replace(password, "***") if password else exc.message
        if _is_wrong_password_msg(exc.message):
            raise ConversionError("WRONG_PASSWORD", "Incorrect or missing archive password") from exc
        raise ConversionError(exc.code, sanitized) from exc


def _parse_7z_slt(stdout: str) -> list[dict[str, Any]]:
    marker = "----------"
    idx = stdout.find(marker)
    if idx == -1:
        return []
    body = stdout[idx + len(marker) :].strip()
    if not body:
        return []
    entries: list[dict[str, Any]] = []
    for block in re.split(r"\r?\n\r?\n", body):
        kv: dict[str, str] = {}
        for line in block.splitlines():
            if " = " in line:
                k, v = line.split(" = ", 1)
                kv[k.strip()] = v.strip()
        path = kv.get("Path")
        if not path:
            continue
        is_dir = kv.get("Folder") == "+" or "D" in kv.get("Attributes", "").split()
        attrs = kv.get("Attributes", "")
        mode = kv.get("Mode", "")
        is_symlink = bool(kv.get("Symbolic Link")) or mode.startswith("l") or ("L" in attrs and "Folder" in kv)
        entries.append(
            {
                "path": path.replace("\\", "/"),
                "is_dir": is_dir,
                "size": int(kv.get("Size") or 0),
                "compressed_size": int(kv.get("Packed Size") or 0),
                "is_symlink": is_symlink,
                "encrypted": kv.get("Encrypted") == "+",
            }
        )
    return entries


def _inspect_entries(src: Path, password: str = "") -> tuple[str, list[dict[str, Any]]]:
    kind = _archive_kind(src)
    entries: list[dict[str, Any]] = []
    if kind == "zip":
        try:
            with zipfile.ZipFile(src, "r") as zf:
                for info in zf.infolist():
                    mode = info.external_attr >> 16
                    entries.append(
                        {
                            "path": info.filename,
                            "is_dir": info.is_dir(),
                            "size": info.file_size,
                            "compressed_size": info.compress_size,
                            "is_symlink": stat.S_ISLNK(mode),
                            "encrypted": bool(info.flag_bits & 0x1),
                        }
                    )
        except zipfile.BadZipFile as exc:
            raise ConversionError("INVALID_INPUT", f"Corrupt or invalid ZIP archive: {src.name}") from exc
        return kind, entries

    if kind == "tar":
        try:
            with tarfile.open(src, "r:*") as tf:
                for m in tf.getmembers():
                    is_link = m.issym() or m.islnk() or m.isdev()
                    entries.append(
                        {
                            "path": m.name,
                            "is_dir": m.isdir(),
                            "size": m.size,
                            "compressed_size": m.size,
                            "is_symlink": is_link,
                            "encrypted": False,
                        }
                    )
        except (tarfile.TarError, EOFError, OSError) as exc:
            raise ConversionError("INVALID_INPUT", f"Corrupt or invalid TAR archive: {src.name}") from exc
        return kind, entries

    args = ["l", "-slt"]
    if password:
        args.append(f"-p{password}")
    else:
        args.append("-p-")
    args.append(str(src))
    stdout = _run_7z_safe(args, password=password)
    return kind, _parse_7z_slt(stdout)


def _build_tree(paths: list[str]) -> str:
    lines: list[str] = []
    for p in sorted(paths):
        clean = p.rstrip("/")
        if not clean:
            continue
        parts = [seg for seg in re.split(r"[\\/]+", clean) if seg]
        indent = "  " * max(0, len(parts) - 1)
        lines.append(f"{indent}{parts[-1]}")
    return "\n".join(lines)


def _publish_file(src: Path, dest: Path) -> None:
    """Move a finished file into place, including when temp and output are on different drives."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
    except OSError:
        shutil.copy2(src, dest)
        src.unlink(missing_ok=True)


def _unique_arcname(name: str, seen: set[str]) -> str:
    if name not in seen:
        seen.add(name)
        return name
    path = Path(name)
    stem, suffix = path.stem, path.suffix
    parent = path.parent.as_posix()
    for i in range(1, 10_000):
        candidate_name = f"{stem}_{i}{suffix}"
        candidate = candidate_name if parent in ("", ".") else f"{parent}/{candidate_name}"
        if candidate not in seen:
            seen.add(candidate)
            return candidate
    raise ConversionError("INVALID_INPUT", f"Too many duplicate archive names for {name}")


def _create_archive_from_pairs(pairs: list[tuple[Path, str]], out_path: Path, fmt: str, level: int) -> int:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        tmp_arc = tmp_dir / f"staging.{fmt}"
        count = 0

        if fmt == "zip":
            comp = zipfile.ZIP_STORED if level == 0 else zipfile.ZIP_DEFLATED
            kw: dict[str, Any] = {"compression": comp}
            if comp == zipfile.ZIP_DEFLATED:
                kw["compresslevel"] = level
            with zipfile.ZipFile(tmp_arc, "w", **kw) as zf:
                for disk_path, arcname in pairs:
                    if disk_path.is_dir():
                        zf.mkdir(arcname.rstrip("/") + "/")
                    else:
                        zf.write(disk_path, arcname=arcname)
                    count += 1
        elif fmt in _TAR_MODES:
            mode = _TAR_MODES[fmt]
            open_kw: dict[str, Any] = {}
            if mode == "w:gz":
                open_kw["compresslevel"] = level
            elif mode == "w:bz2":
                open_kw["compresslevel"] = max(1, level)
            elif mode == "w:xz":
                open_kw["preset"] = level
            with tarfile.open(tmp_arc, mode, **open_kw) as tf:
                for disk_path, arcname in pairs:
                    tf.add(disk_path, arcname=arcname, recursive=False)
                    count += 1
        elif fmt == "7z":
            stage_root = tmp_dir / "payload"
            stage_root.mkdir()
            for disk_path, arcname in pairs:
                dest = _validate_member_name(arcname, stage_root)
                if disk_path.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(disk_path, dest)
                count += 1
            items = [str(p) for p in stage_root.iterdir()]
            if items:
                _run_7z_safe(["a", "-y", f"-mx={level}", str(tmp_arc), *items])
            else:
                _run_7z_safe(["a", "-y", f"-mx={level}", str(tmp_arc)])
        else:
            raise ConversionError("UNSUPPORTED_FORMAT", f"Unsupported archive format: {fmt}")

        if not tmp_arc.is_file():
            raise ConversionError("INVALID_INPUT", "Archive creation produced no output")
        _publish_file(tmp_arc, out_path)
        return count


def _collect_archive_pairs(inputs: list[Path], exclude_resolved: Path | None = None) -> list[tuple[Path, str]]:
    pairs: list[tuple[Path, str]] = []
    seen_names: set[str] = set()
    for inp in inputs:
        res_inp = inp.resolve()
        if exclude_resolved is not None and res_inp == exclude_resolved:
            continue
        if inp.is_dir():
            root_name = inp.name
            has_children = False
            for child in sorted(inp.rglob("*")):
                if child.is_symlink():
                    ensure_inside(inp, child)
                if exclude_resolved is not None and child.resolve() == exclude_resolved:
                    continue
                rel = child.relative_to(inp).as_posix()
                arcname = f"{root_name}/{rel}"
                if child.is_dir():
                    if not any(child.iterdir()):
                        pairs.append((child, arcname))
                    continue
                has_children = True
                pairs.append((child, _unique_arcname(arcname, seen_names)))
            if not has_children and not pairs:
                pairs.append((inp, root_name))
        else:
            pairs.append((inp, _unique_arcname(inp.name, seen_names)))
    return pairs


def _extract_to_stage(src: Path, stage_dir: Path, password: str = "") -> list[Path]:
    kind, entries = _inspect_entries(src, password=password)
    for entry in entries:
        _validate_member_name(entry["path"], stage_dir, is_symlink=bool(entry["is_symlink"]))

    has_encrypted = any(entry.get("encrypted") for entry in entries)
    if kind == "zip" and not has_encrypted:
        with zipfile.ZipFile(src, "r") as zf:
            for info in zf.infolist():
                dest = _validate_member_name(info.filename, stage_dir, is_symlink=stat.S_ISLNK(info.external_attr >> 16))
                if info.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src_fh, dest.open("wb") as dst_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
    elif kind == "tar":
        with tarfile.open(src, "r:*") as tf:
            for member in tf.getmembers():
                dest = _validate_member_name(
                    member.name,
                    stage_dir,
                    is_symlink=(member.issym() or member.islnk() or member.isdev()),
                )
                if member.isdir():
                    dest.mkdir(parents=True, exist_ok=True)
                elif member.isreg():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    file_obj = tf.extractfile(member)
                    if file_obj is not None:
                        with file_obj, dest.open("wb") as dst_fh:
                            shutil.copyfileobj(file_obj, dst_fh)
    else:
        if has_encrypted and not password:
            raise ConversionError("WRONG_PASSWORD", "Archive is encrypted; password is required")
        args = ["x", "-y"]
        args.append(f"-p{password}" if password else "-p-")
        args.append(f"-o{stage_dir}")
        args.append(str(src))
        _run_7z_safe(args, password=password)

    extracted: list[Path] = []
    for item in sorted(stage_dir.rglob("*")):
        if item.is_symlink():
            raise ConversionError("SAFETY_BLOCK", f"Extracted symlink blocked: {item.name}")
        ensure_inside(stage_dir, item)
        if item.is_file():
            extracted.append(item)
    return extracted


def _move_stage_to_dest(stage_dir: Path, dest_dir: Path, overwrite: bool) -> list[str]:
    outputs: list[str] = []
    stage_files = [p for p in sorted(stage_dir.rglob("*")) if p.is_file()]
    planned: list[tuple[Path, Path]] = []
    for f in stage_files:
        rel = f.relative_to(stage_dir)
        target = ensure_inside(dest_dir, dest_dir / rel)
        if not overwrite and (target.exists() or target.is_symlink()):
            target = safe_out_path(target, target.parent, overwrite=False)
        planned.append((f, target))

    dest_dir.mkdir(parents=True, exist_ok=True)
    for src_f, dst_f in planned:
        dst_f.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_f), str(dst_f))
        outputs.append(str(dst_f))
    return outputs


def _run_arc_create(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    fmt = params["format"]
    level = int(params["level"])
    overwrite = bool(params["overwrite"])
    arc_name = _validate_archive_name(str(params.get("archive_name") or ""))

    base_ref = inputs[0] if not arc_name else inputs[0].with_name(arc_name)
    out_path = safe_out_path(base_ref, out_dir, ext=f".{fmt}", overwrite=overwrite)
    pairs = _collect_archive_pairs(inputs, exclude_resolved=out_path.resolve(strict=False))
    count = _create_archive_from_pairs(pairs, out_path, fmt, level)
    return JobResult(
        True,
        "arc_create",
        [str(out_path)],
        {"format": fmt, "entries": count, "size_bytes": out_path.stat().st_size},
    )


def _run_arc_extract(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    password = str(params.get("password") or "")
    use_subdir = bool(params["subdir"])
    overwrite = bool(params["overwrite"])
    base_out = _default_out_dir(src, out_dir)

    with tempfile.TemporaryDirectory() as tmp:
        stage_dir = Path(tmp) / "stage"
        stage_dir.mkdir()
        _extract_to_stage(src, stage_dir, password=password)
        if use_subdir:
            dest_dir = _safe_dir_path(base_out, _strip_archive_ext(src).name, overwrite=overwrite)
        else:
            dest_dir = base_out
        outputs = _move_stage_to_dest(stage_dir, dest_dir, overwrite=overwrite)
    return JobResult(True, "arc_extract", outputs, {"extract_dir": str(dest_dir), "file_count": len(outputs)})


def _run_arc_repack(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    target = params["target"]
    level = int(params["level"])
    password = str(params.get("password") or "")
    overwrite = bool(params["overwrite"])

    with tempfile.TemporaryDirectory() as tmp:
        stage_dir = Path(tmp) / "stage"
        stage_dir.mkdir()
        _extract_to_stage(src, stage_dir, password=password)
        pairs = [(p, p.relative_to(stage_dir).as_posix()) for p in sorted(stage_dir.rglob("*")) if p.is_file()]
        out_path = safe_out_path(_strip_archive_ext(src), out_dir, ext=f".{target}", overwrite=overwrite)
        count = _create_archive_from_pairs(pairs, out_path, target, level)
    return JobResult(True, "arc_repack", [str(out_path)], {"target": target, "entries": count})


def _run_arc_protect(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    mode = params["mode"]
    fmt = params["format"]
    password = str(params.get("password") or "")
    decrypt_output = params["decrypt_output"]
    overwrite = bool(params["overwrite"])

    if not password:
        raise ConversionError(
            "WRONG_PASSWORD" if mode == "decrypt" else "INVALID_INPUT",
            "Password is required",
        )

    if mode == "encrypt":
        ref = inputs[0]
        out_path = safe_out_path(ref, out_dir, ext=f".{fmt}", suffix="_protected", overwrite=overwrite)
        pairs = _collect_archive_pairs(inputs, exclude_resolved=out_path.resolve(strict=False))
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            stage_root = tmp_dir / "payload"
            stage_root.mkdir()
            for disk_path, arcname in pairs:
                dest = _validate_member_name(arcname, stage_root)
                if disk_path.is_dir():
                    dest.mkdir(parents=True, exist_ok=True)
                else:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(disk_path, dest)
            tmp_arc = tmp_dir / f"protected.{fmt}"
            cmd = ["a", "-y", f"-p{password}"]
            if fmt == "7z":
                cmd.append("-mhe=on")
            else:
                cmd.append("-mem=AES256")
            cmd.append(str(tmp_arc))
            cmd.extend(str(p) for p in stage_root.iterdir())
            _run_7z_safe(cmd, password=password)
            _publish_file(tmp_arc, out_path)
        return JobResult(True, "arc_protect", [str(out_path)], {"mode": "encrypt", "format": fmt})

    # mode == "decrypt"
    if len(inputs) != 1 or inputs[0].is_dir():
        raise ConversionError("INVALID_INPUT", "Decrypt mode requires a single encrypted archive file")
    src = inputs[0]
    base_out = _default_out_dir(src, out_dir)
    with tempfile.TemporaryDirectory() as tmp:
        stage_dir = Path(tmp) / "stage"
        stage_dir.mkdir()
        _extract_to_stage(src, stage_dir, password=password)
        if decrypt_output == "zip":
            out_path = safe_out_path(_strip_archive_ext(src), base_out, ext=".zip", suffix="_unlocked", overwrite=overwrite)
            pairs = [(p, p.relative_to(stage_dir).as_posix()) for p in sorted(stage_dir.rglob("*")) if p.is_file()]
            count = _create_archive_from_pairs(pairs, out_path, "zip", 6)
            return JobResult(True, "arc_protect", [str(out_path)], {"mode": "decrypt", "entries": count})
        dest_dir = _safe_dir_path(base_out, f"{_strip_archive_ext(src).name}_unlocked", overwrite=overwrite)
        outputs = _move_stage_to_dest(stage_dir, dest_dir, overwrite=overwrite)
        return JobResult(True, "arc_protect", outputs, {"mode": "decrypt", "extract_dir": str(dest_dir), "file_count": len(outputs)})


def _run_arc_inspect(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    password = str(params.get("password") or "")
    write_report = bool(params["write_report"])
    overwrite = bool(params["overwrite"])

    kind, entries = _inspect_entries(src, password=password)
    total_files = sum(1 for e in entries if not e["is_dir"])
    total_dirs = sum(1 for e in entries if e["is_dir"])
    total_size = sum(int(e["size"]) for e in entries)
    total_compressed = sum(int(e["compressed_size"]) for e in entries)
    tree = _build_tree([str(e["path"]) for e in entries])
    payload = {
        "format": kind,
        "total_files": total_files,
        "total_dirs": total_dirs,
        "total_size": total_size,
        "total_compressed": total_compressed,
        "tree": tree,
        "entries": entries,
    }
    outputs: list[str] = []
    if write_report:
        out_path = safe_out_path(_strip_archive_ext(src), out_dir, ext=".json", suffix="_inspect", overwrite=overwrite)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        outputs.append(str(out_path))
    return JobResult(True, "arc_inspect", outputs, payload)


def _require_brotli_if_needed(src: Path, target: str) -> None:
    if (target == "woff2" or src.suffix.lower() == ".woff2") and importlib.util.find_spec("brotli") is None:
        raise ConversionError("MISSING_ENGINE", "WOFF2 requires the 'brotli' package, which is not installed")


def _ttf_to_otf(font: TTFont) -> TTFont:
    upm = font["head"].unitsPerEm
    glyph_order = font.getGlyphOrder()
    gset = font.getGlyphSet()
    hmtx = font["hmtx"].metrics
    charstrings = {}
    for gname in glyph_order:
        width = hmtx[gname][0] if gname in hmtx else 500
        t2_pen = T2CharStringPen(width, None)
        q2c = Qu2CuPen(t2_pen, max_err=1.0, all_cubic=True)
        gset[gname].draw(q2c)
        charstrings[gname] = t2_pen.getCharString()
    fb = FontBuilder(upm, isTTF=False)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(font.getBestCmap() or {})
    fam = font["name"].getDebugName(1) or "OmniFont"
    style = font["name"].getDebugName(2) or "Regular"
    ps_name = re.sub(r"[^A-Za-z0-9_-]+", "", f"{fam}-{style}") or "OmniFont-Regular"
    fb.setupCFF(ps_name, {"FullName": f"{fam} {style}", "FamilyName": fam}, charstrings, {})
    fb.setupHorizontalMetrics({g: hmtx[g] for g in glyph_order if g in hmtx})
    fb.setupHorizontalHeader(ascent=font["hhea"].ascent, descent=font["hhea"].descent)
    fb.setupNameTable({"familyName": fam, "styleName": style})
    fb.setupOS2()
    fb.setupPost()
    return fb.font


def _otf_to_ttf(font: TTFont) -> TTFont:
    upm = font["head"].unitsPerEm
    glyph_order = font.getGlyphOrder()
    gset = font.getGlyphSet()
    hmtx = font["hmtx"].metrics
    glyf = {}
    for gname in glyph_order:
        tt_pen = TTGlyphPen(gset)
        c2q = Cu2QuPen(tt_pen, max_err=1.0, reverse_direction=True)
        gset[gname].draw(c2q)
        glyf[gname] = tt_pen.glyph()
    fb = FontBuilder(upm, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(font.getBestCmap() or {})
    fb.setupGlyf(glyf)
    fam = font["name"].getDebugName(1) or "OmniFont"
    style = font["name"].getDebugName(2) or "Regular"
    fb.setupHorizontalMetrics({g: hmtx[g] for g in glyph_order if g in hmtx})
    fb.setupHorizontalHeader(ascent=font["hhea"].ascent, descent=font["hhea"].descent)
    fb.setupNameTable({"familyName": fam, "styleName": style})
    fb.setupOS2()
    fb.setupPost()
    return fb.font


def _font_metadata(font: TTFont) -> dict[str, Any]:
    name_tbl = font["name"]
    return {
        "family": name_tbl.getDebugName(1) or "",
        "style": name_tbl.getDebugName(2) or "",
        "full_name": name_tbl.getDebugName(4) or "",
        "glyph_count": len(font.getGlyphOrder()),
        "cmap_count": len(font.getBestCmap() or {}),
        "units_per_em": font["head"].unitsPerEm if "head" in font else 0,
        "flavor": font.flavor or ("otf" if "CFF " in font or "CFF2" in font else "ttf"),
        "tables": sorted(font.keys()),
    }


def _save_font_atomic(font: TTFont, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=out_path.suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        font.save(str(tmp_path))
        font.close()
        os.replace(tmp_path, out_path)
    except Exception:
        font.close()
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _run_font_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    target = params["target"]
    overwrite = bool(params["overwrite"])
    _require_brotli_if_needed(src, target)

    try:
        with TTFont(str(src)) as font:
            meta = _font_metadata(font)
            if target == "inspect":
                out_path = safe_out_path(src, out_dir, ext=".json", suffix="_fontinfo", overwrite=overwrite)
                out_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                return JobResult(True, "font_convert", [str(out_path)], meta)

            out_font: TTFont | None = None
            try:
                if target == "otf" and "glyf" in font and "CFF " not in font:
                    out_font = _ttf_to_otf(font)
                elif target == "ttf" and ("CFF " in font or "CFF2" in font) and "glyf" not in font:
                    out_font = _otf_to_ttf(font)
                else:
                    out_font = font

                out_font.flavor = target if target in ("woff", "woff2") else None
                out_path = safe_out_path(src, out_dir, ext=f".{target}", overwrite=overwrite)
                _save_font_atomic(out_font, out_path)
                out_font = None
            finally:
                if out_font is not None and out_font is not font:
                    out_font.close()
    except ConversionError:
        raise
    except (TTLibError, OSError, EOFError, struct.error, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt font file '{src.name}': {exc}") from exc

    return JobResult(True, "font_convert", [str(out_path)], {**meta, "target": target})


def _run_font_subset(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    preset = params["preset"]
    custom_text = str(params.get("text") or "")
    flavor = params["flavor"]
    overwrite = bool(params["overwrite"])
    _require_brotli_if_needed(src, flavor)

    if preset == "ascii":
        chars = "".join(chr(c) for c in range(0x20, 0x7F))
    elif preset == "latin1":
        chars = "".join(chr(c) for c in list(range(0x20, 0x7F)) + list(range(0xA0, 0x100)))
    else:
        if not custom_text:
            raise ConversionError("INVALID_INPUT", "Custom subset text cannot be empty")
        chars = custom_text

    try:
        with TTFont(str(src)) as probe:
            orig_glyphs = len(probe.getGlyphOrder())
            orig_is_cff = "CFF " in probe or "CFF2" in probe
            orig_flavor = probe.flavor
    except (TTLibError, OSError, EOFError, struct.error, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt font file '{src.name}': {exc}") from exc

    target_ext = src.suffix.lower().lstrip(".") if flavor == "keep" else flavor
    opts = subset.Options()
    if flavor in ("woff", "woff2"):
        opts.flavor = flavor
    elif flavor == "keep":
        opts.flavor = orig_flavor
    else:
        opts.flavor = None

    sub_font = subset.load_font(str(src), opts)
    try:
        subsetter = subset.Subsetter(opts)
        subsetter.populate(text=chars)
        subsetter.subset(sub_font)

        converted: TTFont | None = None
        final_font = sub_font
        if target_ext == "otf" and not orig_is_cff and "glyf" in sub_font:
            converted = _ttf_to_otf(sub_font)
            converted.flavor = None
            final_font = converted
        elif target_ext == "ttf" and orig_is_cff and "CFF " in sub_font:
            converted = _otf_to_ttf(sub_font)
            converted.flavor = None
            final_font = converted

        out_path = safe_out_path(src, out_dir, ext=f".{target_ext}", suffix="_subset", overwrite=overwrite)
        final_font.flavor = target_ext if target_ext in ("woff", "woff2") else None
        _save_font_atomic(final_font, out_path)
    finally:
        sub_font.close()

    with TTFont(str(out_path)) as out_probe:
        new_glyphs = len(out_probe.getGlyphOrder())
    return JobResult(
        True,
        "font_subset",
        [str(out_path)],
        {"preset": preset, "original_glyphs": orig_glyphs, "subset_glyphs": new_glyphs},
    )


def register_archives_fonts() -> list[ToolSpec]:
    """Register all 7 Archives & Fonts (ARC) tools."""
    specs = [
        ToolSpec(
            id="arc_create",
            category="ARC",
            name="Create Archive",
            description="Create ZIP, 7Z, TAR, TAR.GZ, TAR.BZ2, or TAR.XZ from files or folders",
            engine="zipfile / tarfile / 7z",
            accepts=("*", "dir"),
            params=(
                ParamSpec("format", "Format", "choice", "zip", choices=("zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz")),
                ParamSpec("archive_name", "Archive Name", "str", ""),
                ParamSpec("level", "Compression Level", "int", 6, min_val=0, max_val=9),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_arc_create,
            multi_input=True,
        ),
        ToolSpec(
            id="arc_extract",
            category="ARC",
            name="Extract Archive",
            description="Safely extract ZIP, 7Z, TAR, or RAR with strict zip-slip and symlink validation",
            engine="zipfile / tarfile / 7z",
            accepts=_ARCHIVE_ACCEPTS,
            params=(
                ParamSpec("password", "Password (optional)", "password", ""),
                ParamSpec("subdir", "Extract Into Subfolder", "bool", True),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_arc_extract,
        ),
        ToolSpec(
            id="arc_repack",
            category="ARC",
            name="Repack Archive",
            description="Convert archive format directly between ZIP, 7Z, TAR, TAR.GZ, TAR.BZ2, and TAR.XZ",
            engine="zipfile / tarfile / 7z",
            accepts=_ARCHIVE_ACCEPTS,
            params=(
                ParamSpec("target", "Target Format", "choice", "zip", choices=("zip", "7z", "tar", "tar.gz", "tar.bz2", "tar.xz")),
                ParamSpec("level", "Compression Level", "int", 6, min_val=0, max_val=9),
                ParamSpec("password", "Source Password (optional)", "password", ""),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_arc_repack,
        ),
        ToolSpec(
            id="arc_protect",
            category="ARC",
            name="Protect / Unlock Archive",
            description="Create password-encrypted 7Z or ZIP archives or decrypt password-protected archives",
            engine="7z",
            accepts=("*", "dir"),
            params=(
                ParamSpec("mode", "Mode", "choice", "encrypt", choices=("encrypt", "decrypt")),
                ParamSpec("format", "Encrypted Format", "choice", "7z", choices=("7z", "zip")),
                ParamSpec("password", "Password", "password", ""),
                ParamSpec("decrypt_output", "Decrypt Output", "choice", "extract", choices=("extract", "zip")),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_arc_protect,
            multi_input=True,
        ),
        ToolSpec(
            id="arc_inspect",
            category="ARC",
            name="Inspect Archive",
            description="List archive entries, compressed/uncompressed sizes, and tree without extracting",
            engine="zipfile / tarfile / 7z",
            accepts=_ARCHIVE_ACCEPTS,
            params=(
                ParamSpec("password", "Password (optional)", "password", ""),
                ParamSpec("write_report", "Save JSON Report", "bool", True),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_arc_inspect,
        ),
        ToolSpec(
            id="font_convert",
            category="ARC",
            name="Font Converter",
            description="Convert TTF, OTF, and WOFF fonts (plus WOFF2 when brotli installed) or inspect metadata",
            engine="fontTools",
            accepts=_FONT_ACCEPTS,
            params=(
                ParamSpec("target", "Target Format", "choice", "woff", choices=("ttf", "otf", "woff", "woff2", "inspect")),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_font_convert,
        ),
        ToolSpec(
            id="font_subset",
            category="ARC",
            name="Subset Font",
            description="Subset a font to ASCII, Latin-1, or a custom character set",
            engine="fontTools.subset",
            accepts=_FONT_ACCEPTS,
            params=(
                ParamSpec("preset", "Character Preset", "choice", "ascii", choices=("ascii", "latin1", "custom")),
                ParamSpec("text", "Custom Characters", "str", "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"),
                ParamSpec("flavor", "Output Format", "choice", "keep", choices=("keep", "ttf", "otf", "woff", "woff2")),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_font_subset,
        ),
    ]
    return register_many(specs)


register_archives_fonts()
