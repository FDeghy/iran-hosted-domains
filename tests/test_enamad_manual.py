import csv
import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, call, patch


script = Path(__file__).resolve().parents[1] / "scripts/enamad-scraper/scrape_enamad.py"
spec = importlib.util.spec_from_file_location("scrape_enamad", script)
enamad = importlib.util.module_from_spec(spec)
spec.loader.exec_module(enamad)


def response(payload):
    reply = MagicMock()
    reply.__enter__.return_value.json.return_value = payload
    return reply


class EnamadTests(unittest.TestCase):
    def test_follow_up_page_uses_manual_answer_with_fresh_token(self):
        challenge = {"cptToken": "first", "captha": "aW1hZ2U="}
        fresh = {"cptToken": "second", "captha": "bmV3LWltYWdl"}
        listing = {"result": 1, "page": 2, "applicantDomainsList": [
            {"domain_address": "example.ir"},
        ]}
        session = Mock()
        session.post.side_effect = [
            response(challenge), response({"result": -100}),
            response(fresh), response(listing),
        ]
        solve = Mock(return_value="ABCDE")

        self.assertEqual(enamad.fetch_page(session, 2, solve), listing)
        solve.assert_called_once_with(b"new-image")
        first = session.post.call_args_list[1].kwargs["data"]
        second = session.post.call_args_list[3].kwargs["data"]
        self.assertEqual((first["page"], first["checkcapga"], first["Capt"]), (2, 0, ""))
        self.assertEqual((second["Capt"], second["token"], second["cptToken"]),
                         ("ABCDE", "second", "second"))

    def test_rejected_answer_retries_with_a_fresh_challenge(self):
        listing = {"result": 1}
        session = Mock()
        session.post.side_effect = [
            response({"cptToken": "initial"}),
            response({"result": -100}),
            response({"cptToken": "rejected-token", "captha": "aW1hZ2U="}),
            response({"result": -1, "result_msg": "کد امنیتی اشتباه است"}),
            response({"cptToken": "accepted-token", "captha": "bmV3LWltYWdl"}),
            response(listing),
        ]
        solve = Mock(side_effect=["ABCDE", "FGHIJ"])

        self.assertEqual(enamad.fetch_page(session, 2, solve), listing)
        self.assertEqual(solve.call_args_list, [call(b"image"), call(b"new-image")])
        submissions = [item.kwargs["data"] for item in session.post.call_args_list[1::2]]
        self.assertEqual(
            [(data["Capt"], data["token"], data["cptToken"]) for data in submissions],
            [("", "initial", "initial"), ("ABCDE", "rejected-token", "rejected-token"),
             ("FGHIJ", "accepted-token", "accepted-token")],
        )

    def test_retries_stop_at_the_captcha_limit(self):
        session = Mock()
        session.post.side_effect = [
            response({"cptToken": "initial"}), response({"result": -100}),
            *[reply for index in range(5) for reply in (
                response({"cptToken": str(index), "captha": "aW1hZ2U="}),
                response({"result": -100}),
            )],
        ]
        solve = Mock(return_value="ABCDE")

        with self.assertRaisesRegex(ValueError, "page 2 after 5 attempts"):
            enamad.fetch_page(session, 2, solve)
        self.assertEqual(solve.call_count, 5)
        self.assertEqual(session.post.call_count, 12)

    def test_unrelated_server_error_stops_instead_of_prompting_again(self):
        session = Mock()
        session.post.side_effect = [
            response({"cptToken": "initial"}), response({"result": -100}),
            response({"cptToken": "manual", "captha": "aW1hZ2U="}),
            response({"result": -1, "result_msg": "Directory unavailable"}),
        ]
        solve = Mock(return_value="ABCDE")

        with self.assertRaisesRegex(ValueError, "Directory unavailable"):
            enamad.fetch_page(session, 2, solve)
        solve.assert_called_once_with(b"image")

    def test_csv_exports_requested_pages_with_public_fields(self):
        page = {"result": 1, "page": 7, "applicantDomainsList": [
            {"domain_address": "example.ir", "persian_name": "فروشگاه", "tax_code": "private"},
        ]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "list.csv"
            with patch.object(enamad, "fetch_page", return_value=page) as fetch:
                count = enamad.export_csv(Mock(), path, 1, 2, Mock())
            self.assertEqual([call.args[1] for call in fetch.call_args_list], [1, 2])
            with path.open(encoding="utf-8-sig", newline="") as file:
                rows = list(csv.DictReader(file))
            self.assertEqual(count, 2)
            self.assertEqual(rows[0]["persian_name"], "فروشگاه")
            self.assertNotIn("tax_code", rows[0])

    def test_failed_page_preserves_existing_csv(self):
        page = {"page": 2, "applicantDomainsList": [{"domain_address": "example.ir"}]}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "list.csv"
            path.write_bytes(b"previous")
            with patch.object(enamad, "fetch_page", side_effect=[page, ValueError("failed")]):
                with self.assertRaisesRegex(ValueError, "failed"):
                    enamad.export_csv(Mock(), path, 1, 2, Mock())
            self.assertEqual(path.read_bytes(), b"previous")
            self.assertEqual(list(path.parent.iterdir()), [path])
