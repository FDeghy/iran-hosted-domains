import json
from threading import Event
import unittest
from unittest.mock import Mock, patch

import requests

from test_scrape_enamad import enamad


def reply(status, body, headers=None):
    response = requests.Response()
    response.status_code = status
    response.url = "https://www.enamad.ir/getDomainList"
    response.headers.update(headers or {"Content-Type": "text/html"})
    response._content = body
    response._content_consumed = True
    return response


class RetryTests(unittest.TestCase):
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
