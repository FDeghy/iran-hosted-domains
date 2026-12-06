"""Export Enamad listings and publish the root CSV to origin."""

import argparse
import csv
import subprocess
import sys
from pathlib import Path

from scrape_enamad import FIELDS, ROOT_CSV

sys.path.insert(0, str(ROOT_CSV.parent))
from scripts.publish_csv import publish_csv


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", help="branch to publish to (default: origin's default branch)")
    parser.add_argument("--workers", type=int, default=8,
                        help="concurrent scraper page sessions (default: 8)")
    parser.add_argument("--restart", action="store_true", help="discard scraper progress and start fresh")
    parser.add_argument("--allow-empty-pages", action="store_true",
                        help="allow publishing with pages confirmed empty after four attempts")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--max-pages", type=int, help="publish only the first N pages")
    mode.add_argument("--publish-only", action="store_true", help="publish the existing root CSV")
    args = parser.parse_args()
    if args.max_pages is not None and args.max_pages < 1:
        parser.error("--max-pages must be positive")
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.publish_only and args.restart:
        parser.error("--restart cannot be combined with --publish-only")
    if args.publish_only and args.allow_empty_pages:
        parser.error("--allow-empty-pages cannot be combined with --publish-only")

    try:
        if not args.publish_only:
            scraper = Path(__file__).with_name("scrape_enamad.py")
            options = ["--all-pages"] if args.max_pages is None else ["--max-pages", str(args.max_pages)]
            if args.restart:
                options.append("--restart")
            if args.allow_empty_pages:
                options.append("--allow-empty-pages")
            options.extend(["--workers", str(args.workers)])
            subprocess.run([sys.executable, str(scraper), *options], check=True)
        with ROOT_CSV.open(encoding="utf-8-sig", newline="") as source:
            rows = csv.DictReader(source)
            if rows.fieldnames != list(FIELDS) or not any(
                (row["domain_address"] or "").strip() for row in rows
            ):
                raise ValueError(f"{ROOT_CSV.name} must contain Enamad listings")
        print(f"Saved CSV available at {ROOT_CSV}", flush=True)
        publish_csv(ROOT_CSV.parent, ROOT_CSV, args.branch, "Update Enamad website list")
    except subprocess.CalledProcessError as error:
        program = Path(error.cmd[0]).name
        parser.exit(1, f"Publishing stopped: {program} exited with status {error.returncode}.\n")
    except (OSError, ValueError, csv.Error) as error:
        parser.exit(1, f"Publishing stopped: {error}\n")
    except KeyboardInterrupt:
        parser.exit(130, "Publishing interrupted.\n")


if __name__ == "__main__":
    main()
