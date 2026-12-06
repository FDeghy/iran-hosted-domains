import base64
from contextlib import closing
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, get_ident
import unittest
from unittest.mock import patch

from test_scrape_enamad import enamad, response


class Sessions:
    def __init__(self, total=10, concurrent=False, fail_page=None, drift_page=None):
        self.total, self.fail_page, self.drift_page = total, fail_page, drift_page
        self.barrier = Barrier(8, timeout=5) if concurrent else None
        self.last = Event()
        self.lock = Lock()
        self.items, self.completed = [], []
        self.active = self.peak = 0

    def __call__(self):
        factory = self

        class Session:
            def __init__(self):
                self.headers = {}
                self.closed = False
                self.pages, self.threads = [], []
                with factory.lock:
                    self.number = len(factory.items)
                    factory.items.append(self)

            def __enter__(self):
                with factory.lock:
                    factory.active += 1
                    factory.peak = max(factory.peak, factory.active)
                return self

            def __exit__(self, *args):
                self.closed = True
                with factory.lock:
                    factory.active -= 1

            def get(self, url, **kwargs):
                return response({})

            def post(self, url, **kwargs):
                token = f"token-{self.number}"
                if url.endswith("refreshCapt"):
                    return response({"cptToken": token,
                                     "captha": base64.b64encode(token.encode()).decode()})
                data = kwargs["data"]
                assert data["token"] == data["cptToken"] == token
                if not data["Capt"]:
                    return response({"result": -100})
                assert data["Capt"] == token
                page = data["page"] or 1
                self.pages.append(page)
                self.threads.append(get_ident())
                if factory.barrier and 2 <= page <= 9:
                    factory.barrier.wait()
                    if page == 9:
                        factory.last.set()
                    elif page == 2:
                        assert factory.last.wait(5)
                if page == factory.fail_page:
                    raise ValueError(f"bad page {page}")
                with factory.lock:
                    factory.completed.append(page)
                return response({"result": 1,
                                 "page": factory.total + (page == factory.drift_page),
                                 "applicantDomainsList": [{"domain_address": f"page-{page}.ir"}]})

        return Session()


class EnamadConcurrencyTests(unittest.TestCase):
    def test_failed_concurrent_export_resumes_at_first_uncommitted_page(self):
        sessions = Sessions(total=6, fail_page=3)
        with TemporaryDirectory() as directory, \
             patch.object(enamad.requests, "Session", side_effect=sessions):
            output = Path(directory) / "list.csv"
            with self.assertRaisesRegex(ValueError, "bad page 3"):
                enamad.export_csv(None, output, 1, None, bytes.decode, workers=2)
            previous_sessions = len(sessions.items)
            sessions.fail_page = None
            self.assertEqual(enamad.export_csv(None, output, 1, None, bytes.decode, workers=3), 6)
            with output.open(encoding="utf-8-sig", newline="") as file:
                domains = [r["domain_address"] for r in csv.DictReader(file)]
        self.assertEqual(domains, [f"page-{p}.ir" for p in range(1, 7)])
        self.assertEqual(sorted(p for s in sessions.items[previous_sessions:] for p in s.pages),
                         [3, 4, 5, 6])
        self.assertTrue(all(s.closed for s in sessions.items))

    def test_eight_sessions_fetch_concurrently_and_export_in_page_order(self):
        sessions = Sessions(concurrent=True)
        with TemporaryDirectory() as directory, \
             patch.object(enamad.requests, "Session", side_effect=sessions):
            output = Path(directory) / "list.csv"
            count = enamad.export_csv(None, output, 1, None, bytes.decode, workers=8)
            with output.open(encoding="utf-8-sig", newline="") as file:
                rows = list(csv.DictReader(file))
        self.assertEqual(count, 10)
        self.assertEqual([r["domain_address"] for r in rows],
                         [f"page-{p}.ir" for p in range(1, 11)])
        self.assertEqual(sessions.peak, 8)
        self.assertLess(sessions.completed.index(9), sessions.completed.index(2))
        self.assertTrue(all(s.closed and len(s.pages) == 1 for s in sessions.items))

    def test_range_stops_at_max_pages_and_directory_end(self):
        for limit, expected in ((2, [4, 5]), (20, [4, 5, 6])):
            sessions = Sessions(total=6)
            with patch.object(enamad.requests, "Session", side_effect=sessions):
                pages = list(enamad.scrape_pages(None, 4, limit, bytes.decode, workers=3))
            self.assertEqual([page for page, _ in pages], expected)
            self.assertEqual(sorted(s.pages[0] for s in sessions.items), expected)

    def test_failure_preserves_csv_and_closes_sessions(self):
        for options, message in (({"fail_page": 3}, "bad page 3"),):
            sessions = Sessions(**options)
            with TemporaryDirectory() as directory, \
                 patch.object(enamad.requests, "Session", side_effect=sessions):
                output = Path(directory) / "list.csv"
                output.write_bytes(b"previous")
                with self.assertRaisesRegex(ValueError, message):
                    enamad.export_csv(None, output, 1, None, bytes.decode, workers=2)
                self.assertEqual(output.read_bytes(), b"previous")
                self.assertEqual(set(output.parent.iterdir()),
                                 {output, output.with_name("list.csv.resume.sqlite3")})
            self.assertTrue(all(s.closed for s in sessions.items))
            self.assertLessEqual(sessions.peak, 2)

    def test_count_fluctuation_does_not_abort_or_duplicate_pages(self):
        sessions = Sessions(total=6, drift_page=3)
        with TemporaryDirectory() as directory, \
             patch.object(enamad.requests, "Session", side_effect=sessions):
            output = Path(directory) / "list.csv"
            self.assertEqual(enamad.export_csv(None, output, 1, None, bytes.decode, workers=3), 6)
        requested = [s.pages[0] for s in sessions.items if s.pages]
        self.assertTrue(all(requested.count(p) == 1 for p in range(1, 7)))
        self.assertEqual(len(requested), len(set(requested)))
        self.assertTrue(set(requested) <= set(range(1, 8)))
        self.assertTrue(all(s.closed for s in sessions.items))

    def test_closing_generator_cancels_bounded_pending_work(self):
        sessions = Sessions(total=1000)
        with patch.object(enamad.requests, "Session", side_effect=sessions), \
             closing(enamad.scrape_pages(None, 1, None, bytes.decode, workers=3)) as pages:
            next(pages)
            next(pages)
        self.assertTrue(all(s.closed for s in sessions.items))
        self.assertLessEqual(len(sessions.items), 5)
        self.assertLessEqual(sessions.peak, 3)

    def test_manual_entry_runs_in_calling_thread_with_one_session(self):
        sessions = Sessions(total=3)
        with patch.object(enamad.requests, "Session", side_effect=sessions), \
             patch.object(enamad, "prompt_for_captcha", side_effect=bytes.decode):
            list(enamad.scrape_pages(None, 1, None, enamad.prompt_for_captcha, workers=8))
        self.assertEqual(sessions.peak, 1)
        self.assertTrue(all(s.threads == [get_ident()] and s.closed for s in sessions.items))

    def test_invalid_workers_open_no_sessions(self):
        with patch.object(enamad.requests, "Session") as session:
            with self.assertRaises(ValueError):
                list(enamad.scrape_pages(None, 1, None, bytes.decode, workers=0))
        session.assert_not_called()
