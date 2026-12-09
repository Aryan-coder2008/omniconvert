"""Deterministic test fixture generators for all supported OmniConvert file families."""

from __future__ import annotations

import io
import math
import sqlite3
import struct
import tarfile
import wave
import zipfile
from pathlib import Path

import docx
import openpyxl
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from PIL import Image
from reportlab.pdfgen import canvas

from omniconvert.tools_external import run_cmd


def _prep(out_dir: Path, name: str) -> Path:
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d / name


def make_png(out_dir: Path, name: str = "sample.png") -> Path:
    p = _prep(out_dir, name)
    Image.new("RGB", (64, 64), (30, 144, 255)).save(p, format="PNG")
    return p


def make_jpg(out_dir: Path, name: str = "sample.jpg") -> Path:
    p = _prep(out_dir, name)
    Image.new("RGB", (64, 64), (220, 80, 40)).save(p, format="JPEG", quality=90)
    return p


def make_gif(out_dir: Path, name: str = "sample.gif") -> Path:
    p = _prep(out_dir, name)
    frames = [Image.new("RGB", (32, 32), c) for c in ((255, 0, 0), (0, 200, 80))]
    frames[0].save(p, format="GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    return p


def make_pdf(out_dir: Path, name: str = "sample.pdf") -> Path:
    p = _prep(out_dir, name)
    c = canvas.Canvas(str(p))
    c.drawString(72, 720, "OmniConvert PDF Page 1")
    c.showPage()
    c.drawString(72, 720, "OmniConvert PDF Page 2")
    c.save()
    return p


def make_docx(out_dir: Path, name: str = "sample.docx") -> Path:
    p = _prep(out_dir, name)
    doc = docx.Document()
    doc.add_heading("OmniConvert Fixture", level=1)
    doc.add_paragraph("Deterministic DOCX paragraph for testing.")
    doc.save(str(p))
    return p


def make_xlsx(out_dir: Path, name: str = "sample.xlsx") -> Path:
    p = _prep(out_dir, name)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Data"
    ws.append(["id", "name", "value"])
    ws.append([1, "alpha", 42])
    ws.append([2, "beta", 99])
    wb.save(str(p))
    return p


def make_sqlite(out_dir: Path, name: str = "sample.sqlite") -> Path:
    p = _prep(out_dir, name)
    if p.exists():
        p.unlink()
    conn = sqlite3.connect(str(p))
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, score REAL)")
        conn.executemany(
            "INSERT INTO items (id, name, score) VALUES (?, ?, ?)",
            [(1, "alpha", 1.5), (2, "beta", 2.5)],
        )
        conn.commit()
    finally:
        conn.close()
    return p


def make_wav(out_dir: Path, name: str = "sample.wav") -> Path:
    p = _prep(out_dir, name)
    rate = 16000
    frames = int(rate * 0.2)
    samples = bytearray()
    for i in range(frames):
        val = int(16000 * math.sin(2.0 * math.pi * 440.0 * i / rate))
        samples.extend(struct.pack("<h", val))
    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(samples))
    return p


def make_mp4(out_dir: Path, name: str = "sample.mp4") -> Path:
    p = _prep(out_dir, name)
    run_cmd(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=64x64:d=0.5:r=10",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "0.5",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(p),
        ]
    )
    return p


def make_ttf(out_dir: Path, name: str = "sample.ttf") -> Path:
    p = _prep(out_dir, name)
    fb = FontBuilder(1000, isTTF=True)
    fb.setupGlyphOrder([".notdef", "A"])
    fb.setupCharacterMap({65: "A"})

    pen0 = TTGlyphPen(None)
    pen0.moveTo((50, 0))
    pen0.lineTo((50, 700))
    pen0.lineTo((450, 700))
    pen0.lineTo((450, 0))
    pen0.closePath()

    pen_a = TTGlyphPen(None)
    pen_a.moveTo((50, 0))
    pen_a.lineTo((250, 700))
    pen_a.lineTo((450, 0))
    pen_a.closePath()

    fb.setupGlyf({".notdef": pen0.glyph(), "A": pen_a.glyph()})
    fb.setupHorizontalMetrics({".notdef": (500, 50), "A": (500, 50)})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({"familyName": "OmniTest", "styleName": "Regular"})
    fb.setupOS2()
    fb.setupPost()
    fb.save(str(p))
    return p


def make_zip(out_dir: Path, name: str = "sample.zip") -> Path:
    p = _prep(out_dir, name)
    with zipfile.ZipFile(p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hello.txt", "hello omniconvert\n")
        zf.writestr("sub/data.json", '{"ok": true}\n')
    return p


def make_tar_gz(out_dir: Path, name: str = "sample.tar.gz") -> Path:
    p = _prep(out_dir, name)
    with tarfile.open(p, "w:gz") as tf:
        for arcname, payload in (("hello.txt", b"hello omniconvert\n"), ("sub/data.json", b'{"ok": true}\n')):
            info = tarfile.TarInfo(arcname)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))
    return p


def make_zipslip_zip(out_dir: Path, name: str = "zipslip.zip") -> Path:
    p = _prep(out_dir, name)
    with zipfile.ZipFile(p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../evil.txt", "traversal payload\n")
        zf.writestr("safe.txt", "safe payload\n")
    return p


def make_empty_file(out_dir: Path, name: str = "empty.bin") -> Path:
    p = _prep(out_dir, name)
    p.write_bytes(b"")
    return p


def make_corrupt_file(out_dir: Path, name: str = "corrupt.bin") -> Path:
    p = _prep(out_dir, name)
    p.write_bytes(b"\x00\xffCORRUPT_OMNICONVERT_PAYLOAD\xde\xad\xbe\xef" * 4)
    return p
