import json
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from scripts import enamad_captcha


FIXTURES = Path(__file__).parent / "fixtures" / "enamad-captchas"


class EnamadCaptchaTests(unittest.TestCase):
    def test_held_out_live_images_are_read_without_tesseract(self):
        labels = json.loads((FIXTURES / "labels.json").read_text())
        with patch.object(enamad_captcha.ito_ocr, "read_text",
                          side_effect=AssertionError("Unexpected OCR fallback")):
            for name, expected in labels["validation"].items():
                with self.subTest(image=name):
                    self.assertEqual(enamad_captcha.solve_captcha((FIXTURES / name).read_bytes()),
                                     expected)

    def test_invalid_image_is_reported(self):
        for data in (b"", b"not an image"):
            with self.subTest(data=data), self.assertRaisesRegex(ValueError, "decode|empty"):
                enamad_captcha.solve_captcha(data)

    def test_blank_image_never_invents_an_answer(self):
        image = np.full((40, 90, 3), 255, np.uint8)
        data = cv2.imencode(".png", image)[1].tobytes()
        self.assertEqual(enamad_captcha.solve_captcha(data), "")

    def test_changed_layout_uses_alphanumeric_fallback(self):
        image = np.full((50, 150), 255, np.uint8)
        cv2.putText(image, "AB1ZQ", (5, 35), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
        data = cv2.imencode(".png", image)[1].tobytes()
        with patch.object(enamad_captcha.ito_ocr, "read_text", return_value=("AB1ZQ", 90)):
            self.assertEqual(enamad_captcha.solve_captcha(data), "AB1ZQ")

    def test_fallback_rejects_non_ascii_or_incomplete_answers(self):
        image = np.full((50, 150), 255, np.uint8)
        cv2.putText(image, "ABC", (5, 35), cv2.FONT_HERSHEY_SIMPLEX, 1, 0, 2)
        data = cv2.imencode(".png", image)[1].tobytes()
        for text in ("", "ABC", "ABCDEF", "AB\u06f1ZQ", "AB!ZQ"):
            with self.subTest(text=text), patch.object(
                enamad_captcha.ito_ocr, "read_text", return_value=(text, 90)
            ):
                self.assertEqual(enamad_captcha.solve_captcha(data), "")
