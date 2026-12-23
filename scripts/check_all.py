"""End-to-end repository verification script for OmniConvert."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VALIDATE_TOKENS_SCRIPT = Path(
    os.environ.get(
        "OMNI_VALIDATE_TOKENS",
        r"C:\Users\LENOVO\.gemini\config\skills\design-system\scripts\validate-tokens.cjs",
    )
)
EXPECTED_TOTAL_TOOLS = 94
EXPECTED_CATEGORIES = {
    "IMG": 19,
    "PDF": 21,
    "DATA": 15,
    "VID": 10,
    "AUD": 8,
    "ARC": 7,
    "SEC": 10,
    "SUB": 2,
    "BOOK": 2,
}


def _run_step(label: str, cmd: list[str], cwd: Path = REPO_ROOT) -> subprocess.CompletedProcess[str]:
    print(f"\n==> {label}")
    print(f"    $ {' '.join(cmd)}")
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.stdout:
        print(proc.stdout.rstrip())
    if proc.stderr:
        print(proc.stderr.rstrip(), file=sys.stderr)
    if proc.returncode != 0:
        raise RuntimeError(f"Step failed ({proc.returncode}): {label}")
    return proc


def check_unittests() -> None:
    _run_step(
        "1. Full unittest suite",
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
    )


def check_registry_and_cli() -> None:
    print("\n==> 2. Registry completeness (94 tools, 0 duplicate IDs) & CLI smoke checks")
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    import omniconvert.registry as reg

    # Reload cleanly with a duplicate-detecting wrapper on register_tool.
    reg.TOOLS.clear()
    seen_ids: list[str] = []
    orig_register = reg.register_tool

    def _tracking_register(spec):
        if spec.id in seen_ids:
            raise AssertionError(f"Duplicate tool ID registered: {spec.id}")
        seen_ids.append(spec.id)
        return orig_register(spec)

    # Clear already-imported engine modules if any, so load_all_engines re-registers cleanly.
    for mod_name in [m for m in list(sys.modules) if m.startswith("omniconvert.engines.")]:
        del sys.modules[mod_name]

    reg.register_tool = _tracking_register
    try:
        loaded = reg.load_all_engines()
    finally:
        reg.register_tool = orig_register

    print(f"    Loaded engine modules ({len(loaded)}): {', '.join(loaded)}")
    if len(seen_ids) != EXPECTED_TOTAL_TOOLS or len(reg.TOOLS) != EXPECTED_TOTAL_TOOLS:
        raise AssertionError(
            f"Expected {EXPECTED_TOTAL_TOOLS} tools, got seen={len(seen_ids)}, registered={len(reg.TOOLS)}"
        )

    cat_counts: dict[str, int] = {}
    for spec in reg.TOOLS.values():
        cat_counts[spec.category] = cat_counts.get(spec.category, 0) + 1
    if cat_counts != EXPECTED_CATEGORIES:
        raise AssertionError(f"Category mismatch: expected {EXPECTED_CATEGORIES}, got {cat_counts}")
    print(f"    Verified {len(reg.TOOLS)} unique tools across categories: {cat_counts}")

    list_proc = _run_step("CLI smoke: list --json", [sys.executable, "-m", "omniconvert", "list", "--json"])
    list_data = json.loads(list_proc.stdout)
    if not list_data.get("ok") or list_data.get("count") != EXPECTED_TOTAL_TOOLS:
        raise AssertionError(f"CLI list returned unexpected count: {list_data.get('count')}")

    insp_proc = _run_step("CLI smoke: inspect img_convert --json", [sys.executable, "-m", "omniconvert", "inspect", "img_convert", "--json"])
    insp_data = json.loads(insp_proc.stdout)
    if not insp_data.get("ok") or insp_data.get("tool", {}).get("id") != "img_convert":
        raise AssertionError("CLI inspect failed for img_convert")

    run_proc = _run_step(
        "CLI smoke: run util_encode --json",
        [sys.executable, "-m", "omniconvert", "run", "util_encode", "--param", "text=omniconvert", "--param", "codec=base64", "--json"],
    )
    run_data = json.loads(run_proc.stdout)
    if not run_data.get("ok") or run_data.get("data", {}).get("result") != "b21uaWNvbnZlcnQ=":
        raise AssertionError(f"CLI run util_encode returned unexpected payload: {run_data}")


def check_design_tokens() -> None:
    node = shutil.which("node")
    if not node:
        raise RuntimeError("Node.js executable not found in PATH")
    if not VALIDATE_TOKENS_SCRIPT.is_file():
        raise RuntimeError(f"Token validator script not found: {VALIDATE_TOKENS_SCRIPT}")
    _run_step(
        "3. Design token validation",
        [node, str(VALIDATE_TOKENS_SCRIPT), "--dir", "frontend"],
    )


def check_zero_em_dash() -> None:
    print("\n==> 4. Zero em-dash (\\u2014) check across frontend/ and design-system/")
    checked = 0
    offenders: list[str] = []
    for folder in (REPO_ROOT / "frontend", REPO_ROOT / "design-system"):
        if not folder.exists():
            raise RuntimeError(f"Expected directory missing: {folder}")
        for file_path in sorted(folder.rglob("*")):
            if not file_path.is_file():
                continue
            checked += 1
            text = file_path.read_text(encoding="utf-8")
            if "\u2014" in text:
                offenders.append(str(file_path.relative_to(REPO_ROOT)))
    if offenders:
        raise AssertionError(f"Found em-dash (\\u2014) in: {', '.join(offenders)}")
    print(f"    PASS: 0 em-dashes across {checked} files in frontend/ and design-system/")


def main() -> int:
    try:
        check_unittests()
        check_registry_and_cli()
        check_design_tokens()
        check_zero_em_dash()
    except Exception as exc:
        print(f"\nCHECK FAILED: {exc}", file=sys.stderr)
        return 1
    print("\nALL CHECKS PASSED (unittest + 94 tools/CLI + validate-tokens + zero em-dash).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
