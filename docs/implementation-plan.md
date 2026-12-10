# OmniConvert Phase 1 Implementation Plan

> **For agentic workers:** Execute via `/swarm` parallel workers (1 worker per non-overlapping file group) plus dedicated `verifier` and `ui-validator` gates. Steps use checkbox (`- [ ]`) syntax. Do NOT start Phase 2 (`.exe` packaging / Windows Explorer integration / Android `.apk`).

**Goal:** Build and verify Phase 1 of **OmniConvert** in `C:\Users\LENOVO\.gemini\antigravity\scratch\omniconvert` — a compact, 100% offline Python 3.12 converter engine supporting **82 working, self-tested features** paired with a zero-lag, `antislop`-verified Studio Workbench Web UI.

**Architecture:** One declarative `ToolSpec` registry (`omniconvert/registry.py`) dispatches unified job requests across 6 focused engine modules (`images`, `documents`, `data`, `media`, `archives_fonts`, `utils`). A stdlib `ThreadingHTTPServer` (`omniconvert/server.py`) serves the zero-build static frontend (`frontend/`) and exposes JSON + `FormData`/local-path endpoints secured by a per-process `X-Omni-Token` and strict `127.0.0.1` Origin enforcement.

**Tech Stack:** Python 3.12.10 (installed libs: `Pillow`, `opencv-contrib-python`, `pypdf`, `reportlab`, `python-docx`, `openpyxl`, `pandas`, `PyYAML`, `tomlkit`, `beautifulsoup4`, `lxml`, `markdown-it-py`, `markdownify`, `html2text`, `docutils`, `fonttools`, `cryptography`, `sqlparse`, `scipy`, `numpy`, stdlib `unittest`), `ffmpeg` + `7z` on `PATH`, Node `v26.12.1` (`design-system` `generate-tokens.cjs` / `validate-tokens.cjs`), zero-build HTML/CSS/JS.

