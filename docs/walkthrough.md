# OmniConvert Phase 1 Walkthrough

## Completed Deliverables (`omniconvert`)
- **Location:** `C:\Users\LENOVO\.gemini\antigravity\scratch\omniconvert`
- **Local Git Commit:** `0ece380` on `master` (`Phase 1 complete: OmniConvert 82 offline tools, local server/CLI, and Studio v6 UI`), tracking source, tests, design tokens, and `.gitignore` (`__pycache__` excluded).

### Backend & 82 Offline Tools
- **Core & Safety:** `omniconvert/models.py`, `omniconvert/tools_external.py`, `omniconvert/registry.py`, `omniconvert/engines/__init__.py`
  - Enforces canonical containment (`ensure_inside`), zero-overwrite outputs (`safe_out_path`), zero-byte/corrupt file guards (`require_valid_file`), typed `ConversionError`, and atomic writes across engines.
- **Engines (`82` unique registered tools across `7` categories):**
  - `omniconvert/engines/images.py`: `18` `IMG` tools
  - `omniconvert/engines/documents.py`: `15` `PDF` tools
  - `omniconvert/engines/data.py`: `14` `DATA` tools
  - `omniconvert/engines/media.py`: `18` tools (`10` `VID` + `8` `AUD`)
  - `omniconvert/engines/archives_fonts.py`: `7` `ARC` tools (`WOFF2` raises `ConversionError("MISSING_ENGINE", ...)` when `brotli` is absent)
  - `omniconvert/engines/utils.py`: `10` `SEC` tools
- **Local HTTP Server & CLI:** `omniconvert/server.py`, `omniconvert/cli.py`, `omniconvert/__main__.py`, `README.md`, `scripts/check_all.py`
  - `OmniHTTPServer` binds strictly to `127.0.0.1` with per-process `X-Omni-Token`, `Origin`/`Host` enforcement (`403 SAFETY_BLOCK`), `email.parser.BytesParser` multipart upload support, `local_paths[]` JSON mode, and traversal/symlink-guarded `/api/download/<session>/<filename>`.

### UI & Design System (v6 Calm Showcase)
- **Files:** `design-system/tokens.json`, `frontend/styles/design-tokens.css`, `frontend/index.html`, `frontend/styles/app.css`, `frontend/js/app.js`
- Verified `0` design-token violations via `validate-tokens.cjs`, `0` em dashes, `>= 4.5:1` WCAG AA contrast across 5 themes (`Forest Green`, `Midnight Blue`, `Carbon`, `Pure Black`, `Crisp Light`), live `/api/*` wiring, `#tool-sheet` inspector with dynamic `ParamSpec` controls, animated `#dock-slider` + `#cat-underline`, dark themed scrollbars, `Escape` modal/sheet close, and `0px` horizontal overflow across `390x844` and `1280x800`.

### Final Verification Summary
- **`python scripts/check_all.py`** (ran after final code/UI edits):
  - `python -m unittest discover -s tests -v`: `Ran 121 tests in 64.859s` -> `OK`
  - Registry & CLI checks (`list`, `inspect`, `run`): `82` unique tools registered, `0` duplicate IDs
  - `validate-tokens.cjs --dir frontend`: `No token violations found`
  - Zero em-dash check: `PASS: 0 em-dashes across 5 files in frontend/ and design-system/`
- **Live Server Browser E2E (`http://127.0.0.1:8765`, `ec382a50`):**
  - Full interactive flow (`img_convert` PNG -> WEBP download, `util_aes` encryption download, `Queue`, `Settings` live `/api/health`, `Themes`, `Ctrl+K` Search) ran cleanly prior to the final 4-bug UI polish pass; post-edit reload verified `0` console errors, `0` failed GETs, `#sheet-subtools` vertical clearance (`26.38px` above `Input Files`), `Escape` closing `#tool-sheet`, `#dock-slider` tab glide, dark scrollbars, and `0px` horizontal scroll at `390x844` and `1280x800` ([final_step_50.png](file:///C:/Users/LENOVO/.gemini/antigravity/brain/c0c9b210-16c9-40d1-b614-5440871027c7/browser_evidence/ec382a50-658a-43af-8067-41d56a1bfc9f/final_step_50.png)).

### Ponytail `# shortcut:` Debt Ledger (Reported by `verifier`)
1. `omniconvert/models.py:107`: `# shortcut: 9999 collision suffixes, switch to uuid suffix if exceeded`
2. `omniconvert/engines/images.py:372`: `# shortcut: binary search bounded to 8 steps over quality 1..95 without downscaling dimensions`
3. `omniconvert/engines/data.py:427`: `# shortcut: Excel auto-width capped at 60 chars, widen if wide multi-paragraph cells need full width`
4. `omniconvert/engines/archives_fonts.py:70`: `# shortcut: 9999 directory collision suffixes, switch to uuid suffix if exceeded`
5. `omniconvert/engines/utils.py:578`: `# shortcut: 9999 collision suffixes, switch to uuid suffix if exceeded`
6. `omniconvert/engines/utils.py:776`: `# shortcut: max 20 pipeline steps, increase or stream graph if needed`
