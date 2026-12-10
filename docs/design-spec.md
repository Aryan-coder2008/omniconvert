# OmniConvert — Phase 1 Design Specification

**Project Target Directory:** `C:\Users\LENOVO\.gemini\antigravity\scratch\omniconvert`  
**Status:** Design Specification (Pre-Approval — Phase 1 Only)  
**Mode:** `/ponytail` (`full`) · `/design-system` · `/ui-styling` · `/ui-ux-pro-max` · `/ui-ux-designer`

---

## 1. Intent & Why

Build **OmniConvert**, a single-user, 100% offline Windows file conversion and utility suite designed to live cleanly in a personal repository. The codebase is intentionally **short, modular, and data-driven** so it can later be packaged into a Windows `.exe` (Phase 2) and wrapped with the exact same static frontend into an Android `.apk` (future phase) without rewriting the UI or design system.

**Scope Boundary:** Phase 1 builds and verifies the complete working Python core, all **82 offline features**, the vibrant zero-lag **Liquid Glass** web UI (powered by 3-layer design tokens), CLI interface, and automated verification tests. **Phase 2 (`.exe` packaging via PyInstaller/`pywebview`, Windows Explorer shell integration, and Capacitor `.apk` bundling) MUST NOT be started in Phase 1.**

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **82 genuine, working offline features** across 7 categories (Images, PDF & Docs, Data & Sheets, Video, Audio, Archives & Fonts, Security & Utilities) backed by a compact declarative `ToolSpec` registry.
- **Vibrant, zero-lag Liquid Glass UI** synthesizing the **Adaptive Workbench** (left category rail + `Ctrl+K` tool search) and **Focus Drop Card** (instant dropzone + auto-suggested actions + bottom execution dock), responsive down to `390px` mobile width for future APK reuse.
- **Strict 3-layer `/design-system` compliance:** `design-system/tokens.json` -> `tokens.css` generated via `generate-tokens.cjs` and verified with `validate-tokens.cjs` (zero hardcoded hex/px/rem outside token files).
- **100% local & offline:** zero external CDN links, zero Google Fonts fetches, zero telemetry or network uploads.
- **Self-tested with zero mistakes:** automated `unittest` suite generating real binary/text fixtures and verifying all 82 tools, edge cases, HTTP endpoints, and design-token/UI compliance.

### Non-Goals (Explicitly Deferred to Phase 2+)
- Compiling or bundling `.exe` with PyInstaller or installing `pywebview`.
- Registering Windows Explorer right-click context menus or file associations.
- Compiling Android `.apk` / Capacitor project setup.
- Proprietary closed formats lacking local offline engines (e.g., native AutoCAD `.dwg`, editable Adobe `.psd` layers, DRM-locked PDFs/media).

### Anti-Goals (Must Avoid)
- Applying `backdrop-filter: blur(...)` to 82 individual scrollable cards (causes GPU readback lag in WebView2 and Android WebView).
- Writing 82 copy-pasted converter scripts or bloated React/`node_modules` frontend toolchains.
- Using emojis as UI icons (use uniform `1.75px` stroke inline SVG icons only).
- Overwriting original input files silently when converting.

---

## 3. Environment Constraints (Verified)

- **OS:** Windows 11 x86_64
- **Python:** `3.12.10`
- **Already Installed Python Libraries (no extra `pip install` needed in Phase 1):**
  `Pillow 11.0.0`, `opencv-contrib-python 4.12.0.88`, `pypdf 6.17.0`, `reportlab 4.4.3`, `python-docx 1.2.0`, `openpyxl 3.1.5`, `pandas 3.0.5`, `PyYAML 6.0.2`, `tomlkit 0.15.1`, `beautifulsoup4 4.15.0`, `lxml 6.0.0`, `markdown-it-py 4.2.0`, `markdownify 1.2.3`, `html2text 2025.4.15`, `docutils 0.21.2`, `fonttools 4.64.0` (including `cu2quPen`), `cryptography 47.0.0`, `sqlparse 0.5.1`, `scipy 1.18.1`, `numpy 2.2.6`.
