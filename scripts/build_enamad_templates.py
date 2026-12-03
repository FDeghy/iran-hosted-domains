"""Rebuild the Enamad glyph bank from the labeled training images only.

Run from the repository root: python -m scripts.build_enamad_templates
"""

import json
from pathlib import Path

import cv2
import numpy as np

from .enamad_captcha import ALPHABET, glyphs


def main():
    fixtures = Path(__file__).resolve().parents[1] / "tests/fixtures/enamad-captchas"
    manifest = json.loads((fixtures / "labels.json").read_text(encoding="utf-8"))
    bank, labels = [], []
    for name, answer in manifest["training"].items():
        image = cv2.imread(str(fixtures / name), cv2.IMREAD_GRAYSCALE)
        if image is None or image.shape != (40, 90):
            raise ValueError(f"Invalid training image: {name}")
        if len(answer) != 5 or any(c not in ALPHABET for c in answer):
            raise ValueError(f"Invalid training label: {name}")
        bank.extend(glyphs(image))
        labels.extend(answer)
    path = Path(__file__).with_name("enamad-glyph-templates.npz")
    np.savez_compressed(path, glyphs=np.array(bank), labels=np.array(labels))
    print(f"Saved {len(bank)} glyphs ({len(set(labels))} characters) to {path}")


if __name__ == "__main__":
    main()
