import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import publish_ito


class PublisherTests(unittest.TestCase):
    def test_completed_csv_survives_failed_push_and_can_be_retried(self):
        csv = "WebsiteURL,IP\nhttps://example.ir,192.0.2.1\n"
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            saved_csv = repo / "output" / "ito-websites.csv"
            pushed_files = []

            def scrape(command, *, check):
                Path(command[command.index("--output") + 1]).write_text(csv, encoding="utf-8")

            def git(checkout, command, *args):
                self.assertEqual(saved_csv.read_text(encoding="utf-8"), csv)
                if command == "remote":
                    return "origin-url"
                if command == "clone":
                    Path(args[-1]).mkdir()
                if command == "symbolic-ref":
                    return "refs/heads/main"
                if command == "diff":
                    return "ito-websites.csv"
                if command == "push":
                    pushed_files.append((checkout / "ito-websites.csv").read_text(encoding="utf-8"))
                    if len(pushed_files) == 1:
                        raise subprocess.CalledProcessError(1, ["git", "push"])

            with (
                patch.object(publish_ito, "__file__", str(repo / "scripts" / "publish_ito.py")),
                patch.object(publish_ito, "git", side_effect=git),
                patch.object(publish_ito.subprocess, "run", side_effect=scrape) as run,
                patch.object(sys, "argv", ["publish_ito.py", "--branch", "main"]),
            ):
                with self.assertRaises(SystemExit) as failure:
                    publish_ito.main()
                self.assertEqual(failure.exception.code, 1)
                self.assertEqual(saved_csv.read_text(encoding="utf-8"), csv)

                sys.argv.append("--publish-only")
                publish_ito.main()

            run.assert_called_once()
            self.assertEqual(pushed_files, [csv, csv])

    def test_failed_scrape_keeps_the_previous_csv(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            saved_csv = repo / "output" / "ito-websites.csv"
            saved_csv.parent.mkdir()
            saved_csv.write_bytes(b"previous export")

            def fail_scrape(command, *, check):
                Path(command[command.index("--output") + 1]).write_bytes(b"partial export")
                raise subprocess.CalledProcessError(1, command)

            with (
                patch.object(publish_ito, "__file__", str(repo / "scripts" / "publish_ito.py")),
                patch.object(publish_ito, "git") as git,
                patch.object(publish_ito.subprocess, "run", side_effect=fail_scrape),
                patch.object(sys, "argv", ["publish_ito.py"]),
            ):
                with self.assertRaises(SystemExit):
                    publish_ito.main()

            git.assert_not_called()
            self.assertEqual(saved_csv.read_bytes(), b"previous export")
