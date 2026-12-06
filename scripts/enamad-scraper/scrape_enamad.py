"""Export public listings from the Enamad directory to CSV."""

import argparse
import base64
import csv
import os
import sqlite3
import sys
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Event
from time import time
from urllib.parse import urljoin

import requests


DIRECTORY = "https://www.enamad.ir/DomainListForMIMT"
ROOT_CSV = Path(__file__).resolve().parents[2] / "enamad-websites.csv"
FIELDS = ("domain_address", "persian_name", "province", "city", "rating", "approve_date")
TIMEOUT = 30
MAX_CAPTCHA_ATTEMPTS = 5
MAX_PAGE_RETRIES = 3

if str(ROOT_CSV.parent) not in sys.path:
    sys.path.insert(0, str(ROOT_CSV.parent))
from scripts.enamad_checkpoint import ExportCheckpoint


class NonJsonResponseError(requests.RequestException):
    """The directory returned an empty/error page instead of its JSON API."""


class InvalidPageResponseError(ValueError):
    """JSON was decoded, but the server response cannot be used safely."""


class EmptyPageResponseError(InvalidPageResponseError):
    """A successful response contains an empty list inside the reported range."""


def retry_wait(stopped, delay):
    if stopped.wait(delay):
        raise CancelledError("Enamad export stopped during retry backoff")


def retry_delay(error, attempt):
    delay = 2 ** (attempt + 1)
    response = getattr(error, "response", None)
    header = response.headers.get("Retry-After", "").strip() if response is not None else ""
    try:
        if header.isascii() and header.isdecimal():
            delay = max(delay, int(header))
        elif header:
            deadline = parsedate_to_datetime(header)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            delay = max(delay, deadline.timestamp() - time())
    except (ValueError, OverflowError):
        pass
    return delay


def post_json(session, endpoint, *, stop_event=None, **kwargs):
    if stop_event is not None and stop_event.is_set():
        raise CancelledError("Enamad export stopped")
    with session.post(urljoin(DIRECTORY, endpoint), timeout=TIMEOUT, **kwargs) as reply:
        reply.raise_for_status()
        try:
            payload = reply.json()
        except ValueError as error:
            content_type = reply.headers.get("Content-Type", "unknown")
            raise NonJsonResponseError(
                f"{endpoint}: HTTP {reply.status_code} returned non-JSON "
                f"(Content-Type: {content_type}; {len(reply.content)} bytes)", response=reply
            ) from error
    if not isinstance(payload, dict):
        raise InvalidPageResponseError(
            f"{endpoint} returned {type(payload).__name__}; expected a JSON object")
    return payload


def captcha_requested(payload):
    return str(payload.get("result")) == "-100" or (
        str(payload.get("result")) != "1" and "کد امنیتی" in str(payload.get("result_msg"))
    )


def fetch_page(session, page, solve_captcha, *, stop_event=None):
    headers = {"Content-Type": "application/json; charset=UTF-8"}
    challenge = post_json(session, "refreshCapt", headers=headers, stop_event=stop_event)
    data = {
        "s#ms-domain-address": "",
        "s#ms-persian-name": "",
        "s#ms-product-service-id-enc": "",
        "s#mi-rating": "-1",
        "s#ms-province-id-enc": "",
        "s#ms-city-id-enc": "",
        "Capt": "",
        "Csearch": "",
        # The directory sends zero for its initial page load.
        "page": 0 if page == 1 else page,
        "checkcapga": 1 if page == 1 else 0,
    }

    def submit(token):
        if not isinstance(token, str) or not token:
            raise InvalidPageResponseError(f"Enamad returned no CAPTCHA token for page {page}")
        return post_json(session, "getDomainList", data=dict(data, token=token, cptToken=token),
                         stop_event=stop_event)

    payload = submit(challenge.get("cptToken"))
    if captcha_requested(payload):
        data["checkcapga"] = 0
        for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
            challenge = post_json(session, "refreshCapt", headers=headers, stop_event=stop_event)
            encoded = challenge.get("captha")
            if not isinstance(encoded, str) or not encoded:
                raise InvalidPageResponseError(f"Enamad returned no CAPTCHA image for page {page}")
            print(f"Enamad page {page}: CAPTCHA attempt {attempt}/{MAX_CAPTCHA_ATTEMPTS}",
                  file=sys.stderr)
            try:
                image = base64.b64decode(encoded, validate=True)
            except ValueError as error:
                raise InvalidPageResponseError(
                    f"refreshCapt returned invalid CAPTCHA encoding for page {page}") from error
            data["Capt"] = solve_captcha(image)
            if not data["Capt"]:
                print("No CAPTCHA text recognized. Requesting a fresh image.", file=sys.stderr)
                continue
            payload = submit(challenge.get("cptToken"))
            if not captcha_requested(payload):
                break
            if attempt < MAX_CAPTCHA_ATTEMPTS:
                print("Enamad rejected the CAPTCHA. Requesting a fresh image.", file=sys.stderr)
        else:
            raise ValueError(f"Enamad could not resolve the CAPTCHA on page {page} "
                             f"after {MAX_CAPTCHA_ATTEMPTS} attempts")

    if str(payload.get("result")) != "1":
        message = payload.get("result_msg") or "request rejected"
        raise ValueError(f"Enamad page {page}: {message}")
    return payload


