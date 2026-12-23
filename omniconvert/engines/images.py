"""Image conversion, processing, OpenCV FX, and inspection engine (18 IMG tools)."""

from __future__ import annotations

import io
import json
import math
import os
import uuid
from pathlib import Path
from typing import Any

from PIL import (
    ExifTags,
    Image,
    ImageColor,
    ImageDraw,
    ImageEnhance,
    ImageFilter,
    ImageFont,
    ImageOps,
    ImageSequence,
)
from reportlab.lib.pagesizes import A4, letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas

from omniconvert.models import (
    ConversionError,
    JobResult,
    ParamSpec,
    ToolSpec,
    require_valid_file,
    safe_out_path,
)
from omniconvert.registry import register_many

IMG_ACCEPTS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".gif",
    ".ico",
    ".ppm",
    ".pgm",
    ".pbm",
    ".tga",
)

# format key -> (extension, Pillow format name, supports_alpha)
_FMT_META: dict[str, tuple[str, str, bool]] = {
    "PNG": (".png", "PNG", True),
    "JPG": (".jpg", "JPEG", False),
    "WEBP": (".webp", "WEBP", True),
    "BMP": (".bmp", "BMP", True),
    "TIFF": (".tiff", "TIFF", True),
    "GIF": (".gif", "GIF", True),
    "ICO": (".ico", "ICO", True),
    "PPM": (".ppm", "PPM", False),
    "TGA": (".tga", "TGA", True),
}

_EXT_TO_FMT: dict[str, str] = {
    ".png": "PNG",
    ".jpg": "JPG",
    ".jpeg": "JPG",
    ".webp": "WEBP",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".gif": "GIF",
    ".ppm": "PPM",
    ".tga": "TGA",
}

_RESAMPLES = {
    "lanczos": Image.Resampling.LANCZOS,
    "bicubic": Image.Resampling.BICUBIC,
    "bilinear": Image.Resampling.BILINEAR,
    "nearest": Image.Resampling.NEAREST,
}

_ASPECTS = {
    "1:1": (1, 1),
    "16:9": (16, 9),
    "9:16": (9, 16),
    "4:3": (4, 3),
}

_OVERWRITE_PARAM = ParamSpec(
    "overwrite",
    "Overwrite",
    "bool",
    False,
    help="Allow overwriting source or existing destination files",
)


def _infer_format(path: Path) -> str:
    return _EXT_TO_FMT.get(path.suffix.lower(), "PNG")


def _parse_color(raw: str) -> tuple[int, int, int, int]:
    text = (raw or "").strip()
    if not text:
        raise ConversionError("INVALID_INPUT", "Color value cannot be empty")
    try:
        rgb = ImageColor.getrgb(text)
    except ValueError as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid color value: {raw!r}") from exc
    if len(rgb) == 3:
        return (rgb[0], rgb[1], rgb[2], 255)
    return (rgb[0], rgb[1], rgb[2], rgb[3])


def _to_rgba(im: Image.Image) -> Image.Image:
    return im if im.mode == "RGBA" else im.convert("RGBA")


def _to_rgb(im: Image.Image, bg: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    if im.mode == "RGB":
        return im
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = _to_rgba(im)
        base = Image.new("RGB", rgba.size, bg)
        base.paste(rgba, mask=rgba.getchannel("A"))
        return base
    return im.convert("RGB")


def _split_alpha(im: Image.Image) -> tuple[Image.Image, Image.Image | None]:
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        rgba = _to_rgba(im)
        return rgba.convert("RGB"), rgba.getchannel("A")
    return _to_rgb(im), None


def _reattach_alpha(rgb: Image.Image, alpha: Image.Image | None) -> Image.Image:
    if alpha is None:
        return rgb
    rgba = rgb.convert("RGBA")
    rgba.putalpha(alpha)
    return rgba


def _open_image(path: Path, transpose: bool = True) -> Image.Image:
    p = require_valid_file(path)
    try:
        with Image.open(p) as im:
            im.load()
            if transpose:
                out = ImageOps.exif_transpose(im)
                return out if out is not im else im.copy()
            return im.copy()
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt image '{p.name}': {exc}") from exc


def _iter_frames(path: Path) -> list[tuple[Image.Image, int]]:
    p = require_valid_file(path)
    frames: list[tuple[Image.Image, int]] = []
    try:
        with Image.open(p) as im:
            for frame in ImageSequence.Iterator(im):
                frame.load()
                dur = int(frame.info.get("duration", im.info.get("duration", 100)) or 100)
                frames.append((_to_rgba(frame).copy(), dur))
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as exc:
        raise ConversionError("INVALID_INPUT", f"Invalid or corrupt animated image '{p.name}': {exc}") from exc
    if not frames:
        raise ConversionError("INVALID_INPUT", f"No frames found in '{p.name}'")
    return frames


def _encode_image_bytes(
    im: Image.Image,
    fmt: str,
    quality: int = 90,
    lossless: bool = False,
    bg: tuple[int, int, int] = (255, 255, 255),
    **extra: Any,
) -> bytes:
    if fmt not in _FMT_META:
        raise ConversionError("UNSUPPORTED_FORMAT", f"Unsupported output image format: {fmt}")
    _, pil_fmt, supports_alpha = _FMT_META[fmt]
    work = im
    if fmt == "ICO" and (work.width > 256 or work.height > 256) and "sizes" not in extra:
        work = ImageOps.contain(work, (256, 256), method=Image.Resampling.LANCZOS)
    if not supports_alpha:
        work = _to_rgb(work, bg)
    elif fmt == "ICO":
        work = _to_rgba(work)
    elif work.mode not in ("RGB", "RGBA", "L", "P"):
        work = _to_rgba(work)

    save_kw: dict[str, Any] = dict(extra)
    if fmt == "JPG":
        save_kw.setdefault("quality", quality)
        save_kw.setdefault("optimize", True)
    elif fmt == "WEBP":
        save_kw.setdefault("quality", quality)
        save_kw.setdefault("lossless", lossless)
    elif fmt == "PNG":
        save_kw.setdefault("optimize", True)

    buf = io.BytesIO()
    try:
        work.save(buf, format=pil_fmt, **save_kw)
    except (OSError, ValueError) as exc:
        raise ConversionError("INVALID_INPUT", f"Failed to encode image as {fmt}: {exc}") from exc
    return buf.getvalue()


def _write_atomic_bytes(out_path: Path, data: bytes) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.stem}.{uuid.uuid4().hex[:8]}.tmp{out_path.suffix}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, out_path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return out_path


