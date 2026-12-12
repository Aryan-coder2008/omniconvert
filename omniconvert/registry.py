"""Central tool registry, param validation/merging, and dynamic engine loader."""

from __future__ import annotations

import importlib
import pkgutil
import time
from pathlib import Path
from typing import Any, Iterable

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    parse_bool,
    parse_float,
    parse_int,
    require_valid_file,
)

TOOLS: dict[str, ToolSpec] = {}
_DIR_ACCEPTS = frozenset({"dir", "directory", "folder"})


def register_tool(spec: ToolSpec) -> ToolSpec:
    """Register a single ToolSpec in the central registry."""
    TOOLS[spec.id] = spec
    return spec


def register_many(specs: Iterable[ToolSpec]) -> list[ToolSpec]:
    """Register multiple ToolSpecs in order."""
    registered: list[ToolSpec] = []
    for spec in specs:
        registered.append(register_tool(spec))
    return registered


def get_tool(tool_id: str) -> ToolSpec:
    """Look up a registered tool by ID or raise UNSUPPORTED_FORMAT."""
    if tool_id not in TOOLS:
        raise ConversionError("UNSUPPORTED_FORMAT", f"Unknown tool: {tool_id}")
    return TOOLS[tool_id]


def list_tools(category: str | None = None, query: str = "") -> list[dict[str, Any]]:
    """Return JSON-serializable tool metadata filtered by optional category and search query."""
    cat = category.strip().lower() if category else ""
    q = query.strip().lower()
    items: list[dict[str, Any]] = []
    for spec in TOOLS.values():
        if cat and spec.category.lower() != cat:
            continue
        if q:
            haystack = " ".join(
                (spec.id, spec.category, spec.name, spec.description, spec.engine, *spec.accepts)
            ).lower()
            if q not in haystack:
                continue
        items.append(
            {
                "id": spec.id,
                "category": spec.category,
                "name": spec.name,
                "description": spec.description,
                "engine": spec.engine,
                "accepts": list(spec.accepts),
                "multi_input": spec.multi_input,
                "params": [p.to_dict() for p in spec.params],
            }
        )
    return items


def _coerce_param(spec: ParamSpec, value: Any) -> Any:
    if value in (None, "") and spec.default is None:
        return None
    if spec.kind == "bool":
        return parse_bool(value)
    if spec.kind == "int":
        return parse_int(value, spec.name, spec.min_val, spec.max_val)
    if spec.kind == "float":
        return parse_float(value, spec.name, spec.min_val, spec.max_val)
    if spec.kind == "choice" and spec.choices and value not in spec.choices:
        raise ConversionError(
            "INVALID_INPUT",
            f"Parameter '{spec.name}' must be one of {spec.choices}, got {value!r}",
        )
    if spec.kind in ("str", "text", "password"):
        return "" if value is None else str(value)
    return value


def _merge_params(spec: ToolSpec, raw: dict[str, Any] | None) -> dict[str, Any]:
    merged: dict[str, Any] = {p.name: p.default for p in spec.params}
    if raw:
        merged.update(raw)
    param_map = {p.name: p for p in spec.params}
    for name, param_spec in param_map.items():
        merged[name] = _coerce_param(param_spec, merged[name])
    return merged


def _to_path(raw: Path | str) -> Path:
    if isinstance(raw, str) and not raw.strip():
        raise ConversionError("INVALID_INPUT", "Input path cannot be empty")
    return Path(raw)


def _validate_input_path(p: Path, accepts: tuple[str, ...]) -> Path:
    accept_set = {a.lower() for a in accepts}
    allows_dir = bool(accept_set & _DIR_ACCEPTS)
    only_dir = bool(accepts) and accept_set <= _DIR_ACCEPTS
    if allows_dir:
        if not p.exists():
            raise ConversionError("INVALID_INPUT", f"Input path does not exist: {p}")
        if p.is_dir():
            return p
        if only_dir:
            raise ConversionError("INVALID_INPUT", f"Input path must be a directory: {p}")
    return require_valid_file(p)


def run_tool(
    tool_id: str,
    inputs: list[Path | str] | Path | str | None,
    params: dict[str, Any] | None = None,
    output_dir: Path | str | None = None,
) -> JobResult:
    """Validate inputs and params, execute the tool runner, and record duration_ms."""
    spec = get_tool(tool_id)
    if inputs is None:
        in_paths: list[Path] = []
    elif isinstance(inputs, (str, Path)):
        in_paths = [_to_path(inputs)]
    else:
        in_paths = [_to_path(p) for p in inputs]

    if spec.accepts:
        if not in_paths:
            raise ConversionError("INVALID_INPUT", f"Tool '{tool_id}' requires at least one input")
        if not spec.multi_input and len(in_paths) > 1:
            raise ConversionError("INVALID_INPUT", f"Tool '{tool_id}' accepts only one input")
        in_paths = [_validate_input_path(p, spec.accepts) for p in in_paths]
    elif in_paths:
        in_paths = [_validate_input_path(p, spec.accepts) for p in in_paths]

    merged_params = _merge_params(spec, params)
    out_dir = Path(output_dir) if (output_dir is not None and str(output_dir).strip()) else None

    started = time.perf_counter()
    result = spec.runner(in_paths, merged_params, out_dir)
    result.duration_ms = int(round((time.perf_counter() - started) * 1000))
    if not result.tool_id:
        result.tool_id = tool_id
    return result


def load_all_engines() -> list[str]:
    """Import all omniconvert.engines.* modules on demand; returns empty list if absent."""
    importlib.invalidate_caches()
    try:
        engines_pkg = importlib.import_module("omniconvert.engines")
    except ModuleNotFoundError as exc:
        if exc.name in ("omniconvert.engines", "engines"):
            return []
        raise

    loaded: list[str] = []
    for mod_info in sorted(pkgutil.iter_modules(engines_pkg.__path__, f"{engines_pkg.__name__}."), key=lambda m: m.name):
        leaf = mod_info.name.rsplit(".", 1)[-1]
        if leaf.startswith("_"):
            continue
        module = importlib.import_module(mod_info.name)
        register_engine = getattr(module, f"register_{leaf}", None)
        if register_engine is not None:
            register_engine()
        loaded.append(mod_info.name)
    return loaded
