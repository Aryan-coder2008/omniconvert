"""Local loopback HTTP server and REST API for OmniConvert Studio."""

from __future__ import annotations

import email.policy
import hashlib
import importlib.util
import json
import mimetypes
import os
import platform
import re
import secrets
import shutil
import tempfile
import threading
import time
import urllib.parse
import uuid
import wave
from collections import OrderedDict
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from PIL import Image
from pypdf import PdfReader

from omniconvert.models import ConversionError, ensure_inside, require_valid_file
from omniconvert.registry import get_tool, list_tools, load_all_engines, run_tool
from omniconvert.tools_external import find_binary, run_cmd

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
MAX_UPLOAD_BYTES = 512 * 1024 * 1024
_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ENGINE_LOCK = threading.Lock()
_ENGINES_LOADED = False
_PRESETS_LOCK = threading.Lock()
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tiff", ".tif", ".ico"}
_ARCHIVE_EXTS = {".zip", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz", ".rar"}
_FONT_EXTS = {".ttf", ".otf", ".woff", ".woff2"}
_AV_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".webm", ".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac"}
_MIME_OVERRIDES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}


def _ensure_engines_loaded() -> None:
    global _ENGINES_LOADED
    if _ENGINES_LOADED:
        return
    with _ENGINE_LOCK:
        if not _ENGINES_LOADED:
            load_all_engines()
            _ENGINES_LOADED = True


def _guess_mime(path: Path) -> str:
    ext = path.suffix.lower()
    if ext in _MIME_OVERRIDES:
        return _MIME_OVERRIDES[ext]
    guessed, _ = mimetypes.guess_type(str(path))
    return guessed or "application/octet-stream"


def _error_status(code: str) -> int:
    if code == "SAFETY_BLOCK":
        return HTTPStatus.FORBIDDEN
    if code in ("INVALID_INPUT", "UNSUPPORTED_FORMAT", "WRONG_PASSWORD"):
        return HTTPStatus.BAD_REQUEST
    if code == "MISSING_ENGINE":
        return HTTPStatus.SERVICE_UNAVAILABLE
    if code == "NOT_FOUND":
        return HTTPStatus.NOT_FOUND
    return HTTPStatus.INTERNAL_SERVER_ERROR


def _error_payload(code: str, message: str) -> dict[str, Any]:
    return {"ok": False, "error": {"code": code, "message": message}}


def _has_symlink_component(root: Path, target: Path) -> bool:
    """Return True if target or any intermediate directory inside root is a symlink."""
    root_res = root.resolve(strict=False)
    cur = target
    while True:
        if cur.is_symlink():
            return True
        if cur.resolve(strict=False) == root_res or cur == cur.parent:
            break
        cur = cur.parent
    return False


def _sanitize_upload_filename(raw_name: str, index: int) -> str:
    cleaned = raw_name.replace("\\", "/").split("/")[-1].strip().strip("\x00")
    if not cleaned or cleaned in (".", ".."):
        return f"upload_{index}"
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", cleaned)
    return safe or f"upload_{index}"


def _unique_dest(directory: Path, filename: str) -> Path:
    cand = ensure_inside(directory, directory / filename)
    if not cand.exists():
        return cand
    stem = cand.stem
    suffix = cand.suffix
    for i in range(1, 10_000):
        nxt = ensure_inside(directory, directory / f"{stem}_{i}{suffix}")
        if not nxt.exists():
            return nxt
    raise ConversionError("INVALID_INPUT", "Too many uploaded filename collisions")


def _multipart_boundary(content_type: str) -> str:
    for piece in content_type.split(";"):
        item = piece.strip()
        if item.lower().startswith("boundary="):
            return item.split("=", 1)[1].strip().strip('"')
    raise ConversionError("INVALID_INPUT", "Missing multipart boundary")


def _raw_multipart_payloads(body: bytes, boundary: str) -> list[bytes]:
    marker = b"--" + boundary.encode("utf-8", "replace")
    payloads: list[bytes] = []
    for chunk in body.split(marker)[1:]:
        if chunk.startswith(b"--"):
            break
        if chunk.startswith(b"\r\n"):
            chunk = chunk[2:]
        elif chunk.startswith(b"\n"):
            chunk = chunk[1:]
        if chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        elif chunk.endswith(b"\n"):
            chunk = chunk[:-1]
        separator = b"\r\n\r\n" if b"\r\n\r\n" in chunk else b"\n\n"
        payloads.append(chunk.split(separator, 1)[1] if separator in chunk else b"")
    return payloads


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], list[tuple[str, str, bytes]]]:
    """Parse multipart/form-data using stdlib email.parser.BytesParser."""
    if "boundary=" not in content_type.lower():
        raise ConversionError("INVALID_INPUT", "Missing multipart boundary")
    raw_msg = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1")
        + body
    )
    msg = BytesParser(policy=email.policy.default).parsebytes(raw_msg)
    if not msg.is_multipart():
        raise ConversionError("INVALID_INPUT", "Malformed multipart/form-data payload")

    raw_payloads = _raw_multipart_payloads(body, _multipart_boundary(content_type))
    fields: dict[str, str] = {}
    files: list[tuple[str, str, bytes]] = []
    for idx, part in enumerate(msg.iter_parts()):
        field_name = part.get_param("name", header="content-disposition")
        if not field_name:
            continue
        filename = part.get_filename()
        payload = raw_payloads[idx] if idx < len(raw_payloads) else part.get_payload(decode=True)
        if payload is None:
            raw_p = part.get_payload()
            payload = raw_p.encode("utf-8") if isinstance(raw_p, str) else b""
        if filename is not None:
            files.append((str(field_name), str(filename), payload))
        else:
            fields[str(field_name)] = payload.decode("utf-8", errors="replace")
    return fields, files