def solve_captcha(image):
    # Keep manual mode usable without the optional OCR dependencies.
    try:
        from scripts.enamad_captcha import solve_captcha as recognize
    except ImportError as error:
        raise ValueError("Install OCR dependencies: python -m pip install "
                         "-r scripts/enamad-scraper/requirements.txt") from error
    return recognize(image)


def prompt_for_captcha(image):
    if not sys.stdin.isatty():
        raise ValueError("Enamad requires a CAPTCHA. Run in an interactive terminal.")
    with TemporaryDirectory(prefix="enamad-") as directory:
        path = Path(directory) / "captcha.jpg"
        path.write_bytes(image)
        print(f"Open this CAPTCHA image: {path}", file=sys.stderr)
        while True:
            answer = input("Enter the CAPTCHA shown in the image: ").strip()
            if answer:
                return answer


def csv_value(value):
    # Keep directory-supplied text inert when opened in a spreadsheet.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def validate_page(payload, page):
    value = payload.get("page", "<missing>")
    try:
        if isinstance(value, bool) or not isinstance(value, (int, str)):
            raise ValueError("Page count must be an integer")
        total_pages = int(value)
        if total_pages < 1:
            raise ValueError("Page count must be positive")
    except (TypeError, ValueError) as error:
        raise InvalidPageResponseError(
            f"Invalid page count from Enamad on page {page}: "
            f"getDomainList.page={repr(value)[:120]} ({type(value).__name__}); "
            "expected a positive integer") from error
    rows = payload.get("applicantDomainsList")
    if not isinstance(rows, list):
        raise InvalidPageResponseError(f"Enamad returned no listings for page {page}")
    if page <= total_pages and not rows:
        raise EmptyPageResponseError(
            f"Enamad returned no listings for page {page} (reported pages: {total_pages})")
    if page > total_pages:
        if rows:
            raise InvalidPageResponseError(
                f"Enamad returned listings beyond its page count on page {page}")
        # A successful, empty response beyond the new end is a terminal page.
        return total_pages
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("domain_address"), str):
            raise InvalidPageResponseError(f"Invalid listing from Enamad on page {page}")
        if not row["domain_address"].strip():
            raise InvalidPageResponseError(f"Missing domain address from Enamad on page {page}")
    return total_pages