- **External CLI Tools on `PATH`:** `ffmpeg` (`N-128227`), `7z`, `node` (`v26.12.1`).
- **Missing Optional Packages (Explicitly Handled):**
  - `brotli` is not installed, so font conversion supports `TTF <-> OTF <-> WOFF` out-of-the-box, and gracefully enables `WOFF2` only when `brotli` is present (never advertising a broken `WOFF2` action if unavailable, or cleanly rejecting with an explicit dependency message).
  - `pytest` is not installed; use Python stdlib `unittest` (`python -m unittest discover -s tests -v`).

---

## 4. Approaches Considered

1. **Approach 1 — Slim Python Core + Web Design-System UI (Selected)**
   - **Architecture:** Compact Python 3.12 package (`omniconvert`) driven by a declarative `ToolSpec` registry + stdlib `ThreadingHTTPServer` serving a zero-build static HTML/CSS/JS frontend (`frontend/`). On Windows Phase 2, `pywebview` (Edge WebView2) + PyInstaller wraps this exact server into `.exe`. Later for Android, `frontend/` drops directly into Capacitor/WebView.
   - **Why Chosen:** Shortest Python backend leveraging libraries already on the machine, native 1:1 CSS token support for `/design-system`, zero `node_modules` bloat, fastest time to 82 tested working features.
2. **Approach 2 — Unified TypeScript/WASM + Thin Local Bridge (Rejected)**
   - **Trade-off:** Higher code sharing with Capacitor, but weak/bulky JS/WASM support for DOCX, PDF manipulation, OpenCV filters, fonts, and Excel styling.
3. **Approach 3 — .NET 10 MAUI / Avalonia C# (Rejected)**
   - **Trade-off:** Single C# compiler for `.exe` + `.apk`, but verbose boilerplate and CSS design tokens cannot be used natively.

---

## 5. Studio Workbench & Reference-Matched Liquid Glass Specification (v6 Calm Showcase)

### Design Read (`antislop` + Reference Video + `/design-system`)
> Reading this as: Local single-user conversion utility (Windows desktop + future mobile APK) inspired by the user's reference recording: calm centered OLED-dark static canvas (`max-width: 820px`) with a single full-width Quick Pipeline card, spacious 2-column matte cards containing minimal dark visual stages, progressive slide-up Tool Inspector Sheet (keeping Home clean while exposing all 82 converters), live theme swatches (`Forest Green`, `Midnight Blue`, `Carbon`, `Pure Black`, `Crisp Light`), and a 2-piece floating Liquid Glass bottom dock, dial `ENERGY 2 / RHYTHM 2 / MOTION 2`.

### Three-Layer Token System (`design-system/tokens.json` -> `design-tokens.css`)
- **Layer 1 (`primitive`):** 4px spacing grid (`4..24px`), radii (`8/14/18/22/9999px`), typography (`"Segoe UI Variable", "Segoe UI", system-ui` + `"Cascadia Code", ui-monospace` for extension tags/counts), motion tokens (`--dur-fast: 150ms`, `--dur-view: 240ms`, `--dur-pill: 320ms`, `--ease-spring: cubic-bezier(0.34, 1.42, 0.64, 1)`).
- **Layer 2 (`semantic` - 5 Contrast-Verified Themes, `>= 4.5:1` AA via `contrast-check.py`):**
  - **Forest Green (Default Dark):** Static canvas `#050507`, matte cards `#141519`, sunken inset well `#090A0D`, control well `#1F2128`, text `#F5F6F8` (`16.87:1`) / `#C2C6D0` (`10.67:1`) / `#949AA6` (`6.46:1`), single accent `#1E7B3C` (`#FFFFFF` `5.31:1`).
  - **Midnight Blue Dark:** Accent `#1A6ED8` (`#FFFFFF` `4.92:1`).
  - **Carbon Orange Dark:** Accent `#C2410C` (`#FFFFFF` `5.18:1`).
  - **Pure Black Monochrome:** Canvas `#000000`, Accent `#F5F6F8` (`#050507` `18.83:1`).
  - **Crisp Light:** Static canvas `#F3F4F6`, cards `#FFFFFF`, text `#0F172A` (`17.85:1`) / `#475569` (`7.58:1`), accent `#1A6ED8`.
- **Layer 3 (`component`):** `--glass-bg` (`rgba(20, 22, 27, 0.80)` dark / `rgba(255, 255, 255, 0.86)` light), `--glass-border`, `--glass-rim`, `--shadow-dock`, `--vignette`.

