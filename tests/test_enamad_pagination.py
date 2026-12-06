from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_scrape_enamad import enamad
from test_enamad_resume import page, read_domains


class LivePaginationTests(unittest.TestCase):
    def export(self, fetch, workers=1, limit=None):
        with TemporaryDirectory() as directory, \
             patch.object(enamad, "fetch_page", side_effect=fetch) as requested, \
             patch.object(enamad.requests, "Session"), patch.object(enamad, "retry_wait"):
            output = Path(directory) / "list.csv"
            enamad.export_csv(None, output, 1, limit, Mock(), workers=workers)
            return read_domains(output), [c.args[1] for c in requested.call_args_list]

    def test_all_pages_follows_growth_in_sequential_and_concurrent_modes(self):
        for workers in (1, 3):
            with self.subTest(workers=workers):
                rows, requested = self.export(
                    lambda s, n, c, **kw: page(n, 2 if n == 1 else 4), workers)
                self.assertEqual(rows, [f"page-{p}.ir" for p in range(1, 5)])
                self.assertEqual(sorted(requested), [1, 2, 3, 4])

    def test_shrink_stops_at_latest_end_and_ignores_out_of_range_prefetch(self):
        for workers in (1, 3):
            with self.subTest(workers=workers):
                def fetch(session, number, solve, **kwargs):
                    if number > 2:
                        raise ValueError("out-of-range prefetch must not abort the export")
                    return page(number, 5 if number == 1 else 2)
                rows, _ = self.export(fetch, workers)
                self.assertEqual(rows, ["page-1.ir", "page-2.ir"])

    def test_empty_page_beyond_updated_count_is_end_of_directory(self):
        def fetch(session, number, solve, **kwargs):
            return page(number) if number < 3 else {"page": 2, "applicantDomainsList": []}
        rows, _ = self.export(fetch)
        self.assertEqual(rows, ["page-1.ir", "page-2.ir"])

    def test_growth_never_exceeds_explicit_page_limit(self):
        rows, requested = self.export(lambda s, n, c, **kw: page(n, 10 + n), 3, limit=2)
        self.assertEqual(rows, ["page-1.ir", "page-2.ir"])
        self.assertEqual(sorted(requested), [1, 2])

    def test_invalid_page_counts_and_missing_rows_still_fail(self):
        for payload in ({"page": 3, "applicantDomainsList": []},
                        {"page": 0, "applicantDomainsList": []},
                        {"page": "bad", "applicantDomainsList": []},
                        {"page": True, "applicantDomainsList": []},
                        {"page": 3.5, "applicantDomainsList": [{"domain_address": "bad.ir"}]},
                        {"page": 3},
                        {"page": 1, "applicantDomainsList": [{"domain_address": "bad.ir"}]}):
            with self.subTest(payload=payload):
                def fetch(session, number, solve, **kwargs):
                    return page(1) if number == 1 else payload
                with self.assertRaises(ValueError):
                    self.export(fetch)