def _save_image(
    im: Image.Image,
    src: Path,
    out_dir: Path | None,
    fmt: str,
    suffix: str = "",
    overwrite: bool = False,
    quality: int = 90,
    lossless: bool = False,
    bg: tuple[int, int, int] = (255, 255, 255),
    **extra: Any,
) -> Path:
    ext = _FMT_META[fmt][0]
    payload = _encode_image_bytes(im, fmt, quality=quality, lossless=lossless, bg=bg, **extra)
    out = safe_out_path(src, out_dir, ext=ext, suffix=suffix, overwrite=overwrite)
    return _write_atomic_bytes(out, payload)


def _anchor_xy(cw: int, ch: int, ow: int, oh: int, anchor: str, margin: int) -> tuple[int, int]:
    v, h = ("center", "center") if anchor == "center" else anchor.split("_", 1)
    if h == "left":
        x = margin
    elif h == "center":
        x = (cw - ow) // 2
    else:
        x = cw - ow - margin

    if v == "top":
        y = margin
    elif v == "center":
        y = (ch - oh) // 2
    else:
        y = ch - oh - margin
    return x, y


def _json_safe(val: Any) -> Any:
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace").rstrip("\x00")
    if isinstance(val, (tuple, list)):
        return [_json_safe(v) for v in val]
    if isinstance(val, dict):
        return {str(k): _json_safe(v) for k, v in val.items()}
    if hasattr(val, "numerator") and hasattr(val, "denominator"):
        return float(val) if getattr(val, "denominator", 0) else None
    if isinstance(val, (str, int, float, bool)) or val is None:
        return val
    return str(val)


