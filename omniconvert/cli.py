"""Command-line interface for OmniConvert."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Sequence

from omniconvert.models import ConversionError
from omniconvert.registry import get_tool, list_tools, load_all_engines, run_tool
from omniconvert.server import DEFAULT_PORT, serve


def _parse_kv_params(raw_params: list[str] | None) -> dict[str, Any]:
    parsed: dict[str, Any] = {}
    for item in raw_params or []:
        if "=" not in item:
            raise ConversionError("INVALID_INPUT", f"Parameter must be in key=value format, got: {item!r}")
        key, val = item.split("=", 1)
        key = key.strip()
        if not key:
            raise ConversionError("INVALID_INPUT", f"Empty parameter name in: {item!r}")
        parsed[key] = val
    return parsed


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omniconvert",
        description="OmniConvert offline multi-format conversion studio and CLI",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="List available conversion tools")
    p_list.add_argument("--category", default=None, help="Filter by category (IMG, PDF, DATA, VID, AUD, ARC, SEC)")
    p_list.add_argument("--query", default="", help="Filter tools by search keyword")
    p_list.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_insp = sub.add_parser("inspect", help="Inspect a tool schema and parameters")
    p_insp.add_argument("tool_id", help="Tool ID to inspect")
    p_insp.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_run = sub.add_parser("run", help="Run a conversion or utility tool")
    p_run.add_argument("tool_id", help="Tool ID to execute")
    p_run.add_argument("inputs", nargs="*", help="Input file(s) or directory paths")
    p_run.add_argument("--param", action="append", default=[], metavar="k=v", help="Tool parameter override (repeatable)")
    p_run.add_argument("--out", default=None, metavar="DIR", help="Output directory")
    p_run.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    p_serve = sub.add_parser("serve", help="Start the local OmniConvert web UI server")
    p_serve.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"Loopback port (default: {DEFAULT_PORT})")
    p_serve.add_argument("--no-open", action="store_true", help="Do not automatically open a browser tab")

    return parser


def _cmd_list(args: argparse.Namespace) -> int:
    load_all_engines()
    tools = list_tools(category=args.category, query=args.query)
    if args.as_json:
        print(json.dumps({"ok": True, "count": len(tools), "tools": tools}, indent=2))
        return 0
    print(f"OmniConvert tools ({len(tools)}):")
    for t in tools:
        print(f"  {t['id']:<22} [{t['category']}] {t['name']} - {t['description']}")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    load_all_engines()
    spec = get_tool(args.tool_id)
    payload = {
        "id": spec.id,
        "category": spec.category,
        "name": spec.name,
        "description": spec.description,
        "engine": spec.engine,
        "accepts": list(spec.accepts),
        "multi_input": spec.multi_input,
        "params": [p.to_dict() for p in spec.params],
    }
    if args.as_json:
        print(json.dumps({"ok": True, "tool": payload}, indent=2))
        return 0
    print(f"{spec.id} ({spec.category}) - {spec.name}")
    print(f"  Description: {spec.description}")
    print(f"  Engine:      {spec.engine}")
    print(f"  Accepts:     {', '.join(spec.accepts) if spec.accepts else '(none / optional)'}")
    print(f"  Multi-input: {spec.multi_input}")
    if spec.params:
        print("  Parameters:")
        for p in spec.params:
            extra = f" choices={list(p.choices)}" if p.choices else ""
            if p.min_val is not None or p.max_val is not None:
                extra += f" range=[{p.min_val}, {p.max_val}]"
            print(f"    --param {p.name}=<{p.kind}> (default={p.default!r}{extra})  {p.help}")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    load_all_engines()
    params = _parse_kv_params(args.param)
    res = run_tool(args.tool_id, list(args.inputs), params, output_dir=args.out)
    payload = {
        "ok": res.ok,
        "tool_id": res.tool_id,
        "outputs": res.outputs,
        "data": res.data,
        "duration_ms": res.duration_ms,
    }
    if args.as_json:
        print(json.dumps(payload, indent=2))
        return 0 if res.ok else 1
    print(f"{res.tool_id}: {'OK' if res.ok else 'FAILED'} ({res.duration_ms} ms)")
    for out in res.outputs:
        print(f"  output: {out}")
    if res.data:
        print(f"  data: {json.dumps(res.data)}")
    return 0 if res.ok else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    as_json = bool(getattr(args, "as_json", False))
    try:
        if args.command == "list":
            return _cmd_list(args)
        if args.command == "inspect":
            return _cmd_inspect(args)
        if args.command == "run":
            return _cmd_run(args)
        if args.command == "serve":
            return serve(port=args.port, open_browser=not args.no_open)
        parser.print_help()
        return 2
    except ConversionError as exc:
        if as_json:
            print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, indent=2))
        else:
            print(f"Error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