### Calm Showcase Surface & Progressive Tool Sheet (v6)
1. **Static Solid Cards & Buttons + Selective 2-Piece Liquid Glass Dock (`R-10`):** All backgrounds, matte cards (`#141519`), sunken visual stages (`#090A0D`), segmented controls, and action buttons stay static solid colors. Genuine Liquid Glass (`backdrop-filter: blur(18px) saturate(165%)` + `inset 0 1px 0` top rim) is applied strictly to the **pinned 2-piece floating bottom dock** (4-tab navigation pill + separated circular inspector FAB inside a viewport-locked shell with `96px` bottom gradient vignette) and transient **floating status toast**.
2. **Uncluttered `Convert` Home (Zero Multi-Column Dashboard Bloat):**
   - Clean header (`Convert`, live queue count pill only when files > 0, circular Search button).
   - Single-row category strip (`All · 82`, `Images`, `Documents`, `Data`, `Video`, `Audio`, `Archives`, `Security`) with sliding accent underline.
   - Single top **Quick Pipeline** card (quick target circular nodes + solid square run button, quiet footer with `Load Sample`, dynamic `Clear`, and real `[hidden]` status/error banners).
   - Spacious 2-column `.visual-grid` (`Images`, `Documents`, `Data & Sheets`, `Video`, `Audio`, `Archives & Fonts`) with clean minimal `#090A0D` graphics and no extra text walls or chip dumps on Home.
3. **Focused Slide-Up Tool Sheet (`#tool-sheet`):** Tapping any family card, tool card, or the floating FAB opens a calm modal sheet containing horizontal sub-tool selector chips, segmented output format pills, precision `<input type="range">` slider + monospace readout, circular-knob boolean switch (`role="switch"`), queue status, and full-width `Convert Files` CTA (closes on `Close`, `Escape`, or backdrop click, restoring focus).
4. **4 Reference-Matched GPU Animations (`transform` & `opacity` only):** Sliding dock pill (`320ms` spring, instant snap on `ResizeObserver` resize), gliding category underline, `240ms` fade + `scale(0.975) -> 1` view transition, and upward floating glass toast (`2.2s`). All motion halts cleanly under `@media (prefers-reduced-motion: reduce)`.
5. **Zero Unneeded Features & Responsive 3-State Reflow (`R-03`, `antislop-layoutmobile`):** Strictly 4 views (`Convert`, `Queue`, `Settings`, `Themes`) + Search modal (`Ctrl+K`), zero em dashes (`—`), `max-width: 820px` calm desktop frame -> clean 2-col card grid down to `390px` mobile APK (and `1-col` <= `340px`) with `>= 44px` tap targets, compact icon-only dock tabs carrying explicit `aria-label` `@media (max-width: 520px)`, and `0px` horizontal overflow.

---

## 6. Architecture & File Layout

```
omniconvert/
├── design-system/
│   └── tokens.json                 # W3C DTCG 3-layer tokens
├── frontend/                       # Zero-build static UI (Phase 2 .exe + future APK)
│   ├── index.html
│   ├── styles/
│   │   ├── tokens.css              # Generated by design-system/scripts/generate-tokens.cjs
│   │   └── app.css                 # Token-only Liquid Glass stylesheet
│   └── js/
│       ├── icons.js                # Consistent 1.75px stroke inline SVGs
│       └── app.js                  # State, search, drag-drop queue, dynamic param forms, API client
├── omniconvert/
│   ├── __init__.py
│   ├── __main__.py                 # Entrypoint -> cli.main()
│   ├── models.py                   # ToolSpec, ParamSpec, JobResult, path/safety helpers
│   ├── tools_external.py           # Auto-detect ffmpeg/7z on PATH or ./bin + safe subprocess runner
│   ├── registry.py                 # Central 82-tool registry, search/suggest, dispatch
│   ├── server.py                   # Localhost ThreadingHTTPServer (API + static UI + multipart upload)
│   ├── cli.py                      # CLI (`run`, `list`, `inspect`, `serve`)
│   └── engines/
│       ├── images.py               # Tools 01–18
│       ├── documents.py            # Tools 19–33
│       ├── data.py                 # Tools 34–47
│       ├── media.py                # Tools 48–65
│       ├── archives_fonts.py       # Tools 66–72
│       └── utils.py                # Tools 73–82
├── tests/
│   ├── fixtures.py                 # Deterministic local generator for sample files (zero static binary bloat)
│   ├── test_images.py
│   ├── test_documents.py
│   ├── test_data.py
│   ├── test_media.py
│   ├── test_archives_fonts.py
│   ├── test_utils.py
│   └── test_server_and_cli.py
├── scripts/
│   └── check_all.py                # Runs token validation + unittest suite + UI DOM sanity check
└── README.md
```

