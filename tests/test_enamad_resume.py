import csv
from contextlib import closing
import sqlite3
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from test_scrape_enamad import enamad, script


def page(number, total=4):
    return {"page": total, "applicantDomainsList": [
        {"domain_address": f"page-{number}.ir", "persian_name": "فروشگاه"},
    ]}


def read_domains(output):
    with output.open(encoding="utf-8-sig", newline="") as file:
        return [row["domain_address"] for row in csv.DictReader(file)]


class ResumeTests(unittest.TestCase):
    def interrupt(self, output, *, max_pages=None):
        def fetch(session, number, solve, **kwargs):
            if number == 3:
                raise ValueError("bad page 3")
            return page(number)

        with patch.object(enamad, "fetch_page", side_effect=fetch), \
             self.assertRaisesRegex(ValueError, "bad page 3"):
            enamad.export_csv(Mock(), output, 1, max_pages, Mock())

    def test_resume_only_fetches_missing_pages_and_preserves_previous_csv(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            output.write_bytes(b"previous")
            self.interrupt(output)
            self.assertEqual(output.read_bytes(), b"previous")
            requested = []

            def fetch(session, number, solve, **kwargs):
                requested.append(number)
                return page(number)

            with patch.object(enamad, "fetch_page", side_effect=fetch):
                self.assertEqual(enamad.export_csv(Mock(), output, 1, None, Mock()), 4)
            self.assertEqual(requested, [3, 4])
            self.assertEqual(read_domains(output), [f"page-{p}.ir" for p in range(1, 5)])

    def test_hard_process_exit_keeps_committed_pages(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            code = '''
import importlib.util, os, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("enamad", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
def fetch(session, number, solve, **kwargs):
    if number == 3: os._exit(23)
    return {"page": 4, "applicantDomainsList": [{"domain_address": f"page-{number}.ir"}]}
m.fetch_page = fetch
m.export_csv(object(), Path(sys.argv[2]), 1, None, lambda image: "ABCDE")
'''
            result = subprocess.run([sys.executable, "-c", code, str(script), str(output)],
                                    capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 23, result.stderr.decode(errors="replace"))
            with patch.object(enamad, "fetch_page", side_effect=lambda s, n, c, **kw: page(n)) as fetch:
                enamad.export_csv(Mock(), output, 1, None, Mock())
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [3, 4])
            self.assertEqual(len(read_domains(output)), 4)

    def test_complete_checkpoint_retries_finalization_without_network(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            with patch.object(enamad, "fetch_page", side_effect=lambda s, n, c, **kw: page(n)), \
                 patch.object(Path, "replace", side_effect=OSError("destination busy")), \
                 self.assertRaisesRegex(OSError, "destination busy"):
                enamad.export_csv(Mock(), output, 1, None, Mock())
            with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected refetch")):
                self.assertEqual(enamad.export_csv(Mock(), output, 1, None, Mock()), 4)

    def test_incompatible_range_requires_explicit_restart(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            self.interrupt(output)
            with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected refetch")), \
                 self.assertRaisesRegex(ValueError, "checkpoint.*--restart"):
                enamad.export_csv(Mock(), output, 1, 2, Mock())
            with patch.object(enamad, "fetch_page", side_effect=lambda s, n, c, **kw: page(n)) as fetch:
                enamad.export_csv(Mock(), output, 1, 2, Mock(), restart=True)
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [1, 2])
            self.assertEqual(read_domains(output), ["page-1.ir", "page-2.ir"])

    def test_resume_follows_new_page_count_without_losing_saved_pages(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            self.interrupt(output)
            with patch.object(enamad, "fetch_page", side_effect=lambda s, n, c, **kw: page(n, 5)) as fetch:
                enamad.export_csv(Mock(), output, 1, None, Mock())
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [3, 4, 5])
            self.assertEqual(read_domains(output), [f"page-{p}.ir" for p in range(1, 6)])

    def test_page_count_change_remains_resumable_after_another_failure(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            self.interrupt(output)

            def fetch(session, number, solve, **kwargs):
                if number == 4:
                    raise ValueError("bad page 4")
                return page(number, total=5)

            with patch.object(enamad, "fetch_page", side_effect=fetch), \
                 self.assertRaisesRegex(ValueError, "bad page 4"):
                enamad.export_csv(Mock(), output, 1, None, Mock())
            with patch.object(enamad, "fetch_page", side_effect=lambda s, n, c, **kw: page(n, 5)) as fetch:
                enamad.export_csv(Mock(), output, 1, None, Mock())
            self.assertEqual([c.args[1] for c in fetch.call_args_list], [4, 5])
            self.assertEqual(len(read_domains(output)), 5)

    def test_shrink_below_saved_prefix_keeps_saved_rows_and_can_finalize_again(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            self.interrupt(output)
            end = {"page": 1, "applicantDomainsList": []}
            with patch.object(enamad, "fetch_page", return_value=end), \
                 patch.object(Path, "replace", side_effect=OSError("destination busy")), \
                 self.assertRaisesRegex(OSError, "destination busy"):
                enamad.export_csv(Mock(), output, 1, None, Mock())
            with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected refetch")):
                enamad.export_csv(Mock(), output, 1, None, Mock())
            self.assertEqual(read_domains(output), ["page-1.ir", "page-2.ir"])

    def test_completed_export_starts_a_fresh_scrape_next_time(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            with patch.object(enamad, "fetch_page", return_value=page(1)) as fetch:
                enamad.export_csv(Mock(), output, 1, 1, Mock())
                enamad.export_csv(Mock(), output, 1, 1, Mock())
            self.assertEqual(fetch.call_count, 2)

    def test_second_export_cannot_modify_a_locked_checkpoint(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            self.interrupt(output)
            checkpoint = output.with_name("list.csv.resume.sqlite3")
            with closing(sqlite3.connect(checkpoint)) as database:
                database.execute("BEGIN EXCLUSIVE")
                with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected request")), \
                     self.assertRaisesRegex(ValueError, "checkpoint.*in use"):
                    enamad.export_csv(Mock(), output, 1, None, Mock())

    def test_corrupt_checkpoint_does_not_overwrite_final_csv(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "list.csv"
            output.write_bytes(b"previous")
            output.with_name("list.csv.resume.sqlite3").write_bytes(b"not a database")
            with patch.object(enamad, "fetch_page", side_effect=AssertionError("Unexpected request")), \
                 self.assertRaisesRegex(ValueError, "checkpoint"):
                enamad.export_csv(Mock(), output, 1, None, Mock())
            self.assertEqual(output.read_bytes(), b"previous")
