"""Video (10) and Audio (8) offline media engine powered by FFmpeg, FFprobe, SciPy, and Pillow."""

from __future__ import annotations

import json
import math
import re
import shutil
import tempfile
import uuid
import wave
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import numpy as np
from PIL import Image, ImageDraw
from scipy.signal import spectrogram

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    require_valid_file,
    safe_out_path,
)
from omniconvert.registry import register_many
from omniconvert.tools_external import find_binary, run_cmd

VIDEO_ACCEPTS = (".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv", ".ts", ".m4v", ".wmv", ".mpg", ".mpeg")
AUDIO_ACCEPTS = (".mp3", ".wav", ".flac", ".ogg", ".aac", ".m4a", ".opus", ".wma", ".aiff")

_TS_RE = re.compile(r"^(?:\d+(?:\.\d+)?|\d{1,2}:\d{2}(?:\.\d+)?|\d+:\d{2}:\d{2}(?:\.\d+)?)$")
_HEX_RE = re.compile(r"^#?[0-9a-fA-F]{6}$")

# (vcodec, acodec, extra_vargs, extra_aargs)
_VID_CODECS: dict[str, tuple[str, str, tuple[str, ...], tuple[str, ...]]] = {
    "mp4": ("libx264", "aac", ("-pix_fmt", "yuv420p", "-movflags", "+faststart"), ()),
    "mkv": ("libx264", "aac", ("-pix_fmt", "yuv420p"), ()),
    "mov": ("libx264", "aac", ("-pix_fmt", "yuv420p", "-movflags", "+faststart"), ()),
    "avi": ("mpeg4", "libmp3lame", ("-q:v", "4"), ()),
    "webm": ("libvpx-vp9", "libopus", ("-b:v", "0", "-crf", "32", "-deadline", "realtime", "-cpu-used", "4"), ()),
    "flv": ("libx264", "aac", ("-pix_fmt", "yuv420p"), ("-ar", "44100")),
    "ts": ("libx264", "aac", ("-pix_fmt", "yuv420p", "-f", "mpegts"), ()),
}

# (acodec, supports_bitrate, extra_aargs)
_AUD_CODECS: dict[str, tuple[str, bool, tuple[str, ...]]] = {
    "mp3": ("libmp3lame", True, ()),
    "wav": ("pcm_s16le", False, ()),
    "flac": ("flac", False, ()),
    "ogg": ("libvorbis", True, ()),
    "aac": ("aac", True, ()),
    "m4a": ("aac", True, ()),
    "opus": ("libopus", True, ()),
    "wma": ("wmav2", True, ()),
}

_SCALE_PRESETS = {
    "2160p": "scale=-2:2160",
    "1080p": "scale=-2:1080",
    "720p": "scale=-2:720",
    "480p": "scale=-2:480",
    "360p": "scale=-2:360",
}

_ROTATE_FILTERS = {
    "none": "",
    "90_cw": "transpose=1",
    "90_ccw": "transpose=2",
    "180": "transpose=2,transpose=2",
}

_FLIP_FILTERS = {
    "none": "",
    "horizontal": "hflip",
    "vertical": "vflip",
    "both": "hflip,vflip",
}


def _require_bin(name: str) -> str:
    found = find_binary(name)
    if not found:
        raise ConversionError("MISSING_ENGINE", f"Required binary '{name}' not found on PATH or ./bin")
    return found


def _probe(path: Path) -> dict[str, Any]:
    src = require_valid_file(path)
    ffprobe = _require_bin("ffprobe")
    proc = run_cmd([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(src)])
    try:
        info = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise ConversionError("INVALID_INPUT", f"Failed to parse media metadata for {src.name}") from exc
    if not isinstance(info, dict) or not info.get("streams"):
        raise ConversionError("INVALID_INPUT", f"No valid media streams found in {src.name}")
    return info


def _get_stream(info: dict[str, Any], codec_type: str) -> dict[str, Any] | None:
    for stream in info.get("streams", []):
        if stream.get("codec_type") == codec_type:
            return stream
    return None


def _has_stream(info: dict[str, Any], codec_type: str) -> bool:
    return _get_stream(info, codec_type) is not None


def _require_stream(info: dict[str, Any], codec_type: str, filename: str) -> dict[str, Any]:
    stream = _get_stream(info, codec_type)
    if stream is None:
        raise ConversionError("INVALID_INPUT", f"No {codec_type} stream found in {filename}")
    return stream


def _duration_sec(info: dict[str, Any]) -> float:
    raw = info.get("format", {}).get("duration")
    if raw is not None and raw != "N/A":
        try:
            val = float(raw)
            if math.isfinite(val) and val > 0:
                return val
        except (TypeError, ValueError):
            pass
    for stream in info.get("streams", []):
        sraw = stream.get("duration")
        if sraw is not None and sraw != "N/A":
            try:
                val = float(sraw)
                if math.isfinite(val) and val > 0:
                    return val
            except (TypeError, ValueError):
                pass
    return 0.0


def _stream_fps(vstream: dict[str, Any]) -> float:
    for key in ("avg_frame_rate", "r_frame_rate"):
        raw = str(vstream.get(key, ""))
        if "/" in raw:
            num_s, den_s = raw.split("/", 1)
            try:
                num, den = float(num_s), float(den_s)
                if den > 0 and num > 0:
                    return num / den
            except ValueError:
                pass
    return 24.0


@contextmanager
def _atomic_out(
    src: Path,
    output_dir: Path | None,
    ext: str | None = None,
    suffix: str = "",
) -> Iterator[tuple[Path, Path]]:
    src_path = Path(src)
    out_path = safe_out_path(src_path, output_dir, ext=ext, suffix=suffix, overwrite=False)
    if out_path.resolve(strict=False) == src_path.resolve(strict=False):
        raise ConversionError("SAFETY_BLOCK", "Refusing to overwrite input file")
    tmp_path = out_path.parent / f".omni_tmp_{uuid.uuid4().hex}{out_path.suffix}"
    try:
        yield tmp_path, out_path
        if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
            raise ConversionError("INVALID_INPUT", f"Engine produced empty output for {src_path.name}")
        tmp_path.replace(out_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


@contextmanager
def _temp_work_dir(output_dir: Path | None, anchor: Path) -> Iterator[tuple[Path, Path]]:
    out_root = Path(output_dir) if output_dir is not None else Path(anchor).parent / "omniconvert_out"
    out_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out_root, prefix=".omni_work_") as tmp:
        yield Path(tmp), out_root


