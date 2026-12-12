"""Subtitle conversion and timing adjustment shared by desktop and Android."""

from pathlib import Path
from tempfile import TemporaryDirectory

from omniconvert.models import ConversionError, JobResult, ParamSpec, ToolSpec, safe_out_path
from omniconvert.registry import register_tool


def _convert(inputs, params, out_dir):
    try:
        import pysubs2
    except ImportError as exc:
        raise ConversionError("MISSING_ENGINE", "Subtitle tools require pysubs2.") from exc

    source = inputs[0]
    input_format = source.suffix.lower().removeprefix(".")
    format_name = params["format"]
    shift_ms = params["shift_ms"]
    try:
        subtitles = pysubs2.load(str(source), encoding="utf-8-sig", format_=input_format)
    except (UnicodeError, ValueError, pysubs2.Pysubs2Error) as exc:
        raise ConversionError("INVALID_INPUT", f"Could not read the subtitle file: {exc}") from exc

    kept = []
    for event in subtitles:
        event.start = max(0, event.start + shift_ms)
        event.end += shift_ms
        if event.end > event.start:
            kept.append(event)
    if not kept:
        raise ConversionError("INVALID_INPUT", "No timed cues remain after the shift.")
    subtitles.events = kept

    dest = safe_out_path(source, out_dir, f".{format_name}", "_shifted" if shift_ms else "_converted")
    with TemporaryDirectory(dir=dest.parent) as work:
        staged = Path(work) / f"subtitles.{format_name}"
        subtitles.save(str(staged), encoding="utf-8", format_=format_name)
        staged.replace(dest)
    return JobResult(True, "sub_convert", [str(dest)], {"cues": len(kept), "shift_ms": shift_ms})


_TOOL = ToolSpec(
    "sub_convert", "SUB", "Convert or Shift Subtitles",
    "Convert SRT, VTT, or ASS subtitles and move cue timing earlier or later.",
    "pysubs2", (".srt", ".vtt", ".ass"),
    (
        ParamSpec("format", "Output format", "choice", "srt", choices=("srt", "vtt", "ass")),
        ParamSpec("shift_ms", "Timing shift (ms)", "int", 0, min_val=-86400000, max_val=86400000),
    ),
    _convert,
)


def register_subtitles() -> ToolSpec:
    return register_tool(_TOOL)


register_subtitles()
