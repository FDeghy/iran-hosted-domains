from concurrent.futures import CancelledError
from contextlib import redirect_stderr
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, get_ident
import unittest
from unittest.mock import Mock, patch

from scripts import scrape_ito as ito


class SessionFactory:
    def __init__(self, total=95, concurrent=False, fail_page=None):
        self.total = total
        self.fail_page = fail_page
        self.barrier = Barrier(8, timeout=5) if concurrent else None
        self.last_finished = Event()
        self.lock = Lock()
        self.sessions = []
        self.active = self.peak = 0
        self.completed = []

    def __call__(self):
        factory = self

        class Session:
            def __init__(self):
                with factory.lock:
                    self.number = len(factory.sessions) + 1
                    factory.sessions.append(self)
                self.closed = False
                self.pages = []
                self.threads = []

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
                if url == ito.SEARCH_URL:
                    html = (f'<form action="/search"><input id="searchBox">'
                            f'<input name="__RequestVerificationToken" value="token-{self.number}">'
                            f'<img id="imgcpatcha" src="/captcha-{self.number}"></form>')
                    return Mock(status_code=200, url=url, content=html.encode())
                return Mock(status_code=200, content=f'{self.number:05d}'.encode())

            def post(self, url, *, data, **kwargs):
                # A cookie/token or temporary-image mix-up between pages is
                # detected here, rather than hidden by a shared mock session.
                assert data['__RequestVerificationToken'] == f'token-{self.number}'
                assert data['CaptchaCode'] == f'{self.number:05d}'
                assert data['WebsiteURL'] == 'http'
                assert data['IPSubnet'] == ''
                page = data['Page']
                self.pages.append(page)
                self.threads.append(get_ident())
                if factory.barrier is not None and 2 <= page <= 9:
                    factory.barrier.wait()
                    if page == 9:
                        factory.last_finished.set()
                    elif page == 2:
                        assert factory.last_finished.wait(5)
                if page == factory.fail_page:
                    raise ValueError(f'bad page {page}')
                count = min(data['PageSize'], factory.total - (page - 1) * data['PageSize'])
                rows = []
                for index in range(count):
                    row = dict.fromkeys(ito.FIELDS, '')
                    row['WebsiteURL'] = f'page-{page}-row-{index}'
                    rows.append(row)
                with factory.lock:
                    factory.completed.append(page)
                response = Mock(status_code=200)
                response.json.return_value = {'Data': {'Result': rows, 'TotalCount': factory.total}}
                return response

        return Session()


class ConcurrencyTests(unittest.TestCase):
    def run_pages(self, factory, *, manual=False):
        paths = set()

        def read(path, manual=False):
            paths.add(path.name)
            return path.read_text()

        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            with patch.object(ito.requests, 'Session', side_effect=factory):
                with patch.object(ito, 'read_captcha', side_effect=read):
                    rows = list(ito.scrape_pages('http', '', Path(directory), page_size=10,
                                                 workers=8, manual_captcha=manual))
        return rows, paths

    def test_eight_independent_sessions_preserve_page_order_and_close(self):
        factory = SessionFactory(concurrent=True)
        rows, paths = self.run_pages(factory)
        self.assertEqual(factory.peak, 8)
        self.assertEqual(len(factory.sessions), 10)
        self.assertTrue(all(session.closed for session in factory.sessions))
        self.assertTrue(all(len(session.pages) == 1 for session in factory.sessions))
        self.assertEqual(len(paths), 10)
        self.assertLess(factory.completed.index(9), factory.completed.index(2))
        self.assertEqual([row['WebsiteURL'] for row in rows],
                         [f'page-{page}-row-{index}' for page in range(1, 11)
                          for index in range(5 if page == 10 else 10)])

    def test_worker_failure_keeps_contiguous_rows_and_closes_sessions(self):
        factory = SessionFactory(total=40, fail_page=3)
        rows = []
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            with patch.object(ito.requests, 'Session', side_effect=factory):
                with patch.object(ito, 'read_captcha', side_effect=lambda path, manual=False: path.read_text()):
                    with self.assertRaisesRegex(ValueError, 'bad page 3'):
                        for row in ito.scrape_pages('http', '', Path(directory), page_size=10, workers=2):
                            rows.append(row)
        self.assertEqual(len(rows), 20)
        self.assertTrue(all(session.closed for session in factory.sessions))
        self.assertLessEqual(factory.peak, 2)

    def test_manual_entry_is_sequential_in_the_calling_thread(self):
        factory = SessionFactory(total=21)
        rows, _ = self.run_pages(factory, manual=True)
        self.assertEqual(len(rows), 21)
        self.assertEqual(factory.peak, 1)
        self.assertTrue(all(session.threads == [get_ident()] for session in factory.sessions))
        self.assertTrue(all(session.closed for session in factory.sessions))

    def test_closing_generator_cancels_bounded_pending_work(self):
        factory = SessionFactory(total=1000)
        with TemporaryDirectory() as directory, redirect_stderr(io.StringIO()):
            with patch.object(ito.requests, 'Session', side_effect=factory):
                with patch.object(ito, 'read_captcha', side_effect=lambda path, manual=False: path.read_text()):
                    pages = ito.scrape_pages('http', '', Path(directory), page_size=10, workers=3)
                    for _ in range(11):
                        next(pages)
                    pages.close()
        self.assertTrue(all(session.closed for session in factory.sessions))
        self.assertLessEqual(factory.peak, 3)
        self.assertLessEqual(len(factory.sessions), 5)

    def test_cancellation_interrupts_rate_limit_backoff(self):
        cancelled = Event()
        limited = Mock(status_code=429, headers={'Retry-After': '90'})

        def request(*args, **kwargs):
            cancelled.set()
            return limited

        with patch.object(ito, 'sleep', side_effect=AssertionError('Uninterruptible backoff')):
            with redirect_stderr(io.StringIO()), self.assertRaises(CancelledError):
                ito.request_with_rate_limit(request, 'https://example.test', stop_event=cancelled)
        limited.close.assert_called_once()

    def test_invalid_worker_count_does_not_open_sessions(self):
        with patch.object(ito.requests, 'Session') as session:
            with self.assertRaises(ValueError):
                list(ito.scrape_pages('http', '', Path('.'), workers=0))
        session.assert_not_called()


if __name__ == '__main__':
    unittest.main()