def _parse_json_dict(raw: bytes) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid JSON body: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ConversionError("INVALID_INPUT", "JSON body must be an object")
    return parsed


def _parse_params_field(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConversionError("INVALID_INPUT", f"Invalid params JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ConversionError("INVALID_INPUT", "params must be a JSON object")
        return parsed
    raise ConversionError("INVALID_INPUT", "params must be a JSON object")


def _parse_local_paths_field(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        stripped = raw.strip()
        if stripped.startswith("["):
            try:
                raw = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise ConversionError("INVALID_INPUT", f"Invalid local_paths JSON: {exc}") from exc
        else:
            return [line.strip() for line in stripped.splitlines() if line.strip()]
    if not isinstance(raw, list):
        raise ConversionError("INVALID_INPUT", "local_paths must be a list of paths")
    return [str(p).strip() for p in raw if str(p).strip()]


def _inspect_single_file(path: Path, display_name: str | None = None) -> dict[str, Any]:
    p = Path(path)
    if p.is_dir():
        count = sum(1 for _ in p.iterdir())
        return {
            "name": display_name or p.name,
            "kind": "directory",
            "entries_count": count,
        }
    require_valid_file(p)
    ext = p.suffix.lower()
    hasher = hashlib.sha256()
    with p.open("rb") as fh:
        while chunk := fh.read(65536):
            hasher.update(chunk)

    info: dict[str, Any] = {
        "name": display_name or p.name,
        "extension": ext,
        "size_bytes": p.stat().st_size,
        "mime_type": _guess_mime(p),
        "sha256": hasher.hexdigest(),
    }

    if ext in _IMAGE_EXTS:
        try:
            with Image.open(p) as im:
                info.update(
                    {
                        "kind": "image",
                        "format": im.format,
                        "mode": im.mode,
                        "width": im.width,
                        "height": im.height,
                        "frames": getattr(im, "n_frames", 1),
                        "exif_keys": len(im.getexif()),
                    }
                )
        except Exception as exc:
            info["inspect_warning"] = str(exc)
    elif ext == ".pdf":
        try:
            reader = PdfReader(str(p))
            info.update(
                {
                    "kind": "pdf",
                    "pages": len(reader.pages),
                    "encrypted": reader.is_encrypted,
                    "metadata": {str(k): str(v) for k, v in (reader.metadata or {}).items()},
                }
            )
        except Exception as exc:
            info["inspect_warning"] = str(exc)
    elif ext in _ARCHIVE_EXTS:
        try:
            res = run_tool("arc_inspect", [p], {"write_report": False})
            info.update({"kind": "archive", **res.data})
        except ConversionError as exc:
            info["inspect_warning"] = exc.message
    elif ext in _FONT_EXTS:
        try:
            with tempfile.TemporaryDirectory(prefix="omni_font_") as font_tmp:
                res = run_tool("font_convert", [p], {"target": "inspect"}, output_dir=font_tmp)
            info.update({"kind": "font", **res.data})
        except ConversionError as exc:
            info["inspect_warning"] = exc.message
    elif ext in _AV_EXTS:
        if find_binary("ffprobe"):
            try:
                proc = run_cmd(
                    ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", "-show_streams", str(p)]
                )
                probed = json.loads(proc.stdout or "{}")
                fmt = probed.get("format", {})
                info.update(
                    {
                        "kind": "media",
                        "format_name": fmt.get("format_name"),
                        "duration": fmt.get("duration"),
                        "bit_rate": fmt.get("bit_rate"),
                        "streams": [
                            {"codec_type": s.get("codec_type"), "codec_name": s.get("codec_name")}
                            for s in probed.get("streams", [])
                        ],
                    }
                )
            except Exception as exc:
                info["inspect_warning"] = str(exc)
        elif ext == ".wav":
            try:
                with wave.open(str(p), "rb") as wf:
                    info.update(
                        {
                            "kind": "audio",
                            "channels": wf.getnchannels(),
                            "sample_rate": wf.getframerate(),
                            "frames": wf.getnframes(),
                        }
                    )
            except Exception as exc:
                info["inspect_warning"] = str(exc)
    return info


def _build_downloads(outputs: list[str], session_id: str | None, session_out_dir: Path | None) -> tuple[list[str], list[dict[str, str]]]:
    if not session_id or session_out_dir is None:
        return [], []
    out_res = session_out_dir.resolve(strict=False)
    download_urls: list[str] = []
    downloads: list[dict[str, str]] = []
    for raw_out in outputs:
        out_path = Path(raw_out)
        if not out_path.is_file():
            continue
        out_file_res = out_path.resolve(strict=False)
        if not out_file_res.is_relative_to(out_res):
            continue
        rel = out_file_res.relative_to(out_res).as_posix()
        encoded_rel = "/".join(urllib.parse.quote(part, safe="") for part in rel.split("/"))
        url = f"/api/download/{session_id}/{encoded_rel}"
        download_urls.append(url)
        downloads.append({"name": out_path.name, "url": url})
    return download_urls, downloads


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def _read_presets_dict(presets_path: Path) -> dict[str, Any]:
    if not presets_path.is_file():
        return {}
    try:
        data = json.loads(presets_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConversionError("INVALID_INPUT", f"Corrupt presets file: {exc}") from exc
    if not isinstance(data, dict):
        raise ConversionError("INVALID_INPUT", "Presets file must contain a JSON object")
    return data


def _extract_pipeline_steps(payload: dict[str, Any], params: dict[str, Any]) -> list[Any] | None:
    raw_steps = payload.get("steps") if "steps" in payload else params.get("steps")
    if isinstance(raw_steps, str):
        stripped = raw_steps.strip()
        if not stripped:
            return None
        try:
            raw_steps = json.loads(stripped)
        except json.JSONDecodeError:
            return None
    if isinstance(raw_steps, list) and len(raw_steps) > 0:
        return raw_steps
    return None


def _format_presets_list(raw_map: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for key, val in raw_map.items():
        if isinstance(val, list):
            items.append(
                {
                    "id": key,
                    "name": key,
                    "tool_id": "util_pipeline",
                    "steps": val,
                    "params": {"action": "run", "preset_name": key, "steps": json.dumps(val)},
                }
            )
        elif isinstance(val, dict):
            entry = {
                "id": key,
                "name": str(val.get("name") or key),
                "tool_id": str(val.get("tool_id") or "util_pipeline"),
                "params": val.get("params") if isinstance(val.get("params"), dict) else {},
            }
            if "steps" in val:
                entry["steps"] = val["steps"]
            items.append(entry)
    return items


class OmniHTTPServer(ThreadingHTTPServer):
    """Loopback-only threaded HTTP server holding session, token, and path config."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(
        self,
        server_address: tuple[str, int],
        RequestHandlerClass: type[BaseHTTPRequestHandler],
        *,
        token: str | None = None,
        frontend_dir: Path | None = None,
        sessions_root: Path | None = None,
        presets_path: Path | None = None,
        default_output_dir: Path | None = None,
    ) -> None:
        self.token = token or secrets.token_urlsafe(32)
        self.output_locations: OrderedDict[str, Path] = OrderedDict()
        self.output_locations_lock = threading.Lock()
        self.jobs: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self.jobs_lock = threading.Lock()
        repo_root = Path(__file__).resolve().parent.parent
        self.frontend_dir = (frontend_dir or (repo_root / "frontend")).resolve()
        self._owns_sessions_root = sessions_root is None
        if sessions_root is None:
            self.sessions_root = Path(tempfile.mkdtemp(prefix="omniconvert_sessions_")).resolve()
        else:
            self.sessions_root = Path(sessions_root).resolve()
            self.sessions_root.mkdir(parents=True, exist_ok=True)
        self.presets_path = Path(presets_path) if presets_path is not None else (Path.home() / ".omniconvert" / "presets.json")
        self.default_output_dir = Path(default_output_dir) if default_output_dir is not None else (Path.cwd() / "omniconvert_out")
        _ensure_engines_loaded()
        super().__init__(server_address, RequestHandlerClass)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self._owns_sessions_root and self.sessions_root.exists():
                shutil.rmtree(self.sessions_root, ignore_errors=True)


class OmniRequestHandler(BaseHTTPRequestHandler):
    """HTTP request handler implementing OmniConvert REST API and static UI serving."""

    server: OmniHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload).encode("utf-8")
        self._send_bytes(
            status,
            body,
            "application/json; charset=utf-8",
            {"Cache-Control": "no-store"},
        )

    def _send_error_json(self, code: str, message: str, status: int | None = None) -> None:
        self._send_json(status if status is not None else _error_status(code), _error_payload(code, message))

    def _allowed_hosts(self) -> set[str]:
        port = self.server.server_port
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _allowed_origins(self) -> set[str]:
        port = self.server.server_port
        return {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _verify_token(self) -> None:
        provided = self.headers.get("X-Omni-Token") or ""
        if not provided or not secrets.compare_digest(provided, self.server.token):
            raise ConversionError("SAFETY_BLOCK", "Missing or invalid X-Omni-Token header")

    def _verify_post_security(self) -> None:
        self._verify_token()

        host = (self.headers.get("Host") or "").strip().lower()
        if host and host not in self._allowed_hosts():
            raise ConversionError("SAFETY_BLOCK", f"Disallowed Host header: {host}")

        origin = self.headers.get("Origin")
        if origin is not None:
            norm_origin = origin.strip().rstrip("/").lower()
            if norm_origin not in self._allowed_origins():
                raise ConversionError("SAFETY_BLOCK", f"Cross-origin request blocked: {origin}")

    def _read_body(self) -> bytes:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise ConversionError("INVALID_INPUT", "Missing Content-Length header")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ConversionError("INVALID_INPUT", "Invalid Content-Length header") from exc
        if length < 0 or length > MAX_UPLOAD_BYTES:
            raise ConversionError("INVALID_INPUT", f"Request body size out of bounds: {length}")
        return self.rfile.read(length)

    def _create_session_dirs(self) -> tuple[str, Path, Path]:
        session_id = uuid.uuid4().hex[:16]
        sess_dir = ensure_inside(self.server.sessions_root, self.server.sessions_root / session_id)
        in_dir = ensure_inside(sess_dir, sess_dir / "in")
        out_dir = ensure_inside(sess_dir, sess_dir / "out")
        in_dir.mkdir(parents=True, exist_ok=True)
        out_dir.mkdir(parents=True, exist_ok=True)
        return session_id, in_dir, out_dir

    def _extract_run_inputs(
        self,
        require_tool: bool = True,
    ) -> tuple[str, dict[str, Any], list[Path], str | None, Path | None, Path | None]:
        ctype = self.headers.get("Content-Type") or ""
        body = self._read_body()

        if ctype.lower().startswith("multipart/form-data"):
            fields, uploaded = _parse_multipart(ctype, body)
            tool_id = str(fields.get("tool_id") or "").strip()
            if require_tool and not tool_id:
                raise ConversionError("INVALID_INPUT", "Missing required field: tool_id")
            params = _parse_params_field(fields.get("params"))
            local_paths = [Path(p) for p in _parse_local_paths_field(fields.get("local_paths"))]

            session_id, in_dir, out_dir = self._create_session_dirs()
            saved_paths: list[Path] = []
            for idx, (_, raw_name, raw_bytes) in enumerate(uploaded, start=1):
                safe_name = _sanitize_upload_filename(raw_name, idx)
                dest = _unique_dest(in_dir, safe_name)
                dest.write_bytes(raw_bytes)
                saved_paths.append(dest)
            inputs = [*saved_paths, *local_paths]
            return tool_id, params, inputs, session_id, out_dir, in_dir

        payload = _parse_json_dict(body)
        tool_id = str(payload.get("tool_id") or "").strip()
        if require_tool and not tool_id:
            raise ConversionError("INVALID_INPUT", "Missing required field: tool_id")
        params = _parse_params_field(payload.get("params"))
        inputs = [Path(p) for p in _parse_local_paths_field(payload.get("local_paths"))]
        raw_out = payload.get("output_dir")
        out_dir = Path(str(raw_out)) if (raw_out is not None and str(raw_out).strip()) else None
        return tool_id, params, inputs, None, out_dir, None

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path
        try:
            if raw_path == "/api/health":
                self._handle_health()
                return
            if raw_path == "/api/tools":
                self._handle_tools(parsed.query)
                return
            if raw_path == "/api/presets":
                self._handle_get_presets()
                return
            if raw_path.startswith("/api/download/"):
                self._handle_download(raw_path)
                return
            if raw_path.startswith("/api/jobs/"):
                self._verify_token()
                self._handle_job_status(raw_path)
                return
            if raw_path.startswith("/api/"):
                self._send_error_json("NOT_FOUND", f"Unknown API endpoint: {raw_path}", HTTPStatus.NOT_FOUND)
                return
            self._handle_static(raw_path)
        except ConversionError as exc:
            self._send_error_json(exc.code, exc.message)
        except Exception as exc:
            self._send_error_json("INTERNAL_ERROR", str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        raw_path = parsed.path
        try:
            self._verify_post_security()
            if raw_path == "/api/inspect":
                self._handle_inspect()
                return
            if raw_path == "/api/run":
                self._handle_run()
                return
            if raw_path == "/api/batch":
                self._handle_batch()
                return
            if raw_path == "/api/jobs":
                self._handle_start_job()
                return
            if raw_path == "/api/show-output":
                self._handle_show_output()
                return
            if raw_path == "/api/presets":
                self._handle_post_presets()
                return
            self._send_error_json("NOT_FOUND", f"Unknown API endpoint: {raw_path}", HTTPStatus.NOT_FOUND)
        except ConversionError as exc:
            self._send_error_json(exc.code, exc.message)
        except Exception as exc:
            self._send_error_json("INTERNAL_ERROR", str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def _output_locations(self, outputs: list[str]) -> list[dict[str, str]]:
        if not hasattr(os, "startfile"):
            return []
        locations = []
        with self.server.output_locations_lock:
            for output in dict.fromkeys(outputs):
                try:
                    path = Path(output).resolve()
                    if not path.is_file():
                        continue
                except (OSError, RuntimeError):
                    continue
                output_id = secrets.token_urlsafe(18)
                self.server.output_locations[output_id] = path
                locations.append({"id": output_id, "folder": str(path.parent)})
            while len(self.server.output_locations) > 1024:
                self.server.output_locations.popitem(last=False)
        return locations

    def _handle_show_output(self) -> None:
        output_id = _parse_json_dict(self._read_body()).get("id")
        if not isinstance(output_id, str):
            raise ConversionError("INVALID_INPUT", "Select an output to show its folder.")
        with self.server.output_locations_lock:
            path = self.server.output_locations.get(output_id)
        if path is None or not path.is_file():
            raise ConversionError("NOT_FOUND", "This output is unavailable. Convert the file again to show its folder.")
        try:
            os.startfile(str(path.parent))
        except OSError as exc:
            raise ConversionError("INVALID_INPUT", "Windows could not open this folder.") from exc
        self._send_json(HTTPStatus.OK, {"ok": True})

    def _handle_health(self) -> None:
        ffmpeg_ok = find_binary("ffmpeg") is not None
        ffprobe_ok = find_binary("ffprobe") is not None
        sevenzip_ok = find_binary("7z") is not None
        brotli_ok = importlib.util.find_spec("brotli") is not None
        engines = {
            "python": True,
            "ffmpeg": ffmpeg_ok,
            "7z": sevenzip_ok,
            "woff2": brotli_ok,
        }
        capabilities = {
            **engines,
            "ffprobe": ffprobe_ok,
            "brotli": brotli_ok,
        }
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "engines": engines,
                "capabilities": capabilities,
                "python_version": platform.python_version(),
                "output_dir": str(self.server.default_output_dir),
            },
        )

    def _handle_tools(self, query_str: str) -> None:
        _ensure_engines_loaded()
        qs = urllib.parse.parse_qs(query_str)
        category = qs.get("category", [None])[0]
        query = qs.get("query", [""])[0]
        tools = list_tools(category=category, query=query)
        self._send_json(HTTPStatus.OK, {"ok": True, "count": len(tools), "tools": tools})

    def _handle_inspect(self) -> None:
        _ensure_engines_loaded()
        _, _, inputs, session_id, out_dir, _ = self._extract_run_inputs(require_tool=False)
        try:
            if not inputs:
                raise ConversionError("INVALID_INPUT", "Provide at least one file or local_path to inspect")
            items = [_inspect_single_file(p) for p in inputs]
            self._send_json(HTTPStatus.OK, {"ok": True, "count": len(items), "files": items})
        finally:
            self._cleanup_session(session_id, out_dir)

    def _cleanup_session(self, session_id: str | None, out_dir: Path | None) -> None:
        if session_id is not None and out_dir is not None:
            session_dir = out_dir.parent
            if session_dir.exists():
                shutil.rmtree(session_dir, ignore_errors=True)

    def _execute_run(
        self,
        tool_id: str,
        params: dict[str, Any],
        inputs: list[Path],
        session_id: str | None,
        out_dir: Path | None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            res = run_tool(tool_id, inputs, params, output_dir=out_dir)
            download_urls, downloads = _build_downloads(res.outputs, session_id, out_dir)
        except Exception:
            self._cleanup_session(session_id, out_dir)
            raise
        if session_id is not None and not download_urls:
            self._cleanup_session(session_id, out_dir)
            session_id = None
        return HTTPStatus.OK, {
            "ok": res.ok,
            "tool_id": res.tool_id,
            "session": session_id,
            "outputs": res.outputs,
            "download_urls": download_urls,
            "downloads": downloads,
            "output_locations": self._output_locations(res.outputs) if res.ok else [],
            "data": res.data,
            "duration_ms": res.duration_ms,
        }

    def _execute_batch(
        self,
        tool_id: str,
        params: dict[str, Any],
        inputs: list[Path],
        session_id: str | None,
        out_dir: Path | None,
    ) -> tuple[int, dict[str, Any]]:
        try:
            spec = get_tool(tool_id)

            if not inputs:
                if spec.accepts:
                    raise ConversionError("INVALID_INPUT", f"Tool '{tool_id}' requires at least one input")
                batches: list[list[Path]] = [[]]
            else:
                batches = [[p] for p in inputs]

            started = time.perf_counter()
            all_outputs: list[str] = []
            items: list[dict[str, Any]] = []
            errors: list[dict[str, str]] = []

            for batch_in in batches:
                label = str(batch_in[0].name if batch_in else "<params>")
                try:
                    res = run_tool(tool_id, batch_in, params, output_dir=out_dir)
                    item_urls, _ = _build_downloads(res.outputs, session_id, out_dir)
                    all_outputs.extend(res.outputs)
                    items.append(
                        {
                            "input": label,
                            "ok": res.ok,
                            "outputs": res.outputs,
                            "download_urls": item_urls,
                            "data": res.data,
                            "duration_ms": res.duration_ms,
                        }
                    )
                except ConversionError as exc:
                    err_rec = {"input": label, "code": exc.code, "message": exc.message}
                    errors.append(err_rec)
                    items.append({"input": label, "ok": False, "error": {"code": exc.code, "message": exc.message}})

            total_ms = int(round((time.perf_counter() - started) * 1000))
            download_urls, downloads = _build_downloads(all_outputs, session_id, out_dir)
        except Exception:
            self._cleanup_session(session_id, out_dir)
            raise

        succeeded = sum(1 for it in items if it.get("ok"))
        if succeeded == 0 and errors:
            self._cleanup_session(session_id, out_dir)
            first = errors[0]
            return _error_status(first["code"]), {
                "ok": False,
                "tool_id": tool_id,
                "session": None,
                "outputs": [],
                "download_urls": [],
                "downloads": [],
                "items": items,
                "errors": errors,
                "error": {"code": first["code"], "message": first["message"]},
                "duration_ms": total_ms,
            }

        if session_id is not None and not download_urls:
            self._cleanup_session(session_id, out_dir)
            session_id = None

        return HTTPStatus.OK, {
            "ok": True,
            "tool_id": tool_id,
            "session": session_id,
            "succeeded": succeeded,
            "failed": len(errors),
            "outputs": all_outputs,
            "download_urls": download_urls,
            "downloads": downloads,
            "output_locations": self._output_locations(all_outputs),
            "items": items,
            "errors": errors,
            "duration_ms": total_ms,
        }

    def _handle_run(self) -> None:
        _ensure_engines_loaded()
        tool_id, params, inputs, session_id, out_dir, _ = self._extract_run_inputs(require_tool=True)
        status, payload = self._execute_run(tool_id, params, inputs, session_id, out_dir)
        self._send_json(status, payload)

    def _handle_batch(self) -> None:
        _ensure_engines_loaded()
        tool_id, params, inputs, session_id, out_dir, _ = self._extract_run_inputs(require_tool=True)
        status, payload = self._execute_batch(tool_id, params, inputs, session_id, out_dir)
        self._send_json(status, payload)

    def _job_snapshot(self, job: dict[str, Any]) -> dict[str, Any]:
        elapsed_ms = int(round((time.perf_counter() - job["started"]) * 1000))
        if job["status"] != "running" and job.get("elapsed_ms") is not None:
            elapsed_ms = int(job["elapsed_ms"])
        payload = {
            "ok": True,
            "job_id": job["id"],
            "status": job["status"],
            "elapsed_ms": elapsed_ms,
            "tool_id": job["tool_id"],
        }
        if job["status"] != "running":
            payload["result"] = job.get("result")
            if job.get("error"):
                payload["ok"] = False
                payload["error"] = job["error"]
        return payload

    def _store_job(self, job: dict[str, Any]) -> None:
        with self.server.jobs_lock:
            self.server.jobs[job["id"]] = job
            while len(self.server.jobs) > 32:
                oldest_id, oldest = next(iter(self.server.jobs.items()))
                if oldest["status"] == "running":
                    break
                self.server.jobs.pop(oldest_id, None)

    def _run_conversion_job(
        self,
        job_id: str,
        batch: bool,
        tool_id: str,
        params: dict[str, Any],
        inputs: list[Path],
        session_id: str | None,
        out_dir: Path | None,
    ) -> None:
        started = time.perf_counter()
        try:
            if batch:
                status, result = self._execute_batch(tool_id, params, inputs, session_id, out_dir)
            else:
                status, result = self._execute_run(tool_id, params, inputs, session_id, out_dir)
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            if result.get("duration_ms") is None:
                result["duration_ms"] = elapsed_ms
            with self.server.jobs_lock:
                job = self.server.jobs.get(job_id)
                if job is None:
                    return
                job["elapsed_ms"] = elapsed_ms
                job["result"] = result
                job["http_status"] = status
                if result.get("ok") is False:
                    job["status"] = "error"
                    job["error"] = result.get("error") or {"code": "INTERNAL_ERROR", "message": "Conversion failed."}
                else:
                    job["status"] = "done"
        except ConversionError as exc:
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            with self.server.jobs_lock:
                job = self.server.jobs.get(job_id)
                if job is None:
                    return
                job["status"] = "error"
                job["elapsed_ms"] = elapsed_ms
                job["error"] = {"code": exc.code, "message": exc.message}
                job["result"] = {"ok": False, "error": job["error"], "duration_ms": elapsed_ms}
        except Exception as exc:
            elapsed_ms = int(round((time.perf_counter() - started) * 1000))
            with self.server.jobs_lock:
                job = self.server.jobs.get(job_id)
                if job is None:
                    return
                job["status"] = "error"
                job["elapsed_ms"] = elapsed_ms
                job["error"] = {"code": "INTERNAL_ERROR", "message": str(exc)}
                job["result"] = {"ok": False, "error": job["error"], "duration_ms": elapsed_ms}

    def _handle_start_job(self) -> None:
        _ensure_engines_loaded()
        tool_id, params, inputs, session_id, out_dir, _ = self._extract_run_inputs(require_tool=True)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        batch = query.get("batch", ["0"])[0].lower() in {"1", "true", "yes"}
        job_id = secrets.token_urlsafe(12)
        job = {
            "id": job_id,
            "status": "running",
            "started": time.perf_counter(),
            "elapsed_ms": 0,
            "tool_id": tool_id,
            "result": None,
            "error": None,
        }
        self._store_job(job)
        worker = threading.Thread(
            target=self._run_conversion_job,
            args=(job_id, batch, tool_id, params, inputs, session_id, out_dir),
            daemon=True,
        )
        worker.start()
        self._send_json(HTTPStatus.ACCEPTED, self._job_snapshot(job))

    def _handle_job_status(self, raw_path: str) -> None:
        job_id = urllib.parse.unquote(raw_path[len("/api/jobs/") :]).strip()
        if not job_id or "/" in job_id or "\\" in job_id:
            raise ConversionError("INVALID_INPUT", "Invalid conversion job id")
        with self.server.jobs_lock:
            job = self.server.jobs.get(job_id)
            snapshot = self._job_snapshot(job) if job is not None else None
        if snapshot is None:
            raise ConversionError("NOT_FOUND", "This conversion job is no longer available.")
        self._send_json(HTTPStatus.OK, snapshot)

    def _handle_get_presets(self) -> None:
        with _PRESETS_LOCK:
            raw_map = _read_presets_dict(self.server.presets_path)
        presets = _format_presets_list(raw_map)
        self._send_json(HTTPStatus.OK, {"ok": True, "presets": presets})

    def _handle_post_presets(self) -> None:
        payload = _parse_json_dict(self._read_body())
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ConversionError("INVALID_INPUT", "Preset name cannot be empty")
        action = str(payload.get("action") or "save").strip().lower()

        with _PRESETS_LOCK:
            presets = _read_presets_dict(self.server.presets_path)
            if action == "delete":
                if name not in presets:
                    raise ConversionError("INVALID_INPUT", f"Unknown preset: {name}")
                del presets[name]
                _atomic_write_json(self.server.presets_path, presets)
                self._send_json(HTTPStatus.OK, {"ok": True, "deleted": name, "presets": _format_presets_list(presets)})
                return

            tool_id = str(payload.get("tool_id") or "util_pipeline").strip()
            params = _parse_params_field(payload.get("params"))
            pipeline_steps = _extract_pipeline_steps(payload, params) if tool_id == "util_pipeline" else None
            if pipeline_steps is not None:
                presets[name] = pipeline_steps
            else:
                entry: dict[str, Any] = {"name": name, "tool_id": tool_id, "params": params}
                if "steps" in payload:
                    entry["steps"] = payload["steps"]
                presets[name] = entry

            _atomic_write_json(self.server.presets_path, presets)
            formatted = _format_presets_list(presets)
        saved = next((p for p in formatted if p["id"] == name), None)
        self._send_json(HTTPStatus.OK, {"ok": True, "preset": saved, "presets": formatted})

    def _handle_download(self, raw_path: str) -> None:
        rest = raw_path[len("/api/download/") :]
        if "/" not in rest:
            raise ConversionError("SAFETY_BLOCK", "Invalid download path")
        raw_session, raw_rel = rest.split("/", 1)
        session_id = urllib.parse.unquote(raw_session)
        if not _SESSION_RE.fullmatch(session_id):
            raise ConversionError("SAFETY_BLOCK", f"Invalid session id: {session_id!r}")

        if "\\" in raw_rel or "\x00" in raw_rel:
            raise ConversionError("SAFETY_BLOCK", "Unsafe path characters in download path")
        raw_segments = [s for s in raw_rel.split("/") if s != ""]
        if not raw_segments:
            raise ConversionError("SAFETY_BLOCK", "Missing download filename")

        rel_parts: list[str] = []
        for seg in raw_segments:
            if seg in (".", ".."):
                raise ConversionError("SAFETY_BLOCK", "Path traversal is forbidden")
            decoded = urllib.parse.unquote(seg)
            if not decoded or decoded in (".", "..") or "/" in decoded or "\\" in decoded or "\x00" in decoded:
                raise ConversionError("SAFETY_BLOCK", "Unsafe segment in download path")
            rel_parts.append(decoded)

        sess_dir = ensure_inside(self.server.sessions_root, self.server.sessions_root / session_id)
        out_root = ensure_inside(sess_dir, sess_dir / "out")
        if _has_symlink_component(self.server.sessions_root, out_root):
            raise ConversionError("SAFETY_BLOCK", "Symlinks are forbidden in session directory")

        cand = out_root.joinpath(*rel_parts)
        if _has_symlink_component(out_root, cand):
            raise ConversionError("SAFETY_BLOCK", "Symlink download is forbidden")
        resolved = ensure_inside(out_root, cand)
        if not resolved.is_file():
            self._send_error_json("NOT_FOUND", f"Output file not found: {'/'.join(rel_parts)}", HTTPStatus.NOT_FOUND)
            return

        data = resolved.read_bytes()
        safe_disp_name = resolved.name.replace('"', "_")
        ascii_name = safe_disp_name.encode("ascii", "replace").decode("ascii").replace("?", "_")
        encoded_name = urllib.parse.quote(safe_disp_name)
        self._send_bytes(
            HTTPStatus.OK,
            data,
            _guess_mime(resolved),
            {
                "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded_name}",
                "Cache-Control": "no-store",
            },
        )

    def _handle_static(self, raw_path: str) -> None:
        if "\\" in raw_path or "\x00" in raw_path:
            raise ConversionError("SAFETY_BLOCK", "Invalid static path")
        trimmed = raw_path.lstrip("/")
        if not trimmed or trimmed == "index.html":
            index_path = ensure_inside(self.server.frontend_dir, self.server.frontend_dir / "index.html")
            if not index_path.is_file():
                self._send_error_json("NOT_FOUND", "index.html not found", HTTPStatus.NOT_FOUND)
                return
            html = index_path.read_text(encoding="utf-8").replace("__OMNI_TOKEN__", self.server.token)
            self._send_bytes(
                HTTPStatus.OK,
                html.encode("utf-8"),
                "text/html; charset=utf-8",
                {"Cache-Control": "no-store"},
            )
            return

        raw_segments = [s for s in trimmed.split("/") if s != ""]
        parts: list[str] = []
        for seg in raw_segments:
            if seg in (".", ".."):
                raise ConversionError("SAFETY_BLOCK", "Path traversal is forbidden")
            decoded = urllib.parse.unquote(seg)
            if not decoded or decoded in (".", "..") or "/" in decoded or "\\" in decoded or "\x00" in decoded:
                raise ConversionError("SAFETY_BLOCK", "Unsafe static path segment")
            parts.append(decoded)

        cand = self.server.frontend_dir.joinpath(*parts)
        if _has_symlink_component(self.server.frontend_dir, cand):
            raise ConversionError("SAFETY_BLOCK", "Symlinks are forbidden in static assets")
        resolved = ensure_inside(self.server.frontend_dir, cand)
        if not resolved.is_file():
            self._send_error_json("NOT_FOUND", f"Asset not found: {raw_path}", HTTPStatus.NOT_FOUND)
            return
        self._send_bytes(HTTPStatus.OK, resolved.read_bytes(), _guess_mime(resolved))


def create_server(
    port: int = DEFAULT_PORT,
    *,
    token: str | None = None,
    frontend_dir: Path | None = None,
    sessions_root: Path | None = None,
    presets_path: Path | None = None,
    default_output_dir: Path | None = None,
) -> OmniHTTPServer:
    """Create a loopback-bound OmniHTTPServer on 127.0.0.1."""
    return OmniHTTPServer(
        (DEFAULT_HOST, port),
        OmniRequestHandler,
        token=token,
        frontend_dir=frontend_dir,
        sessions_root=sessions_root,
        presets_path=presets_path,
        default_output_dir=default_output_dir,
    )


def serve(port: int = DEFAULT_PORT, open_browser: bool = True) -> int:
    """Run the local OmniConvert web studio server until interrupted."""
    import webbrowser

    httpd = create_server(port=port)
    url = f"http://{DEFAULT_HOST}:{httpd.server_port}/"
    print(f"OmniConvert Studio listening on {url}", flush=True)
    if open_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down OmniConvert Studio...", flush=True)
    finally:
        httpd.shutdown()
        httpd.server_close()
    return 0
