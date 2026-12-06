from contextlib import closing
import json
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_scrape_enamad import enamad, script
from test_enamad_resume import page, read_domains


def empty(number, total=8000):
    return {"result": 1, "page": total, "applicantDomainsList": []}


class EmptyPageTests(unittest.TestCase):
    def test_strict_default_still_rejects_repeated_empty_in_range_page(self):
        with patch.object(enamad.requests, "Session"), \
             patch.object(enamad, "fetch_page", return_value=empty(7529)) as fetch, \
             patch.object(enamad, "retry_wait"), \
             self.assertRaisesRegex(ValueError, "page 7529.*4 attempts.*allow-empty-pages"):
            list(enamad.scrape_pages(None, 7529, 1, Mock()))
        self.assertEqual(fetch.call_count, 4)

    def test_opt_in_records_confirmed_empty_page_and_continues_in_order(self):
        for workers in (1, 3):
            with self.subTest(workers=workers), TemporaryDirectory() as directory:
                output = Path(directory) / "list.csv"
                calls = []

                def fetch(session, number, solve, **kwargs):
                    calls.append(number)
                    return empty(number) if number == 7529 else page(number, total=8000)

                with patch.object(enamad.requests, "Session"), \
                     patch.object(enamad, "fetch_page", side_effect=fetch), \
                     patch.object(enamad, "retry_wait"):
                    self.assertEqual(enamad.export_csv(None, output, 7528, 3, Mock(),
                                     workers=workers, allow_empty_pages=True), 2)
                self.assertEqual(read_domains(output), ["page-7528.ir", "page-7530.ir"])
                self.assertEqual(calls.count(7529), 4)
                with closing(sqlite3.connect(output.with_name("list.csv.resume.sqlite3"))) as db:
                    saved = dict(db.execute("SELECT page,rows FROM pages ORDER BY page"))
                    self.assertEqual(set(saved), {7528, 7529, 7530})
                    self.assertEqual(json.loads(saved[7529]), [])

    def test_empty_page_that_recovers_on_retry_is_never_recorded_as_empty(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            with patch.object(enamad.requests, "Session"), \
                 patch.object(enamad, "fetch_page", side_effect=[empty(7529), page(7529, 8000)]), \
                 patch.object(enamad, "retry_wait"):
                enamad.export_csv(None, output, 7529, 1, Mock(), allow_empty_pages=True)
            self.assertEqual(read_domains(output), ["page-7529.ir"])

    def test_option_never_accepts_missing_list_bad_count_or_mixed_failures(self):
        for responses in ([{"page": 8000}] * 4,
                          [{"page": 0, "applicantDomainsList": []}] * 4,
                          [empty(7529), enamad.requests.Timeout("timeout"), empty(7529), empty(7529)]):
            with self.subTest(responses=responses), patch.object(enamad.requests, "Session"), \
                 patch.object(enamad, "fetch_page", side_effect=responses), \
                 patch.object(enamad, "retry_wait"), self.assertRaises(ValueError):
                list(enamad.scrape_pages(None, 7529, 1, Mock(), allow_empty_pages=True))

    def test_checkpoint_retains_empty_page_after_failure_and_requires_opt_in_on_resume(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"

            def fetch(session, number, solve, **kwargs):
                if number == 7530:
                    raise ValueError("bad page 7530")
                return empty(number) if number == 7529 else page(number, 8000)

            with patch.object(enamad, "fetch_page", side_effect=fetch), \
                 patch.object(enamad, "retry_wait"), self.assertRaisesRegex(ValueError, "bad page 7530"):
                enamad.export_csv(Mock(), output, 7528, 3, Mock(), allow_empty_pages=True)
            with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected request")), \
                 self.assertRaisesRegex(ValueError, "checkpoint.*allow-empty-pages"):
                enamad.export_csv(Mock(), output, 7528, 3, Mock())
            with patch.object(enamad, "fetch_page", return_value=page(7530, 8000)) as requested:
                enamad.export_csv(Mock(), output, 7528, 3, Mock(), allow_empty_pages=True)
            self.assertEqual([c.args[1] for c in requested.call_args_list], [7530])
            self.assertEqual(read_domains(output), ["page-7528.ir", "page-7530.ir"])

    def test_all_empty_export_does_not_replace_previous_csv(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            output.write_bytes(b"previous")
            with patch.object(enamad, "fetch_page", return_value=empty(7529)), \
                 patch.object(enamad, "retry_wait"), self.assertRaisesRegex(ValueError, "no listings"):
                enamad.export_csv(Mock(), output, 7529, 1, Mock(), allow_empty_pages=True)
            self.assertEqual(output.read_bytes(), b"previous")

    def test_cli_forwards_empty_page_opt_in(self):
        with patch.object(enamad.sys, "argv", [str(script), "--allow-empty-pages"]), \
             patch.object(enamad, "export_csv", return_value=1) as export:
            self.assertEqual(enamad.main(), 0)
        self.assertTrue(export.call_args.kwargs["allow_empty_pages"])
