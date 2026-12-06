import json
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import MagicMock, Mock, patch

import requests

from test_scrape_enamad import enamad
from test_enamad_resume import read_domains


def reply(status, body, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = "https://www.enamad.ir/getDomainList"
    response.headers.update(headers or {"Content-Type": "text/html"})
    response._content = body
    response._content_consumed = True
    return response


class RetryTests(unittest.TestCase):
    def test_bad_page_count_is_retried_on_the_same_page(self):
        invalid_values = (None, 0, -1, "", "bad", True, 3.5)
        for value in invalid_values:
            bad = {"page": value, "applicantDomainsList": []}
            good = {"page": 4000, "applicantDomainsList": [{"domain_address": "example.ir"}]}
            with self.subTest(value=value), \
                 patch.object(enamad.requests, "Session", side_effect=[MagicMock(), MagicMock()]), \
                 patch.object(enamad, "fetch_page", side_effect=[bad, good]) as fetch, \
                 patch.object(enamad, "retry_wait") as wait:
                result = list(enamad.scrape_pages(None, 1723, 1, Mock()))
            self.assertEqual([p for p, _ in result], [1723])
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [1723, 1723])
            self.assertIsNot(fetch.call_args_list[0].args[0], fetch.call_args_list[1].args[0])
            self.assertEqual(wait.call_args.args[1], 2)

    def test_invalid_metadata_restarts_rpc_flow_with_a_fresh_token(self):
        with patch.object(enamad.requests, "Session") as factory, \
             patch.object(enamad, "retry_wait"):
            first, second = Mock(), Mock()
            factory.return_value.__enter__.side_effect = [first, second]
            for session, token, count in ((first, "old", None), (second, "fresh", 4000)):
                session.get.return_value = reply(200, b"directory")
                session.post.side_effect = [
                    reply(200, json.dumps({"cptToken": token}).encode()),
                    reply(200, json.dumps({"result": 1, "page": count,
                        "applicantDomainsList": [{"domain_address": "example.ir"}]}).encode()),
                ]
            self.assertEqual(len(list(enamad.scrape_pages(None, 1723, 1, Mock()))), 1)
        self.assertTrue(second.post.call_args_list[0].args[0].endswith("refreshCapt"))
        self.assertEqual(second.post.call_args.kwargs["data"]["token"], "fresh")

    def test_invalid_metadata_never_advances_checkpoint_or_overwrites_csv(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            output.write_bytes(b"previous")
            invalid = {"page": 0, "applicantDomainsList": []}

            def failing_page(session, number, solve, **kwargs):
                return invalid if number == 1723 else {
                    "page": 4000, "applicantDomainsList": [{"domain_address": f"page-{number}.ir"}]}

            with patch.object(enamad, "fetch_page", side_effect=failing_page) as fetch, \
                 patch.object(enamad, "retry_wait"), \
                 self.assertRaisesRegex(ValueError, "page 1723.*4 attempts.*page=0"):
                enamad.export_csv(Mock(), output, 1721, 3, Mock())
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [1721, 1722, 1723, 1723, 1723, 1723])
            self.assertEqual(output.read_bytes(), b"previous")
            with closing(sqlite3.connect(output.with_name("list.csv.resume.sqlite3"))) as db:
                self.assertEqual(db.execute("SELECT page FROM pages ORDER BY page").fetchall(),
                                 [(1721,), (1722,)])
            good = {"page": 4000, "applicantDomainsList": [{"domain_address": "example.ir"}]}
            with patch.object(enamad, "fetch_page", return_value=good) as fetch:
                enamad.export_csv(Mock(), output, 1721, 3, Mock())
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(fetch.call_args.args[1], 1723)
            self.assertEqual(read_domains(output), ["page-1721.ir", "page-1722.ir", "example.ir"])

    def test_malformed_challenge_and_json_shape_use_the_same_page_retry(self):
        invalid_flows = ([[]], [{"cptToken": None}],
                         [{"cptToken": "old"}, {"result": -100}, {"cptToken": "other"}],
                         [{"cptToken": "old"}, {"result": -100},
                          {"cptToken": "other", "captha": "!bad!"}])
        for flow in invalid_flows:
            with self.subTest(flow=flow), patch.object(enamad.requests, "Session") as factory, \
                 patch.object(enamad, "retry_wait"):
                first, second = Mock(), Mock()
                factory.return_value.__enter__.side_effect = [first, second]
                for session in (first, second):
                    session.get.return_value = reply(200, b"directory")
                first.post.side_effect = [reply(200, json.dumps(p).encode()) for p in flow]
                second.post.side_effect = [reply(200, b'{"cptToken":"fresh"}'),
                    reply(200, json.dumps({"result": 1, "page": 4000,
                        "applicantDomainsList": [{"domain_address": "example.ir"}]}).encode())]
                solve = Mock()
                self.assertEqual(len(list(enamad.scrape_pages(None, 1723, 1, solve))), 1)
                self.assertEqual(factory.call_count, 2)
                solve.assert_not_called()

    def test_invalid_count_diagnostic_includes_value_and_type(self):
        with self.assertRaisesRegex(ValueError, "page 1723.*page=None.*NoneType"):
            enamad.validate_page({"page": None, "applicantDomainsList": []}, 1723)

    def test_malformed_listing_response_retries_without_accepting_bad_rows(self):
        invalid = ({"applicantDomainsList": []},
                   {"page": 4000, "applicantDomainsList": []},
                   {"page": 4000, "applicantDomainsList": None},
                   {"page": 4000, "applicantDomainsList": [{}]},
                   {"page": 4000, "applicantDomainsList": [{"domain_address": ""}]})
        good = {"page": 4000, "applicantDomainsList": [{"domain_address": "example.ir"}]}
        for bad in invalid:
            with self.subTest(payload=bad), patch.object(enamad.requests, "Session"), \
                 patch.object(enamad, "fetch_page", side_effect=[bad, good]), \
                 patch.object(enamad, "retry_wait"):
                self.assertEqual(list(enamad.scrape_pages(None, 1723, 1, Mock()))[0][1], good)

    def test_local_solver_error_does_not_retry_as_server_metadata(self):
        with patch.object(enamad.requests, "Session") as factory, \
             patch.object(enamad, "fetch_page", side_effect=ValueError("OCR dependency missing")), \
             self.assertRaisesRegex(ValueError, "OCR dependency missing"):
            list(enamad.scrape_pages(None, 1723, 1, Mock()))
        self.assertEqual(factory.call_count, 1)

    def test_non_json_error_identifies_endpoint_and_http_status(self):
        session = Mock()
        session.post.return_value = reply(200, b"<html>temporary error</html>")
        with self.assertRaisesRegex(requests.RequestException, "getDomainList.*HTTP 200.*non-JSON"):
            enamad.post_json(session, "getDomainList")

    def test_temporary_page_failure_reopens_session_and_retries_with_backoff(self):
        for error in (requests.Timeout("read timed out"),
                      requests.HTTPError(response=reply(500, b"server error")),
                      requests.HTTPError(response=reply(429, b"limited", {"Retry-After": "7"}))):
            with self.subTest(error=type(error).__name__), \
                 patch.object(enamad.requests, "Session") as factory, \
                 patch.object(enamad, "fetch_page", side_effect=[error, {
                     "page": 4000, "applicantDomainsList": [{"domain_address": "example.ir"}],
                 }]) as fetch, patch.object(enamad, "retry_wait", create=True) as wait:
                pages = list(enamad.scrape_pages(None, 3156, 1, Mock(), workers=1))
                self.assertEqual([p for p, _ in pages], [3156])
                self.assertEqual(factory.call_count, 2)
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual(wait.call_args.args[1], 7 if error.response is not None
                                 and error.response.status_code == 429 else 2)

    def test_html_or_empty_response_retries_entire_challenge_not_stale_post(self):
        for body in (b"", b"<html>busy</html>"):
            with self.subTest(body=body), patch.object(enamad.requests, "Session") as factory, \
                 patch.object(enamad, "retry_wait", create=True):
                first, second = Mock(), Mock()
                factory.return_value.__enter__.side_effect = [first, second]
                for session in (first, second):
                    session.get.return_value = reply(200, b"directory")
                first.post.return_value = reply(200, body)
                second.post.side_effect = [
                    reply(200, json.dumps({"cptToken": "fresh"}).encode()),
                    reply(200, json.dumps({"result": 1, "page": 4000,
                        "applicantDomainsList": [{"domain_address": "example.ir"}]}).encode()),
                ]
                pages = list(enamad.scrape_pages(None, 3156, 1, Mock()))
                self.assertEqual(len(pages), 1)
                self.assertTrue(second.post.call_args_list[0].args[0].endswith("refreshCapt"))
                self.assertEqual(second.post.call_args.kwargs["data"]["token"], "fresh")

    def test_retry_exhaustion_names_page_and_stops_after_four_attempts(self):
        error = requests.HTTPError("HTTP 503", response=reply(503, b"busy"))
        with patch.object(enamad.requests, "Session") as factory, \
             patch.object(enamad, "fetch_page", side_effect=error), \
             patch.object(enamad, "retry_wait", create=True) as wait, \
             self.assertRaisesRegex(ValueError, "page 3156.*4 attempts.*HTTP 503"):
            list(enamad.scrape_pages(None, 3156, 1, Mock()))
        self.assertEqual(factory.call_count, 4)
        self.assertEqual([c.args[1] for c in wait.call_args_list], [2, 4, 8])

    def test_http_403_does_not_retry(self):
        error = requests.HTTPError("HTTP 403", response=reply(403, b"denied"))
        with patch.object(enamad.requests, "Session") as factory, \
             patch.object(enamad, "fetch_page", side_effect=error), \
             self.assertRaisesRegex(ValueError, "page 3156.*HTTP 403"):
            list(enamad.scrape_pages(None, 3156, 1, Mock()))
        self.assertEqual(factory.call_count, 1)

    def test_cancellation_interrupts_backoff(self):
        stopped = Event()
        stopped.set()
        with self.assertRaises(enamad.CancelledError):
            enamad.retry_wait(stopped, 60)
