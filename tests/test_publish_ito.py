import subprocess
import io
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import publish_csv, publish_ito


class PublisherTests(unittest.TestCase):
    def test_messengers_only_selects_scraper_saved_files_and_publication(self):
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            saved_csv = repo / 'output' / 'ito-messengers.csv'
            website_csv = repo / 'output' / 'ito-websites.csv'
            website_csv.parent.mkdir()
            website_csv.write_bytes(b'website export')

            def scrape(command, *, check):
                self.assertEqual(Path(command[1]).name, 'scrape_ito_messengers.py')
                self.assertEqual(command[command.index('--workers') + 1], '3')
                self.assertIn('--manual-captcha', command)
                output = Path(command[command.index('--output') + 1])
                self.assertEqual(output.name, 'ito-messengers.csv')
                output.write_bytes(b'messenger export')
                output.with_suffix('.queries.json').write_text('{"complete": true}', encoding='utf-8')

            with (
                patch.object(publish_ito, '__file__', str(repo / 'scripts' / 'publish_ito.py')),
                patch.object(publish_ito, 'publish_csv') as publish,
                patch.object(publish_ito.subprocess, 'run', side_effect=scrape) as run,
                patch.object(sys, 'argv', ['publish_ito.py', '--messengers-only',
                                         '--workers', '3', '--manual-captcha']),
            ):
                publish_ito.main()
                self.assertEqual(saved_csv.read_bytes(), b'messenger export')
                self.assertTrue(saved_csv.with_suffix('.queries.json').is_file())
                self.assertEqual(website_csv.read_bytes(), b'website export')
                publish.assert_called_once_with(repo, saved_csv, None, 'Update ITO messenger list')
                publish.reset_mock()
                sys.argv = ['publish_ito.py', '--messengers-only', '--publish-only', '--branch', 'main']
                publish_ito.main()
                run.assert_called_once()
                publish.assert_called_once_with(repo, saved_csv, 'main', 'Update ITO messenger list')

    def test_completed_csv_survives_failed_push_and_can_be_retried(self):
        csv = "WebsiteURL,IP\nhttps://example.ir,192.0.2.1\n"
        with TemporaryDirectory() as directory:
            repo = Path(directory)
            saved_csv = repo / "output" / "ito-websites.csv"
            pushed_files = []

            def scrape(command, *, check):
                self.assertEqual(command[command.index("--workers") + 1], "8")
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
                patch.object(publish_csv, "git", side_effect=git),
                patch.object(publish_ito.subprocess, "run", side_effect=scrape) as run,
                patch.object(sys, "argv", ["publish_ito.py", "--branch", "main", "--workers", "8"]),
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
                patch.object(publish_csv, "git") as git,
                patch.object(publish_ito.subprocess, "run", side_effect=fail_scrape),
                patch.object(sys, "argv", ["publish_ito.py"]),
            ):
                with self.assertRaises(SystemExit):
                    publish_ito.main()

            git.assert_not_called()
            self.assertEqual(saved_csv.read_bytes(), b"previous export")

    def test_worker_count_and_manual_flag_are_forwarded_to_scraper(self):
        cases = [([], "8", False), (["--workers", "3"], "3", False),
                 (["--workers", "8", "--manual-captcha"], "8", True)]
        for options, workers, manual in cases:
            with self.subTest(options=options), TemporaryDirectory() as directory:
                with (
                    patch.object(publish_ito, "__file__", str(Path(directory) / "scripts" / "publish_ito.py")),
                    patch.object(publish_csv, "git") as git,
                    patch.object(publish_ito.subprocess, "run",
                                 side_effect=subprocess.CalledProcessError(1, ["scraper"])) as run,
                    patch.object(sys, "argv", ["publish_ito.py", *options]),
                    redirect_stderr(io.StringIO()),
                ):
                    with self.assertRaises(SystemExit) as failure:
                        publish_ito.main()
                self.assertEqual(failure.exception.code, 1)
                command = run.call_args.args[0]
                self.assertEqual(command[command.index("--workers") + 1], workers)
                self.assertEqual("--manual-captcha" in command, manual)
                git.assert_not_called()

    def test_invalid_worker_count_stops_before_scraping_or_git(self):
        for workers in ("0", "-1", "bad"):
            with (
                self.subTest(workers=workers),
                patch.object(sys, "argv", ["publish_ito.py", "--workers", workers]),
                patch.object(publish_ito.subprocess, "run") as run,
                patch.object(publish_csv, "git") as git,
                redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as failure:
                    publish_ito.main()
                self.assertEqual(failure.exception.code, 2)
                run.assert_not_called()
                git.assert_not_called()
