from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

from scripts import ito_ocr, ito_templates, scrape_ito


FIXTURES = Path(__file__).parent / "fixtures" / "ito-captchas"


class OcrBackendTests(unittest.TestCase):
    def test_alphanumeric_backend_preserves_letters_and_leading_zeroes(self):
        image = np.full((20, 60), 255, dtype=np.uint8)
        data = {"text": ["", "0AB", "9Q"], "conf": [-1, 80, 90]}
        alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        with patch.object(ito_ocr, "_native_engine", return_value=None), \
             patch.object(ito_ocr.pytesseract, "image_to_data", return_value=data) as cli:
            self.assertEqual(ito_ocr.read_text(image, 7, timeout=1, whitelist=alphabet),
                             ("0AB9Q", 80.0))
        self.assertIn(f"tessedit_char_whitelist={alphabet}", cli.call_args.kwargs["config"])

    def test_cli_fallback_preserves_leading_zeroes_confidence_and_timeout(self):
        data = {"text": ["", "001", "23"], "conf": [-1, 25, 30]}
        image = np.full((20, 60), 255, dtype=np.uint8)
        with patch.object(ito_ocr, "_native_engine", return_value=None):
            with patch.object(ito_ocr.pytesseract, "image_to_data", return_value=data) as cli:
                self.assertEqual(ito_ocr.read_digits(image, 8, timeout=0.25), ("00123", 25.0))
        self.assertEqual(cli.call_args.kwargs["timeout"], 0.25)
        self.assertIn("--psm 8", cli.call_args.kwargs["config"])

    def test_failed_native_initialization_releases_the_engine(self):
        library = Mock(datapath=None)
        library.api.TessBaseAPICreate.return_value = 1234
        library.api.TessBaseAPIInit3.return_value = 1
        with self.assertRaisesRegex(RuntimeError, "initialize"):
            ito_ocr._Engine(library)
        library.api.TessBaseAPIDelete.assert_called_once_with(1234)

    def test_native_engine_does_not_keep_previous_image_results(self):
        # Configure the same executable/data lookup used by the command line.
        scrape_ito.read_captcha(FIXTURES / "96592.jpg")
        if ito_ocr._native_engine() is None:
            self.skipTest("Native Tesseract library is unavailable; CLI fallback is supported")
        image = cv2.imread(str(FIXTURES / "96592.jpg"))
        prepared = scrape_ito.prepare_ocr_image(cv2.medianBlur(image.max(axis=2), 3)[5:26, 10:80])
        with patch.object(ito_ocr.pytesseract, "image_to_data",
                          side_effect=AssertionError("Unexpected CLI subprocess")):
            first = ito_ocr.read_digits(prepared, 7, timeout=30)
            self.assertEqual(first[0], "96592")
            self.assertEqual(ito_ocr.read_digits(np.full_like(prepared, 255), 7, timeout=30), ("", 0))
            self.assertEqual(ito_ocr.read_digits(prepared, 7, timeout=30), first)

    def test_native_alphabets_do_not_leak_between_scrapers(self):
        scrape_ito.read_captcha(FIXTURES / "96592.jpg")
        if ito_ocr._native_engine() is None:
            self.skipTest("Native Tesseract library is unavailable")
        image = np.full((80, 260), 255, dtype=np.uint8)
        cv2.putText(image, "AB12Q", (15, 55), cv2.FONT_HERSHEY_SIMPLEX, 1.6, 0, 3)
        alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        self.assertEqual(ito_ocr.read_text(image, 7, timeout=2, whitelist=alphabet)[0], "AB12Q")
        digits = ito_ocr.read_digits(image, 7, timeout=2)[0]
        self.assertTrue(all(c in "0123456789" for c in digits))
        self.assertEqual(ito_ocr.read_text(image, 7, timeout=2, whitelist=alphabet)[0], "AB12Q")

    def test_template_check_does_not_invent_digits_for_blank_images(self):
        blank = np.full((33, 120), 255, dtype=np.uint8)
        self.assertEqual(ito_templates.refine_digits(blank, "12345"), "12345")
        self.assertEqual(ito_templates.refine_digits(blank, ""), "")
        self.assertEqual(ito_templates.refine_digits(blank, "bad"), "bad")

    def test_recognition_uses_pixels_with_an_arbitrary_filename(self):
        with TemporaryDirectory() as directory:
            image = Path(directory) / "unlabeled.jpg"
            image.write_bytes((FIXTURES / "12511.jpg").read_bytes())
            self.assertEqual(scrape_ito.read_captcha(image), "12511")


if __name__ == "__main__":
    unittest.main()