def _parse_timestamp(ts: str, name: str) -> float:
    s = ts.strip()
    if not _TS_RE.match(s):
        raise ConversionError("INVALID_INPUT", f"Invalid {name} timestamp format: {ts!r}")
    parts = [float(p) for p in s.split(":")]
    if len(parts) == 1:
        return parts[0]
    if len(parts) == 2:
        return parts[0] * 60.0 + parts[1]
    return parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]


def _trim_bounds(params: dict[str, Any], media_dur: float) -> tuple[float, float | None]:
    start_sec = _parse_timestamp(str(params.get("start") or "0"), "start")
    if media_dur > 0 and start_sec >= media_dur:
        raise ConversionError("INVALID_INPUT", f"Start time ({start_sec:.3f}s) exceeds media duration ({media_dur:.3f}s)")
    end_raw = str(params.get("end") or "").strip()
    dur_param = float(params.get("duration") or 0.0)
    if end_raw:
        end_sec = _parse_timestamp(end_raw, "end")
        if end_sec <= start_sec:
            raise ConversionError("INVALID_INPUT", f"End time ({end_sec:.3f}s) must be greater than start ({start_sec:.3f}s)")
        return start_sec, end_sec - start_sec
    if dur_param > 0:
        return start_sec, dur_param
    return start_sec, None


def _atempo_filters(factor: float) -> list[str]:
    if math.isclose(factor, 1.0, rel_tol=1e-4):
        return []
    filters: list[str] = []
    rem = factor
    while rem > 2.0:
        filters.append("atempo=2.0")
        rem /= 2.0
    while rem < 0.5:
        filters.append("atempo=0.5")
        rem /= 0.5
    filters.append(f"atempo={rem:.6f}")
    return filters


_VORBIS_Q = {"96k": "2", "128k": "4", "192k": "6", "256k": "7", "320k": "9"}


def _audio_codec_args(fmt: str, bitrate: str | None = None) -> list[str]:
    key = fmt.lower().lstrip(".")
    if key == "ogg":
        q = _VORBIS_Q.get(bitrate or "192k", "5")
        return ["-c:a", "libvorbis", "-q:a", q]
    codec, supports_br, extra = _AUD_CODECS.get(key, ("aac", True, ()))
    args = ["-c:a", codec, *extra]
    if supports_br and bitrate:
        args.extend(["-b:a", bitrate])
    return args


def _video_codec_args(fmt: str, has_audio: bool, crf: int | None = None, preset: str | None = None) -> list[str]:
    vcodec, acodec, vextra, aextra = _VID_CODECS.get(fmt.lower(), _VID_CODECS["mp4"])
    args = ["-c:v", vcodec, *vextra]
    if preset and vcodec == "libx264":
        args.extend(["-preset", preset])
    if crf is not None and vcodec in ("libx264", "libvpx-vp9"):
        args.extend(["-crf", str(crf)])
    if has_audio:
        args.extend(["-c:a", acodec, *aextra])
    else:
        args.append("-an")
    return args


def _escape_ffmpeg_filter_path(p: Path) -> str:
    raw = str(p.resolve(strict=False)).replace("\\", "/")
    for ch in (":", "'", "[", "]", ",", ";"):
        raw = raw.replace(ch, f"\\{ch}")
    return raw


def _parse_hex_rgb(val: str, name: str) -> tuple[int, int, int]:
    s = val.strip()
    if not _HEX_RE.match(s):
        raise ConversionError("INVALID_INPUT", f"Invalid hex color for {name}: {val!r}")
    s = s.lstrip("#")
    return int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16)


def _append_even_scale(args: list[str]) -> list[str]:
    even = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    updated = list(args)
    if "-vf" in updated:
        idx = updated.index("-vf")
        updated[idx + 1] = f"{updated[idx + 1]},{even}"
    else:
        updated[-1:-1] = ["-vf", even]
    return updated


def _run_ffmpeg(args: list[str], timeout: int = 3600) -> None:
    ffmpeg = _require_bin("ffmpeg")
    encode_args = list(args)
    if "-c:v" in encode_args and "-filter_complex" not in encode_args:
        idx = encode_args.index("-c:v")
        if idx + 1 < len(encode_args) and encode_args[idx + 1] not in ("copy", "libwebp_anim"):
            encode_args = _append_even_scale(encode_args)
    run_cmd([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *encode_args], timeout=timeout)


# ---------------------------------------------------------------------------
# Video Tools (10)
# ---------------------------------------------------------------------------


def _vid_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    has_audio = _has_stream(info, "audio")
    fmt = str(params["format"]).lower()
    copy_streams = bool(params["copy_streams"])

    with _atomic_out(src, out_dir, ext=f".{fmt}") as (tmp, out):
        args = ["-i", str(src)]
        if copy_streams:
            args.extend(["-c", "copy"])
        else:
            args.extend(_video_codec_args(fmt, has_audio))
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_convert", [str(out)], {"format": fmt})


