import csv
import io
import json
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from requests import HTTPError

from scripts import scrape_ito as ito


class ItoTests(unittest.TestCase):
    def test_rate_limit_respects_retry_after_and_repeats_same_request(self):
        limited = Mock(status_code=429, headers={"Retry-After": "90"})
        success = Mock(status_code=200)
        request = Mock(side_effect=[limited, success])

        with patch.object(ito, "sleep") as sleep:
            response = ito.request_with_rate_limit(request, "https://example.test", data={"Page": 2})

        self.assertIs(response, success)
        self.assertEqual(request.call_args_list[0], request.call_args_list[1])
        sleep.assert_called_once_with(90)
        limited.close.assert_called_once()

    def test_rate_limit_backs_off_and_stops_after_three_retries(self):
        limited = Mock(status_code=429, headers={})
        limited.raise_for_status.side_effect = HTTPError("429")
        request = Mock(return_value=limited)

        with patch.object(ito, "sleep") as sleep, self.assertRaises(HTTPError):
            ito.request_with_rate_limit(request, "https://example.test")

        self.assertEqual(request.call_count, 4)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [30, 60, 120])

    def run_scrape(self, payloads, rejected_captcha_dir=None, ocr_results=None):
        form = Mock(content=b'<form action="/search"><input id="searchBox"><input name="__RequestVerificationToken" value="token"><img id="imgcpatcha" src="/captcha"></form>', url=ito.SEARCH_URL)
        session = Mock()
        session.get.side_effect = lambda url, **kw: form if url == ito.SEARCH_URL else Mock(content=b'image')
        responses = []
        for payload in payloads:
            response = Mock()
            response.json.return_value = payload
            responses.append(response)
        session.post.side_effect = responses
        reader = (patch.object(ito, 'read_captcha', return_value='01234')
                  if ocr_results is None else
                  patch.object(ito, 'solve_captcha', side_effect=ocr_results))
        with TemporaryDirectory() as directory, reader:
            rows = list(ito.scrape(session, 'http', '', Path(directory) / 'captcha.jpg', 10,
                                   rejected_captcha_dir=rejected_captcha_dir))
        return rows, session

    def test_invalid_ocr_retries_fresh_images_without_posting_invalid_codes(self):
        row = dict.fromkeys(ito.FIELDS, '')
        log = io.StringIO()
        with redirect_stderr(log):
            rows, session = self.run_scrape(
                [{'Data': {'Result': [row], 'TotalCount': 1}}],
                ocr_results=['', 'bad', '01234'])
        self.assertEqual(rows, [row])
        self.assertEqual(session.post.call_count, 1)
        self.assertEqual(session.post.call_args.kwargs['data']['CaptchaCode'], '01234')
        self.assertEqual([call.args[0] for call in session.get.call_args_list], [
            ito.SEARCH_URL, 'https://eservices.ito.gov.ir/captcha',
            'https://eservices.ito.gov.ir/Captcha/CaptchaImage/1',
            'https://eservices.ito.gov.ir/Captcha/CaptchaImage/1',
        ])
        self.assertIn("Page 1, attempt 1/5, OCR result ''", log.getvalue())
        self.assertIn("Page 1, attempt 2/5, OCR result 'bad'", log.getvalue())
        self.assertIn('CAPTCHA accepted after 3 attempts', log.getvalue())

    def test_ocr_and_server_failures_share_five_attempt_budget_and_diagnostics(self):
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()) as log:
            saved = Path(directory) / 'captchas'
            with self.assertRaisesRegex(ValueError, '5 attempts'):
                self.run_scrape([{'Success': False}] * 2, saved,
                                ocr_results=['', '01234', '', '01234', 'bad'])
            self.assertEqual(len(list(saved.glob('*.jpg'))), 5)
            for attempt in range(1, 6):
                image = saved / f'page-0001-attempt-{attempt}.jpg'
                self.assertEqual(image.read_bytes(), b'image')
                metadata = json.loads(image.with_suffix('.json').read_text(encoding='utf-8'))
                if attempt in (1, 3, 5):
                    self.assertEqual(metadata['failure_type'], 'ocr_validation')
                    self.assertIsNone(metadata['submitted_code'])
                    self.assertEqual(metadata['ocr_result'], 'bad' if attempt == 5 else '')
                else:
                    self.assertEqual(metadata['submitted_code'], '01234')
            self.assertIn('attempt 5/5', log.getvalue())
            self.assertIn('attempt limit reached', log.getvalue())

    def test_invalid_ocr_keeps_the_current_page_after_prior_pages(self):
        row = dict.fromkeys(ito.FIELDS, '')
        payloads = [{'Data': {'Result': [row] * count, 'TotalCount': 31}}
                    for count in (10, 10, 10, 1)]
        with redirect_stderr(io.StringIO()) as log:
            rows, session = self.run_scrape(payloads, ocr_results=['01234'] * 3 + ['', '01234'])
        self.assertEqual(len(rows), 31)
        self.assertEqual([call.kwargs['data']['Page'] for call in session.post.call_args_list],
                         [1, 2, 3, 4])
        self.assertIn("Page 4, attempt 1/5, OCR result ''", log.getvalue())
        self.assertIn("Requesting page 4/4, attempt 2/5.", log.getvalue())
        self.assertIn("Received 30/31 rows in ", log.getvalue())
        self.assertIn("Received 31/31 rows in ", log.getvalue())

    def test_missing_tesseract_stops_without_retrying(self):
        with redirect_stderr(io.StringIO()) as log:
            with self.assertRaisesRegex(ValueError, 'Tesseract executable not found'):
                self.run_scrape([], ocr_results=[ito.pytesseract.TesseractNotFoundError()])
        self.assertNotIn('attempt', log.getvalue())

    def test_ocr_known_captchas(self):
        fixtures = Path(__file__).parent / 'fixtures' / 'ito-captchas'
        for image in sorted(fixtures.glob('*.jpg')):
            with self.subTest(image=image.name):
                self.assertEqual(ito.read_captcha(image), image.stem)

    def test_rejections_stop_after_five_attempts(self):
        with self.assertRaisesRegex(ValueError, '5 attempts'):
            self.run_scrape([{'Success': False, 'Message': 'Rejected'}] * 5)

    def test_rejected_images_and_codes_survive_failure(self):
        with TemporaryDirectory() as directory:
            saved = Path(directory) / 'captchas'
            with self.assertRaisesRegex(ValueError, '5 attempts'):
                self.run_scrape([{'Success': False, 'Message': 'Rejected'}] * 5, saved)
            self.assertEqual(len(list(saved.glob('*.jpg'))), 5)
            for image in saved.glob('*.jpg'):
                self.assertEqual(image.read_bytes(), b'image')
                metadata = json.loads(image.with_suffix('.json').read_text(encoding='utf-8'))
                self.assertEqual(metadata['submitted_code'], '01234')
                self.assertEqual(metadata['page'], 1)

    def test_fifth_attempt_succeeds_and_budget_resets_per_page(self):
        row = dict.fromkeys(ito.FIELDS, '')
        rejected = [{'Success': False}] * 4
        rows, session = self.run_scrape([
            *rejected,
            {'Data': {'Result': [row] * 10, 'TotalCount': 11}},
            *rejected,
            {'Data': {'Result': [row], 'TotalCount': 11}},
        ])
        self.assertEqual(len(rows), 11)
        self.assertEqual([c.kwargs['data']['Page'] for c in session.post.call_args_list],
                         [1] * 5 + [2] * 5)

    def test_rejected_page_is_retried_without_skipping(self):
        row = dict.fromkeys(ito.FIELDS, '')
        rows, session = self.run_scrape([
            {'Success': False},
            {'Success': True, 'Data': {'Result': [row] * 10, 'TotalCount': 11}},
            {'Success': True, 'Data': {'Result': [row], 'TotalCount': 11}},
        ])
        self.assertEqual(len(rows), 11)
        self.assertEqual([c.kwargs['data']['Page'] for c in session.post.call_args_list], [1, 1, 2])
        self.assertEqual(session.post.call_args.kwargs['data']['CaptchaCode'], '01234')

    def test_malformed_rows_fail_before_export(self):
        for rows in ([{}], [None], [dict.fromkeys(ito.FIELDS, '')] * 2):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.run_scrape([{'Success': True, 'Data': {'Result': rows, 'TotalCount': 1}}])

    def test_negative_total_is_rejected(self):
        with self.assertRaises(ValueError):
            self.run_scrape([{'Success': True, 'Data': {'Result': [], 'TotalCount': -1}}])

    def test_cli_writes_csv_and_refuses_overwrite(self):
        row = dict.fromkeys(ito.FIELDS, '')
        row['WebsiteURL'] = 'https://example.ir'
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'export.csv'
            args = ['scrape_ito.py', '-o', str(output)]
            with patch.object(sys, 'argv', args), patch.object(ito, 'scrape_pages', return_value=(item for item in [row])) as scrape:
                ito.main()
            self.assertEqual(scrape.call_args.kwargs['workers'], 8)
            with output.open(encoding='utf-8-sig', newline='') as stream:
                self.assertEqual(list(csv.DictReader(stream)), [row])
            original = output.read_bytes()
            with patch.object(sys, 'argv', args), self.assertRaises(SystemExit) as error:
                ito.main()
            self.assertEqual(error.exception.code, 1)
            self.assertEqual(output.read_bytes(), original)

    def test_cli_rejects_invalid_worker_count_before_creating_output(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'export.csv'
            with patch.object(sys, 'argv', ['scrape_ito.py', '--workers', '0', '-o', str(output)]):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                    ito.main()
            self.assertEqual(error.exception.code, 2)
            self.assertFalse(output.exists())

    def test_changed_total_stops_export(self):
        row = dict.fromkeys(ito.FIELDS, '')
        with self.assertRaisesRegex(ValueError, 'changed total'):
            self.run_scrape([
                {'Data': {'Result': [row] * 10, 'TotalCount': 11}},
                {'Data': {'Result': [row], 'TotalCount': 12}},
            ])

    def test_zero_matches(self):
        rows, _ = self.run_scrape([{'Success': True, 'Data': {'Result': [], 'TotalCount': 0}}])
        self.assertEqual(rows, [])


if __name__ == '__main__':
    unittest.main()
