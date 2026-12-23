import base64
import json
import mimetypes
from pathlib import Path
from tempfile import TemporaryDirectory

from omniconvert.engines import archives_fonts, data, documents, images, subtitles, utils
from omniconvert.registry import list_tools, run_tool

_UNAVAILABLE = {"util_pipeline", "arc_protect", "util_dedup_files", "util_privacy_scrub", "pdf_render"}
_UNAVAILABLE_SUFFIXES = {".7z", ".rar", ".woff2", "dir"}
_UNAVAILABLE_CHOICES = {"7z", "woff2"}
_ANDROID_IMAGE_TOOLS = {
    "img_compress",
    "img_contact_sheet",
    "img_crop_pad",
    "img_exif",
    "img_frame",
    "img_rotate_flip",
    "img_to_pdf",
    "img_tone",
    "img_watermark",
}
_DESCRIPTIONS = {
    "arc_create": "Create a ZIP or TAR archive from files",
    "arc_extract": "Extract files from ZIP and TAR archives",
    "arc_repack": "Convert between ZIP and TAR archive formats",
    "font_convert": "Convert TTF, OTF, and WOFF fonts or inspect font metadata",
}


def encode_gif(folder, fps):
    from PIL import Image

    directory = Path(folder)
    frames = []
    try:
        for path in sorted(directory.glob("frame-*.jpg")):
            with Image.open(path) as frame:
                frames.append(frame.convert("P", palette=Image.Palette.ADAPTIVE))
        if not frames:
            raise ValueError("No video frames were decoded.")
        frames[0].save(
            directory / "output.gif", save_all=True, append_images=frames[1:],
            duration=round(1000 / fps), loop=0, disposal=2,
        )
    finally:
        for frame in frames:
            frame.close()


def catalog():
    tools = []
    for tool in list_tools():
        if tool["id"] in _UNAVAILABLE:
            continue
        if tool["category"] == "IMG" and tool["id"] not in _ANDROID_IMAGE_TOOLS:
            continue
        tool["description"] = _DESCRIPTIONS.get(tool["id"], tool["description"])
        tool["accepts"] = [ext for ext in tool["accepts"] if ext not in _UNAVAILABLE_SUFFIXES]
        if tool["id"].startswith("arc_"):
            tool["engine"] = "zipfile / tarfile"
        for param in tool["params"]:
            param["choices"] = [choice for choice in param["choices"] if choice not in _UNAVAILABLE_CHOICES]
        tool["params"] = [param for param in tool["params"] if param["name"] != "include_dirs"]
        tools.append(tool)
    return json.dumps(tools)


def run(tool_id, inputs_json, params_json, cache_dir):
    try:
        tool = next((entry for entry in json.loads(catalog()) if entry["id"] == tool_id), None)
        if tool is None:
            raise ValueError("This tool is unavailable on Android.")
        raw_params = json.loads(params_json)
        params = {}
        for spec in tool["params"]:
            name = spec["name"]
            if name in raw_params:
                value = raw_params[name]
                if spec["choices"] and value not in spec["choices"]:
                    raise ValueError(f"Unsupported value for {name}")
                params[name] = value
        with TemporaryDirectory(dir=cache_dir) as job:
            root = Path(job)
            output_dir = root / "output"
            output_dir.mkdir()
            paths = []
            for index, entry in enumerate(json.loads(inputs_json)):
                parent = root / str(index)
                parent.mkdir()
                name = Path(entry["name"].replace(chr(92), "/")).name
                if name in {"", ".", ".."}:
                    raise ValueError("Invalid input filename")
                path = parent / name
                if "*" not in tool["accepts"] and tool["accepts"] and path.suffix.lower() not in tool["accepts"]:
                    raise ValueError("Unsupported input format")
                path.write_bytes(base64.b64decode(entry["dataUrl"].split(",", 1)[1], validate=True))
                paths.append(path)
            result = run_tool(tool_id, paths, params, output_dir)
            outputs = []
            total_bytes = 0
            for path in map(Path, result.outputs):
                if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                    continue
                total_bytes += path.stat().st_size
                if total_bytes > 24 * 1024 * 1024:
                    raise ValueError("Android jobs support up to 24 MB of output.")
                mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
                outputs.append({"name": path.name, "data_url": f"data:{mime};base64,{encoded}"})
            return json.dumps({"ok": result.ok, "outputs": outputs, "data": result.data,
                               "duration_ms": result.duration_ms}, default=str)
    except Exception as error:
        return json.dumps({"ok": False, "error": {"message": str(error)}})
