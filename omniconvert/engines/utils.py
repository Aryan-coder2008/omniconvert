"""Security, privacy, and batch utility engine (SEC: 10 tools)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import shutil
import struct
import tempfile
import urllib.parse
import uuid
import zlib
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from PIL import Image
from pypdf import PdfReader, PdfWriter

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    ensure_inside,
    safe_out_path,
)
from omniconvert.registry import get_tool, register_many, run_tool
from omniconvert.tools_external import run_cmd

_AES_MAGIC = b"OMNIAES1"
_UNDO_FILENAME = ".omniconvert-undo.json"
_DUP_DIRNAME = "_omniconvert_duplicates"
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tiff", ".tif", ".bmp"}
_VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm"}
_AUDIO_EXTS = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}
_PRIVACY_ACCEPTS = tuple(sorted(_IMAGE_EXTS | {".pdf"} | _VIDEO_EXTS | _AUDIO_EXTS))


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), suffix=dest.suffix or ".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(data)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _atomic_write_text(dest: Path, text: str, encoding: str = "utf-8") -> None:
    _atomic_write_bytes(dest, text.encode(encoding))


def _run_util_encode(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    codec = params["codec"]
    mode = params["mode"]
    raw_text = str(params.get("text") or "")
    overwrite = bool(params["overwrite"])

    has_file = bool(inputs)
    if has_file:
        src = inputs[0]
        raw_bytes = src.read_bytes()
    elif raw_text != "":
        raw_bytes = raw_text.encode("utf-8")
    else:
        raise ConversionError("INVALID_INPUT", "Provide an input file or non-empty text")

    try:
        if mode == "encode":
            if codec == "base64":
                out_bytes = base64.b64encode(raw_bytes)
            elif codec == "base32":
                out_bytes = base64.b32encode(raw_bytes)
            elif codec == "hex":
                out_bytes = raw_bytes.hex().encode("ascii")
            else:
                out_bytes = urllib.parse.quote_from_bytes(raw_bytes).encode("ascii")
        else:
            text_in = raw_bytes.decode("utf-8", errors="strict")
            if codec == "base64":
                out_bytes = base64.b64decode("".join(text_in.split()), validate=True)
            elif codec == "base32":
                out_bytes = base64.b32decode("".join(text_in.split()), casefold=False)
            elif codec == "hex":
                out_bytes = bytes.fromhex(text_in.strip())
            else:
                out_bytes = urllib.parse.unquote_to_bytes(text_in)
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Failed to {mode} using {codec}: {exc}") from exc

    out_str = out_bytes.decode("utf-8", errors="replace")
    outputs: list[str] = []
    if has_file:
        out_ext = ".txt" if mode == "encode" else ".bin"
        out_path = safe_out_path(inputs[0], out_dir, ext=out_ext, suffix=f"_{codec}_{mode}", overwrite=overwrite)
        _atomic_write_bytes(out_path, out_bytes)
        outputs.append(str(out_path))
    return JobResult(True, "util_encode", outputs, {"codec": codec, "mode": mode, "result": out_str, "bytes": len(out_bytes)})


def _hash_stream(path: Path | None, data_bytes: bytes | None, algos: tuple[str, ...]) -> dict[str, str]:
    hashers = {a: hashlib.new(a) for a in algos if a != "crc32"}
    crc = 0
    if path is not None:
        with path.open("rb") as fh:
            while chunk := fh.read(65536):
                for h in hashers.values():
                    h.update(chunk)
                if "crc32" in algos:
                    crc = zlib.crc32(chunk, crc)
    else:
        buf = data_bytes or b""
        for h in hashers.values():
            h.update(buf)
        if "crc32" in algos:
            crc = zlib.crc32(buf)
    out = {a: hashers[a].hexdigest() for a in algos if a != "crc32"}
    if "crc32" in algos:
        out["crc32"] = f"{crc & 0xFFFFFFFF:08x}"
    return out


def _run_util_hash(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    algo = params["algorithm"]
    expected = str(params.get("expected") or "").strip().lower()
    text = str(params.get("text") or "")
    write_file = bool(params["write_file"])
    overwrite = bool(params["overwrite"])

    if not inputs and text == "":
        raise ConversionError("INVALID_INPUT", "Provide an input file or non-empty text")

    algos = ("md5", "sha1", "sha256", "sha512", "crc32") if algo == "all" else (algo,)
    if inputs:
        per_file = {str(p): _hash_stream(p, None, algos) for p in inputs}
        primary = per_file[str(inputs[0])]
    else:
        primary = _hash_stream(None, text.encode("utf-8"), algos)
        per_file = {"<text>": primary}

    digest = primary.get(algo) if algo != "all" else primary["sha256"]
    verified: bool | None = None
    if expected:
        verified = expected in set(primary.values()) if algo == "all" else (digest == expected)

    outputs: list[str] = []
    if write_file and inputs:
        report_lines = [f"{fpath}: {json.dumps(digs)}" for fpath, digs in per_file.items()]
        out_path = safe_out_path(inputs[0], out_dir, ext=".txt", suffix="_checksums", overwrite=overwrite)
        _atomic_write_text(out_path, "\n".join(report_lines) + "\n")
        outputs.append(str(out_path))

    return JobResult(
        True,
        "util_hash",
        outputs,
        {"algorithm": algo, "digest": digest, "digests": primary, "files": per_file, "verified": verified},
    )


def _derive_aes_key(password: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=iterations)
    return kdf.derive(password.encode("utf-8"))


def _run_util_aes(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    mode = params["mode"]
    password = str(params.get("password") or "")
    iterations = int(params["iterations"])
    overwrite = bool(params["overwrite"])

    if not password:
        raise ConversionError("WRONG_PASSWORD" if mode == "decrypt" else "INVALID_INPUT", "Password cannot be empty")

    if mode == "encrypt":
        salt = os.urandom(16)
        nonce = os.urandom(12)
        orig_ext = src.suffix.replace("/", "").replace("\\", "").encode("utf-8")[:32]
        header = _AES_MAGIC + struct.pack(">IB", iterations, len(orig_ext)) + salt + nonce + orig_ext
        key = _derive_aes_key(password, salt, iterations)
        ct = AESGCM(key).encrypt(nonce, src.read_bytes(), header)
        out_path = safe_out_path(src, out_dir, ext=".omnienc", overwrite=overwrite)
        _atomic_write_bytes(out_path, header + ct)
        return JobResult(True, "util_aes", [str(out_path)], {"mode": "encrypt", "iterations": iterations})

    raw = src.read_bytes()
    min_hdr = len(_AES_MAGIC) + 5 + 16 + 12
    if len(raw) < min_hdr + 16 or not raw.startswith(_AES_MAGIC):
        raise ConversionError("INVALID_INPUT", f"Not a valid OmniConvert AES-256-GCM file: {src.name}")
    pos = len(_AES_MAGIC)
    file_iters, ext_len = struct.unpack(">IB", raw[pos : pos + 5])
    pos += 5
    hdr_end = pos + 16 + 12 + ext_len
    if file_iters < 1000 or file_iters > 10_000_000 or len(raw) < hdr_end + 16:
        raise ConversionError("INVALID_INPUT", f"Corrupt AES header in {src.name}")
    salt = raw[pos : pos + 16]
    nonce = raw[pos + 16 : pos + 28]
    orig_ext = raw[pos + 28 : hdr_end].decode("utf-8", errors="ignore")
    if "/" in orig_ext or "\\" in orig_ext or ".." in orig_ext:
        orig_ext = ".bin"
    header = raw[:hdr_end]
    ciphertext = raw[hdr_end:]

    key = _derive_aes_key(password, salt, file_iters)
    try:
        plaintext = AESGCM(key).decrypt(nonce, ciphertext, header)
    except InvalidTag as exc:
        raise ConversionError("WRONG_PASSWORD", "Incorrect password or corrupted encrypted file") from exc

    out_ext = orig_ext if orig_ext.startswith(".") else ".bin"
    out_path = safe_out_path(src, out_dir, ext=out_ext, suffix="_decrypted", overwrite=overwrite)
    _atomic_write_bytes(out_path, plaintext)
    return JobResult(True, "util_aes", [str(out_path)], {"mode": "decrypt", "bytes": len(plaintext)})


def _decode_text_auto(raw: bytes, source_enc: str) -> tuple[str, str]:
    if source_enc != "auto":
        try:
            return raw.decode(source_enc), source_enc
        except UnicodeDecodeError as exc:
            raise ConversionError("INVALID_INPUT", f"Cannot decode input as {source_enc}: {exc}") from exc
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ConversionError("INVALID_INPUT", "Unable to decode text file with supported encodings")


def _run_util_text_encoding(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    src_enc = params["source_encoding"]
    dst_enc = params["target_encoding"]
    eol = params["line_ending"]
    overwrite = bool(params["overwrite"])

    text, detected = _decode_text_auto(src.read_bytes(), src_enc)
    if eol != "keep":
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if eol == "crlf":
            text = text.replace("\n", "\r\n")
    try:
        encoded = text.encode(dst_enc)
    except UnicodeEncodeError as exc:
        raise ConversionError("INVALID_INPUT", f"Text cannot be encoded as {dst_enc}: {exc}") from exc

    out_path = safe_out_path(src, out_dir, overwrite=overwrite)
    _atomic_write_bytes(out_path, encoded)
    return JobResult(
        True,
        "util_text_encoding",
        [str(out_path)],
        {"detected_encoding": detected, "target_encoding": dst_enc, "line_ending": eol, "lines": text.count("\n") + 1},
    )


def _transform_text(content: str, params: dict[str, Any]) -> tuple[str, int, int]:
    find = str(params.get("find") or "")
    replace = str(params.get("replace") or "")
    use_regex = bool(params["use_regex"])
    trim_lines = bool(params["trim_lines"])
    strip_blank = bool(params["strip_blank"])
    dedupe_lines = bool(params["dedupe_lines"])
    sort_lines = params["sort_lines"]
    case = params["case"]

    if find:
        if use_regex:
            try:
                content = re.compile(find).sub(replace, content)
            except re.error as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid regex pattern or replacement: {exc}") from exc
        else:
            content = content.replace(find, replace)

    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    before = len(lines)
    if trim_lines:
        lines = [ln.strip() for ln in lines]
    if strip_blank:
        lines = [ln for ln in lines if ln.strip() != ""]
    if dedupe_lines:
        seen: set[str] = set()
        unique: list[str] = []
        for ln in lines:
            if ln not in seen:
                seen.add(ln)
                unique.append(ln)
        lines = unique
    if sort_lines == "asc":
        lines = sorted(lines)
    elif sort_lines == "desc":
        lines = sorted(lines, reverse=True)

    result = "\n".join(lines)
    if case == "lower":
        result = result.lower()
    elif case == "upper":
        result = result.upper()
    elif case == "title":
        result = result.title()
    return result, before, len(lines)


def _run_util_text_ops(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    raw_text = str(params.get("text") or "")
    overwrite = bool(params["overwrite"])
    if not inputs and raw_text == "":
        raise ConversionError("INVALID_INPUT", "Provide input file(s) or non-empty text")

    if inputs:
        outputs: list[str] = []
        last_text = ""
        for src in inputs:
            content, _ = _decode_text_auto(src.read_bytes(), "auto")
            transformed, before, after = _transform_text(content, params)
            out_path = safe_out_path(src, out_dir, suffix="_ops", overwrite=overwrite)
            _atomic_write_text(out_path, transformed)
            outputs.append(str(out_path))
            last_text = transformed
        return JobResult(True, "util_text_ops", outputs, {"files": len(outputs), "text": last_text})

    transformed, before, after = _transform_text(raw_text, params)
    return JobResult(True, "util_text_ops", [], {"text": transformed, "lines_before": before, "lines_after": after})


def _undo_manifest_ops(root: Path, expected_tool: str) -> list[dict[str, str]]:
    manifest = ensure_inside(root, root / _UNDO_FILENAME)
    if not manifest.is_file():
        raise ConversionError("INVALID_INPUT", f"No undo manifest found in {root}")
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ConversionError("INVALID_INPUT", f"Corrupt undo manifest: {exc}") from exc
    if payload.get("tool") != expected_tool or not isinstance(payload.get("ops"), list):
        raise ConversionError("INVALID_INPUT", f"Undo manifest does not match {expected_tool}")

    ops: list[tuple[Path, Path]] = []
    for entry in reversed(payload["ops"]):
        src = ensure_inside(root, root / entry["to"])
        dst = ensure_inside(root, root / entry["from"])
        if not src.exists():
            raise ConversionError("INVALID_INPUT", f"Cannot undo; missing path {src}")
        ops.append((src, dst))

    tmp_hops: list[tuple[Path, Path, Path]] = []
    for src, dst in ops:
        tmp = src.with_name(f"__omni_undo_{uuid.uuid4().hex[:8]}_{src.name}")
        src.rename(tmp)
        tmp_hops.append((tmp, dst, src))

    restored: list[dict[str, str]] = []
    for tmp, dst, orig_to in tmp_hops:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp.rename(dst)
        restored.append({"from": str(orig_to), "to": str(dst)})

    dup_dir = root / _DUP_DIRNAME
    if dup_dir.is_dir():
        for sub in sorted(dup_dir.rglob("*"), reverse=True):
            if sub.is_dir() and not any(sub.iterdir()):
                sub.rmdir()
        if not any(dup_dir.iterdir()):
            dup_dir.rmdir()
    manifest.unlink()
    return restored


def _run_util_batch_rename(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    undo = bool(params["undo"])
    dry_run = bool(params["dry_run"])
    prefix = str(params.get("prefix") or "")
    suffix = str(params.get("suffix") or "")
    find = str(params.get("find") or "")
    replace = str(params.get("replace") or "")
    lowercase = bool(params["lowercase"])
    counter = bool(params["counter"])
    start_idx = int(params["start_index"])
    pad = int(params["pad"])
    include_dirs = bool(params["include_dirs"])
    recursive = bool(params["recursive"])

    if len(inputs) == 1 and inputs[0].is_dir():
        root_dir = inputs[0]
    else:
        parents = [p.parent.resolve() for p in inputs]
        root_dir = Path(os.path.commonpath([str(p) for p in parents]))
    if undo:
        restored = _undo_manifest_ops(root_dir, "util_batch_rename")
        return JobResult(True, "util_batch_rename", [r["to"] for r in restored], {"undone": True, "count": len(restored)})

    targets: list[Path] = []
    for inp in inputs:
        if inp.is_dir():
            it = inp.rglob("*") if recursive else inp.iterdir()
            for child in sorted(it):
                if child.name in (_UNDO_FILENAME, _DUP_DIRNAME) or _DUP_DIRNAME in child.parts:
                    continue
                if child.is_dir() and not include_dirs:
                    continue
                targets.append(child)
        else:
            targets.append(inp)

    regex_pat = None
    if find:
        try:
            regex_pat = re.compile(find)
        except re.error as exc:
            raise ConversionError("INVALID_INPUT", f"Invalid regex pattern: {exc}") from exc

    planned: list[tuple[Path, Path]] = []
    for idx, item in enumerate(targets, start=start_idx):
        stem = item.stem if item.is_file() else item.name
        ext = item.suffix if item.is_file() else ""
        if regex_pat is not None:
            try:
                stem = regex_pat.sub(replace, stem)
            except re.error as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid regex replacement: {exc}") from exc
        cnt_str = f"_{idx:0{pad}d}" if counter else ""
        new_name = f"{prefix}{stem}{suffix}{cnt_str}{ext}"
        if lowercase:
            new_name = new_name.lower()
        if (
            not new_name
            or any(ch in new_name for ch in '<>:"/\\|?*\x00')
            or any(ord(ch) < 32 for ch in new_name)
            or new_name in (".", "..")
            or new_name.endswith((" ", "."))
        ):
            raise ConversionError("SAFETY_BLOCK", f"Unsafe target filename: {new_name!r}")
        dest = ensure_inside(item.parent, item.parent / new_name)
        if dest != item:
            planned.append((item, dest))

    src_keys = {str(s).lower() for s, _ in planned}
    dst_keys: set[str] = set()
    for src, dst in planned:
        dk = str(dst).lower()
        if dk in dst_keys:
            raise ConversionError("INVALID_INPUT", f"Batch rename collision on target '{dst.name}'")
        dst_keys.add(dk)
        if dst.exists() and dk not in src_keys:
            raise ConversionError("INVALID_INPUT", f"Target already exists: {dst}")

    plan_records = [{"from": str(s), "to": str(d)} for s, d in planned]
    if dry_run:
        return JobResult(True, "util_batch_rename", [], {"dry_run": True, "plan": plan_records, "count": len(plan_records)})

    file_plan = [(src, dst) for src, dst in planned if not src.is_dir()]
    dir_plan = sorted(
        [(src, dst) for src, dst in planned if src.is_dir()],
        key=lambda pair: len(pair[0].parts),
        reverse=True,
    )
    hops: list[tuple[Path, Path, Path]] = []

    def _rename_pairs(pairs: list[tuple[Path, Path]]) -> None:
        local_hops: list[tuple[Path, Path, Path]] = []
        for src, dst in pairs:
            tmp = src.with_name(f"__omni_ren_{uuid.uuid4().hex[:8]}_{src.name}")
            src.rename(tmp)
            local_hops.append((src, tmp, dst))
            hops.append((src, tmp, dst))
        for _, tmp, dst in local_hops:
            tmp.rename(dst)

    try:
        _rename_pairs(file_plan)
        for src, dst in dir_plan:
            _rename_pairs([(src, dst)])
    except OSError as exc:
        for src, tmp, dst in reversed(hops):
            current = dst if dst.exists() else tmp
            if current.exists() and not src.exists():
                current.rename(src)
        raise ConversionError("INVALID_INPUT", f"Batch rename failed and was rolled back: {exc}") from exc

    manifest_path = ensure_inside(root_dir, root_dir / _UNDO_FILENAME)
    root_res = root_dir.resolve()
    manifest_ops = [
        {"from": s.resolve().relative_to(root_res).as_posix(), "to": d.resolve().relative_to(root_res).as_posix()}
        for s, d in planned
    ]
    _atomic_write_text(manifest_path, json.dumps({"tool": "util_batch_rename", "ops": manifest_ops}, indent=2))
    return JobResult(
        True,
        "util_batch_rename",
        [str(d) for _, d in planned],
        {"dry_run": False, "plan": plan_records, "undo_manifest": str(manifest_path), "count": len(plan_records)},
    )


def _run_util_dedup_files(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    target_dir = inputs[0]
    undo = bool(params["undo"])
    dry_run = bool(params["dry_run"])
    isolate = bool(params["isolate"])
    min_size = int(params["min_size"])

    if undo:
        restored = _undo_manifest_ops(target_dir, "util_dedup_files")
        return JobResult(True, "util_dedup_files", [r["to"] for r in restored], {"undone": True, "count": len(restored)})

    by_size: dict[int, list[Path]] = {}
    for p in sorted(target_dir.rglob("*")):
        if p.is_symlink() or not p.is_file():
            continue
        if p.name == _UNDO_FILENAME or _DUP_DIRNAME in p.relative_to(target_dir).parts:
            continue
        sz = p.stat().st_size
        if sz < min_size:
            continue
        by_size.setdefault(sz, []).append(p)

    groups: list[dict[str, Any]] = []
    duplicates: list[tuple[Path, Path, str]] = []
    for sz, candidates in by_size.items():
        if len(candidates) < 2:
            continue
        by_hash: dict[str, list[Path]] = {}
        for cand in candidates:
            digest = _hash_stream(cand, None, ("sha256",))["sha256"]
            by_hash.setdefault(digest, []).append(cand)
        for digest, group_files in by_hash.items():
            if len(group_files) < 2:
                continue
            keeper = group_files[0]
            dups = group_files[1:]
            groups.append({"sha256": digest, "size": sz, "keep": str(keeper), "duplicates": [str(d) for d in dups]})
            for dup in dups:
                duplicates.append((keeper, dup, digest))

    if dry_run or not isolate:
        return JobResult(
            True,
            "util_dedup_files",
            [],
            {"dry_run": True, "duplicate_count": len(duplicates), "groups": groups},
        )

    dup_root = ensure_inside(target_dir, target_dir / _DUP_DIRNAME)
    manifest_ops: list[dict[str, str]] = []
    moved_outputs: list[str] = []
    target_res = target_dir.resolve()
    for _, dup, _ in duplicates:
        rel = dup.resolve().relative_to(target_res)
        dst = ensure_inside(dup_root, dup_root / rel)
        if dst.exists():
            dst = safe_out_path(dst, dst.parent, overwrite=False)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dup), str(dst))
        manifest_ops.append({"from": rel.as_posix(), "to": dst.resolve().relative_to(target_res).as_posix()})
        moved_outputs.append(str(dst))

    manifest_path = ensure_inside(target_dir, target_dir / _UNDO_FILENAME)
    _atomic_write_text(manifest_path, json.dumps({"tool": "util_dedup_files", "ops": manifest_ops}, indent=2))
    return JobResult(
        True,
        "util_dedup_files",
        moved_outputs,
        {
            "dry_run": False,
            "duplicate_count": len(duplicates),
            "groups": groups,
            "undo_manifest": str(manifest_path),
        },
    )


def _run_util_split_join(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    mode = params["mode"]
    chunk_mb = float(params["chunk_mb"])
    chunk_bytes = int(params["chunk_bytes"])
    expected_sha = str(params.get("expected_sha256") or "").strip().lower()
    overwrite = bool(params["overwrite"])

    if mode == "split":
        if len(inputs) != 1:
            raise ConversionError("INVALID_INPUT", "Split mode requires a single input file")
        src = inputs[0]
        part_size = chunk_bytes if chunk_bytes > 0 else max(1, int(round(chunk_mb * 1024 * 1024)))
        dest_dir = out_dir if out_dir is not None else src.parent / "omniconvert_out"
        dest_dir.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        outputs: list[str] = []
        idx = 1
        total = 0
        part_prefix = src.name
        if not overwrite and (dest_dir / f"{part_prefix}.part001").exists():
            for n in range(1, 10_000):  # shortcut: 9999 collision suffixes, switch to uuid suffix if exceeded
                cand_prefix = f"{src.stem}_{n}{src.suffix}"
                if not (dest_dir / f"{cand_prefix}.part001").exists():
                    part_prefix = cand_prefix
                    break
        with src.open("rb") as fh:
            while True:
                buf = fh.read(part_size)
                if not buf:
                    break
                hasher.update(buf)
                total += len(buf)
                part_path = ensure_inside(dest_dir, dest_dir / f"{part_prefix}.part{idx:03d}")
                _atomic_write_bytes(part_path, buf)
                outputs.append(str(part_path))
                idx += 1
        return JobResult(
            True,
            "util_split_join",
            outputs,
            {"mode": "split", "parts_count": len(outputs), "total_bytes": total, "sha256": hasher.hexdigest()},
        )

    # mode == "join"
    first = inputs[0]
    m = re.match(r"^(.*)\.part(\d+)$", first.name)
    if not m:
        raise ConversionError("INVALID_INPUT", f"Part filename must end with .partNNN: {first.name}")
    base_name = m.group(1)
    if len(inputs) == 1:
        parts = sorted(
            [p for p in first.parent.iterdir() if p.is_file() and re.match(rf"^{re.escape(base_name)}\.part\d+$", p.name)],
            key=lambda p: int(p.name.rsplit(".part", 1)[1]),
        )
    else:
        parts = sorted(inputs, key=lambda p: int(p.name.rsplit(".part", 1)[1]) if ".part" in p.name else 0)

    numbers: list[int] = []
    for part in parts:
        match = re.match(rf"^{re.escape(base_name)}\.part(\d+)$", part.name)
        if not match:
            raise ConversionError("INVALID_INPUT", f"Part filename must end with .partNNN: {part.name}")
        numbers.append(int(match.group(1)))
    if numbers != list(range(1, len(numbers) + 1)):
        raise ConversionError("INVALID_INPUT", f"Split parts are missing or out of order: {numbers}")

    out_path = safe_out_path(first.with_name(base_name), out_dir, overwrite=overwrite)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=".join")
    os.close(fd)
    tmp_path = Path(tmp_name)
    hasher = hashlib.sha256()
    total = 0
    try:
        with tmp_path.open("wb") as dst_fh:
            for part in parts:
                with part.open("rb") as src_fh:
                    while chunk := src_fh.read(65536):
                        hasher.update(chunk)
                        dst_fh.write(chunk)
                        total += len(chunk)
        actual_sha = hasher.hexdigest()
        if expected_sha and actual_sha != expected_sha:
            raise ConversionError("INVALID_INPUT", f"SHA256 mismatch: expected {expected_sha}, got {actual_sha}")
        os.replace(tmp_path, out_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return JobResult(True, "util_split_join", [str(out_path)], {"mode": "join", "total_bytes": total, "sha256": actual_sha})


def _probe_av_metadata(src: Path) -> dict[str, Any]:
    proc = run_cmd(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(src)])
    try:
        parsed = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        parsed = {}
    return {
        "format_tags": parsed.get("format", {}).get("tags", {}),
        "stream_tags": [s.get("tags", {}) for s in parsed.get("streams", []) if s.get("tags")],
    }


def _run_util_privacy_scrub(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    mode = params["mode"]
    overwrite = bool(params["overwrite"])
    ext = src.suffix.lower()

    meta_before: dict[str, Any] = {}
    if ext in _IMAGE_EXTS:
        try:
            with Image.open(src) as im:
                im.load()
                meta_before = {
                    "exif": {str(k): str(v) for k, v in im.getexif().items()},
                    "info_keys": sorted(str(k) for k in im.info.keys()),
                }
                if mode == "inspect":
                    out_path = safe_out_path(src, out_dir, ext=".json", suffix="_metadata", overwrite=overwrite)
                    _atomic_write_text(out_path, json.dumps(meta_before, indent=2))
                    return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata": meta_before})

                from PIL import ImageOps, ImageSequence

                fmt = im.format or "PNG"
                frames = []
                for frame in ImageSequence.Iterator(im):
                    oriented = ImageOps.exif_transpose(frame) or frame
                    if oriented.mode == "P":
                        clean_frame = Image.new("P", oriented.size)
                        if pal := oriented.getpalette():
                            clean_frame.putpalette(pal)
                        clean_frame.putdata(list(oriented.getdata()))
                    else:
                        clean_frame = Image.frombytes(oriented.mode, oriented.size, oriented.tobytes())
                    frames.append(clean_frame)
                clean = frames[0]
                extra_frames = frames[1:]
        except ConversionError:
            raise
        except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
            raise ConversionError("INVALID_INPUT", f"Corrupt or unsupported image '{src.name}': {exc}") from exc

        out_path = safe_out_path(src, out_dir, suffix="_clean", overwrite=overwrite)
        fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=out_path.suffix)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            save_kw = {"format": fmt}
            if extra_frames:
                save_kw.update({"save_all": True, "append_images": extra_frames, "duration": 100, "loop": 0})
            clean.save(tmp_path, **save_kw)
            os.replace(tmp_path, out_path)
        except (OSError, ValueError) as exc:
            if tmp_path.exists():
                tmp_path.unlink()
            raise ConversionError("INVALID_INPUT", f"Failed to write scrubbed image '{src.name}': {exc}") from exc
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise
        return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata_before": meta_before})

    if ext == ".pdf":
        try:
            reader = PdfReader(str(src))
            meta_before = {str(k): str(v) for k, v in (reader.metadata or {}).items()}
        except Exception as exc:
            raise ConversionError("INVALID_INPUT", f"Invalid PDF file '{src.name}': {exc}") from exc
        if mode == "inspect":
            out_path = safe_out_path(src, out_dir, ext=".json", suffix="_metadata", overwrite=overwrite)
            _atomic_write_text(out_path, json.dumps(meta_before, indent=2))
            return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata": meta_before})

        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page)
        writer.add_metadata({})
        if "/Metadata" in writer._root_object:
            del writer._root_object["/Metadata"]
        out_path = safe_out_path(src, out_dir, suffix="_clean", overwrite=overwrite)
        fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=".pdf")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with tmp_path.open("wb") as fh:
                writer.write(fh)
            os.replace(tmp_path, out_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise
        return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata_before": meta_before})

    if ext in _VIDEO_EXTS or ext in _AUDIO_EXTS:
        meta_before = _probe_av_metadata(src)
        if mode == "inspect":
            out_path = safe_out_path(src, out_dir, ext=".json", suffix="_metadata", overwrite=overwrite)
            _atomic_write_text(out_path, json.dumps(meta_before, indent=2))
            return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata": meta_before})

        out_path = safe_out_path(src, out_dir, suffix="_clean", overwrite=overwrite)
        fd, tmp_name = tempfile.mkstemp(dir=str(out_path.parent), suffix=out_path.suffix)
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            run_cmd(["ffmpeg", "-y", "-i", str(src), "-map", "0", "-map_metadata", "-1", "-fflags", "+bitexact", "-c", "copy", str(tmp_path)])
            os.replace(tmp_path, out_path)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise
        return JobResult(True, "util_privacy_scrub", [str(out_path)], {"metadata_before": meta_before})

    raise ConversionError("UNSUPPORTED_FORMAT", f"Unsupported format for privacy scrub: {ext}")


def _load_presets(presets_file: Path) -> dict[str, Any]:
    if not presets_file.is_file():
        return {}
    try:
        data = json.loads(presets_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ConversionError("INVALID_INPUT", f"Corrupt presets file: {exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError("INVALID_INPUT", "Presets file must contain a JSON object")
    return data


def _parse_steps(raw_steps: str) -> list[dict[str, Any]]:
    try:
        steps = json.loads(raw_steps)
    except json.JSONDecodeError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid pipeline steps JSON: {exc}") from exc
    if not isinstance(steps, list) or not steps:
        raise ConversionError("INVALID_INPUT", "Pipeline steps must be a non-empty JSON list")
    if len(steps) > 20:  # shortcut: max 20 pipeline steps, increase or stream graph if needed
        raise ConversionError("INVALID_INPUT", "Pipeline exceeds maximum of 20 steps")
    for step in steps:
        if not isinstance(step, dict) or not step.get("tool_id"):
            raise ConversionError("INVALID_INPUT", "Each pipeline step must include 'tool_id'")
        tid = str(step["tool_id"])
        if tid == "util_pipeline":
            raise ConversionError("SAFETY_BLOCK", "Recursive util_pipeline step is forbidden")
        get_tool(tid)
    return steps


def _run_util_pipeline(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    action = params["action"]
    preset_name = str(params.get("preset_name") or "").strip()
    presets_override = str(params.get("presets_path") or "").strip()
    presets_file = Path(presets_override) if presets_override else Path.home() / ".omniconvert" / "presets.json"

    if action == "list_presets":
        return JobResult(True, "util_pipeline", [], {"presets": _load_presets(presets_file)})

    if action == "delete_preset":
        presets = _load_presets(presets_file)
        if preset_name not in presets:
            raise ConversionError("INVALID_INPUT", f"Unknown preset: {preset_name}")
        del presets[preset_name]
        _atomic_write_text(presets_file, json.dumps(presets, indent=2))
        return JobResult(True, "util_pipeline", [str(presets_file)], {"deleted": preset_name})

    if action == "save_preset":
        if not preset_name:
            raise ConversionError("INVALID_INPUT", "Preset name is required")
        parsed_steps = _parse_steps(str(params.get("steps") or ""))
        presets = _load_presets(presets_file)
        presets[preset_name] = parsed_steps
        _atomic_write_text(presets_file, json.dumps(presets, indent=2))
        return JobResult(True, "util_pipeline", [str(presets_file)], {"preset": preset_name, "steps": parsed_steps})

    if action == "run_preset":
        presets = _load_presets(presets_file)
        if preset_name not in presets:
            raise ConversionError("INVALID_INPUT", f"Unknown preset: {preset_name}")
        parsed_steps = _parse_steps(json.dumps(presets[preset_name]))
    else:
        parsed_steps = _parse_steps(str(params.get("steps") or ""))

    base_out = out_dir if out_dir is not None else (inputs[0].parent / "omniconvert_out" if inputs else Path.cwd() / "omniconvert_out")
    current_inputs: list[Path | str] = list(inputs)
    current_text: str | None = None
    step_summaries: list[dict[str, Any]] = []
    last_outputs: list[str] = []

    for idx, step in enumerate(parsed_steps):
        tid = str(step["tool_id"])
        step_params = dict(step.get("params") or {})
        if not current_inputs and current_text is not None and "text" not in step_params:
            step_params["text"] = current_text
        step_out = base_out if idx == len(parsed_steps) - 1 else base_out / f"step_{idx + 1}_{tid}"
        res = run_tool(tid, current_inputs, step_params, output_dir=step_out)
        step_summaries.append({"step": idx + 1, "tool_id": tid, "outputs": res.outputs, "data": res.data})
        last_outputs = list(res.outputs)
        if res.outputs:
            current_inputs = list(res.outputs)
            current_text = None
        else:
            current_inputs = []
            current_text = res.data.get("text") or res.data.get("result")

    return JobResult(
        True,
        "util_pipeline",
        last_outputs,
        {"steps_executed": len(parsed_steps), "step_results": step_summaries},
    )


def register_utils() -> list[ToolSpec]:
    """Register all 10 Security, Privacy & Utility (SEC) tools."""
    specs = [
        ToolSpec(
            id="util_encode",
            category="SEC",
            name="Encode / Decode",
            description="Encode or decode Base64, Base32, Hex, or URL (raw text or files)",
            engine="stdlib",
            accepts=(),
            params=(
                ParamSpec("codec", "Codec", "choice", "base64", choices=("base64", "base32", "hex", "url")),
                ParamSpec("mode", "Mode", "choice", "encode", choices=("encode", "decode")),
                ParamSpec("text", "Input Text (if no file)", "str", ""),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_encode,
        ),
        ToolSpec(
            id="util_hash",
            category="SEC",
            name="Checksums & Hash",
            description="Compute MD5, SHA1, SHA256, SHA512, CRC32 checksums and verify expected digest",
            engine="hashlib / zlib",
            accepts=(),
            params=(
                ParamSpec("algorithm", "Algorithm", "choice", "sha256", choices=("sha256", "sha512", "sha1", "md5", "crc32", "all")),
                ParamSpec("expected", "Expected Digest", "str", ""),
                ParamSpec("text", "Input Text (if no file)", "str", ""),
                ParamSpec("write_file", "Write Checksum File", "bool", False),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_hash,
            multi_input=True,
        ),
        ToolSpec(
            id="util_aes",
            category="SEC",
            name="AES-256-GCM File Vault",
            description="Offline AES-256-GCM encrypt and decrypt with PBKDF2-HMAC-SHA256",
            engine="cryptography",
            accepts=("*",),
            params=(
                ParamSpec("mode", "Mode", "choice", "encrypt", choices=("encrypt", "decrypt")),
                ParamSpec("password", "Password", "password", ""),
                ParamSpec("iterations", "PBKDF2 Iterations", "int", 200000, min_val=10000, max_val=2000000),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_aes,
        ),
        ToolSpec(
            id="util_text_encoding",
            category="SEC",
            name="Text Encoding & Line Endings",
            description="Convert text encoding (UTF-8, UTF-8-BOM, UTF-16, Latin-1, ASCII) and CRLF/LF",
            engine="stdlib",
            accepts=(".txt", ".md", ".csv", ".json", ".xml", ".html", ".py", ".js", ".css", ".log", ".ini", ".env", "*"),
            params=(
                ParamSpec("target_encoding", "Target Encoding", "choice", "utf-8", choices=("utf-8", "utf-8-sig", "utf-16", "latin-1", "ascii")),
                ParamSpec("source_encoding", "Source Encoding", "choice", "auto", choices=("auto", "utf-8", "utf-8-sig", "utf-16", "cp1252", "latin-1", "ascii")),
                ParamSpec("line_ending", "Line Endings", "choice", "keep", choices=("keep", "lf", "crlf")),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_text_encoding,
        ),
        ToolSpec(
            id="util_text_ops",
            category="SEC",
            name="Batch Text Transform",
            description="Regex find/replace, sort lines, deduplicate lines, case convert, strip blank lines",
            engine="stdlib re",
            accepts=(),
            params=(
                ParamSpec("text", "Input Text (if no file)", "str", ""),
                ParamSpec("find", "Find Pattern", "str", ""),
                ParamSpec("replace", "Replacement", "str", ""),
                ParamSpec("use_regex", "Use Regex", "bool", True),
                ParamSpec("case", "Case Transform", "choice", "none", choices=("none", "lower", "upper", "title")),
                ParamSpec("sort_lines", "Sort Lines", "choice", "none", choices=("none", "asc", "desc")),
                ParamSpec("dedupe_lines", "Deduplicate Lines", "bool", False),
                ParamSpec("strip_blank", "Strip Blank Lines", "bool", False),
                ParamSpec("trim_lines", "Trim Lines", "bool", False),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_text_ops,
            multi_input=True,
        ),
        ToolSpec(
            id="util_batch_rename",
            category="SEC",
            name="Safe Batch Rename",
            description="Preview or apply batch rename (prefix, suffix, regex, counter, lowercase) with undo",
            engine="stdlib",
            accepts=("dir", "*"),
            params=(
                ParamSpec("dry_run", "Dry Run (Preview Only)", "bool", True),
                ParamSpec("undo", "Rollback Last Rename", "bool", False),
                ParamSpec("prefix", "Prefix", "str", ""),
                ParamSpec("suffix", "Suffix", "str", ""),
                ParamSpec("find", "Regex Find", "str", ""),
                ParamSpec("replace", "Regex Replace", "str", ""),
                ParamSpec("lowercase", "Lowercase", "bool", False),
                ParamSpec("counter", "Append Counter", "bool", False),
                ParamSpec("start_index", "Counter Start", "int", 1, min_val=0, max_val=100000),
                ParamSpec("pad", "Counter Digits", "int", 3, min_val=1, max_val=8),
                ParamSpec("include_dirs", "Include Folders", "bool", False),
                ParamSpec("recursive", "Recursive Scan", "bool", False),
            ),
            runner=_run_util_batch_rename,
            multi_input=True,
        ),
        ToolSpec(
            id="util_dedup_files",
            category="SEC",
            name="Deduplicate Directory",
            description="Scan directory recursively by SHA256 and report or isolate duplicates with undo",
            engine="hashlib",
            accepts=("dir",),
            params=(
                ParamSpec("dry_run", "Dry Run (Report Only)", "bool", True),
                ParamSpec("isolate", "Isolate Duplicates", "bool", True),
                ParamSpec("undo", "Rollback Last Isolation", "bool", False),
                ParamSpec("min_size", "Minimum Bytes", "int", 1, min_val=0, max_val=1000000000),
            ),
            runner=_run_util_dedup_files,
        ),
        ToolSpec(
            id="util_split_join",
            category="SEC",
            name="Split & Rejoin Files",
            description="Split large files into N-MB chunks (.part001) and rejoin with SHA256 verification",
            engine="stdlib + hashlib",
            accepts=("*",),
            params=(
                ParamSpec("mode", "Mode", "choice", "split", choices=("split", "join")),
                ParamSpec("chunk_mb", "Chunk Size (MB)", "float", 10.0, min_val=0.0001, max_val=4096.0),
                ParamSpec("chunk_bytes", "Exact Chunk Bytes (0 = MB)", "int", 0, min_val=0, max_val=1000000000),
                ParamSpec("expected_sha256", "Expected SHA256 (for join)", "str", ""),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_split_join,
            multi_input=True,
        ),
        ToolSpec(
            id="util_privacy_scrub",
            category="SEC",
            name="Privacy Metadata Scrubber",
            description="Inspect or scrub metadata from Images, PDF, Video, and Audio safely",
            engine="Pillow / pypdf / ffmpeg",
            accepts=_PRIVACY_ACCEPTS,
            params=(
                ParamSpec("mode", "Action", "choice", "scrub", choices=("scrub", "inspect")),
                ParamSpec("overwrite", "Overwrite Existing", "bool", False),
            ),
            runner=_run_util_privacy_scrub,
        ),
        ToolSpec(
            id="util_pipeline",
            category="SEC",
            name="Multi-Step Pipeline",
            description="Save, load, and execute multi-step JSON conversion presets sequentially",
            engine="OmniConvert Registry",
            accepts=(),
            params=(
                ParamSpec("steps", "Steps JSON", "str", "[]"),
                ParamSpec("preset_name", "Preset Name", "str", ""),
                ParamSpec("action", "Action", "choice", "run", choices=("run", "save_preset", "run_preset", "list_presets", "delete_preset")),
                ParamSpec("presets_path", "Presets File Override", "str", ""),
            ),
            runner=_run_util_pipeline,
            multi_input=True,
        ),
    ]
    return register_many(specs)


register_utils()
