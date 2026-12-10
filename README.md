# OmniConvert

Offline-first local file conversion studio and CLI supporting **82 conversion, inspection, security, and batch utility tools** across 7 categories.

## Tool Families (82 Tools)

| Category | Count | Capabilities |
| --- | ---: | --- |
| **IMG** (Images) | 18 | Format convert (PNG/JPG/WEBP/AVIF/ICO/PDF), resize, target-KB compress, crop/pad, rotate/flip, tone, filters, OpenCV FX, watermark, frame, contact sheet, EXIF scrub, animation frames, palette, alpha mask, stitch/diff |
| **PDF** (Documents) | 15 | PDF merge, split, reorder/rotate, duplex fix, text/image extract, compress, encrypt/decrypt, stamp/watermark, metadata edit; Markdown/RST/HTML/DOCX/PDF conversions |
| **DATA** (Data & Sheets) | 14 | JSON/YAML/TOML/XML, CSV/TSV/JSONL, XLSX export/merge/split, INI/`.env`, pretty/minify/validate, tabular clean/dedup, SQLite import/export, structured diff, JSON Schema inference |
| **VID** (Video) | 10 | Transcode, target-size compress, scale/FPS, trim, merge, audio extract, mute, GIF/WebP animation, keyframe extract, rotate/speed/SRT burn-in (via FFmpeg) |
| **AUD** (Audio) | 8 | Format convert, trim, merge, resample/bitrate, loudness normalize, fade/tempo, ID3 tag edit/strip, waveform/spectrogram render (via FFmpeg) |
| **ARC** (Archives & Fonts) | 7 | Create/extract/repack/encrypt/inspect ZIP, 7Z, TAR/GZ/BZ2/XZ, RAR; font convert & subset (TTF/OTF/WOFF/WOFF2) |
| **SEC** (Security & Utils) | 10 | Encode/decode (Base64/Base32/Hex/URL), checksums (MD5/SHA/CRC32), AES-256-GCM file vault, text encoding/line endings, batch text transform, safe batch rename (undo), directory dedup (undo), split/rejoin, privacy metadata scrubber, multi-step pipelines |

## Quickstart

### Windows executable

Download `OmniConvert.exe` from the repository's Releases page. Double-click it
to open the local Studio, or run `OmniConvert.exe list` to use the CLI. Keep the
console open while using the Studio.

The executable bundles Python and the frontend. Tools that use FFmpeg, FFprobe,
or 7-Zip still need those programs available on the PC.

To build from source in Windows PowerShell with Python 3.12 x64:

```powershell
python -m pip install -r requirements-windows.txt
.\scripts\build-windows.ps1
```

The executable is written to `dist\OmniConvert.exe`.

### Web Studio (`serve`)

Starts a loopback-only HTTP server on `http://127.0.0.1:8765/` with per-process CSRF token injection (`X-Omni-Token`), same-origin checks, and isolated temporary download sessions:

```bash
python -m omniconvert serve
python -m omniconvert serve --port 8765 --no-open
```

### CLI (`list`, `inspect`, `run`)

```bash
# List all tools or filter by category / keyword
python -m omniconvert list
python -m omniconvert list --category IMG --query resize

# Inspect parameters for a specific tool
python -m omniconvert inspect img_convert

# Convert files or run parameter-only utilities
python -m omniconvert run img_convert input.png --param format=WEBP --param quality=85 --out ./out
python -m omniconvert run util_encode --param codec=base64 --param mode=encode --param text=hello --json
```

### Tests

Run the server and CLI suite, or the full test suite across all engines:

```bash
python -m unittest tests.test_server_and_cli -v
python -m unittest discover -s tests -v
```