---

## 7. Complete 82-Feature Offline Catalog

### A. Images (`engines/images.py` — 18 tools)
1. `img_convert`: Convert between `PNG`, `JPG`, `WEBP`, `BMP`, `TIFF`, `GIF`, `ICO`, `PPM`, `TGA`.
2. `img_resize`: Resize by exact `width`/`height`, max-box aspect fit, or percentage scale.
3. `img_compress`: Optimize & compress (`quality`, or binary-search target file size in KB for `JPG`/`WEBP`).
4. `img_crop_pad`: Crop by normalized/px rect or aspect-ratio (`1:1`, `16:9`, `9:16`, `4:3`) crop or letterbox pad.
5. `img_rotate_flip`: Rotate (`90`/`180`/`270`/custom angle) and flip horizontal/vertical.
6. `img_tone`: Adjust brightness, contrast, color saturation, and sharpness factors.
7. `img_filter`: Studio filters (`grayscale`, `sepia`, `invert`, `blur`, `sharpen`, `emboss`).
8. `img_cv_fx`: OpenCV filters (`pencil_sketch`, `canny_edges`, `adaptive_threshold`, `denoise`).
9. `img_watermark`: Overlay text or logo image with opacity, scale, and 9-point anchor.
10. `img_frame`: Apply rounded corners (`radius`), solid border padding, and soft drop-shadow canvas.
11. `img_contact_sheet`: Build labeled multi-image grid collage (`cols`, `thumb_size`, `gap`).
12. `img_exif`: Inspect EXIF metadata to JSON or strip all EXIF/GPS tags cleanly.
13. `img_ico_bundle`: Generate multi-resolution Windows `.ico` (`16,32,48,64,128,256`).
14. `img_to_pdf`: Combine 1+ images into a multi-page PDF.
15. `img_anim_frames`: Extract animated GIF/WebP frames to PNGs or build animated GIF/WebP from image list.
16. `img_palette`: Extract top-N dominant colors (`k`-means/quantize) -> JSON/CSS variables + swatch PNG.
17. `img_alpha`: Flatten RGBA onto solid RGB background color or key out target background color to alpha.
18. `img_stitch_diff`: Stitch images horizontally/vertically or output highlighted pixel-diff image.

### B. PDF & Documents (`engines/documents.py` — 15 tools)
19. `pdf_merge`: Merge multiple PDFs in order.
20. `pdf_split`: Split PDF by page range expression (`1-3,5`), fixed chunk size, or single pages.
21. `pdf_pages`: Delete, reorder, or rotate (`90/180/270`) selected PDF pages.
22. `pdf_duplex_fix`: Reverse page order or interleave odd/even duplex-scanned PDFs.
23. `pdf_extract_text`: Extract text per page to `.txt` or `.md`.
24. `pdf_extract_images`: Extract embedded images from PDF pages.
25. `pdf_compress`: Compress PDF content streams and remove redundant objects.
26. `pdf_protect`: Encrypt with user/owner password or decrypt (with password).
27. `pdf_stamp`: Stamp diagonal text watermark and/or bottom page numbers via `reportlab` overlay.
28. `pdf_metadata`: Read, edit (`title`/`author`/`subject`), or scrub PDF metadata dictionary.
29. `doc_md_html`: Convert TXT or Markdown <-> styled standalone HTML using local CSS tokens.
30. `doc_rst_convert`: Convert reStructuredText (`.rst`) -> HTML or TXT (`docutils`).
31. `doc_html_extract`: Convert HTML -> clean Markdown (`markdownify`) or plain text (`html2text` / `bs4`).
32. `doc_to_pdf`: Render TXT, Markdown, HTML, or RST into clean paginated PDF (`reportlab`).
33. `docx_convert`: Inspect/word-count DOCX, convert DOCX <-> TXT / Markdown / HTML, and render DOCX paragraphs/headings/tables -> PDF (`python-docx` + `reportlab`).

