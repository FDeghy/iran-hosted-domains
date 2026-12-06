"""Run the ITO scraper and publish its CSV to the repository's origin."""

import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


if __package__:
    from .publish_csv import publish_csv
else:
    from publish_csv import publish_csv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", help="branch to publish to (default: origin's default branch)")
    parser.add_argument("--workers", type=int, default=8,
                        help="Concurrent scraper sessions (default: 8; unused with --publish-only)")
    parser.add_argument("--manual-captcha", action="store_true", help="enter CAPTCHA digits interactively")
    parser.add_argument("--publish-only", action="store_true", help="publish the saved CSV without scraping")
    parser.add_argument("--messengers-only", action="store_true",
                        help="scrape and publish ito-messengers.csv instead of the website list")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.publish_only and args.manual_captcha:
        parser.error("--publish-only cannot be combined with --manual-captcha")

    scripts = Path(__file__).resolve().parent
    source = scripts.parent
    filename = "ito-messengers.csv" if args.messengers_only else "ito-websites.csv"
    scraper = "scrape_ito_messengers.py" if args.messengers_only else "scrape_ito.py"
    commit_message = "Update ITO messenger list" if args.messengers_only else "Update ITO website list"
    saved_csv = source / "output" / filename

    try:
        if args.publish_only:
            if not saved_csv.is_file():
                parser.error(f"No saved CSV found at {saved_csv}")
        else:
            # Use the same filesystem so replacing the previous export is atomic.
            saved_csv.parent.mkdir(exist_ok=True)
            with TemporaryDirectory(prefix="ito-export-", dir=saved_csv.parent) as directory:
                output = Path(directory) / filename
                scraper_options = ["--workers", str(args.workers)]
                if args.manual_captcha:
                    scraper_options.append("--manual-captcha")
                subprocess.run(
                    [sys.executable, str(scripts / scraper), "--output", str(output), *scraper_options],
                    check=True,
                )
                if args.messengers_only:
                    output.with_suffix(".queries.json").replace(saved_csv.with_suffix(".queries.json"))
                output.replace(saved_csv)

        print(f"Saved CSV available at {saved_csv}", flush=True)

        publish_csv(source, saved_csv, args.branch, commit_message)
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Publishing stopped: {error.cmd[0]} exited with status {error.returncode}.\n")
    except OSError as error:
        parser.exit(1, f"Publishing stopped: {error}\n")


if __name__ == "__main__":
    main()
