"""External CLI binary lookup and safe subprocess runner."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from omniconvert.models import ConversionError


def _exe_name(name: str) -> str:
    if sys.platform == "win32" and not name.lower().endswith(".exe"):
        return f"{name}.exe"
    return name


def find_binary(name: str) -> str | None:
    """Locate an external binary in ./bin, PATH, or common Windows install paths."""
    if not name:
        return None
    exe = _exe_name(name)
    repo_root = Path(__file__).resolve().parent.parent

    # Bundled binaries next to the app take priority over PATH. Do not search the
    # current working directory, which may contain an untrusted ffmpeg.exe.
    local = repo_root / "bin" / exe
    if local.is_file():
        return str(local.resolve())

    found = shutil.which(name) or (shutil.which(exe) if exe != name else None)
    if found:
        return found

    if sys.platform != "win32":
        return None

    local_app = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    prog_files = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    ]
    stem = Path(exe).stem.lower()
    candidates = [
        local_app / "Microsoft" / "WinGet" / "Links" / exe,
        local_app / "Microsoft" / "WindowsApps" / exe,
        Path.home() / "scoop" / "shims" / exe,
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "chocolatey" / "bin" / exe,
    ]
    for pf in prog_files:
        candidates.extend([
            pf / stem / exe,
            pf / stem / "bin" / exe,
            pf / "7-Zip" / exe,
            pf / "NanaZip" / exe,
            pf / "ffmpeg" / "bin" / exe,
            pf / "FFmpeg" / "bin" / exe,
            pf / "LibreOffice" / "program" / exe,
            pf / "Calibre2" / exe,
        ])
    for cand in candidates:
        if cand.is_file():
            return str(cand)

    pkg_root = local_app / "Microsoft" / "WinGet" / "Packages"
    if pkg_root.is_dir():
        for pattern in (f"*{stem}*/*/{exe}", f"*{stem}*/*/bin/{exe}", f"*{stem}*/*/*/{exe}", f"*/*/{exe}"):
            for match in pkg_root.glob(pattern):
                if match.is_file():
                    return str(match)
    return None


def _decode_stream(data: bytes | str | None) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace").strip()
    return data.strip()


def run_cmd(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess:
    """Execute an external command hidden on Windows, raising ConversionError on failure."""
    if not args:
        raise ConversionError("INVALID_INPUT", "Command arguments cannot be empty")

    cmd0 = args[0]
    cmd_path = Path(cmd0)
    if cmd_path.is_absolute():
        if not cmd_path.is_file():
            raise ConversionError("MISSING_ENGINE", f"Required binary not found: {cmd0}")
        exe_path = str(cmd_path)
    elif cmd_path.parent != Path(".") and cmd_path.is_file():
        exe_path = str(cmd_path)
    else:
        resolved = find_binary(cmd0)
        if resolved is None:
            raise ConversionError("MISSING_ENGINE", f"Required binary not found: {cmd0}")
        exe_path = resolved

    kwargs: dict[str, Any] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    try:
        proc = subprocess.run([exe_path, *args[1:]], **kwargs)
    except FileNotFoundError as exc:
        raise ConversionError("MISSING_ENGINE", f"Required binary not found: {cmd0}") from exc
    except subprocess.TimeoutExpired as exc:
        detail = _decode_stream(exc.stderr) or _decode_stream(exc.output) or "timed out"
        raise ConversionError("INVALID_INPUT", f"Command timed out after {timeout}s: {detail}") from exc

    if proc.returncode != 0:
        detail = _decode_stream(proc.stderr) or _decode_stream(proc.stdout) or f"exit code {proc.returncode}"
        raise ConversionError(
            "INVALID_INPUT",
            f"Command '{Path(exe_path).name}' failed ({proc.returncode}): {detail}",
        )
    return proc