def _vid_compress(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    has_audio = _has_stream(info, "audio")
    fmt = str(params["format"]).lower()
    mode = str(params["mode"])
    preset = str(params["preset"])
    data: dict[str, Any] = {"mode": mode, "format": fmt}

    with _atomic_out(src, out_dir, ext=f".{fmt}", suffix="_compressed") as (tmp, out):
        args = ["-i", str(src)]
        if mode == "crf":
            crf = int(params["crf"])
            args.extend(_video_codec_args(fmt, has_audio, crf=crf, preset=preset))
            data["crf"] = crf
        else:
            dur = _duration_sec(info)
            if dur <= 0:
                raise ConversionError("INVALID_INPUT", "Cannot determine video duration for target_mb compression")
            target_mb = float(params["target_mb"])
            total_bps = (target_mb * 8.0 * 1024.0 * 1024.0) / dur
            audio_bps = min(96_000, max(24_000, int(total_bps * 0.2))) if has_audio else 0
            video_bps = max(20_000, int(total_bps - audio_bps))
            vcodec, acodec, vextra, aextra = _VID_CODECS[fmt]
            # Strip -crf from vextra in target_mb mode so ABR bitrate takes effect cleanly.
            cleaned_extra: list[str] = []
            skip_next = False
            for tok in vextra:
                if skip_next:
                    skip_next = False
                    continue
                if tok in ("-crf", "-b:v"):
                    skip_next = True
                    continue
                cleaned_extra.append(tok)
            args.extend(["-c:v", vcodec, *cleaned_extra])
            if vcodec == "libx264":
                args.extend(["-preset", preset])
            args.extend(["-b:v", str(video_bps), "-maxrate", str(int(video_bps * 1.5)), "-bufsize", str(video_bps * 2)])
            if has_audio:
                args.extend(["-c:a", acodec, *aextra, "-b:a", str(audio_bps)])
            else:
                args.append("-an")
            data.update({"target_mb": target_mb, "video_bps": video_bps, "audio_bps": audio_bps})
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_compress", [str(out)], data)


def _vid_scale_fps(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    has_audio = _has_stream(info, "audio")
    preset = str(params["preset"])
    fps = float(params["fps"])
    width = int(params["width"])
    height = int(params["height"])

    vfilters: list[str] = []
    if preset in _SCALE_PRESETS:
        vfilters.append(_SCALE_PRESETS[preset])
    elif preset == "custom":
        if width <= 0 and height <= 0:
            raise ConversionError("INVALID_INPUT", "Specify width and/or height when preset is 'custom'")
        ew = max(2, width - (width % 2)) if width > 0 else -2
        eh = max(2, height - (height % 2)) if height > 0 else -2
        vfilters.append(f"scale={ew}:{eh}")
    if fps > 0:
        vfilters.append(f"fps={fps:g}")

    ext = src.suffix.lower() if src.suffix.lower().lstrip(".") in _VID_CODECS else ".mp4"
    with _atomic_out(src, out_dir, ext=ext, suffix="_scaled") as (tmp, out):
        args = ["-i", str(src)]
        if vfilters:
            args.extend(["-vf", ",".join(vfilters)])
            args.extend(_video_codec_args(ext.lstrip("."), has_audio))
        else:
            args.extend(["-c", "copy"])
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_scale_fps", [str(out)], {"preset": preset, "fps": fps})


def _vid_trim(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    has_audio = _has_stream(info, "audio")
    start_sec, dur_sec = _trim_bounds(params, _duration_sec(info))
    accurate = bool(params["accurate"])
    ext = src.suffix.lower() if src.suffix.lower().lstrip(".") in _VID_CODECS else ".mp4"

    with _atomic_out(src, out_dir, ext=ext, suffix="_trim") as (tmp, out):
        args = ["-ss", f"{start_sec:.6f}", "-i", str(src)]
        if dur_sec is not None:
            args.extend(["-t", f"{dur_sec:.6f}"])
        if accurate:
            args.extend(_video_codec_args(ext.lstrip("."), has_audio))
        else:
            args.extend(["-c", "copy"])
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_trim", [str(out)], {"start": start_sec, "duration": dur_sec})


def _can_concat_demux(probes: list[dict[str, Any]], out_fmt: str) -> bool:
    if out_fmt not in ("mp4", "mkv", "mov", "ts"):
        return False
    sigs: list[tuple[Any, ...]] = []
    for info in probes:
        vs = _require_stream(info, "video", "input")
        aus = _get_stream(info, "audio")
        sigs.append((
            vs.get("codec_name"),
            vs.get("width"),
            vs.get("height"),
            vs.get("pix_fmt"),
            aus.get("codec_name") if aus else None,
            aus.get("sample_rate") if aus else None,
            aus.get("channels") if aus else None,
        ))
    return len(set(sigs)) == 1


def _vid_merge(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    if len(inputs) < 2:
        raise ConversionError("INVALID_INPUT", "vid_merge requires at least 2 video files")
    probes = [_probe(p) for p in inputs]
    v0 = _require_stream(probes[0], "video", inputs[0].name)
    fmt = str(params["format"]).lower()
    reencode = bool(params["reencode"])

    with _atomic_out(inputs[0], out_dir, ext=f".{fmt}", suffix="_merged") as (tmp, out):
        if not reencode and _can_concat_demux(probes, fmt):
            try:
                with _temp_work_dir(out_dir, inputs[0]) as (work_dir, _):
                    list_file = work_dir / "concat.txt"
                    lines = [f"file '{str(p.resolve()).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in inputs]
                    list_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
                    _run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy", str(tmp)])
                return JobResult(True, "vid_merge", [str(out)], {"mode": "demuxer", "count": len(inputs)})
            except ConversionError:
                tmp.unlink(missing_ok=True)

        w0 = int(v0.get("width") or 1280)
        h0 = int(v0.get("height") or 720)
        w0 -= w0 % 2
        h0 -= h0 % 2
        fps0 = _stream_fps(v0)
        any_audio = any(_has_stream(info, "audio") for info in probes)
        args: list[str] = []
        for p in inputs:
            args.extend(["-i", str(p)])

        extra_idx = len(inputs)
        filter_parts: list[str] = []
        concat_inputs: list[str] = []
        for idx, info in enumerate(probes):
            filter_parts.append(
                f"[{idx}:v]scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps0:.4f},format=yuv420p[v{idx}]"
            )
            concat_inputs.append(f"[v{idx}]")
            if any_audio:
                if _has_stream(info, "audio"):
                    filter_parts.append(
                        f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]"
                    )
                else:
                    dur = max(0.05, _duration_sec(info))
                    args.extend(["-f", "lavfi", "-t", f"{dur:.6f}", "-i", "anullsrc=r=44100:cl=stereo"])
                    filter_parts.append(f"[{extra_idx}:a]asetpts=PTS-STARTPTS[a{idx}]")
                    extra_idx += 1
                concat_inputs.append(f"[a{idx}]")

        a_out_flag = 1 if any_audio else 0
        out_labels = "[vout][aout]" if any_audio else "[vout]"
        filter_parts.append(f"{''.join(concat_inputs)}concat=n={len(inputs)}:v=1:a={a_out_flag}{out_labels}")
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[vout]"])
        if any_audio:
            args.extend(["-map", "[aout]"])
        args.extend(_video_codec_args(fmt, any_audio))
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_merge", [str(out)], {"mode": "filter", "count": len(inputs)})


def _vid_extract_audio(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    fmt = str(params["format"]).lower()
    bitrate = str(params["bitrate"])

    with _atomic_out(src, out_dir, ext=f".{fmt}") as (tmp, out):
        args = ["-i", str(src), "-vn", *_audio_codec_args(fmt, bitrate), str(tmp)]
        _run_ffmpeg(args)
    return JobResult(True, "vid_extract_audio", [str(out)], {"format": fmt})


def _vid_mute(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    faststart = bool(params["faststart"])
    ext = src.suffix.lower() or ".mp4"

    with _atomic_out(src, out_dir, ext=ext, suffix="_muted") as (tmp, out):
        args = ["-i", str(src), "-an", "-c:v", "copy"]
        if faststart and ext in (".mp4", ".mov", ".m4v"):
            args.extend(["-movflags", "+faststart"])
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "vid_mute", [str(out)], {"muted": True})


def _vid_to_anim(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    fmt = str(params["format"]).lower()
    fps = int(params["fps"])
    width = int(params["width"])
    loop = int(params["loop"])

    with _atomic_out(src, out_dir, ext=f".{fmt}") as (tmp, out):
        base_vf = f"fps={fps},scale={width}:-1:flags=lanczos"
        if fmt == "gif":
            vf = f"{base_vf},split[s0][s1];[s0]palettegen=stats_mode=diff[p];[s1][p]paletteuse=dither=bayer"
            args = ["-i", str(src), "-vf", vf, "-loop", str(loop), str(tmp)]
        else:
            args = ["-i", str(src), "-vf", base_vf, "-c:v", "libwebp_anim", "-loop", str(loop), "-an", str(tmp)]
        _run_ffmpeg(args)
    return JobResult(True, "vid_to_anim", [str(out)], {"format": fmt, "fps": fps, "width": width})


def _vid_frames(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    mode = str(params["mode"])
    interval_sec = float(params["interval_sec"])
    max_frames = int(params["max_frames"])
    cols = int(params["cols"])
    img_fmt = str(params["image_format"]).lower()

    with _temp_work_dir(out_dir, src) as (work_dir, out_root):
        pattern = str(work_dir / f"frame_%04d.{img_fmt}")
        if mode == "keyframes":
            args = ["-i", str(src), "-vf", r"select=eq(pict_type\,I)", "-fps_mode", "vfr", "-frames:v", str(max_frames), pattern]
        else:
            rate = 1.0 / interval_sec
            args = ["-i", str(src), "-vf", f"fps={rate:.6f}", "-frames:v", str(max_frames), pattern]
        _run_ffmpeg(args)
        frames = sorted(work_dir.glob(f"frame_*.{img_fmt}"))
        if not frames:
            _run_ffmpeg(["-i", str(src), "-frames:v", "1", pattern])
            frames = sorted(work_dir.glob(f"frame_*.{img_fmt}"))
        if not frames:
            raise ConversionError("INVALID_INPUT", f"No frames extracted from {src.name}")

        if mode == "contact_sheet":
            with Image.open(frames[0]) as first:
                fw, fh = first.size
            gap = 8
            grid_cols = max(1, min(cols, len(frames)))
            grid_rows = math.ceil(len(frames) / grid_cols)
            canvas_w = grid_cols * fw + (grid_cols + 1) * gap
            canvas_h = grid_rows * fh + (grid_rows + 1) * gap
            sheet = Image.new("RGB", (canvas_w, canvas_h), (9, 10, 13))
            for i, fp in enumerate(frames):
                r, c = divmod(i, grid_cols)
                with Image.open(fp) as im:
                    sheet.paste(im.convert("RGB"), (gap + c * (fw + gap), gap + r * (fh + gap)))
            with _atomic_out(src, out_root, ext=f".{img_fmt}", suffix="_contact") as (tmp, out):
                sheet.save(tmp)
            return JobResult(True, "vid_frames", [str(out)], {"mode": mode, "frames": len(frames)})

        outputs: list[str] = []
        for idx, fp in enumerate(frames, start=1):
            dest = safe_out_path(src, out_root, ext=f".{img_fmt}", suffix=f"_frame_{idx:04d}", overwrite=False)
            shutil.move(str(fp), str(dest))
            outputs.append(str(dest))
    return JobResult(True, "vid_frames", outputs, {"mode": mode, "frames": len(outputs)})


def _vid_transform(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "video", src.name)
    action = str(params["action"])

    if action == "probe_json":
        with _atomic_out(src, out_dir, ext=".json", suffix="_probe") as (tmp, out):
            tmp.write_text(json.dumps(info, indent=2), encoding="utf-8")
        return JobResult(True, "vid_transform", [str(out)], {"probe": info})

    has_audio = _has_stream(info, "audio")
    rotate = str(params["rotate"])
    flip = str(params["flip"])
    speed = float(params["speed"])
    srt_raw = str(params.get("srt_path") or "").strip()

    vfilters: list[str] = []
    if _ROTATE_FILTERS.get(rotate):
        vfilters.append(_ROTATE_FILTERS[rotate])
    if _FLIP_FILTERS.get(flip):
        vfilters.append(_FLIP_FILTERS[flip])
    if not math.isclose(speed, 1.0, rel_tol=1e-4):
        orig_fps = _stream_fps(_require_stream(info, "video", src.name))
        target_fps = min(60.0, max(orig_fps, orig_fps * speed))
        vfilters.append(f"setpts=PTS/{speed:.6f},fps={target_fps:.4f}")

    afilters = _atempo_filters(speed) if has_audio else []
    ext = src.suffix.lower() if src.suffix.lower().lstrip(".") in _VID_CODECS else ".mp4"

    with _temp_work_dir(out_dir, src) as (work_dir, out_root):
        with tempfile.TemporaryDirectory(prefix="omni_subs_") as sub_tmp:
            if srt_raw:
                srt_src = require_valid_file(Path(srt_raw))
                srt_copy = Path(sub_tmp) / "burn_subs.srt"
                shutil.copy2(srt_src, srt_copy)
                vfilters.append(f"subtitles=filename='{_escape_ffmpeg_filter_path(srt_copy)}'")

            with _atomic_out(src, out_root, ext=ext, suffix="_transformed") as (tmp, out):
                args = ["-i", str(src)]
                if vfilters:
                    args.extend(["-vf", ",".join(vfilters)])
                if afilters:
                    args.extend(["-af", ",".join(afilters)])
                if vfilters or afilters:
                    args.extend(_video_codec_args(ext.lstrip("."), has_audio))
                else:
                    args.extend(["-c", "copy"])
                args.append(str(tmp))
                _run_ffmpeg(args)
    return JobResult(True, "vid_transform", [str(out)], {"rotate": rotate, "flip": flip, "speed": speed, "burned_srt": bool(srt_raw)})


# ---------------------------------------------------------------------------
# Audio Tools (8)
# ---------------------------------------------------------------------------


def _aud_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    fmt = str(params["format"]).lower()
    bitrate = str(params["bitrate"])

    with _atomic_out(src, out_dir, ext=f".{fmt}") as (tmp, out):
        _run_ffmpeg(["-i", str(src), "-vn", *_audio_codec_args(fmt, bitrate), str(tmp)])
    return JobResult(True, "aud_convert", [str(out)], {"format": fmt})


def _aud_trim(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    start_sec, dur_sec = _trim_bounds(params, _duration_sec(info))
    fmt = src.suffix.lower().lstrip(".")
    if fmt not in _AUD_CODECS:
        fmt = "wav"

    with _atomic_out(src, out_dir, ext=f".{fmt}", suffix="_trim") as (tmp, out):
        args = ["-ss", f"{start_sec:.6f}", "-i", str(src)]
        if dur_sec is not None:
            args.extend(["-t", f"{dur_sec:.6f}"])
        args.extend(["-vn", *_audio_codec_args(fmt, "192k"), str(tmp)])
        _run_ffmpeg(args)
    return JobResult(True, "aud_trim", [str(out)], {"start": start_sec, "duration": dur_sec})


def _aud_merge(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    if len(inputs) < 2:
        raise ConversionError("INVALID_INPUT", "aud_merge requires at least 2 audio files")
    for p in inputs:
        _require_stream(_probe(p), "audio", p.name)
    fmt = str(params["format"]).lower()
    bitrate = str(params["bitrate"])

    with _atomic_out(inputs[0], out_dir, ext=f".{fmt}", suffix="_merged") as (tmp, out):
        args: list[str] = []
        filter_parts: list[str] = []
        labels: list[str] = []
        for idx, p in enumerate(inputs):
            args.extend(["-i", str(p)])
            filter_parts.append(f"[{idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,asetpts=PTS-STARTPTS[a{idx}]")
            labels.append(f"[a{idx}]")
        filter_parts.append(f"{''.join(labels)}concat=n={len(inputs)}:v=0:a=1[aout]")
        args.extend(["-filter_complex", ";".join(filter_parts), "-map", "[aout]", *_audio_codec_args(fmt, bitrate), str(tmp)])
        _run_ffmpeg(args)
    return JobResult(True, "aud_merge", [str(out)], {"format": fmt, "count": len(inputs)})


def _aud_resample(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    sr = int(params["sample_rate"])
    channels = str(params["channels"])
    bitrate = str(params["bitrate"])
    fmt_param = str(params["format"]).lower()
    fmt = src.suffix.lower().lstrip(".") if fmt_param == "same" else fmt_param
    if fmt not in _AUD_CODECS:
        fmt = "wav"

    with _atomic_out(src, out_dir, ext=f".{fmt}", suffix="_resampled") as (tmp, out):
        args = ["-i", str(src), "-vn", "-ar", str(sr)]
        if channels == "mono":
            args.extend(["-ac", "1"])
        elif channels == "stereo":
            args.extend(["-ac", "2"])
        args.extend([*_audio_codec_args(fmt, bitrate), str(tmp)])
        _run_ffmpeg(args)
    return JobResult(True, "aud_resample", [str(out)], {"sample_rate": sr, "channels": channels, "format": fmt})


def _aud_normalize(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    mode = str(params["mode"])
    target_lufs = float(params["target_lufs"])
    true_peak = float(params["true_peak"])
    gain_db = float(params["gain_db"])
    fmt = src.suffix.lower().lstrip(".")
    if fmt not in _AUD_CODECS:
        fmt = "wav"

    af = f"loudnorm=I={target_lufs:.2f}:TP={true_peak:.2f}:LRA=11" if mode == "loudnorm" else f"volume={gain_db:.2f}dB"
    with _atomic_out(src, out_dir, ext=f".{fmt}", suffix="_norm") as (tmp, out):
        _run_ffmpeg(["-i", str(src), "-vn", "-af", af, *_audio_codec_args(fmt, "192k"), str(tmp)])
    return JobResult(True, "aud_normalize", [str(out)], {"mode": mode})


def _aud_fx(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    dur = _duration_sec(info)
    fade_in = float(params["fade_in"])
    fade_out = float(params["fade_out"])
    tempo = float(params["tempo"])
    fmt = src.suffix.lower().lstrip(".")
    if fmt not in _AUD_CODECS:
        fmt = "wav"

    afilters = _atempo_filters(tempo)
    adj_dur = dur / tempo if dur > 0 else 0.0
    if fade_in > 0:
        d_in = min(fade_in, adj_dur) if adj_dur > 0 else fade_in
        afilters.append(f"afade=t=in:st=0:d={d_in:.4f}")
    if fade_out > 0:
        st_out = max(0.0, adj_dur - fade_out) if adj_dur > 0 else 0.0
        d_out = min(fade_out, adj_dur) if adj_dur > 0 else fade_out
        afilters.append(f"afade=t=out:st={st_out:.4f}:d={d_out:.4f}")

    with _atomic_out(src, out_dir, ext=f".{fmt}", suffix="_fx") as (tmp, out):
        args = ["-i", str(src), "-vn"]
        if afilters:
            args.extend(["-af", ",".join(afilters)])
        args.extend([*_audio_codec_args(fmt, "192k"), str(tmp)])
        _run_ffmpeg(args)
    return JobResult(True, "aud_fx", [str(out)], {"fade_in": fade_in, "fade_out": fade_out, "tempo": tempo})


def _aud_tags(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    action = str(params["action"])

    if action == "inspect":
        tags: dict[str, Any] = dict(info.get("format", {}).get("tags") or {})
        astream = _get_stream(info, "audio") or {}
        for k, v in (astream.get("tags") or {}).items():
            tags.setdefault(k, v)
        with _atomic_out(src, out_dir, ext=".json", suffix="_tags") as (tmp, out):
            tmp.write_text(json.dumps({"tags": tags, "format": info.get("format", {})}, indent=2), encoding="utf-8")
        return JobResult(True, "aud_tags", [str(out)], {"tags": tags})

    ext = src.suffix.lower() or ".mp3"
    if action == "strip":
        with _atomic_out(src, out_dir, ext=ext, suffix="_notags") as (tmp, out):
            _run_ffmpeg(["-i", str(src), "-map", "0", "-map_metadata", "-1", "-c", "copy", str(tmp)])
        return JobResult(True, "aud_tags", [str(out)], {"stripped": True})

    updates = {
        "title": str(params.get("title") or "").strip(),
        "artist": str(params.get("artist") or "").strip(),
        "album": str(params.get("album") or "").strip(),
        "date": str(params.get("year") or "").strip(),
        "genre": str(params.get("genre") or "").strip(),
    }
    with _atomic_out(src, out_dir, ext=ext, suffix="_tagged") as (tmp, out):
        args = ["-i", str(src), "-map", "0", "-c", "copy"]
        if ext == ".mp3":
            args.extend(["-id3v2_version", "3"])
        for k, v in updates.items():
            if v:
                args.extend(["-metadata", f"{k}={v}"])
        args.append(str(tmp))
        _run_ffmpeg(args)
    return JobResult(True, "aud_tags", [str(out)], {"updated": {k: v for k, v in updates.items() if v}})


def _read_pcm_mono(src: Path, work_dir: Path) -> tuple[int, np.ndarray]:
    wav_path = src
    if src.suffix.lower() != ".wav":
        wav_path = work_dir / "decoded.wav"
        _run_ffmpeg(["-i", str(src), "-vn", "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(wav_path)])
    try:
        with wave.open(str(wav_path), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    except wave.Error:
        wav_path = work_dir / "decoded_fallback.wav"
        _run_ffmpeg(["-i", str(src), "-vn", "-ac", "1", "-ar", "22050", "-c:a", "pcm_s16le", str(wav_path)])
        with wave.open(str(wav_path), "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())

    if not raw:
        raise ConversionError("INVALID_INPUT", f"Audio file contains 0 samples: {src.name}")
    if sw == 1:
        arr = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sw == 2:
        arr = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif sw == 4:
        arr = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    else:
        wav_path = work_dir / "decoded_pcm16.wav"
        _run_ffmpeg(["-i", str(src), "-vn", "-ac", "1", "-c:a", "pcm_s16le", str(wav_path)])
        return _read_pcm_mono(wav_path, work_dir)
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1)
    if arr.size == 0:
        raise ConversionError("INVALID_INPUT", f"Audio file contains 0 samples: {src.name}")
    return sr, arr


def _render_waveform(samples: np.ndarray, width: int, height: int, fg: tuple[int, int, int], bg: tuple[int, int, int]) -> Image.Image:
    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)
    mid = height / 2.0
    baseline = tuple(min(255, int(bg[i] * 0.7 + fg[i] * 0.3)) for i in range(3))
    draw.line([(0, int(mid)), (width - 1, int(mid))], fill=baseline, width=1)

    if samples.size < width:
        idx = np.linspace(0, samples.size - 1, num=width)
        interp = np.interp(idx, np.arange(samples.size), samples)
        mins = np.minimum(0.0, interp)
        maxs = np.maximum(0.0, interp)
    else:
        chunks = np.array_split(samples, width)
        mins = np.array([float(c.min()) for c in chunks], dtype=np.float32)
        maxs = np.array([float(c.max()) for c in chunks], dtype=np.float32)

    scale = max(1.0, (height - 12) / 2.0)
    for x in range(width):
        y_top = max(2, int(round(mid - maxs[x] * scale)))
        y_bot = min(height - 3, int(round(mid - mins[x] * scale)))
        if y_bot <= y_top:
            y_bot = min(height - 3, y_top + 1)
        draw.line([(x, y_top), (x, y_bot)], fill=fg, width=1)
    return img


def _render_spectrogram(samples: np.ndarray, sr: int, width: int, height: int, fg: tuple[int, int, int], bg: tuple[int, int, int]) -> Image.Image:
    nperseg = min(512, max(16, samples.size // 8))
    if nperseg > samples.size:
        nperseg = samples.size
    noverlap = min(max(0, nperseg - 1), int(nperseg * 0.75)) if nperseg > 1 else 0
    _, _, sxx = spectrogram(samples, fs=sr, nperseg=nperseg, noverlap=noverlap)
    db = 10.0 * np.log10(sxx + 1e-12)
    lo, hi = float(db.min()), float(db.max())
    norm = np.zeros_like(db) if hi - lo < 1e-9 else np.clip((db - lo) / (hi - lo), 0.0, 1.0)
    norm = norm[::-1, :]

    stops = np.array([0.0, 0.45, 0.8, 1.0], dtype=np.float32)
    palette = np.array(
        [
            list(bg),
            [max(bg[0], fg[0] // 2), max(bg[1], fg[1] // 2), max(bg[2], fg[2] // 2)],
            list(fg),
            [245, 246, 248],
        ],
        dtype=np.float32,
    )
    rgb = np.stack([np.interp(norm, stops, palette[:, c]) for c in range(3)], axis=-1).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB").resize((width, height), Image.Resampling.BICUBIC)


def _aud_visual(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    info = _probe(src)
    _require_stream(info, "audio", src.name)
    mode = str(params["mode"])
    width = int(params["width"])
    height = int(params["height"])
    fg = _parse_hex_rgb(str(params["fg_color"]), "fg_color")
    bg = _parse_hex_rgb(str(params["bg_color"]), "bg_color")

    outputs: list[str] = []
    with _temp_work_dir(out_dir, src) as (work_dir, out_root):
        sr, samples = _read_pcm_mono(src, work_dir)
        if mode in ("waveform", "both"):
            img = _render_waveform(samples, width, height, fg, bg)
            with _atomic_out(src, out_root, ext=".png", suffix="_waveform") as (tmp, out):
                img.save(tmp, format="PNG")
            outputs.append(str(out))
        if mode in ("spectrogram", "both"):
            img = _render_spectrogram(samples, sr, width, height, fg, bg)
            with _atomic_out(src, out_root, ext=".png", suffix="_spectrogram") as (tmp, out):
                img.save(tmp, format="PNG")
            outputs.append(str(out))
    return JobResult(True, "aud_visual", outputs, {"mode": mode, "sample_rate": sr, "samples": int(samples.size)})


def register_media() -> list[ToolSpec]:
    """Register all 10 Video and 8 Audio ToolSpecs in the central registry."""
    specs = [
        ToolSpec(
            id="vid_convert",
            category="VID",
            name="Video Convert",
            description="Convert between MP4, MKV, AVI, MOV, WEBM, FLV, and TS containers.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("format", "Target Format", "choice", "mp4", ("mp4", "mkv", "avi", "mov", "webm", "flv", "ts")),
                ParamSpec("copy_streams", "Stream Copy", "bool", False, help="Copy codecs directly when compatible"),
            ),
            runner=_vid_convert,
        ),
        ToolSpec(
            id="vid_compress",
            category="VID",
            name="Smart Video Compress",
            description="Compress video using CRF quality or target-size MB bitrate calculation.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "crf", ("crf", "target_mb")),
                ParamSpec("crf", "CRF Quality", "int", 28, min_val=14, max_val=51),
                ParamSpec("target_mb", "Target Size (MB)", "float", 5.0, min_val=0.05, max_val=10000.0),
                ParamSpec("preset", "Encoder Preset", "choice", "fast", ("ultrafast", "veryfast", "fast", "medium", "slow")),
                ParamSpec("format", "Container", "choice", "mp4", ("mp4", "mkv", "webm")),
            ),
            runner=_vid_compress,
        ),
        ToolSpec(
            id="vid_scale_fps",
            category="VID",
            name="Scale & FPS",
            description="Resize video resolution (presets or custom even dimensions) and change FPS.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("preset", "Resolution Preset", "choice", "720p", ("original", "2160p", "1080p", "720p", "480p", "360p", "custom")),
                ParamSpec("width", "Custom Width", "int", 0, min_val=0, max_val=7680),
                ParamSpec("height", "Custom Height", "int", 0, min_val=0, max_val=4320),
                ParamSpec("fps", "Target FPS", "float", 0.0, min_val=0.0, max_val=240.0),
            ),
            runner=_vid_scale_fps,
        ),
        ToolSpec(
            id="vid_trim",
            category="VID",
            name="Trim Video Clip",
            description="Trim video clip by start/end timestamps or duration.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("start", "Start Timestamp", "str", "0", help="SS or HH:MM:SS"),
                ParamSpec("end", "End Timestamp", "str", "", help="Optional end timestamp"),
                ParamSpec("duration", "Duration (s)", "float", 0.0, min_val=0.0, max_val=86400.0),
                ParamSpec("accurate", "Frame Accurate", "bool", True),
            ),
            runner=_vid_trim,
        ),
        ToolSpec(
            id="vid_merge",
            category="VID",
            name="Merge Videos",
            description="Concatenate multiple video clips with concat demuxer or re-encode fallback.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("format", "Target Format", "choice", "mp4", ("mp4", "mkv", "mov", "webm")),
                ParamSpec("reencode", "Force Re-encode", "bool", False),
            ),
            runner=_vid_merge,
            multi_input=True,
        ),
        ToolSpec(
            id="vid_extract_audio",
            category="VID",
            name="Extract Audio",
            description="Extract audio stream from video to MP3, WAV, AAC, FLAC, or OPUS.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("format", "Audio Format", "choice", "mp3", ("mp3", "wav", "aac", "flac", "opus")),
                ParamSpec("bitrate", "Bitrate", "choice", "192k", ("128k", "192k", "256k", "320k")),
            ),
            runner=_vid_extract_audio,
        ),
        ToolSpec(
            id="vid_mute",
            category="VID",
            name="Mute Video",
            description="Strip audio track cleanly from video without video re-encoding.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(ParamSpec("faststart", "MP4 Faststart", "bool", True),),
            runner=_vid_mute,
        ),
        ToolSpec(
            id="vid_to_anim",
            category="VID",
            name="Video to GIF / WebP",
            description="Convert video clip into palette-optimized animated GIF or WebP.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("format", "Format", "choice", "gif", ("gif", "webp")),
                ParamSpec("fps", "FPS", "int", 12, min_val=1, max_val=60),
                ParamSpec("width", "Width (px)", "int", 480, min_val=16, max_val=1920),
                ParamSpec("loop", "Loop Count", "int", 0, min_val=0, max_val=100),
            ),
            runner=_vid_to_anim,
        ),
        ToolSpec(
            id="vid_frames",
            category="VID",
            name="Extract Keyframes",
            description="Extract interval snapshots, keyframes, or build a thumbnail contact sheet.",
            engine="ffmpeg+pillow",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "interval", ("interval", "keyframes", "contact_sheet")),
                ParamSpec("interval_sec", "Interval (s)", "float", 1.0, min_val=0.1, max_val=3600.0),
                ParamSpec("max_frames", "Max Frames", "int", 12, min_val=1, max_val=200),
                ParamSpec("cols", "Contact Columns", "int", 4, min_val=1, max_val=12),
                ParamSpec("image_format", "Image Format", "choice", "png", ("png", "jpg")),
            ),
            runner=_vid_frames,
        ),
        ToolSpec(
            id="vid_transform",
            category="VID",
            name="Rotate / Speed / SRT",
            description="Rotate/flip video, adjust speed (0.25x-4x), burn SRT subtitles, or probe JSON.",
            engine="ffmpeg",
            accepts=VIDEO_ACCEPTS,
            params=(
                ParamSpec("action", "Action", "choice", "transform", ("transform", "probe_json")),
                ParamSpec("rotate", "Rotate", "choice", "none", ("none", "90_cw", "90_ccw", "180")),
                ParamSpec("flip", "Flip", "choice", "none", ("none", "horizontal", "vertical", "both")),
                ParamSpec("speed", "Speed Factor", "float", 1.0, min_val=0.25, max_val=4.0),
                ParamSpec("srt_path", "SRT Subtitle Path", "str", "", help="Optional .srt file to burn in"),
            ),
            runner=_vid_transform,
        ),
        ToolSpec(
            id="aud_convert",
            category="AUD",
            name="Audio Convert",
            description="Convert between MP3, WAV, FLAC, OGG, AAC, M4A, OPUS, and WMA.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("format", "Target Format", "choice", "mp3", ("mp3", "wav", "flac", "ogg", "aac", "m4a", "opus", "wma")),
                ParamSpec("bitrate", "Bitrate", "choice", "192k", ("96k", "128k", "192k", "256k", "320k")),
            ),
            runner=_aud_convert,
        ),
        ToolSpec(
            id="aud_trim",
            category="AUD",
            name="Trim Audio",
            description="Trim audio clip by start and end timestamps or duration.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("start", "Start Timestamp", "str", "0"),
                ParamSpec("end", "End Timestamp", "str", ""),
                ParamSpec("duration", "Duration (s)", "float", 0.0, min_val=0.0, max_val=86400.0),
            ),
            runner=_aud_trim,
        ),
        ToolSpec(
            id="aud_merge",
            category="AUD",
            name="Merge Audio",
            description="Join and normalize multiple audio tracks into one file.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("format", "Target Format", "choice", "mp3", ("wav", "mp3", "flac", "ogg", "m4a", "opus")),
                ParamSpec("bitrate", "Bitrate", "choice", "192k", ("128k", "192k", "256k", "320k")),
            ),
            runner=_aud_merge,
            multi_input=True,
        ),
        ToolSpec(
            id="aud_resample",
            category="AUD",
            name="Resample & Bitrate",
            description="Change sample rate, channel layout (mono/stereo), and bitrate.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("sample_rate", "Sample Rate (Hz)", "choice", "44100", ("22050", "44100", "48000", "96000")),
                ParamSpec("channels", "Channels", "choice", "stereo", ("keep", "mono", "stereo")),
                ParamSpec("bitrate", "Bitrate", "choice", "192k", ("96k", "128k", "192k", "256k", "320k")),
                ParamSpec("format", "Format", "choice", "same", ("same", "wav", "mp3", "flac", "ogg", "m4a")),
            ),
            runner=_aud_resample,
        ),
        ToolSpec(
            id="aud_normalize",
            category="AUD",
            name="Loudness Normalize",
            description="Apply EBU R128 loudness normalization or manual dB gain.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "loudnorm", ("loudnorm", "gain")),
                ParamSpec("target_lufs", "Target LUFS", "float", -16.0, min_val=-36.0, max_val=-5.0),
                ParamSpec("true_peak", "True Peak (dBTP)", "float", -1.5, min_val=-9.0, max_val=0.0),
                ParamSpec("gain_db", "Manual Gain (dB)", "float", 0.0, min_val=-40.0, max_val=40.0),
            ),
            runner=_aud_normalize,
        ),
        ToolSpec(
            id="aud_fx",
            category="AUD",
            name="Fade & Tempo",
            description="Apply fade-in, fade-out, and tempo/speed multiplier without pitch shift.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("fade_in", "Fade In (s)", "float", 0.0, min_val=0.0, max_val=60.0),
                ParamSpec("fade_out", "Fade Out (s)", "float", 0.0, min_val=0.0, max_val=60.0),
                ParamSpec("tempo", "Tempo Factor", "float", 1.0, min_val=0.25, max_val=4.0),
            ),
            runner=_aud_fx,
        ),
        ToolSpec(
            id="aud_tags",
            category="AUD",
            name="Edit / Strip ID3 Tags",
            description="Inspect metadata tags to JSON, update title/artist/album, or strip all tags.",
            engine="ffmpeg",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("action", "Action", "choice", "inspect", ("inspect", "edit", "strip")),
                ParamSpec("title", "Title", "str", ""),
                ParamSpec("artist", "Artist", "str", ""),
                ParamSpec("album", "Album", "str", ""),
                ParamSpec("year", "Year", "str", ""),
                ParamSpec("genre", "Genre", "str", ""),
            ),
            runner=_aud_tags,
        ),
        ToolSpec(
            id="aud_visual",
            category="AUD",
            name="Waveform & Spectrogram",
            description="Render waveform and/or frequency spectrogram PNG visualizations.",
            engine="scipy+pillow",
            accepts=AUDIO_ACCEPTS,
            params=(
                ParamSpec("mode", "Visual Mode", "choice", "waveform", ("waveform", "spectrogram", "both")),
                ParamSpec("width", "Width (px)", "int", 1000, min_val=100, max_val=4096),
                ParamSpec("height", "Height (px)", "int", 320, min_val=64, max_val=2048),
                ParamSpec("fg_color", "Foreground Hex", "str", "#1E7B3C"),
                ParamSpec("bg_color", "Background Hex", "str", "#090A0D"),
            ),
            runner=_aud_visual,
        ),
    ]
    return register_many(specs)


register_media()
