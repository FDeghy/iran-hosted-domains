"""Export public listings from the Enamad directory to CSV."""

import argparse
import base64
import csv
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import sleep
from urllib.parse import urljoin

import requests


DIRECTORY = "https://www.enamad.ir/DomainListForMIMT"
ROOT_CSV = Path(__file__).resolve().parents[2] / "enamad-websites.csv"
FIELDS = ("domain_address", "persian_name", "province", "city", "rating", "approve_date")
TIMEOUT = 30
MAX_CAPTCHA_ATTEMPTS = 5


def post_json(session, endpoint, **kwargs):
    with session.post(urljoin(DIRECTORY, endpoint), timeout=TIMEOUT, **kwargs) as reply:
        reply.raise_for_status()
        payload = reply.json()
    if not isinstance(payload, dict):
        raise ValueError(f"{endpoint} returned an unexpected response")
    return payload


def captcha_requested(payload):
    return str(payload.get("result")) == "-100" or (
        str(payload.get("result")) != "1" and "کد امنیتی" in str(payload.get("result_msg"))
    )


def fetch_page(session, page, read_captcha):
    headers = {"Content-Type": "application/json; charset=UTF-8"}
    challenge = post_json(session, "refreshCapt", headers=headers)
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
            raise ValueError(f"Enamad returned no CAPTCHA token for page {page}")
        return post_json(session, "getDomainList", data=dict(data, token=token, cptToken=token))

    payload = submit(challenge.get("cptToken"))
    if captcha_requested(payload):
        data["checkcapga"] = 0
        for attempt in range(1, MAX_CAPTCHA_ATTEMPTS + 1):
            challenge = post_json(session, "refreshCapt", headers=headers)
            encoded = challenge.get("captha")
            if not isinstance(encoded, str) or not encoded:
                raise ValueError(f"Enamad returned no CAPTCHA image for page {page}")
            print(f"Enamad page {page}: CAPTCHA attempt {attempt}/{MAX_CAPTCHA_ATTEMPTS}",
                  file=sys.stderr)
            data["Capt"] = read_captcha(base64.b64decode(encoded, validate=True))
            payload = submit(challenge.get("cptToken"))
            if not captcha_requested(payload):
                break
            if attempt < MAX_CAPTCHA_ATTEMPTS:
                print("Enamad rejected the CAPTCHA. Requesting a fresh image.", file=sys.stderr)
        else:
            raise ValueError(f"Enamad rejected the CAPTCHA on page {page} "
                             f"after {MAX_CAPTCHA_ATTEMPTS} attempts")

    if str(payload.get("result")) != "1":
        message = payload.get("result_msg") or "request rejected"
        raise ValueError(f"Enamad page {page}: {message}")
    return payload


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


def validate_page(payload, page, expected_total=None):
    try:
        total_pages = int(payload["page"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"Invalid page count from Enamad on page {page}") from error
    if expected_total is not None and total_pages != expected_total:
        raise ValueError(f"Enamad page count changed on page {page}; retry the export")
    rows = payload.get("applicantDomainsList")
    if page > total_pages or not isinstance(rows, list) or not rows:
        raise ValueError(f"Enamad returned no listings for page {page}")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("domain_address"), str):
            raise ValueError(f"Invalid listing from Enamad on page {page}")
        if not row["domain_address"].strip():
            raise ValueError(f"Missing domain address from Enamad on page {page}")
    return total_pages


def export_csv(session, output, start_page, max_pages, read_captcha):
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    temp_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8-sig", newline="", dir=output.parent,
            prefix=".enamad-", suffix=".tmp", delete=False,
        ) as file:
            temp_path = Path(file.name)
            writer = csv.writer(file)
            writer.writerow(FIELDS)
            page = start_page
            last_page = None
            expected_total = None
            while last_page is None or page <= last_page:
                payload = fetch_page(session, page, read_captcha)
                total_pages = validate_page(payload, page, expected_total)
                if last_page is None:
                    expected_total = total_pages
                    last_page = total_pages
                    if max_pages is not None:
                        last_page = min(last_page, start_page + max_pages - 1)
                for row in payload["applicantDomainsList"]:
                    writer.writerow(csv_value(row.get(field)) for field in FIELDS)
                    count += 1
                page += 1
                if page <= last_page:
                    sleep(1)
        temp_path.replace(output)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT_CSV,
                        help="destination CSV (default: enamad-websites.csv in the repository root)")
    parser.add_argument("--start-page", type=int, default=1, help="first page (default: 1)")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--max-pages", type=int, default=1, help="pages to fetch (default: 1)")
    limit.add_argument("--all-pages", action="store_true", help="fetch through the last page")
    args = parser.parse_args()
    if args.start_page < 1 or args.max_pages < 1:
        parser.error("--start-page and --max-pages must be positive")

    try:
        with requests.Session() as session:
            with session.get(DIRECTORY, timeout=TIMEOUT) as reply:
                reply.raise_for_status()
            session.headers.update({"Referer": DIRECTORY, "X-Requested-With": "XMLHttpRequest"})
            count = export_csv(
                session, args.output, args.start_page,
                None if args.all_pages else args.max_pages, prompt_for_captcha,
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
