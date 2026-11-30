"""Run the ITO scraper and publish its CSV to the repository's origin."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args], check=True, text=True,
        stdout=subprocess.PIPE,
    ).stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", help="branch to publish to (default: origin's default branch)")
    parser.add_argument("--workers", type=int, default=8,
                        help="Concurrent scraper sessions (default: 8; unused with --publish-only)")
    parser.add_argument("--manual-captcha", action="store_true", help="enter CAPTCHA digits interactively")
    parser.add_argument("--publish-only", action="store_true", help="publish the saved CSV without scraping")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.publish_only and args.manual_captcha:
        parser.error("--publish-only cannot be combined with --manual-captcha")

    scripts = Path(__file__).resolve().parent
    source = scripts.parent
    filename = "ito-websites.csv"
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
                    [sys.executable, str(scripts / "scrape_ito.py"), "--output", str(output), *scraper_options],
                    check=True,
                )
                output.replace(saved_csv)

        print(f"Saved CSV available at {saved_csv}", flush=True)

        fetch_url = git(source, "remote", "get-url", "origin")
        push_url = git(source, "remote", "get-url", "--push", "origin")
        with TemporaryDirectory(prefix="publish-ito-") as directory:
            workspace = Path(directory)
            checkout = workspace / "checkout"
            clone_options = ["--branch", args.branch] if args.branch else []
            git(source, "clone", "--depth", "1", *clone_options, "--", fetch_url, str(checkout))
            branch_ref = git(checkout, "symbolic-ref", "HEAD")

            shutil.copyfile(saved_csv, checkout / filename)
            git(checkout, "add", "--", filename)
            if not git(checkout, "diff", "--cached", "--name-only", "--", filename):
                print(f"{filename} is unchanged on {branch_ref.removeprefix('refs/heads/')}.")
                return

            git(checkout, "commit", "-m", "Update ITO website list", "--", filename)
            git(checkout, "push", "--", push_url, f"HEAD:{branch_ref}")
            print(f"Published {filename} to {branch_ref.removeprefix('refs/heads/')}.")
    except subprocess.CalledProcessError as error:
        parser.exit(1, f"Publishing stopped: {error.cmd[0]} exited with status {error.returncode}.\n")
    except OSError as error:
        parser.exit(1, f"Publishing stopped: {error}\n")


if __name__ == "__main__":
    main()