**Spec:** [design-spec.md](file:///C:/Users/LENOVO/.gemini/antigravity/brain/c0c9b210-16c9-40d1-b614-5440871027c7/design-spec.md)

---

## Global Constraints

- **Phase Boundary:** Phase 1 ONLY. Do NOT install `pyinstaller`/`pywebview`, compile `.exe`, touch Windows Registry, or create Android Capacitor scaffolding.
- **No Unapproved Dependencies:** Rely strictly on Python 3.12 stdlib (`unittest` for tests) and libraries already verified installed; if `brotli` is absent, support `TTF <-> OTF <-> WOFF` cleanly and reject `WOFF2` with `MISSING_ENGINE`.
- **Lean Ponytail Code:** Parameterized pipelines over copy-pasted handlers; typed `ConversionError(code, message)`; zero speculative wrappers; mark any bounded shortcut as `# shortcut: <ceiling>, <upgrade>`.
- **Hybrid File & Safety Contract:** Never overwrite input files unless `overwrite=True` is explicitly set; directory tools (`util_batch_rename`, `util_dedup_files`) default to `dry_run=True` and write `.omniconvert-undo.json` on apply; server binds strictly to `127.0.0.1` with `X-Omni-Token` + `Origin` checks.
- **UI & `antislop` Rules:** Reference-matched OLED static canvas (`#050507`) + matte rounded cards (`#141519`) + 5 contrast-verified themes (`Forest Green`, `Midnight Blue`, `Carbon`, `Pure Black`, `Crisp Light`); 2-piece floating Liquid Glass bottom dock with sliding accent pill & circular Quick-Run button, sliding category underline, cross-fade view transitions, and floating glass toast (`prefers-reduced-motion` honored); zero unneeded bloat (strictly `Convert`, `Queue`, `Settings`, `Themes` + `Ctrl+K` search); zero em dashes (`—`); zero hardcoded hex/px in `app.css` (`validate-tokens.cjs` must pass); `>= 4.5:1` AA contrast; `390px` / `820px` / `1280px` zero overflow.

## Review Focus

1. **Zip-Slip & Path Traversal:** `arc_extract` and `/api/download` receiving `../escape.txt` or symlinks must raise `ConversionError("SAFETY_BLOCK", ...)` / HTTP `403` without writing outside the destination root.
2. **Wrong Password Cleanup:** `pdf_protect` (decrypt), `arc_protect` (decrypt), and `util_aes` (decrypt) given an incorrect password must raise `ConversionError("WRONG_PASSWORD", ...)` and leave zero partial/corrupt output files on disk.
3. **Zero-Byte / Corrupt Input Files:** Passing a 0-byte or truncated binary file to any engine must raise `ConversionError("INVALID_INPUT", ...)` cleanly without crashing the HTTP server or hanging `ffmpeg`/`7z`.
4. **Output Collision Safety:** Running the same conversion twice without `overwrite=True` must preserve the source file and auto-suffix `_1`, `_2` on the new output file.
5. **UI / Token / Responsive Gate:** `validate-tokens.cjs` exits `0`, `contrast-check.py` passes all 5 themes, all interactive controls (`Convert`, `Queue`, `Settings` switches, `Themes` swatches + toast, `Ctrl+K` modal + `Escape`, sliding dock/underline animations, empty/loading/error states, `390px`/`820px`/`1280px` zero horizontal scroll) pass live browser click-through with `0` console errors.

---

## Swarm Parallel Execution Map

```
[Task 1: Core Contracts & Fixtures]
        │
        ├──► [Task 2: Images (18)]       ──┐
        ├──► [Task 3: Docs & PDF (15)]   ──┤
        ├──► [Task 4: Data & Sheets (14)]──┼──► [Task 7: Server, CLI & Integration]
        ├──► [Task 5: Video & Audio (18)]──┤            │
        ├──► [Task 6: Arc, Fonts & Utils]──┘            ▼
        └──► [Task 8: Design Tokens + Studio UI] ──► [Task 9: Full Self-Test & UI Gate]
```

---

### Task 1: Core Models, External Tool Runner, Registry & Test Fixtures (`worker: core`)

**Files:**
- Create: `omniconvert/__init__.py`
- Create: `omniconvert/models.py`
- Create: `omniconvert/tools_external.py`
- Create: `omniconvert/registry.py`
- Create: `tests/__init__.py`
- Create: `tests/fixtures.py`
- Test: `tests/test_core.py`

**Interfaces:**
- Produces (`models.py`):
  - `class ConversionError(Exception)` with `.code: str`, `.message: str`
  - `@dataclass(frozen=True) class ParamSpec(name, label, kind, default, choices=(), min_val=None, max_val=None, help="")`
  - `@dataclass(frozen=True) class ToolSpec(id, category, name, description, engine, accepts, params, runner, multi_input=False)`
  - `@dataclass class JobResult(ok: bool, tool_id: str, outputs: list[str], data: dict, duration_ms: int)`
  - `safe_out_path(src: Path, output_dir: Path | None, ext: str | None = None, suffix: str = "", overwrite: bool = False) -> Path`
  - `ensure_inside(root: Path, candidate: Path) -> Path`
- Produces (`tools_external.py`):
  - `find_binary(name: str) -> str | None` (checks local `./bin/<name>.exe`, `PATH`, common WinGet paths)
  - `run_cmd(args: list[str], timeout: int = 120) -> subprocess.CompletedProcess`
- Produces (`registry.py`):
  - `register_tool(spec: ToolSpec) -> None`, `list_tools(category: str | None = None, query: str = "") -> list[dict]`
  - `get_tool(tool_id: str) -> ToolSpec`, `run_tool(tool_id: str, inputs: list[Path], params: dict, output_dir: Path | None = None) -> JobResult`
- Produces (`tests/fixtures.py`): deterministic sample generators (`make_png`, `make_gif`, `make_pdf`, `make_docx`, `make_xlsx`, `make_wav`, `make_mp4`, `make_ttf`, `make_zip`).

- [ ] **Step 1: Write failing core tests (`tests/test_core.py`)**
  - Test `safe_out_path` never overwrites source and produces `_1` on collision; `ensure_inside` blocks `../escape`; `find_binary("ffmpeg")` and `find_binary("7z")` return valid executables; `fixtures.py` generates real non-empty PNG, PDF, WAV, MP4, TTF.
- [ ] **Step 2: Run `python -m unittest tests.test_core -v` and confirm failure**
- [ ] **Step 3: Implement `models.py`, `tools_external.py`, `registry.py`, and `tests/fixtures.py`**
- [ ] **Step 4: Run `python -m unittest tests.test_core -v` and verify PASS**

---

### Task 2: Images Engine — 18 Tools (`worker: engine-images`)

**Files:**
- Create: `omniconvert/engines/__init__.py`
- Create: `omniconvert/engines/images.py`
- Test: `tests/test_images.py`

**Interfaces:**
- Consumes: `models.py`, `registry.py`, `tests/fixtures.py`
- Produces: `register_images() -> list[ToolSpec]` registering `img_convert`, `img_resize`, `img_compress`, `img_crop_pad`, `img_rotate_flip`, `img_tone`, `img_filter`, `img_cv_fx`, `img_watermark`, `img_frame`, `img_contact_sheet`, `img_exif`, `img_ico_bundle`, `img_to_pdf`, `img_anim_frames`, `img_palette`, `img_alpha`, `img_stitch_diff`.

- [ ] **Step 1: Write failing tests in `tests/test_images.py`**
  - Verify all 18 tool IDs exist and execute on real generated images (PNG->WEBP/ICO/PDF, target-KB binary search compress respects KB ceiling, OpenCV sketch/edges, EXIF strip leaves clean image, GIF frames split & rebuild, palette JSON + swatch PNG, visual diff, 0-byte corrupt PNG raises `INVALID_INPUT`).
- [ ] **Step 2: Run `python -m unittest tests.test_images -v` and confirm failure**
- [ ] **Step 3: Implement `omniconvert/engines/images.py` via shared image open/save helpers**
- [ ] **Step 4: Run `python -m unittest tests.test_images -v` and verify PASS**

---

### Task 3: PDF & Documents Engine — 15 Tools (`worker: engine-docs`)

**Files:**
- Create: `omniconvert/engines/documents.py`
- Test: `tests/test_documents.py`

**Interfaces:**
- Consumes: `models.py`, `registry.py`, `tests/fixtures.py`
- Produces: `register_documents() -> list[ToolSpec]` registering `pdf_merge`, `pdf_split`, `pdf_pages`, `pdf_duplex_fix`, `pdf_extract_text`, `pdf_extract_images`, `pdf_compress`, `pdf_protect`, `pdf_stamp`, `pdf_metadata`, `doc_md_html`, `doc_rst_convert`, `doc_html_extract`, `doc_to_pdf`, `docx_convert`.

- [ ] **Step 1: Write failing tests in `tests/test_documents.py`**
  - Verify all 15 tools: multi-PDF merge/split/rotate/duplex, text & embedded image extraction, encrypt + wrong password raises `WRONG_PASSWORD` with no leftover output + correct decrypt succeeds, stamp watermark & page numbers, MD/RST/HTML/DOCX->PDF via ReportLab, DOCX->TXT/MD/HTML.
- [ ] **Step 2: Run `python -m unittest tests.test_documents -v` and confirm failure**
- [ ] **Step 3: Implement `omniconvert/engines/documents.py`**
- [ ] **Step 4: Run `python -m unittest tests.test_documents -v` and verify PASS**

---

### Task 4: Data, Code & Spreadsheets Engine — 14 Tools (`worker: engine-data`)

**Files:**
- Create: `omniconvert/engines/data.py`
- Test: `tests/test_data.py`

**Interfaces:**
- Consumes: `models.py`, `registry.py`, `tests/fixtures.py`
- Produces: `register_data() -> list[ToolSpec]` registering `data_json_yaml`, `data_json_toml`, `data_json_xml`, `data_yaml_toml_xml`, `data_tabular_convert`, `data_to_xlsx`, `data_xlsx_export`, `data_xlsx_sheets`, `data_env_ini`, `data_format_lint`, `data_table_clean`, `data_sqlite`, `data_diff`, `data_schema_infer`.

- [ ] **Step 1: Write failing tests in `tests/test_data.py`**
  - Verify all 14 tools: JSON<->YAML<->TOML<->XML round-trips, CSV<->TSV<->JSON<->JSONL, CSV->XLSX styled headers, XLSX->SQL/Markdown/HTML/CSV, INI/`.env`<->JSON, malformed JSON/SQL lint raises `INVALID_INPUT`, tabular dedup/filter/sort, SQLite export & import round-trip, diff report, schema inference.
- [ ] **Step 2: Run `python -m unittest tests.test_data -v` and confirm failure**
- [ ] **Step 3: Implement `omniconvert/engines/data.py`**
- [ ] **Step 4: Run `python -m unittest tests.test_data -v` and verify PASS**

---

### Task 5: Video & Audio Engine — 18 Tools (`worker: engine-media`)

**Files:**
- Create: `omniconvert/engines/media.py`
- Test: `tests/test_media.py`

**Interfaces:**
- Consumes: `models.py`, `tools_external.py`, `registry.py`, `tests/fixtures.py`
- Produces: `register_media() -> list[ToolSpec]` registering 10 Video tools (`vid_convert`, `vid_compress`, `vid_scale_fps`, `vid_trim`, `vid_merge`, `vid_extract_audio`, `vid_mute`, `vid_to_anim`, `vid_frames`, `vid_transform`) + 8 Audio tools (`aud_convert`, `aud_trim`, `aud_merge`, `aud_resample`, `aud_normalize`, `aud_fx`, `aud_tags`, `aud_visual`).

- [ ] **Step 1: Write failing tests in `tests/test_media.py`**
  - Using deterministic short 1.5s test MP4 & WAV generated via `ffmpeg`, verify all 18 tools produce valid non-empty outputs (format convert, CRF compress, 320x240 scale, 0.5s trim, merge 2 clips, extract MP3/WAV, mute audio stream, GIF/WebP anim, frame PNGs, probe JSON / speed / SRT burn, audio convert/resample/loudnorm/fades/tags, waveform & spectrogram PNGs, corrupt video raises `INVALID_INPUT`).
- [ ] **Step 2: Run `python -m unittest tests.test_media -v` and confirm failure**
- [ ] **Step 3: Implement `omniconvert/engines/media.py`**
- [ ] **Step 4: Run `python -m unittest tests.test_media -v` and verify PASS**

---

### Task 6: Archives, Fonts & Security/Utility Engines — 17 Tools (`worker: engine-arc-utils`)

**Files:**
- Create: `omniconvert/engines/archives_fonts.py`
- Create: `omniconvert/engines/utils.py`
- Test: `tests/test_archives_fonts.py`
- Test: `tests/test_utils.py`

**Interfaces:**
- Consumes: `models.py`, `tools_external.py`, `registry.py`, `tests/fixtures.py`
- Produces:
  - `register_archives_fonts()` (Tools 66–72: `arc_create`, `arc_extract`, `arc_repack`, `arc_protect`, `arc_inspect`, `font_convert`, `font_subset`)
  - `register_utils()` (Tools 73–82: `util_encode`, `util_hash`, `util_aes`, `util_text_encoding`, `util_text_ops`, `util_batch_rename`, `util_dedup_files`, `util_split_join`, `util_privacy_scrub`, `util_pipeline`)

- [ ] **Step 1: Write failing tests in `tests/test_archives_fonts.py` and `tests/test_utils.py`**
  - Verify zip-slip `../evil.txt` extraction raises `SAFETY_BLOCK`; encrypted 7z/ZIP wrong password raises `WRONG_PASSWORD` and right password succeeds; `TTF->WOFF->TTF` and `font_subset` shrink glyph count; AES-256-GCM encrypt/decrypt round-trip + wrong password check; `util_batch_rename` & `util_dedup_files` `dry_run=True` leaves disk unchanged, `dry_run=False`/`isolate=True` acts cleanly and writes `.omniconvert-undo.json`; `util_split_join` rejoins with exact SHA256 match; `util_privacy_scrub` strips EXIF & PDF metadata; `util_pipeline` chains 2 steps.
- [ ] **Step 2: Run `python -m unittest tests.test_archives_fonts tests.test_utils -v` and confirm failure**
- [ ] **Step 3: Implement `archives_fonts.py` and `utils.py`**
- [ ] **Step 4: Run `python -m unittest tests.test_archives_fonts tests.test_utils -v` and verify PASS**

---

### Task 7: Local HTTP Server, CLI & Integration (`worker: server-cli`, runs after Tasks 1–6)

**Files:**
- Create: `omniconvert/__main__.py`
- Create: `omniconvert/server.py`
- Create: `omniconvert/cli.py`
- Create: `README.md`
- Test: `tests/test_server_and_cli.py`

**Interfaces:**
- Consumes: `registry.py` + `engines/*.register_*()`
- Produces (`server.py`):
  - `ThreadingHTTPServer` bound strictly to `127.0.0.1`
  - Injects per-run random `X-Omni-Token` into served `frontend/index.html`
  - Endpoints: `GET /api/health`, `GET /api/tools`, `POST /api/inspect`, `POST /api/run` (supports `multipart/form-data` uploads AND JSON `local_paths[]` when `X-Omni-Token` + local `Origin` match), `POST /api/batch`, `GET/POST /api/presets`, `GET /api/download/<session>/<filename>` (path-traversal guarded).
- Produces (`cli.py`): `python -m omniconvert list|inspect|run|serve`.

- [ ] **Step 1: Write failing tests in `tests/test_server_and_cli.py`**
  - Verify `registry` exposes >= 82 unique tools; verify missing/invalid `X-Omni-Token` or cross-origin `Origin` on `POST /api/run` returns HTTP `403`; verify real `FormData` upload conversion + `/api/download` path traversal `../` returns `403`; verify `local_paths[]` conversion returns valid output; verify CLI `list` & `run` exit codes.
- [ ] **Step 2: Run `python -m unittest tests.test_server_and_cli -v` and confirm failure**
- [ ] **Step 3: Implement `server.py`, `cli.py`, `__main__.py`, and concise `README.md`**
- [ ] **Step 4: Run `python -m unittest tests.test_server_and_cli -v` and verify PASS**

---

### Task 8: Design Tokens & Zero-Lag Studio Workbench UI (`worker: frontend-ui`, parallel with Tasks 2–6)

**Files:**
- Create: `design-system/tokens.json`
- Generate: `frontend/styles/design-tokens.css` (via `node C:\Users\LENOVO\.gemini\config\skills\design-system\scripts\generate-tokens.cjs`)
- Create: `frontend/index.html`
- Create: `frontend/styles/app.css`
- Create: `frontend/js/app.js`

**Interfaces:**
- Consumes `/api/tools`, `/api/inspect`, `/api/run`, `/api/batch`, `/api/presets`, `/api/download/...` and injected `<meta name="omni-token" content="...">`
- Validates cleanly against `C:\Users\LENOVO\.gemini\config\skills\design-system\scripts\validate-tokens.cjs` (`0` violations)

- [ ] **Step 1: Author `design-system/tokens.json` (3-layer W3C DTCG tokens with verified `Forest Green`, `Midnight Blue`, `Carbon`, `Pure Black`, and `Crisp Light` palettes) and generate `frontend/styles/design-tokens.css`**
- [ ] **Step 2: Build `frontend/index.html`, `frontend/styles/app.css` (token-only `var(--*)`, calm centered `820px` shell at `100dvh` + bottom gradient vignette, static OLED canvas + matte rounded cards + sunken inset graphics + solid buttons, 2-piece floating Liquid Glass bottom dock with sliding accent pill + circular inspector FAB and `aria-label` on compact mobile dock tabs `@media (max-width: 520px)`, sliding category underline, cross-fade + scale view transitions, floating glass toast, `prefers-reduced-motion`, `:focus-visible`, responsive 2-col card grid), and `frontend/js/app.js` (strictly 4 views: `Convert`, `Queue`, `Settings`, `Themes` + `Ctrl+K` Search modal; decluttered Home with Hero Quick Pipeline + 2-col family showcase cards; focused slide-up Tool Inspector Sheet exposing sub-tools, segmented format pills, precision range slider, and circular switches dynamically mapped from `/api/tools` `ParamSpec`; instant `ResizeObserver` slider/underline resync; drag-drop + local path mode; empty/loading/error states)**
- [ ] **Step 3: Run `node C:\Users\LENOVO\.gemini\config\skills\design-system\scripts\validate-tokens.cjs --dir frontend/` and verify `0` violations**

---

### Task 9: Final Verification, `antislop` Delivery Gate & Ponytail Audit (`workers: verifier, ui-validator`)

**Files:**
- Create: `scripts/check_all.py`

- [ ] **Step 1: Run complete automated test suite:** `python -m unittest discover -s tests -v` (every test across all 82 tools, 5 Review Focus failure modes, HTTP API, CLI passes with zero skipped assertions)
- [ ] **Step 2: Run design-token, em-dash, and contrast checks:** `validate-tokens.cjs --dir frontend/`, `contrast-check.py`, zero `—` scan
- [ ] **Step 3: Run live server + browser click-through validation (`ui-validator`):** launch `python -m omniconvert serve --no-open`, test real file conversion end-to-end in browser, verify `0` console errors, verify Light/Dark modes and `390px` / `820px` / `1280px` zero horizontal overflow, inspect screenshot
- [ ] **Step 4: Run Ponytail Debt & Audit checks** on the finished Phase 1 repo and produce final `walkthrough.md` artifact. Stop cleanly at Phase 1 boundary.
