# OmniConvert

OmniConvert is a local file-conversion toolkit for Windows and Android. It supports 94 Windows tools plus image, document, audio, video, OCR, subtitle, archive, and utility tools on Android. New conversions include PDF to Markdown, HTML, or DOCX, PDF pages to images, tables to PDF, and CSV or JSON to Markdown, HTML, or SQL.

## Download

- [Download page](https://aryan-coder2008.github.io/omniconvert/)
- [Windows EXE](https://github.com/Aryan-coder2008/omniconvert/releases/latest/download/OmniConvert.exe)
- [Android APK](https://github.com/Aryan-coder2008/omniconvert/releases/latest/download/OmniConvert.apk)

## Use

1. Drop or choose a file.
2. OmniConvert shows matching tools and options.
3. Convert, then use **Show in folder** to open the saved output.

Windows opens the output directory in Explorer. Android 10+ saves outputs to **Downloads** and opens the system Downloads view.

## Windows quick start

Run `OmniConvert.exe`, then open <http://127.0.0.1:8765/>. Keep the console window open while using Studio. The command line is also available:

```powershell
.\\OmniConvert.exe inspect img_convert
.\\OmniConvert.exe run img_convert .\\input.png --param format=WEBP --out .\\out
```

## Build

```powershell
python -m pip install -r requirements-windows.txt
python -m unittest discover -s tests -v
```

For Android, open `androidApp` in Android Studio or run `gradlew.bat assembleDebug`.

All processing is local on your device. See the [download page](https://aryan-coder2008.github.io/omniconvert/) or the [latest release](https://github.com/Aryan-coder2008/omniconvert/releases) for checksums and release notes.
