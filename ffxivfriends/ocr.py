"""Text recognition for screenshots.

Engines (first available wins):
  1. Windows' built-in OCR (Windows.Media.Ocr) - no install needed on Win10/11.
  2. Tesseract, if installed (https://github.com/UB-Mannheim/tesseract/wiki).
"""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass

from PIL import Image, ImageOps


@dataclass
class OcrLine:
    text: str
    x: float
    y: float
    w: float
    h: float


class OcrUnavailable(Exception):
    pass


def preprocess(img: Image.Image, scale: float = 2.0) -> Image.Image:
    """Upscale and boost contrast: game chat text is small and anti-aliased."""
    img = img.convert("RGB")
    if scale != 1:
        img = img.resize((int(img.width * scale), int(img.height * scale)), Image.LANCZOS)
    gray = ImageOps.grayscale(img)
    gray = ImageOps.autocontrast(gray, cutoff=1)
    return gray.convert("RGB")


# --------------------------------------------------------------- windows
def _windows_available() -> bool:
    if os.name != "nt":
        return False
    try:
        from winrt.windows.media.ocr import OcrEngine  # noqa: F401
    except Exception:
        return False
    return True


async def _windows_recognize_async(path: str) -> list[OcrLine]:
    from winrt.windows.graphics.imaging import BitmapDecoder, BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import FileAccessMode, StorageFile

    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise OcrUnavailable("Windows OCR has no language pack installed")
    file = await StorageFile.get_file_from_path_async(path)
    stream = await file.open_async(FileAccessMode.READ)
    decoder = await BitmapDecoder.create_async(stream)
    bmp = await decoder.get_software_bitmap_async()
    try:
        bmp = SoftwareBitmap.convert(bmp, BitmapPixelFormat.BGRA8)
    except Exception:
        pass
    result = await engine.recognize_async(bmp)
    lines = []
    for line in result.lines:
        words = list(line.words)
        if words:
            xs = [w.bounding_rect.x for w in words]
            ys = [w.bounding_rect.y for w in words]
            x2 = [w.bounding_rect.x + w.bounding_rect.width for w in words]
            y2 = [w.bounding_rect.y + w.bounding_rect.height for w in words]
            lines.append(OcrLine(line.text, min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys)))
        else:
            lines.append(OcrLine(line.text, 0, 0, 0, 0))
    return lines


def _run_async(coro):
    # Always run in a fresh thread/loop so we never clash with Qt or another loop.
    box: dict = {}

    def target():
        try:
            box["v"] = asyncio.run(coro)
        except BaseException as e:  # noqa: BLE001
            box["e"] = e

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if "e" in box:
        raise box["e"]
    return box["v"]


# ------------------------------------------------------------- tesseract
def _tesseract_cmd(custom: str = "") -> str:
    if custom and os.path.exists(custom):
        return custom
    found = shutil.which("tesseract")
    if found:
        return found
    for p in (r"C:\Program Files\Tesseract-OCR\tesseract.exe", r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe"):
        if os.path.exists(p):
            return p
    return ""


def _tesseract_recognize(img: Image.Image, cmd: str) -> list[OcrLine]:
    import pytesseract

    pytesseract.pytesseract.tesseract_cmd = cmd
    d = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config="--psm 6")
    groups: dict[tuple, list[int]] = {}
    for i, word in enumerate(d["text"]):
        if not word.strip():
            continue
        key = (d["block_num"][i], d["par_num"][i], d["line_num"][i])
        groups.setdefault(key, []).append(i)
    lines = []
    for key in sorted(groups, key=lambda k: min(d["top"][i] for i in groups[k])):
        idx = groups[key]
        x = min(d["left"][i] for i in idx)
        y = min(d["top"][i] for i in idx)
        x2 = max(d["left"][i] + d["width"][i] for i in idx)
        y2 = max(d["top"][i] + d["height"][i] for i in idx)
        lines.append(OcrLine(" ".join(d["text"][i] for i in idx), x, y, x2 - x, y2 - y))
    return lines


# ------------------------------------------------------------------ API
def available_engines(tesseract_path: str = "") -> list[str]:
    out = []
    if _windows_available():
        out.append("windows")
    if _tesseract_cmd(tesseract_path):
        try:
            import pytesseract  # noqa: F401

            out.append("tesseract")
        except ImportError:
            pass
    return out


def recognize(img: Image.Image, engine: str = "auto", tesseract_path: str = "", scale: float = 2.0) -> list[OcrLine]:
    """OCR an image. Coordinates are returned in the *original* image scale."""
    engines = available_engines(tesseract_path)
    if engine != "auto":
        engines = [e for e in engines if e == engine]
    if not engines:
        raise OcrUnavailable(
            "No OCR engine available. On Windows 10/11 the built-in OCR should work "
            "(Settings > Time & language > Language: make sure an English language pack "
            "is installed). Alternatively install Tesseract OCR and set its path in Settings."
        )
    pre = preprocess(img, scale)
    eng = engines[0]
    if eng == "windows":
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            pre.save(tmp)
            lines = _run_async(_windows_recognize_async(tmp))
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
    else:
        lines = _tesseract_recognize(pre, _tesseract_cmd(tesseract_path))
    for ln in lines:
        ln.x /= scale
        ln.y /= scale
        ln.w /= scale
        ln.h /= scale
    return lines