### C. Data, Code & Spreadsheets (`engines/data.py` — 14 tools)
34. `data_json_yaml`: Bidirectional JSON <-> YAML.
35. `data_json_toml`: Bidirectional JSON <-> TOML (`tomlkit`).
36. `data_json_xml`: Bidirectional JSON <-> XML (`lxml` / `xml.etree`).
37. `data_yaml_toml_xml`: Direct YAML <-> TOML and YAML <-> XML.
38. `data_tabular_convert`: Convert between CSV, TSV, JSON array, and JSONL (NDJSON).
39. `data_to_xlsx`: Convert CSV, TSV, or JSON array -> styled `.xlsx` (auto column widths + bold header).
40. `data_xlsx_export`: Export `.xlsx` sheet(s) -> CSV, JSON, HTML table, Markdown table, or SQL `INSERT` script.
41. `data_xlsx_sheets`: Merge multiple CSVs into multi-sheet `.xlsx` or split `.xlsx` sheets into individual CSVs.
42. `data_env_ini`: Bidirectional INI / `.env` / `.properties` <-> JSON.
43. `data_format_lint`: Pretty-print, minify, and syntax-validate JSON, YAML, XML, HTML, CSS, or SQL (`sqlparse`).
44. `data_table_clean`: Deduplicate rows, trim whitespace, drop empty rows, filter, sort, or select/rename columns on CSV/XLSX.
45. `data_sqlite`: Inspect `.db` tables/schema, export table -> CSV/JSON, or import CSV/JSON -> SQLite table.
46. `data_diff`: Structural diff between two JSON/YAML/CSV/TXT files -> readable TXT or HTML diff report.
47. `data_schema_infer`: Infer JSON Schema (draft-07) and Markdown data dictionary from sample JSON or CSV.

### D. Video (`engines/media.py` via `ffmpeg` — 10 tools)
48. `vid_convert`: Convert between `MP4`, `MKV`, `AVI`, `MOV`, `WEBM`, `FLV`, `TS`.
49. `vid_compress`: Compress video via CRF quality or target-size MB bitrate calculation.
50. `vid_scale_fps`: Resize resolution (`1080p`/`720p`/`480p`/custom even dims) and change FPS.
51. `vid_trim`: Trim clip by `start` and `end`/duration timestamps.
52. `vid_merge`: Concatenate multiple video clips cleanly (concat filter/demuxer with safe re-encode fallback).
53. `vid_extract_audio`: Extract audio track to `MP3`, `WAV`, `AAC`, `FLAC`, or `OPUS`.
54. `vid_mute`: Strip audio track from video (`-an -c:v copy`).
55. `vid_to_anim`: Convert video clip -> palette-optimized animated `GIF` or `WEBP` (`fps`, `width`).
56. `vid_frames`: Extract keyframes/interval snapshots or thumbnail contact image (`ffmpeg` / OpenCV).
57. `vid_transform`: Rotate/flip, speed change (`0.5x..4.0x`), burn `.srt` subtitles, or probe stream metadata JSON.

### E. Audio (`engines/media.py` via `ffmpeg` + `scipy`/`Pillow` — 8 tools)
58. `aud_convert`: Convert between `MP3`, `WAV`, `FLAC`, `OGG`, `AAC`, `M4A`, `OPUS`, `WMA`.
59. `aud_trim`: Trim audio by `start` and `end` timestamps.
60. `aud_merge`: Join/concatenate multiple audio files.
61. `aud_resample`: Change bitrate, sample rate (`22050/44100/48000/96000`), and channels (`mono`/`stereo`).
62. `aud_normalize`: Apply EBU R128 loudness normalization (`loudnorm`) or manual dB gain.
63. `aud_fx`: Apply fade-in, fade-out, and tempo/speed factor (`atempo`).
64. `aud_tags`: Inspect, edit (`title`/`artist`/`album`), or strip all ID3/metadata tags.
65. `aud_visual`: Render waveform PNG or frequency spectrogram PNG from audio (`wave`/`ffmpeg` + `scipy` + `Pillow`).

