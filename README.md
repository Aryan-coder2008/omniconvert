# OmniConvert

**Convert, inspect, and batch-process files on your PC.**

OmniConvert brings **82 offline tools** into one Windows app. Use Studio in your browser for everyday conversions and batch jobs, or run the same tools from PowerShell.

**[Download OmniConvert.exe for Windows x64](https://github.com/Aryan-coder2008/omniconvert/releases/latest/download/OmniConvert.exe)**

**[Download OmniConvert.apk for Android](https://github.com/Aryan-coder2008/omniconvert/releases/latest/download/OmniConvert.apk)**

[Release notes and SHA-256 checksum](https://github.com/Aryan-coder2008/omniconvert/releases/latest) · [Tool catalog](#tool-catalog) · [Command line](#command-line) · [Build from source](#build-from-source)

## Quick start

1. Download and open `OmniConvert.exe`. Keep its console window open while you use Studio.
2. Choose a tool and add your files. Use **Load Sample** to try a tool with an example file.
3. Set your output options and run the conversion. Use the **Queue** to run multiple jobs together.

Studio opens at `http://127.0.0.1:8765/`. The executable includes Python. Install **FFmpeg** and **FFprobe** for tools that process media, and **7-Zip** for tools that handle formats such as 7z and RAR. Check **Settings → Offline Engines** to see what OmniConvert found on your PC.

## Tool catalog

| Category | Tools | What you can do |
| :--- | ---: | :--- |
| Images | 18 | Convert formats, resize, crop, compress to a target size, remove EXIF metadata, build contact sheets, and extract animation frames. |
| Documents | 15 | Merge, split, reorder, compress, and protect PDFs. Extract text and images or convert Markdown, reStructuredText, HTML, and DOCX with supported tools. |
| Data and spreadsheets | 14 | Convert JSON, YAML, TOML, XML, and tabular data. Export Excel sheets, deduplicate rows, and import or export SQLite data. |
| Video | 10 | Transcode, trim, join, resize, and mute clips. Extract audio and frames, burn in subtitles, or make GIF and WebP animations. |
| Audio | 8 | Convert, trim, join, and resample tracks. Normalize loudness, edit tags, or render waveforms and spectrograms. |
| Archives and fonts | 7 | Create, extract, inspect, and repack archives. Convert fonts or subset them to a smaller character set. |
| Security and utilities | 10 | Verify checksums, encrypt files, scrub metadata, rename or deduplicate files in batches, and save repeatable pipelines. |

Accepted inputs and output formats vary by tool. Run `inspect` to see the options for a specific tool.

## Android app

<img src="assets/omniconvert-logo.png" alt="OmniConvert app icon" width="144">

**[Download OmniConvert.apk](https://github.com/Aryan-coder2008/omniconvert/releases/latest/download/OmniConvert.apk)** from the latest GitHub Release.

The Android project is in `androidApp/`. It currently provides **Image Inspect**, **Image Resize**, and **Image Format Convert** for one image at a time (up to 24 MB). It exports PNG, JPEG, or WebP. The Android build does not include the Windows Python, FFmpeg, or 7-Zip engines, so the full desktop tool catalog is not available in the APK yet.

Open the repository in Android Studio and build the `androidApp` **debug** variant, or run `./gradlew assembleDebug` (Windows: `gradlew.bat assembleDebug`) from the repository root. The APK is created at `androidApp/build/outputs/apk/debug/androidApp-debug.apk`.

## Command line

Run these examples in PowerShell from the folder containing `OmniConvert.exe`.

```powershell
# Find image tools that resize files
.\OmniConvert.exe list --category IMG --query resize

# Show accepted formats and options
.\OmniConvert.exe inspect img_convert

# Convert an image to WebP
.\OmniConvert.exe run img_convert .\input.png --param format=WEBP --param quality=85 --out .\out
```

Add `--json` to `list`, `inspect`, or `run` for structured output in scripts.

## Build from source

Use **Python 3.12 x64** and Windows PowerShell. Run these commands from the repository root.

```powershell
python -m pip install -r requirements-windows.txt
python -m omniconvert serve
```

To package the app:

```powershell
.\scripts\build-windows.ps1
```

The build produces `dist\OmniConvert.exe`. To run the source test suite, install the optional command line engines listed above and run `python -m unittest discover -s tests -v`.

## Where files are processed

OmniConvert processes files on your device. Studio uses a local server that listens only on the loopback interface. The CLI uses the same conversion tools directly.
