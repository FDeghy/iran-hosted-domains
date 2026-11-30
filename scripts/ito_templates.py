"""Check ambiguous five-digit OCR results against tabular glyph shapes."""

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np


@lru_cache(maxsize=1)
def _templates():
    path = Path(__file__).with_name("ito-digit-templates.npz")
    with np.load(path, allow_pickle=False) as archive:
        advances = archive["advances"]
        bank = [(int(advance), archive[f"glyphs_{index}"])
                for index, advance in enumerate(advances)]
    for advance, glyphs in bank:
        if advance <= 0 or glyphs.dtype != np.uint8 or glyphs.ndim != 3 or len(glyphs) != 10:
            raise ValueError(f"Invalid ITO glyph templates: {path}")
    return bank


def _candidate(image, bank):
    best = (-1, None)
    for advance, glyphs in bank:
        maps = np.array([cv2.matchTemplate(image, glyph, cv2.TM_CCOEFF_NORMED)
                         for glyph in glyphs])
        scores, digits = maps.max(axis=0), maps.argmax(axis=0)
        # Half-pixel spacing variation accommodates anti-aliasing and font
        # metrics without resizing or deleting strokes in the source image.
        for delta in (-1, -0.5, 0, 0.5, 1):
            offsets = [round(index * (advance + delta)) for index in range(5)]
            width = scores.shape[1] - offsets[-1]
            if width <= 0:
                continue
            combined = sum(scores[:, offset:offset + width] for offset in offsets) / 5
            _, score, _, (x, y) = cv2.minMaxLoc(combined)
            if score > best[0]:
                text = "".join(str(digits[y, x + offset]) for offset in offsets)
                best = (score, text)
    return best[1]


def _fit(image, text, bank):
    best = -1
    for advance, glyphs in bank:
        height, width = glyphs[0].shape
        template = np.full((height, 4 * advance + width), 255, dtype=np.uint8)
        for index, digit in enumerate(text):
            left = index * advance
            template[:, left:left + width] = np.minimum(
                template[:, left:left + width], glyphs[int(digit)])
        score = cv2.minMaxLoc(cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED))[1]
        best = max(best, score)
    return best


def refine_digits(image, text):
    if image.shape != (33, 120) or len(text) != 5 or not text.isascii() or not text.isdigit():
        return text
    bank = _templates()
    candidate = _candidate(image, bank)
    if candidate == text or candidate is None:
        return text
    fit = _fit(image, candidate, bank)
    # Small correlation differences can be noise or font mismatch. Preserve
    # OCR unless both absolute support and the improvement are substantial.
    if fit >= 0.55 and fit - _fit(image, text, bank) >= 0.02:
        return candidate
    return text
