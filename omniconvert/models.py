"""Core data models, path safety guards, and parameter parsers."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


class ConversionError(Exception):
    """Domain error with structured code and human-readable message."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ParamSpec:
    """Schema for a configurable tool parameter."""

    name: str
    label: str
    kind: str
    default: Any
    choices: tuple = ()
    min_val: int | float | None = None
    max_val: int | float | None = None
    help: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
            "choices": list(self.choices),
            "min_val": self.min_val,
            "max_val": self.max_val,
            "help": self.help,
        }


@dataclass
class JobResult:
    """Outcome produced by running a tool."""

    ok: bool
    tool_id: str
    outputs: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    duration_ms: int = 0


@dataclass(frozen=True)
class ToolSpec:
    """Definition of a registered conversion or inspection tool."""

    id: str
    category: str
    name: str
    description: str
    engine: str
    accepts: tuple[str, ...]
    params: tuple[ParamSpec, ...]
    runner: Callable[..., JobResult]
    multi_input: bool = False


def ensure_inside(root: Path, candidate: Path) -> Path:
    """Resolve symlinks/segments and block paths escaping root."""
    root_res = Path(root).resolve(strict=False)
    cand_res = Path(candidate).resolve(strict=False)
    if not cand_res.is_relative_to(root_res):
        raise ConversionError("SAFETY_BLOCK", f"Path escapes root '{root_res}': {candidate}")
    return cand_res


def safe_out_path(
    src: Path,
    output_dir: Path | None,
    ext: str | None = None,
    suffix: str = "",
    overwrite: bool = False,
) -> Path:
    """Compute a collision-safe output path that stays inside output_dir and avoids overwriting src."""
    if any(sep in part for part in (suffix, ext or "") for sep in ("/", "\\")):
        raise ConversionError("SAFETY_BLOCK", "Path separators are not allowed in output suffix or extension")

    src_path = Path(src)
    src_res = src_path.resolve(strict=False)
    out_dir = Path(output_dir) if output_dir is not None else src_path.parent / "omniconvert_out"
    out_dir.mkdir(parents=True, exist_ok=True)

    if ext is None:
        out_ext = src_path.suffix
    elif ext == "" or ext.startswith("."):
        out_ext = ext
    else:
        out_ext = f".{ext}"

    stem = f"{src_path.stem}{suffix}"
    cand = ensure_inside(out_dir, out_dir / f"{stem}{out_ext}")
    if not overwrite and (cand.exists() or cand.is_symlink() or cand == src_res):
        for i in range(1, 10_000):  # shortcut: 9999 collision suffixes, switch to uuid suffix if exceeded
            cand = ensure_inside(out_dir, out_dir / f"{stem}_{i}{out_ext}")
            if not (cand.exists() or cand.is_symlink() or cand == src_res):
                return cand
        raise ConversionError("INVALID_INPUT", f"Too many filename collisions in {out_dir}")
    return cand


def require_valid_file(path: Path) -> Path:
    """Ensure path points to an existing non-empty file."""
    p = Path(path)
    if not p.exists():
        raise ConversionError("INVALID_INPUT", f"Input file does not exist: {p}")
    if not p.is_file():
        raise ConversionError("INVALID_INPUT", f"Input path is not a file: {p}")
    if p.stat().st_size <= 0:
        raise ConversionError("INVALID_INPUT", f"Input file is empty (0 bytes): {p}")
    return p


def _check_bounds(val: int | float, name: str, lo: int | float | None, hi: int | float | None) -> None:
    if lo is not None and val < lo:
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be >= {lo}, got {val}")
    if hi is not None and val > hi:
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be <= {hi}, got {val}")


def parse_bool(v: Any) -> bool:
    """Parse strict boolean values from bool, 0/1, or standard strings."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "1", "yes", "on", "y"):
            return True
        if s in ("false", "0", "no", "off", "n"):
            return False
    raise ConversionError("INVALID_INPUT", f"Invalid boolean value: {v!r}")


def parse_int(v: Any, name: str, lo: int | float | None = None, hi: int | float | None = None) -> int:
    """Parse an integer (rejecting booleans and non-integral floats) within optional bounds."""
    if isinstance(v, bool):
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be an integer, got bool")
    if isinstance(v, float):
        if not math.isfinite(v) or not v.is_integer():
            raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be an integer, got {v!r}")
        val = int(v)
    elif isinstance(v, int):
        val = v
    elif isinstance(v, str):
        try:
            val = int(v.strip())
        except ValueError as exc:
            raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be an integer, got {v!r}") from exc
    else:
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be an integer, got {v!r}")
    _check_bounds(val, name, lo, hi)
    return val


def parse_float(v: Any, name: str, lo: int | float | None = None, hi: int | float | None = None) -> float:
    """Parse a finite float (rejecting booleans/NaN/Inf) within optional bounds."""
    if isinstance(v, bool):
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be a number, got bool")
    try:
        val = float(v.strip() if isinstance(v, str) else v)
    except (TypeError, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be a number, got {v!r}") from exc
    if not math.isfinite(val):
        raise ConversionError("INVALID_INPUT", f"Parameter '{name}' must be finite, got {v!r}")
    _check_bounds(val, name, lo, hi)
    return val
