"""Rebuild the small raster glyph bank from locally installed Windows fonts.

This development command requires Pillow (also used by pytesseract). Runtime
recognition uses only the bundled arrays, NumPy and OpenCV, with no font lookup.
"""

import os
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def main():
    folder = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    families = (("calibrii.ttf", 22), ("verdanai.ttf", 18), ("timesi.ttf", 22))
    arrays = {}
    advances = []
    for index, (name, size) in enumerate(families):
        # BASIC layout gives deterministic, integer tabular advances across
        # Pillow builds, including hosts with optional RAQM support enabled.
        font = ImageFont.truetype(str(folder / name), size, layout_engine=ImageFont.Layout.BASIC)
        _, top, _, bottom = font.getbbox("0123456789")
        advances.append(round(font.getlength("0")))
        width = max(font.getbbox(digit)[2] for digit in "0123456789")
        glyphs = []
        for digit in "0123456789":
            canvas = Image.new("L", (width, bottom - top), 255)
            ImageDraw.Draw(canvas).text((0, -top), digit, font=font, fill=0)
            glyphs.append(np.array(canvas))
        arrays[f"glyphs_{index}"] = np.array(glyphs, dtype=np.uint8)
    arrays["advances"] = np.array(advances, dtype=np.int16)
    target = Path(__file__).with_name("ito-digit-templates.npz")
    np.savez_compressed(target, **arrays)
    print(f"Saved {len(families) * 10} glyphs to {target}")


if __name__ == "__main__":
    main()