def scrape_pages(session, start_page, max_pages, solve_captcha, *, workers=8, expected_total=None,
                 allow_empty_pages=False):
    """Yield validated pages in order, bounding sessions and buffered results.

    A supplied session retains the original sequential API. Pass None to use
    independent page sessions, as the CLI does. expected_total is the previous
    checkpoint estimate, not a fixed snapshot size: the directory is live.
    """
    if workers < 1 or start_page < 1 or (max_pages is not None and max_pages < 1):
        raise ValueError("Workers, start page and page limit must be positive")
    if session is not None or solve_captcha is prompt_for_captcha:
        workers = 1
    stopped = Event()

    def load(page):
        empty_attempts = 0
        for attempt in range(MAX_PAGE_RETRIES + 1):
            if stopped.is_set():
                raise CancelledError("Enamad export stopped")
            try:
                if session is not None:
                    payload = fetch_page(session, page, solve_captcha, stop_event=stopped)
                else:
                    # Restart the whole challenge in a fresh session on retry.
                    with requests.Session() as page_session:
                        with page_session.get(DIRECTORY, timeout=TIMEOUT) as reply:
                            reply.raise_for_status()
                        page_session.headers.update(
                            {"Referer": DIRECTORY, "X-Requested-With": "XMLHttpRequest"})
                        payload = fetch_page(page_session, page, solve_captcha, stop_event=stopped)
                validate_page(payload, page)
                return payload
            except (requests.RequestException, InvalidPageResponseError) as error:
                empty_attempts = empty_attempts + 1 if isinstance(error, EmptyPageResponseError) else 0
                response = getattr(error, "response", None)
                transient = isinstance(error, (NonJsonResponseError, InvalidPageResponseError,
                                               requests.Timeout, requests.ConnectionError)) or (
                    response is not None and (response.status_code in (408, 429)
                                              or 500 <= response.status_code < 600))
                if not transient:
                    raise ValueError(f"Enamad page {page}: {error}") from error
                if attempt == MAX_PAGE_RETRIES:
                    if allow_empty_pages and empty_attempts == MAX_PAGE_RETRIES + 1:
                        print(f"WARNING: Enamad page {page} returned an empty list in all "
                              f"{attempt + 1} attempts; recording it as a confirmed-empty page "
                              "and continuing (--allow-empty-pages). Server data may be missing.",
                              file=sys.stderr, flush=True)
                        return payload
                    hint = ""
                    if isinstance(error, EmptyPageResponseError):
                        if allow_empty_pages:
                            hint = ("; --allow-empty-pages requires four successful empty "
                                    "responses; other failures also occurred")
                        else:
                            hint = ("; use --allow-empty-pages only if you accept confirmed "
                                    "empty pages inside the reported range")
                    raise ValueError(f"Enamad page {page} failed after {attempt + 1} attempts: "
                                     f"{error}{hint}") from error
                delay = retry_delay(error, attempt)
                print(f"Enamad page {page}: retry {attempt + 1}/{MAX_PAGE_RETRIES} "
                      f"in {delay:.0f}s after {error}", file=sys.stderr, flush=True)
                retry_wait(stopped, delay)

    total = expected_total
    limit = None if max_pages is None else start_page + max_pages - 1

    def observe(payload, page):
        nonlocal total
        reported = int(payload["page"])
        if total is not None and reported != total:
            print(f"Enamad page count updated: {total} -> {reported} on page {page}; "
                  "continuing with saved progress", file=sys.stderr, flush=True)
        total = reported
        return total if limit is None else min(total, limit)

    # Discover the range and close its session before opening worker sessions.
    first = load(start_page)
    if not first["applicantDomainsList"] and start_page > int(first["page"]) and expected_total is None:
        raise ValueError(f"Enamad returned no listings for page {start_page}")
    last = observe(first, start_page)
    yield start_page, first
    if last <= start_page:
        return
    if workers == 1:
        page = start_page + 1
        while page <= last:
            payload = load(page)
            last = observe(payload, page)
            yield page, payload
            page += 1
        return

    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="enamad-page")
    pending = deque()
    next_page = start_page + 1
    try:
        while True:
            while len(pending) < workers and next_page <= last:
                pending.append((next_page, pool.submit(load, next_page)))
                next_page += 1
            if not pending or pending[0][0] > last:
                break
            page, future = pending.popleft()
            payload = future.result()
            last = observe(payload, page)
            yield page, payload
            if page >= last:
                break
    finally:
        stopped.set()
        for _, future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)


