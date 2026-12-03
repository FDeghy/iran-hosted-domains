"""Recognize Enamad's fixed glyph layout, with reusable Tesseract as fallback."""

from functools import lru_cache
import os
from pathlib import Path
import shutil
import string

import cv2
import numpy as np
import pytesseract

from . import ito_ocr


ALPHABET = string.digits + string.ascii_uppercase
_MASK = np.ones((15, 11), dtype=bool)
# The observed layout erases these horizontal rows in the main text.
_MASK[[3, 9]] = False


def glyphs(image):
    """Extract the five measured cells from the current 90x40 layout."""
    return np.stack([image[12:27, 1 + 11 * i:12 + 11 * i] < 140 for i in range(5)])


@lru_cache(maxsize=1)
def _templates():
    path = Path(__file__).with_name("enamad-glyph-templates.npz")
    with np.load(path, allow_pickle=False) as archive:
        bank, labels = archive["glyphs"], archive["labels"]
    if (bank.dtype != np.bool_ or bank.ndim != 3 or bank.shape[1:] != (15, 11)
            or labels.shape != (len(bank),) or not len(bank)
            or any(len(str(c)) != 1 or str(c) not in ALPHABET for c in labels)):
        raise ValueError(f"Invalid Enamad glyph templates: {path}")
    alphabet = np.unique(labels)
    groups = [labels == c for c in alphabet]
    return bank[:, _MASK], alphabet, groups


def _match(image):
    if image.shape != (40, 90):
        return ""
    bank, alphabet, groups = _templates()
    cells = glyphs(image)[:, _MASK]
    matches = np.mean(cells[:, None, :] == bank[None, :, :], axis=2)
    scores = np.stack([matches[:, group].max(axis=1) for group in groups], axis=1)
    order = np.argsort(scores, axis=1)
    best = scores[np.arange(5), order[:, -1]]
    runner_up = scores[np.arange(5), order[:, -2]]
    # Abstain when the layout/font changes or a character is ambiguous.
    # O/0 differ by two of the 143 unmasked pixels; preserve that distinction.
    if np.any(best < 0.96) or np.any(best - runner_up < 0.01):
        return ""
    return "".join(alphabet[order[:, -1]])


def _fallback(image):
    folder = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR"
    if not shutil.which("tesseract") and (folder / "tesseract.exe").is_file():
        pytesseract.pytesseract.tesseract_cmd = str(folder / "tesseract.exe")
    crop = image[10:28, :57] if image.shape == (40, 90) else image
    binary = cv2.threshold(crop, 140, 255, cv2.THRESH_BINARY)[1]
    closed = 255 - cv2.morphologyEx(255 - binary, cv2.MORPH_CLOSE, np.ones((3, 1), np.uint8))
    readings = []
    for view, mode in ((closed, 7), (closed, 8), (binary, 8)):
        enlarged = cv2.resize(view, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
        bordered = cv2.copyMakeBorder(enlarged, 16, 16, 16, 16, cv2.BORDER_CONSTANT, value=255)
        text, confidence = ito_ocr.read_text(bordered, mode, timeout=1, whitelist=ALPHABET)
        if len(text) == 5 and all(c in ALPHABET for c in text):
            if confidence >= 85:
                return text
            readings.append((confidence, text))
    return max(readings)[1] if readings and max(readings)[0] >= 35 else ""


def solve_captcha(data):
    if not data:
        raise ValueError("CAPTCHA image is empty")
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise ValueError("Could not decode CAPTCHA image")
    if np.ptp(image) < 10:
        return ""
    try:
        return _match(image) or _fallback(image)
    except pytesseract.TesseractNotFoundError as error:
        raise ValueError("Tesseract executable not found. Add its folder to PATH.") from error
    except (cv2.error, pytesseract.TesseractError, RuntimeError) as error:
        raise ValueError(f"CAPTCHA solver failed: {error}") from error