def _run_convert(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    fmt = params["format"]
    bg = _parse_color(params["bg_color"])[:3]
    im = _open_image(src)
    out = _save_image(
        im,
        src,
        out_dir,
        fmt,
        overwrite=params["overwrite"],
        quality=params["quality"],
        lossless=params["lossless"],
        bg=bg,
    )
    return JobResult(
        True,
        "img_convert",
        [str(out)],
        {"format": fmt, "width": im.width, "height": im.height, "size_bytes": out.stat().st_size},
    )


def _run_resize(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _open_image(src)
    orig_size = [im.width, im.height]
    mode = params["mode"]
    w = params["width"]
    h = params["height"]
    method = _RESAMPLES[params["resample"]]

    if mode == "scale":
        nw = max(1, round(im.width * params["scale_percent"] / 100.0))
        nh = max(1, round(im.height * params["scale_percent"] / 100.0))
        resized = im.resize((nw, nh), resample=method)
    elif mode == "exact":
        if w <= 0 or h <= 0:
            raise ConversionError("INVALID_INPUT", "Exact resize requires both width > 0 and height > 0")
        resized = im.resize((w, h), resample=method)
    else:
        if w <= 0 and h <= 0:
            raise ConversionError("INVALID_INPUT", "Fit resize requires width > 0 or height > 0")
        if w <= 0:
            w = max(1, round(im.width * (h / im.height)))
        elif h <= 0:
            h = max(1, round(im.height * (w / im.width)))
        resized = ImageOps.contain(im, (w, h), method=method)

    fmt = _infer_format(src)
    out = _save_image(resized, src, out_dir, fmt, suffix="_resized", overwrite=params["overwrite"])
    return JobResult(
        True,
        "img_resize",
        [str(out)],
        {"orig_size": orig_size, "new_size": [resized.width, resized.height]},
    )


def _run_compress(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    fmt = params["format"]
    target_kb = params["target_kb"]
    if target_kb > 0 and fmt == "PNG":
        raise ConversionError("INVALID_INPUT", "Target KB binary search is supported for JPG and WEBP only")
    if fmt == "AUTO":
        inferred = _infer_format(src)
        if target_kb > 0 and inferred not in ("JPG", "WEBP"):
            fmt = "WEBP"
        elif inferred in ("JPG", "WEBP", "PNG"):
            fmt = inferred
        else:
            fmt = "WEBP"

    im = _open_image(src)
    if target_kb <= 0:
        quality_used = params["quality"]
        extra = {"compress_level": 9} if fmt == "PNG" else {}
        payload = _encode_image_bytes(im, fmt, quality=quality_used, **extra)
        target_reached = True
    else:
        limit = target_kb * 1024
        hi_buf = _encode_image_bytes(im, fmt, quality=95)
        if len(hi_buf) <= limit:
            payload, quality_used, target_reached = hi_buf, 95, True
        else:
            lo_buf = _encode_image_bytes(im, fmt, quality=1)
            if len(lo_buf) > limit:
                payload, quality_used, target_reached = lo_buf, 1, False
            else:
                # shortcut: binary search bounded to 8 steps over quality 1..95 without downscaling dimensions
                lo, hi = 1, 95
                best_buf, best_q = lo_buf, 1
                for _ in range(8):
                    if lo > hi:
                        break
                    mid = (lo + hi) // 2
                    cand = _encode_image_bytes(im, fmt, quality=mid)
                    if len(cand) <= limit:
                        best_buf, best_q = cand, mid
                        lo = mid + 1
                    else:
                        hi = mid - 1
                payload, quality_used, target_reached = best_buf, best_q, True

    out = safe_out_path(src, out_dir, ext=_FMT_META[fmt][0], suffix="_compressed", overwrite=params["overwrite"])
    _write_atomic_bytes(out, payload)
    return JobResult(
        True,
        "img_compress",
        [str(out)],
        {
            "format": fmt,
            "quality_used": quality_used,
            "target_kb": target_kb,
            "target_reached": target_reached,
            "size_bytes": len(payload),
        },
    )


def _run_crop_pad(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _open_image(src)
    mode = params["mode"]
    w, h = im.size

    if mode in ("aspect_crop", "aspect_pad"):
        aw, ah = _ASPECTS[params["aspect"]]
        target_ratio = aw / ah
        cur_ratio = w / h
        if mode == "aspect_crop":
            if cur_ratio > target_ratio:
                nw = max(1, round(h * target_ratio))
                left = (w - nw) // 2
                result_im = im.crop((left, 0, left + nw, h))
            else:
                nh = max(1, round(w / target_ratio))
                top = (h - nh) // 2
                result_im = im.crop((0, top, w, top + nh))
        else:
            pad_rgba = _parse_color(params["pad_color"])
            if cur_ratio > target_ratio:
                cw, ch = w, max(h, round(w / target_ratio))
            else:
                cw, ch = max(w, round(h * target_ratio)), h
            work = _to_rgba(im) if (im.mode in ("RGBA", "LA", "PA") or pad_rgba[3] < 255) else _to_rgb(im)
            bg_fill: Any = pad_rgba if work.mode == "RGBA" else pad_rgba[:3]
            canvas = Image.new(work.mode, (cw, ch), bg_fill)
            canvas.paste(work, ((cw - w) // 2, (ch - h) // 2))
            result_im = canvas
    elif mode == "rect_px":
        x = round(params["x"])
        y = round(params["y"])
        rw = round(params["width"])
        rh = round(params["height"])
        if rw <= 0 or rh <= 0 or x < 0 or y < 0 or x + rw > w or y + rh > h:
            raise ConversionError(
                "INVALID_INPUT",
                f"Pixel crop rect ({x},{y},{rw},{rh}) out of bounds for {w}x{h}",
            )
        result_im = im.crop((x, y, x + rw, y + rh))
    else:
        nx, ny, nw_f, nh_f = params["x"], params["y"], params["width"], params["height"]
        if nw_f <= 0 or nh_f <= 0 or nx < 0 or ny < 0 or nx + nw_f > 1.0001 or ny + nh_f > 1.0001:
            raise ConversionError("INVALID_INPUT", "Normalized crop rect must fit within [0, 1]")
        left = max(0, min(w - 1, round(nx * w)))
        top = max(0, min(h - 1, round(ny * h)))
        right = max(left + 1, min(w, round((nx + nw_f) * w)))
        bottom = max(top + 1, min(h, round((ny + nh_f) * h)))
        result_im = im.crop((left, top, right, bottom))

    out = _save_image(result_im, src, out_dir, _infer_format(src), suffix="_crop", overwrite=params["overwrite"])
    return JobResult(True, "img_crop_pad", [str(out)], {"size": [result_im.width, result_im.height]})


def _run_rotate_flip(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _open_image(src)
    angle = params["angle"]
    flip = params["flip"]
    expand = params["expand"]
    bg_rgba = _parse_color(params["bg_color"])

    work = im
    if flip in ("horizontal", "both"):
        work = work.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    if flip in ("vertical", "both"):
        work = work.transpose(Image.Transpose.FLIP_TOP_BOTTOM)

    norm_angle = angle % 360.0
    if norm_angle != 0.0:
        fmt = _infer_format(src)
        supports_alpha = _FMT_META[fmt][2]
        if abs(norm_angle % 90.0) > 1e-6 and bg_rgba[3] < 255 and supports_alpha:
            work = _to_rgba(work)
        fill: Any = bg_rgba if work.mode == "RGBA" else bg_rgba[:3]
        work = work.rotate(angle, resample=Image.Resampling.BICUBIC, expand=expand, fillcolor=fill)

    out = _save_image(work, src, out_dir, _infer_format(src), suffix="_rot", overwrite=params["overwrite"])
    return JobResult(True, "img_rotate_flip", [str(out)], {"size": [work.width, work.height]})


def _run_tone(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _open_image(src)
    rgb, alpha = _split_alpha(im)

    for cls, key in (
        (ImageEnhance.Brightness, "brightness"),
        (ImageEnhance.Contrast, "contrast"),
        (ImageEnhance.Color, "saturation"),
        (ImageEnhance.Sharpness, "sharpness"),
    ):
        factor = params[key]
        if factor != 1.0:
            rgb = cls(rgb).enhance(factor)

    out_im = _reattach_alpha(rgb, alpha)
    out = _save_image(out_im, src, out_dir, _infer_format(src), suffix="_tone", overwrite=params["overwrite"])
    return JobResult(True, "img_tone", [str(out)], {"size": [out_im.width, out_im.height]})


def _run_filter(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    import numpy as np

    src = inputs[0]
    im = _open_image(src)
    flt = params["filter"]
    strength = params["strength"]
    rgb, alpha = _split_alpha(im)

    if flt == "grayscale":
        res_rgb = ImageOps.grayscale(rgb).convert("RGB")
    elif flt == "sepia":
        arr = np.asarray(rgb, dtype=np.float32)
        matrix = np.array(
            [
                [0.393, 0.769, 0.189],
                [0.349, 0.686, 0.168],
                [0.272, 0.534, 0.131],
            ],
            dtype=np.float32,
        )
        sep = np.clip(arr @ matrix.T, 0, 255).astype(np.uint8)
        res_rgb = Image.fromarray(sep, mode="RGB")
    elif flt == "invert":
        res_rgb = ImageOps.invert(rgb)
    elif flt == "blur":
        res_rgb = rgb.filter(ImageFilter.GaussianBlur(radius=strength))
    elif flt == "sharpen":
        res_rgb = rgb.filter(ImageFilter.UnsharpMask(radius=max(0.5, strength), percent=160, threshold=3))
    else:
        res_rgb = rgb.filter(ImageFilter.EMBOSS)

    out_im = _reattach_alpha(res_rgb, alpha)
    out = _save_image(out_im, src, out_dir, _infer_format(src), suffix=f"_{flt}", overwrite=params["overwrite"])
    return JobResult(True, "img_filter", [str(out)], {"filter": flt})


def _run_cv_fx(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    import cv2
    import numpy as np

    src = inputs[0]
    im = _open_image(src)
    rgb, alpha = _split_alpha(im)
    bgr = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
    fx = params["effect"]

    if fx == "pencil_sketch":
        sigma_s = max(10.0, min(200.0, params["strength"] * 6.0))
        _, out_bgr = cv2.pencilSketch(bgr, sigma_s=sigma_s, sigma_r=0.07, shade_factor=0.05)
    elif fx == "canny_edges":
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        edges = cv2.Canny(gray, params["threshold1"], params["threshold2"])
        out_bgr = cv2.cvtColor(edges, cv2.COLOR_GRAY2BGR)
    elif fx == "adaptive_threshold":
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
        block = max(3, int(round(params["strength"])) | 1)
        th = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, block, 2)
        out_bgr = cv2.cvtColor(th, cv2.COLOR_GRAY2BGR)
    else:
        h_val = params["strength"]
        out_bgr = cv2.fastNlMeansDenoisingColored(bgr, None, h=h_val, hColor=h_val, templateWindowSize=7, searchWindowSize=21)

    res_rgb = Image.fromarray(cv2.cvtColor(out_bgr, cv2.COLOR_BGR2RGB), mode="RGB")
    out_im = _reattach_alpha(res_rgb, alpha)
    out = _save_image(out_im, src, out_dir, _infer_format(src), suffix=f"_{fx}", overwrite=params["overwrite"])
    return JobResult(True, "img_cv_fx", [str(out)], {"effect": fx})


def _run_watermark(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    text = params["text"].strip()
    logo_raw = params["logo_path"].strip()
    if not text and not logo_raw:
        raise ConversionError("INVALID_INPUT", "Provide watermark text or logo_path")

    base = _to_rgba(_open_image(src))
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    opacity = params["opacity"]
    margin = params["margin"]

    if logo_raw:
        logo = _to_rgba(_open_image(Path(logo_raw)))
        target_w = max(8, round(base.width * params["scale"]))
        target_h = max(8, round(logo.height * (target_w / logo.width)))
        logo = logo.resize((target_w, target_h), resample=Image.Resampling.LANCZOS)
        a = logo.getchannel("A").point(lambda p: round(p * opacity))
        logo.putalpha(a)
        x, y = _anchor_xy(base.width, base.height, logo.width, logo.height, params["anchor"], margin)
        overlay.paste(logo, (x, y), logo)
    else:
        col = _parse_color(params["color"])
        font_px = max(10, round(base.width * params["scale"] * 0.5))
        font = ImageFont.load_default(size=font_px)
        draw = ImageDraw.Draw(overlay)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        tw, th = max(1, right - left), max(1, bottom - top)
        x, y = _anchor_xy(base.width, base.height, tw, th, params["anchor"], margin)
        fill = (col[0], col[1], col[2], max(1, min(255, round(255 * opacity))))
        draw.text((x - left, y - top), text, font=font, fill=fill)

    combined = Image.alpha_composite(base, overlay)
    out = _save_image(combined, src, out_dir, _infer_format(src), suffix="_wm", overwrite=params["overwrite"])
    return JobResult(True, "img_watermark", [str(out)], {"anchor": params["anchor"]})


def _run_frame(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _to_rgba(_open_image(src))
    radius = params["radius"]
    border_px = params["border_px"]
    shadow_px = params["shadow_px"]
    border_col = _parse_color(params["border_color"])
    bg_col = _parse_color(params["bg_color"])

    if border_px > 0:
        bordered = Image.new("RGBA", (im.width + 2 * border_px, im.height + 2 * border_px), border_col)
        bordered.paste(im, (border_px, border_px), im)
        work = bordered
    else:
        work = im

    if radius > 0:
        mask = Image.new("L", work.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, work.width - 1, work.height - 1), radius=radius, fill=255)
        rounded = Image.new("RGBA", work.size, (0, 0, 0, 0))
        rounded.paste(work, (0, 0), mask)
        work = rounded

    pad = shadow_px
    cw, ch = work.width + 2 * pad, work.height + 2 * pad
    canvas = Image.new("RGBA", (cw, ch), bg_col)
    if shadow_px > 0:
        sil = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
        alpha_sil = work.getchannel("A").point(lambda a: round(a * 0.45))
        shadow_layer = Image.new("RGBA", work.size, (0, 0, 0, 255))
        shadow_layer.putalpha(alpha_sil)
        offset_y = max(1, shadow_px // 4)
        sil.paste(shadow_layer, (pad, min(ch - work.height, pad + offset_y)))
        sil = sil.filter(ImageFilter.GaussianBlur(radius=max(1, shadow_px // 2)))
        canvas = Image.alpha_composite(canvas, sil)

    fg_layer = Image.new("RGBA", (cw, ch), (0, 0, 0, 0))
    fg_layer.paste(work, (pad, pad), work)
    final = Image.alpha_composite(canvas, fg_layer)

    out = _save_image(final, src, out_dir, "PNG", suffix="_framed", overwrite=params["overwrite"])
    return JobResult(True, "img_frame", [str(out)], {"size": [final.width, final.height]})


def _run_contact_sheet(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    cols = params["cols"]
    thumb = params["thumb_size"]
    gap = params["gap"]
    labels = params["labels"]
    bg_col = _parse_color(params["bg_color"])

    loaded = [(p.name, _to_rgba(_open_image(p))) for p in inputs]
    rows = math.ceil(len(loaded) / cols)
    label_h = 20 if labels else 0
    cell_h = thumb + label_h
    cw = cols * thumb + (cols + 1) * gap
    ch = rows * cell_h + (rows + 1) * gap

    sheet = Image.new("RGBA", (cw, ch), bg_col)
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=12)
    luma = 0.299 * bg_col[0] + 0.587 * bg_col[1] + 0.114 * bg_col[2]
    text_col = (245, 246, 248, 255) if luma < 140 else (15, 23, 42, 255)

    for idx, (name, im) in enumerate(loaded):
        r, c = divmod(idx, cols)
        x0 = gap + c * (thumb + gap)
        y0 = gap + r * (cell_h + gap)
        fit = ImageOps.contain(im, (thumb, thumb), method=Image.Resampling.LANCZOS)
        sheet.paste(fit, (x0 + (thumb - fit.width) // 2, y0 + (thumb - fit.height) // 2), fit)
        if labels:
            short = name if len(name) <= 18 else f"{name[:15]}..."
            draw.text((x0 + 2, y0 + thumb + 4), short, font=font, fill=text_col)

    out = _save_image(sheet, inputs[0], out_dir, "PNG", suffix="_contact_sheet", overwrite=params["overwrite"])
    return JobResult(True, "img_contact_sheet", [str(out)], {"count": len(loaded), "grid": [cols, rows]})


def _run_exif(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _open_image(src, transpose=False)
    exif = im.getexif()
    parsed: dict[str, Any] = {}
    for tag_id, val in exif.items():
        parsed[str(ExifTags.TAGS.get(tag_id, tag_id))] = _json_safe(val)
    try:
        gps_ifd = exif.get_ifd(0x8825)
        if gps_ifd:
            parsed["GPSInfo"] = {str(ExifTags.GPSTAGS.get(k, k)): _json_safe(v) for k, v in gps_ifd.items()}
    except Exception:
        pass

    if params["action"] == "inspect":
        out = safe_out_path(src, out_dir, ext=".json", suffix="_exif", overwrite=params["overwrite"])
        _write_atomic_bytes(out, json.dumps(parsed, indent=2).encode("utf-8"))
        return JobResult(True, "img_exif", [str(out)], {"exif": parsed, "tag_count": len(parsed)})

    oriented = ImageOps.exif_transpose(im) or im
    clean = Image.frombytes(oriented.mode, oriented.size, oriented.tobytes())
    if oriented.mode == "P":
        pal = oriented.getpalette()
        if pal is not None:
            clean.putpalette(pal)
    out = _save_image(clean, src, out_dir, _infer_format(src), suffix="_noexif", overwrite=params["overwrite"])
    return JobResult(True, "img_exif", [str(out)], {"stripped": True, "original_tag_count": len(parsed)})


def _run_ico_bundle(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    raw_tokens = [tok.strip() for tok in params["sizes"].split(",") if tok.strip()]
    if not raw_tokens:
        raise ConversionError("INVALID_INPUT", "ICO sizes cannot be empty")
    parsed_sizes: list[int] = []
    for tok in raw_tokens:
        try:
            s = int(tok)
        except ValueError as exc:
            raise ConversionError("INVALID_INPUT", f"Invalid ICO size: {tok!r}") from exc
        if not (8 <= s <= 256):
            raise ConversionError("INVALID_INPUT", f"ICO sizes must be between 8 and 256, got {s}")
        if s not in parsed_sizes:
            parsed_sizes.append(s)
    parsed_sizes.sort()

    im = _to_rgba(_open_image(src))
    side = max(im.width, im.height)
    square = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    square.paste(im, ((side - im.width) // 2, (side - im.height) // 2), im)
    max_s = max(parsed_sizes)
    if square.width != max_s:
        square = square.resize((max_s, max_s), resample=Image.Resampling.LANCZOS)

    out = _save_image(
        square,
        src,
        out_dir,
        "ICO",
        suffix="_bundle",
        overwrite=params["overwrite"],
        sizes=[(s, s) for s in parsed_sizes],
    )
    return JobResult(True, "img_ico_bundle", [str(out)], {"sizes": parsed_sizes})


def _run_to_pdf(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    page_size = params["page_size"]
    margin = params["margin_px"]
    buf = io.BytesIO()
    c = pdf_canvas.Canvas(buf)

    for p in inputs:
        im = _to_rgb(_open_image(p))
        iw, ih = im.size
        img_buf = io.BytesIO()
        im.save(img_buf, format="PNG")
        img_buf.seek(0)
        reader = ImageReader(img_buf)

        if page_size == "image":
            c.setPageSize((iw, ih))
            c.drawImage(reader, 0, 0, width=iw, height=ih)
        else:
            pw, ph = A4 if page_size == "A4" else letter
            c.setPageSize((pw, ph))
            avail_w = max(1.0, pw - 2 * margin)
            avail_h = max(1.0, ph - 2 * margin)
            scale = min(avail_w / iw, avail_h / ih)
            dw, dh = iw * scale, ih * scale
            c.drawImage(reader, (pw - dw) / 2.0, (ph - dh) / 2.0, width=dw, height=dh)
        c.showPage()

    c.save()
    out = safe_out_path(inputs[0], out_dir, ext=".pdf", suffix="_images", overwrite=params["overwrite"])
    _write_atomic_bytes(out, buf.getvalue())
    return JobResult(True, "img_to_pdf", [str(out)], {"page_count": len(inputs), "page_size": page_size})


def _run_anim_frames(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    mode = params["mode"]
    if mode == "extract":
        if len(inputs) != 1:
            raise ConversionError("INVALID_INPUT", "Extract mode accepts exactly one animated image")
        src = inputs[0]
        frames = _iter_frames(src)
        outputs: list[str] = []
        for idx, (frame, _) in enumerate(frames):
            out = _save_image(
                frame,
                src,
                out_dir,
                "PNG",
                suffix=f"_frame_{idx:03d}",
                overwrite=params["overwrite"],
            )
            outputs.append(str(out))
        return JobResult(True, "img_anim_frames", outputs, {"frame_count": len(outputs)})

    frames_rgba = [_to_rgba(_open_image(p)) for p in inputs]
    base_size = frames_rgba[0].size
    aligned = [
        f if f.size == base_size else ImageOps.pad(f, base_size, color=(0, 0, 0, 0))
        for f in frames_rgba
    ]
    fmt = params["format"]
    ext, pil_fmt, _ = _FMT_META[fmt]
    buf = io.BytesIO()
    save_kw: dict[str, Any] = {
        "format": pil_fmt,
        "save_all": True,
        "append_images": aligned[1:],
        "duration": params["duration_ms"],
        "loop": params["loop"],
    }
    if fmt == "GIF":
        save_kw["disposal"] = 2
    aligned[0].save(buf, **save_kw)
    out = safe_out_path(inputs[0], out_dir, ext=ext, suffix="_anim", overwrite=params["overwrite"])
    _write_atomic_bytes(out, buf.getvalue())
    return JobResult(True, "img_anim_frames", [str(out)], {"frame_count": len(aligned), "format": fmt})


def _run_palette(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    src = inputs[0]
    im = _to_rgb(_open_image(src))
    thumb = im.copy()
    thumb.thumbnail((200, 200), resample=Image.Resampling.BILINEAR)
    n = params["colors"]
    quant = thumb.quantize(colors=n, method=Image.Quantize.MEDIANCUT)
    raw_colors = quant.getcolors(maxcolors=n + 32) or []
    palette_data = quant.getpalette() or []
    total = max(1, sum(c for c, _ in raw_colors))

    entries: list[dict[str, Any]] = []
    for count, pal_idx in sorted(raw_colors, key=lambda item: item[0], reverse=True)[:n]:
        base = pal_idx * 3
        if base + 2 >= len(palette_data):
            continue
        r, g, b = int(palette_data[base]), int(palette_data[base + 1]), int(palette_data[base + 2])
        entries.append(
            {
                "hex": f"#{r:02X}{g:02X}{b:02X}",
                "rgb": [r, g, b],
                "ratio": round(count / total, 4),
            }
        )

    swatch_w = max(360, len(entries) * 90)
    swatch_h = 110
    swatch = Image.new("RGB", (swatch_w, swatch_h), (20, 21, 25))
    draw = ImageDraw.Draw(swatch)
    font = ImageFont.load_default(size=12)
    cell_w = swatch_w / max(1, len(entries))
    for idx, entry in enumerate(entries):
        x0 = round(idx * cell_w)
        x1 = round((idx + 1) * cell_w)
        r, g, b = entry["rgb"]
        draw.rectangle((x0, 0, x1 - 1, swatch_h - 1), fill=(r, g, b))
        luma = 0.299 * r + 0.587 * g + 0.114 * b
        fg = (15, 23, 42) if luma > 150 else (245, 246, 248)
        draw.text((x0 + 8, swatch_h - 24), entry["hex"], font=font, fill=fg)

    swatch_out = _save_image(swatch, src, out_dir, "PNG", suffix="_palette", overwrite=params["overwrite"])
    outputs = [str(swatch_out)]

    css_lines = [":root {"] + [f"  --color-{i}: {e['hex']};" for i, e in enumerate(entries, start=1)] + ["}"]
    css_text = "\n".join(css_lines) + "\n"
    out_fmt = params["output_format"]
    if out_fmt in ("json", "both"):
        json_out = safe_out_path(src, out_dir, ext=".json", suffix="_palette", overwrite=params["overwrite"])
        _write_atomic_bytes(json_out, json.dumps({"colors": entries}, indent=2).encode("utf-8"))
        outputs.append(str(json_out))
    if out_fmt in ("css", "both"):
        css_out = safe_out_path(src, out_dir, ext=".css", suffix="_palette", overwrite=params["overwrite"])
        _write_atomic_bytes(css_out, css_text.encode("utf-8"))
        outputs.append(str(css_out))

    return JobResult(True, "img_palette", outputs, {"colors": entries, "css": css_text})


def _run_alpha(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    import numpy as np

    src = inputs[0]
    im = _open_image(src)
    col = _parse_color(params["color"])

    if params["mode"] == "flatten":
        flat = _to_rgb(im, bg=col[:3])
        out = _save_image(flat, src, out_dir, _infer_format(src), suffix="_flat", overwrite=params["overwrite"])
        return JobResult(True, "img_alpha", [str(out)], {"mode": "flatten", "color": params["color"]})

    rgba = _to_rgba(im)
    arr = np.asarray(rgba, dtype=np.int16).copy()
    target = np.array(col[:3], dtype=np.int16)
    dist = np.max(np.abs(arr[:, :, :3] - target), axis=2)
    mask = dist <= params["tolerance"]
    arr[mask, 3] = 0
    keyed = Image.fromarray(arr.astype(np.uint8), mode="RGBA")
    out = _save_image(keyed, src, out_dir, "PNG", suffix="_alpha", overwrite=params["overwrite"])
    return JobResult(
        True,
        "img_alpha",
        [str(out)],
        {"mode": "colorkey", "keyed_pixels": int(np.sum(mask))},
    )


def _run_stitch_diff(inputs: list[Path], params: dict[str, Any], out_dir: Path | None) -> JobResult:
    import numpy as np

    if len(inputs) < 2:
        raise ConversionError("INVALID_INPUT", "img_stitch_diff requires at least 2 input images")
    mode = params["mode"]
    gap = params["gap"]
    bg_col = _parse_color(params["bg_color"])

    if mode == "diff":
        if len(inputs) != 2:
            raise ConversionError("INVALID_INPUT", "Diff mode compares exactly 2 input images")
        im1 = _to_rgb(_open_image(inputs[0]))
        im2 = _to_rgb(_open_image(inputs[1]))
        if im2.size != im1.size:
            im2 = im2.resize(im1.size, resample=Image.Resampling.BILINEAR)
        a1 = np.asarray(im1, dtype=np.int16)
        a2 = np.asarray(im2, dtype=np.int16)
        max_delta = np.max(np.abs(a1 - a2), axis=2)
        diff_mask = max_delta > params["threshold"]
        gray = np.asarray(ImageOps.grayscale(im1).convert("RGB"), dtype=np.uint8).copy()
        gray = (gray // 2).astype(np.uint8)
        gray[diff_mask] = (255, 48, 48)
        diff_im = Image.fromarray(gray, mode="RGB")
        diff_pixels = int(np.sum(diff_mask))
        total_pixels = int(diff_mask.size)
        out = _save_image(diff_im, inputs[0], out_dir, "PNG", suffix="_diff", overwrite=params["overwrite"])
        return JobResult(
            True,
            "img_stitch_diff",
            [str(out)],
            {
                "mode": "diff",
                "diff_pixels": diff_pixels,
                "total_pixels": total_pixels,
                "diff_ratio": round(diff_pixels / max(1, total_pixels), 6),
            },
        )

    imgs = [_to_rgba(_open_image(p)) for p in inputs]
    if mode == "horizontal":
        cw = sum(i.width for i in imgs) + gap * (len(imgs) - 1)
        ch = max(i.height for i in imgs)
        canvas = Image.new("RGBA", (cw, ch), bg_col)
        x = 0
        for im in imgs:
            canvas.paste(im, (x, (ch - im.height) // 2), im)
            x += im.width + gap
    else:
        cw = max(i.width for i in imgs)
        ch = sum(i.height for i in imgs) + gap * (len(imgs) - 1)
        canvas = Image.new("RGBA", (cw, ch), bg_col)
        y = 0
        for im in imgs:
            canvas.paste(im, ((cw - im.width) // 2, y), im)
            y += im.height + gap

    out = _save_image(canvas, inputs[0], out_dir, "PNG", suffix="_stitched", overwrite=params["overwrite"])
    return JobResult(True, "img_stitch_diff", [str(out)], {"mode": mode, "size": [canvas.width, canvas.height]})


def register_images() -> list[ToolSpec]:
    """Register all 18 IMG tools in the central registry and return their specs."""
    specs = [
        ToolSpec(
            id="img_convert",
            category="IMG",
            name="Image Format Convert",
            description="Convert between PNG, JPG, WEBP, BMP, TIFF, GIF, ICO, PPM, and TGA",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("format", "Target Format", "choice", "WEBP", choices=tuple(_FMT_META.keys())),
                ParamSpec("quality", "Quality", "int", 90, min_val=1, max_val=100),
                ParamSpec("lossless", "Lossless WEBP", "bool", False),
                ParamSpec("bg_color", "Alpha Fill Color", "str", "#FFFFFF"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_convert,
        ),
        ToolSpec(
            id="img_resize",
            category="IMG",
            name="Batch Resize Images",
            description="Resize by exact dimensions, aspect fit box, or percentage scale",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("mode", "Resize Mode", "choice", "fit", choices=("fit", "exact", "scale")),
                ParamSpec("width", "Width (px)", "int", 800, min_val=0, max_val=16384),
                ParamSpec("height", "Height (px)", "int", 600, min_val=0, max_val=16384),
                ParamSpec("scale_percent", "Scale (%)", "float", 50.0, min_val=1.0, max_val=1000.0),
                ParamSpec("resample", "Resample", "choice", "lanczos", choices=tuple(_RESAMPLES.keys())),
                _OVERWRITE_PARAM,
            ),
            runner=_run_resize,
        ),
        ToolSpec(
            id="img_compress",
            category="IMG",
            name="Smart Target-KB Compress",
            description="Optimize image quality or binary-search target file size in KB",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("format", "Output Format", "choice", "AUTO", choices=("AUTO", "JPG", "WEBP", "PNG")),
                ParamSpec("quality", "Quality", "int", 80, min_val=1, max_val=100),
                ParamSpec("target_kb", "Target Size (KB, 0=off)", "int", 0, min_val=0, max_val=50000),
                _OVERWRITE_PARAM,
            ),
            runner=_run_compress,
        ),
        ToolSpec(
            id="img_crop_pad",
            category="IMG",
            name="Crop & Aspect Pad",
            description="Crop by px/normalized rect or aspect-ratio crop and letterbox pad",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "aspect_crop", choices=("aspect_crop", "aspect_pad", "rect_px", "rect_norm")),
                ParamSpec("aspect", "Aspect Ratio", "choice", "1:1", choices=tuple(_ASPECTS.keys())),
                ParamSpec("x", "X", "float", 0.0, min_val=0.0, max_val=100000.0),
                ParamSpec("y", "Y", "float", 0.0, min_val=0.0, max_val=100000.0),
                ParamSpec("width", "Width", "float", 0.0, min_val=0.0, max_val=100000.0),
                ParamSpec("height", "Height", "float", 0.0, min_val=0.0, max_val=100000.0),
                ParamSpec("pad_color", "Pad Color", "str", "#000000"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_crop_pad,
        ),
        ToolSpec(
            id="img_rotate_flip",
            category="IMG",
            name="Rotate & Flip Image",
            description="Rotate by 90/180/270 or custom angle and flip horizontally/vertically",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("angle", "Angle (deg)", "float", 90.0, min_val=-360.0, max_val=360.0),
                ParamSpec("flip", "Flip", "choice", "none", choices=("none", "horizontal", "vertical", "both")),
                ParamSpec("expand", "Expand Canvas", "bool", True),
                ParamSpec("bg_color", "Background Color", "str", "#00000000"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_rotate_flip,
        ),
        ToolSpec(
            id="img_tone",
            category="IMG",
            name="Tone & Light Adjust",
            description="Adjust brightness, contrast, color saturation, and sharpness",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("brightness", "Brightness", "float", 1.0, min_val=0.0, max_val=5.0),
                ParamSpec("contrast", "Contrast", "float", 1.0, min_val=0.0, max_val=5.0),
                ParamSpec("saturation", "Saturation", "float", 1.0, min_val=0.0, max_val=5.0),
                ParamSpec("sharpness", "Sharpness", "float", 1.0, min_val=0.0, max_val=5.0),
                _OVERWRITE_PARAM,
            ),
            runner=_run_tone,
        ),
        ToolSpec(
            id="img_filter",
            category="IMG",
            name="Studio Filters",
            description="Apply grayscale, sepia, invert, blur, sharpen, or emboss filters",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("filter", "Filter", "choice", "grayscale", choices=("grayscale", "sepia", "invert", "blur", "sharpen", "emboss")),
                ParamSpec("strength", "Strength / Radius", "float", 2.0, min_val=0.1, max_val=20.0),
                _OVERWRITE_PARAM,
            ),
            runner=_run_filter,
        ),
        ToolSpec(
            id="img_cv_fx",
            category="IMG",
            name="OpenCV Sketch & Denoise",
            description="Apply OpenCV pencil sketch, Canny edges, adaptive threshold, or denoise",
            engine="opencv",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("effect", "Effect", "choice", "canny_edges", choices=("pencil_sketch", "canny_edges", "adaptive_threshold", "denoise")),
                ParamSpec("threshold1", "Canny Low", "int", 80, min_val=0, max_val=500),
                ParamSpec("threshold2", "Canny High", "int", 180, min_val=1, max_val=500),
                ParamSpec("strength", "Strength / Block", "float", 10.0, min_val=1.0, max_val=50.0),
                _OVERWRITE_PARAM,
            ),
            runner=_run_cv_fx,
        ),
        ToolSpec(
            id="img_watermark",
            category="IMG",
            name="Watermark Overlay",
            description="Overlay text or logo image with opacity, scale, and 9-point anchor",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("text", "Watermark Text", "str", "OmniConvert"),
                ParamSpec("logo_path", "Logo Image Path", "str", ""),
                ParamSpec("opacity", "Opacity", "float", 0.5, min_val=0.05, max_val=1.0),
                ParamSpec("scale", "Width Scale", "float", 0.2, min_val=0.02, max_val=1.0),
                ParamSpec(
                    "anchor",
                    "Anchor",
                    "choice",
                    "bottom_right",
                    choices=(
                        "top_left",
                        "top_center",
                        "top_right",
                        "center_left",
                        "center",
                        "center_right",
                        "bottom_left",
                        "bottom_center",
                        "bottom_right",
                    ),
                ),
                ParamSpec("margin", "Margin (px)", "int", 12, min_val=0, max_val=500),
                ParamSpec("color", "Text Color", "str", "#FFFFFF"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_watermark,
        ),
        ToolSpec(
            id="img_frame",
            category="IMG",
            name="Rounded Corners & Frame",
            description="Apply rounded corners, solid border padding, and soft drop shadow",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("radius", "Corner Radius (px)", "int", 16, min_val=0, max_val=500),
                ParamSpec("border_px", "Border Width (px)", "int", 4, min_val=0, max_val=200),
                ParamSpec("border_color", "Border Color", "str", "#FFFFFF"),
                ParamSpec("shadow_px", "Shadow Padding (px)", "int", 12, min_val=0, max_val=200),
                ParamSpec("bg_color", "Canvas Color", "str", "#00000000"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_frame,
        ),
        ToolSpec(
            id="img_contact_sheet",
            category="IMG",
            name="Contact Sheet Collage",
            description="Build a labeled multi-image grid collage",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("cols", "Columns", "int", 3, min_val=1, max_val=20),
                ParamSpec("thumb_size", "Thumb Size (px)", "int", 160, min_val=32, max_val=2048),
                ParamSpec("gap", "Gap (px)", "int", 12, min_val=0, max_val=200),
                ParamSpec("labels", "Draw Labels", "bool", True),
                ParamSpec("bg_color", "Background Color", "str", "#141519"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_contact_sheet,
            multi_input=True,
        ),
        ToolSpec(
            id="img_exif",
            category="IMG",
            name="EXIF Inspect & Scrub",
            description="Export EXIF/GPS metadata to JSON or strip metadata cleanly",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("action", "Action", "choice", "inspect", choices=("inspect", "strip")),
                _OVERWRITE_PARAM,
            ),
            runner=_run_exif,
        ),
        ToolSpec(
            id="img_ico_bundle",
            category="IMG",
            name="Multi-Size ICO Builder",
            description="Generate multi-resolution Windows .ico icon bundles",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("sizes", "Icon Sizes (px)", "str", "16,32,48,64,128,256"),
                _OVERWRITE_PARAM,
            ),
            runner=_run_ico_bundle,
        ),
        ToolSpec(
            id="img_to_pdf",
            category="IMG",
            name="Images to Multi-Page PDF",
            description="Combine one or more images into a multi-page PDF document",
            engine="reportlab",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("page_size", "Page Size", "choice", "image", choices=("image", "A4", "Letter")),
                ParamSpec("margin_px", "Page Margin (pt)", "int", 24, min_val=0, max_val=200),
                _OVERWRITE_PARAM,
            ),
            runner=_run_to_pdf,
            multi_input=True,
        ),
        ToolSpec(
            id="img_anim_frames",
            category="IMG",
            name="GIF / WebP Frames",
            description="Extract animated GIF/WebP frames to PNG or build animation from images",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "extract", choices=("extract", "build")),
                ParamSpec("format", "Build Format", "choice", "GIF", choices=("GIF", "WEBP")),
                ParamSpec("duration_ms", "Frame Delay (ms)", "int", 100, min_val=10, max_val=10000),
                ParamSpec("loop", "Loop Count (0=forever)", "int", 0, min_val=0, max_val=100),
                _OVERWRITE_PARAM,
            ),
            runner=_run_anim_frames,
            multi_input=True,
        ),
        ToolSpec(
            id="img_palette",
            category="IMG",
            name="Dominant Palette Extract",
            description="Extract dominant color palette to JSON/CSS variables and swatch PNG",
            engine="pillow",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("colors", "Color Count", "int", 6, min_val=2, max_val=24),
                ParamSpec("output_format", "Data Export", "choice", "both", choices=("both", "json", "css")),
                _OVERWRITE_PARAM,
            ),
            runner=_run_palette,
        ),
        ToolSpec(
            id="img_alpha",
            category="IMG",
            name="Alpha Flatten & Mask",
            description="Flatten RGBA onto solid RGB fill or key out background color to alpha",
            engine="numpy",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "flatten", choices=("flatten", "colorkey")),
                ParamSpec("color", "Target / Fill Color", "str", "#FFFFFF"),
                ParamSpec("tolerance", "Key Tolerance", "int", 24, min_val=0, max_val=255),
                _OVERWRITE_PARAM,
            ),
            runner=_run_alpha,
        ),
        ToolSpec(
            id="img_stitch_diff",
            category="IMG",
            name="Stitch & Visual Diff",
            description="Stitch images horizontally/vertically or render a highlighted pixel diff",
            engine="numpy",
            accepts=IMG_ACCEPTS,
            params=(
                ParamSpec("mode", "Mode", "choice", "horizontal", choices=("horizontal", "vertical", "diff")),
                ParamSpec("gap", "Stitch Gap (px)", "int", 0, min_val=0, max_val=200),
                ParamSpec("bg_color", "Background Color", "str", "#000000"),
                ParamSpec("threshold", "Diff Threshold", "int", 10, min_val=0, max_val=255),
                _OVERWRITE_PARAM,
            ),
            runner=_run_stitch_diff,
            multi_input=True,
        ),
    ]
    return register_many(specs)


register_images()
