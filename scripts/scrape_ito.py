"""Export website and IP records from the live ITO search."""

import argparse
import csv
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

import cv2
import numpy as np
import pytesseract
import requests
from bs4 import BeautifulSoup


SEARCH_URL = "https://eservices.ito.gov.ir/page/iplistsearch"
FIELDS = ("WebsiteURL", "IP", "IPNetwork", "ApproveDate", "LastTaskDate")
TIMEOUT = 30


def solve_captcha(image_path, *, save_stage=None):
    image_data = Path(image_path).read_bytes()
    if not image_data:
        raise ValueError("Image file is empty")
    image = cv2.imdecode(np.frombuffer(image_data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("Could not decode image")

    # A dark pixel in every channel is more likely to belong to a digit
    # than to one of the colored lines or dots.
    lightest_channel = image.max(axis=2)
    denoised = cv2.medianBlur(lightest_channel, 3)
    if save_stage is not None:
        save_stage("original", image)
        save_stage("lightest-channel", lightest_channel)
        save_stage("median-filter", denoised)

    sample_layout = image.shape[:2] == (33, 120)
    if not sample_layout:
        prepared = prepare_ocr_image(denoised, save_stage=save_stage)
        return read_digits(prepared, 7)[0]

    # This layout contains five digits. Compare a slightly tighter crop
    # and two segmentation modes to recover digits near the noise.
    wide = prepare_ocr_image(denoised[5:26, 15:80], save_stage=save_stage, prefix="wide-")
    tight = prepare_ocr_image(denoised[7:25, 15:80], save_stage=save_stage, prefix="tight-")
    with ThreadPoolExecutor(max_workers=3) as pool:
        candidates = list(pool.map(read_digits, (wide, tight, tight), (7, 7, 8)))
    return max(candidates, key=lambda result: (len(result[0]) == 5, result[1]))[0]


def prepare_ocr_image(image, *, save_stage=None, prefix=""):
    enlarged = cv2.resize(image, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    bordered = cv2.copyMakeBorder(enlarged, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    if save_stage is not None:
        if prefix:
            save_stage(f"{prefix}crop", image)
        save_stage(f"{prefix}enlarged", enlarged)
        save_stage(f"{prefix}ocr-input", bordered)
    return bordered


def read_digits(image, segmentation):
    result = pytesseract.image_to_data(
        image,
        config=f"--psm {segmentation} -c tessedit_char_whitelist=0123456789",
        output_type=pytesseract.Output.DICT,
        timeout=TIMEOUT,
    )
    words = [
        (text.strip(), float(confidence))
        for text, confidence in zip(result["text"], result["conf"])
        if text.strip()
    ]
    return "".join(text for text, _ in words), min(
        (confidence for _, confidence in words), default=0
    )


def read_captcha(challenge_path, manual=False):
    if manual:
        print(f"Open or refresh {challenge_path}", file=sys.stderr)
        code = input("CAPTCHA: ").strip()
    else:
        tesseract_dir = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR"
        if not shutil.which("tesseract") and (tesseract_dir / "tesseract.exe").is_file():
            pytesseract.pytesseract.tesseract_cmd = str(tesseract_dir / "tesseract.exe")
        try:
            code = solve_captcha(challenge_path).strip()
        except pytesseract.TesseractNotFoundError as error:
            raise ValueError("Tesseract executable not found. Add its folder to PATH.") from error
        except (cv2.error, pytesseract.TesseractError, RuntimeError) as error:
            raise ValueError(f"CAPTCHA solver failed: {error}") from error
    if not code or not code.isascii() or not code.isdigit():
        raise ValueError("CAPTCHA must contain ASCII digits only.")
    return code


def scrape(session, website, subnet, challenge_path, page_size=100,
           manual_captcha=False):
    response = session.get(SEARCH_URL, timeout=TIMEOUT)
    response.raise_for_status()
    html = BeautifulSoup(response.content, "html.parser")
    form = html.select_one("form:has(#searchBox)")
    token = form.select_one('input[name="__RequestVerificationToken"]') if form else None
    image = form.select_one("#imgcpatcha") if form else None
    if not (form and form.get("action") and token and token.get("value")
            and image and image.get("src")):
        raise ValueError("ITO search form is missing expected fields.")

    endpoint = urljoin(response.url, form["action"])
    captcha_url = urljoin(response.url, image["src"])
    page = 1
    while True:
        challenge = session.get(
            captcha_url, timeout=TIMEOUT, headers={"Cache-Control": "no-cache"}
        )
        challenge.raise_for_status()
        challenge_path.write_bytes(challenge.content)
        code = read_captcha(challenge_path, manual_captcha)

        result = session.post(
            endpoint,
            data={
                "__RequestVerificationToken": token["value"],
                "WebsiteURL": website,
                "IPSubnet": subnet,
                "CaptchaCode": code,
                "Sort": "ApproveDate",
                "SortDir": "DESC",
                "Page": page,
                "PageSize": page_size,
            },
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": response.url},
            timeout=TIMEOUT,
        )
        result.raise_for_status()
        payload = result.json()
        if payload.get("Success") is False:
            print(payload.get("Message") or "ITO rejected the search.", file=sys.stderr)
        else:
            data = payload["Data"]
            rows = data["Result"]
            total = int(data["TotalCount"])
            if not isinstance(rows, list) or (not rows and (page - 1) * page_size < total):
                raise ValueError(f"ITO returned invalid rows on page {page}.")
            if page == 1:
                pages = (total + page_size - 1) // page_size
                print(f"ITO reports {total:,} matches across {pages:,} pages.", file=sys.stderr)
            if len(rows) < min(page_size, total - (page - 1) * page_size):
                raise ValueError(f"ITO returned fewer rows than expected on page {page}.")
            yield from rows
            if page * page_size >= total:
                return
            page += 1

        # The browser refreshes the CAPTCHA from this endpoint after each POST.
        captcha_url = urljoin(response.url, f"/Captcha/CaptchaImage/{page % 11}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--website", default="",
                        help="Website filter (defaults to http if no subnet is given)")
    parser.add_argument("--subnet", default="", help="IP or subnet search filter")
    parser.add_argument("--page-size", type=int, choices=(10, 25, 50, 100), default=100,
                        help="Rows per CAPTCHA (default: 100)")
    parser.add_argument("-o", "--output", type=Path, default=Path("ito-websites.csv"))
    parser.add_argument("--manual-captcha", action="store_true",
                        help="Enter CAPTCHA digits manually instead of running the solver")
    args = parser.parse_args()
    subnet = args.subnet.strip()
    website = args.website.strip() or ("" if subnet else "http")

    try:
        count = 0
        with requests.Session() as session, TemporaryDirectory() as directory:
            challenge_path = Path(directory) / "captcha.jpg"
            with args.output.open("x", encoding="utf-8-sig", newline="") as output:
                writer = csv.DictWriter(output, fieldnames=FIELDS, extrasaction="ignore")
                writer.writeheader()
                for row in scrape(session, website, subnet, challenge_path, args.page_size,
                                  args.manual_captcha):
                    writer.writerow(row)
                    count += 1
    except (requests.RequestException, OSError, ValueError, KeyError, TypeError,
            AttributeError, EOFError, KeyboardInterrupt) as error:
        parser.exit(1, f"Export stopped after {count} rows: {error or 'interrupted'}\n")

    if count == 0:
        parser.exit(1, "ITO returned no matches for the supplied filters.\n")
    print(f"Saved {count} rows from the live ITO search to {args.output}")


if __name__ == "__main__":
    main()