def export_csv(session, output, start_page, max_pages, solve_captcha, *, workers=8, restart=False,
               allow_empty_pages=False):
    if workers < 1 or start_page < 1 or (max_pages is not None and max_pages < 1):
        raise ValueError("Workers, start page and page limit must be positive")
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    temp_path = None
    try:
        with ExportCheckpoint(output, start_page, max_pages, FIELDS, DIRECTORY,
                              restart=restart, allow_empty_pages=allow_empty_pages) as checkpoint:
            next_page, last_page = checkpoint.next_page, checkpoint.last_page
            if last_page is not None and next_page > last_page:
                print(f"All requested Enamad pages are saved; finalizing {output}",
                      file=sys.stderr, flush=True)
            elif next_page > start_page:
                print(f"Resuming Enamad from page {next_page}; checkpoint: {checkpoint.path}",
                      file=sys.stderr, flush=True)
            else:
                print(f"Enamad checkpoint: {checkpoint.path}", file=sys.stderr, flush=True)
            if last_page is None or next_page <= last_page:
                # Only the user's explicit limit is fixed. A checkpoint's page
                # count must not turn --all-pages into a stale finite limit.
                remaining = None if max_pages is None else start_page + max_pages - next_page
                with closing(scrape_pages(session, next_page, remaining, solve_captcha,
                                          workers=workers, expected_total=checkpoint.total,
                                          allow_empty_pages=allow_empty_pages)) as pages:
                    for page, payload in pages:
                        rows = [[csv_value(row.get(field)) for field in FIELDS]
                                for row in payload["applicantDomainsList"]]
                        checkpoint.save(page, int(payload["page"]), rows)
                        if rows:
                            message = f"Enamad page {page} saved; next page: {checkpoint.next_page}"
                        elif page <= int(payload["page"]):
                            message = f"Enamad confirmed-empty page {page} saved; next page: {checkpoint.next_page}"
                        else:
                            message = f"Enamad directory now ends before page {page}; keeping previously saved rows"
                        print(message,
                              file=sys.stderr, flush=True)
            with NamedTemporaryFile(
                mode="w", encoding="utf-8-sig", newline="", dir=output.parent,
                prefix=".enamad-", suffix=".tmp", delete=False,
            ) as file:
                temp_path = Path(file.name)
                writer = csv.writer(file)
                writer.writerow(FIELDS)
                for row in checkpoint.rows():
                    writer.writerow(row)
                    count += 1
                if count == 0:
                    raise ValueError("Enamad returned no listings across the requested range; "
                                     "keeping the previous CSV. Use --restart to recheck empty pages.")
                file.flush()
                os.fsync(file.fileno())
            empty_pages = checkpoint.empty_pages()
            if empty_pages:
                print(f"WARNING: Enamad export contains confirmed-empty pages {empty_pages}; "
                      f"no records were available there. Details remain in {checkpoint.path}",
                      file=sys.stderr, flush=True)
            temp_path.replace(output)
            checkpoint.complete()
    except sqlite3.Error as error:
        raise ValueError(f"Enamad checkpoint error: {error}") from error
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT_CSV,
                        help="destination CSV (default: enamad-websites.csv in the repository root)")
    parser.add_argument("--start-page", type=int, default=1, help="first page (default: 1)")
    parser.add_argument("--manual-captcha", action="store_true",
                        help="enter CAPTCHA text manually instead of automatic recognition")
    parser.add_argument("--workers", type=int, default=8,
                        help="concurrent page sessions (default: 8; manual mode uses 1)")
    parser.add_argument("--restart", action="store_true",
                        help="discard saved progress for this output and start a fresh scrape")
    parser.add_argument("--allow-empty-pages", action="store_true",
                        help="record pages empty in all four attempts and continue, with warnings")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--max-pages", type=int, default=1, help="pages to fetch (default: 1)")
    limit.add_argument("--all-pages", action="store_true", help="fetch through the last page")
    args = parser.parse_args()
    if args.start_page < 1 or args.max_pages < 1 or args.workers < 1:
        parser.error("--start-page, --max-pages and --workers must be positive")

    try:
        count = export_csv(
            None, args.output, args.start_page,
            None if args.all_pages else args.max_pages,
            prompt_for_captcha if args.manual_captcha else solve_captcha,
            workers=args.workers,
            restart=args.restart,
            allow_empty_pages=args.allow_empty_pages,
        )
    except (requests.RequestException, OSError, ValueError, EOFError) as error:
        print(f"Enamad scrape failed: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Enamad scrape interrupted", file=sys.stderr)
        return 130
    print(f"Wrote {count} listings to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