### F. Archives & Fonts (`engines/archives_fonts.py` — 7 tools)
66. `arc_create`: Create `ZIP`, `7Z`, `TAR`, `TAR.GZ`, `TAR.BZ2`, `TAR.XZ` from files/folders.
67. `arc_extract`: Safely extract `ZIP`, `7Z`, `TAR*`, or `RAR` (read via `7z`) with strict zip-slip path validation.
68. `arc_repack`: Convert archive directly between formats (`7Z <-> ZIP <-> TAR.GZ`, etc.).
69. `arc_protect`: Create password-encrypted `7Z` or `ZIP` (`7z`) and decrypt password-protected archives.
70. `arc_inspect`: List archive entries, compressed/uncompressed sizes, and tree without extracting.
71. `font_convert`: Convert `TTF <-> OTF <-> WOFF` (plus `WOFF2` when `brotli` installed) and inspect font metadata/glyph count (`fonttools`).
72. `font_subset`: Subset font to ASCII, Latin-1, or custom character set (`fonttools.subset`).

### G. Security, Privacy & Utilities (`engines/utils.py` — 10 tools)
73. `util_encode`: Encode/decode `Base64`, `Base32`, `Hex`, or `URL` (supports raw text or binary files).
74. `util_hash`: Compute `MD5`, `SHA1`, `SHA256`, `SHA512`, `CRC32` checksums and verify expected digest.
75. `util_aes`: Offline `AES-256-GCM` file encrypt & decrypt with PBKDF2-HMAC-SHA256 key derivation + salt/nonce header.
76. `util_text_encoding`: Convert file encoding (`UTF-8`, `UTF-8-BOM`, `UTF-16`, `Latin-1`, `ASCII`) and line endings (`CRLF <-> LF`).
77. `util_text_ops`: Batch text transform (regex find/replace, sort lines, deduplicate lines, case convert, strip blank lines).
78. `util_batch_rename`: Safe file/folder batch rename (`prefix`, `suffix`, `regex`, `counter`, `lowercase`) with `dry_run` preview & collision guard.
79. `util_dedup_files`: Scan directory recursively by exact `SHA256` hash and report (or optionally isolate/list) duplicate files.
80. `util_split_join`: Split large file into `N`-MB chunks (`.part001`, `.part002`) and rejoin back with SHA256 verification.
81. `util_privacy_scrub`: Unified cross-format metadata inspector & privacy scrubber (dispatches Images, PDF, Video, Audio safely).
82. `util_pipeline`: Run & save reusable multi-step JSON presets/pipelines (`~/.omniconvert/presets.json`) chaining compatible tool steps sequentially.

---

## 8. Builder Calls & Contract Decisions

- **Hybrid File Access (`FormData` + Token-Protected Local Path Mode — Recommended Call):** `server.py` binds strictly to `127.0.0.1` (default `--port 8765`), embeds a per-process random `X-Omni-Token` into served HTML, and enforces strict same-origin `Origin` + token checks on all mutating routes. The UI accepts both `FormData` drag-and-drop uploads (portable to future Android APK) and direct local Windows paths (`local_paths[]`) so large videos and directory operations avoid unnecessary copies.
- **Directory Tool Safety (`util_batch_rename`, `util_dedup_files` — Recommended Call):** Both default to `dry_run=True` preview. When `dry_run=False` / `isolate=True`, `util_batch_rename` renames in place and `util_dedup_files` moves duplicates into `<target>/_omniconvert_duplicates/`, writing an undo manifest (`.omniconvert-undo.json`) for one-step rollback rather than copying gigabytes into `omniconvert_out/`.
- **Default Output Rule (All Other Tools):** Tools NEVER overwrite input files unless `overwrite=True` is explicitly passed; default output goes to `<workdir>/omniconvert_out/` (or user `output_dir`) with collision-safe suffixes (`_1`, `_2`) and canonical path containment (`Path.resolve().is_relative_to(...)`).
- **UI Asset Delivery:** `cli.py serve` launches the local HTTP server (`--no-open` in headless/test runs); `frontend/` communicates solely via `fetch('/api/...')` and validates strictly with `design-system/scripts/validate-tokens.cjs`.
- **Error Taxonomy:** Every tool raises typed `ConversionError(code, message)` (`INVALID_INPUT`, `UNSUPPORTED_FORMAT`, `MISSING_ENGINE`, `WRONG_PASSWORD`, `SAFETY_BLOCK`) serialized cleanly as `{ ok: false, error: { code, message } }` in HTTP JSON and non-zero exit codes in CLI.
