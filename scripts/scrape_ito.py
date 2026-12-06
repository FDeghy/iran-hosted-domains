"""Export website and IP records from the live ITO search."""

import argparse
import csv
import json
import os
import shutil
from collections import Counter, deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
import sys
from operator import itemgetter
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic, sleep, time
from urllib.parse import urljoin

import cv2
import numpy as np
import pytesseract
import requests
from bs4 import BeautifulSoup, SoupStrainer

if __package__:
    from . import ito_ocr, ito_templates
else:
    import ito_ocr
    import ito_templates


SEARCH_URL = "https://eservices.ito.gov.ir/page/iplistsearch"
FIELDS = ("WebsiteURL", "IP", "IPNetwork", "ApproveDate", "LastTaskDate")
TIMEOUT = 30
MAX_CAPTCHA_ATTEMPTS = 5
MAX_RATE_LIMIT_RETRIES = 3
_OCR_POOL = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ito-ocr")
_LOG_LOCK = Lock()


@dataclass(frozen=True)
class SearchSource:
    url: str
    name_field: str
    ip_field: str
    fields: tuple[str, ...]


WEBSITE_SOURCE = SearchSource(SEARCH_URL, "WebsiteURL", "IPSubnet", FIELDS)
MESSENGER_SOURCE = SearchSource(
    "https://eservices.ito.gov.ir/Page/IPListMessenger", "WebsiteName", "IP",
    ("WebsiteName", "IP", "IPNetwork", "ApproveDate", "LastTaskDate"))


def log(message):
    with _LOG_LOCK:
        print(message, file=sys.stderr, flush=True)


def _check_cancelled(stop_event):
    if stop_event is not None and stop_event.is_set():
        raise CancelledError("ITO export stopped")


def request_with_rate_limit(request, url, *, stop_event=None, **kwargs):
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        _check_cancelled(stop_event)
        response = request(url, **kwargs)
        if response.status_code != 429 or attempt == MAX_RATE_LIMIT_RETRIES:
            response.raise_for_status()
            return response

        delay = 30 * 2**attempt
        retry_after = response.headers.get("Retry-After", "").strip()
        try:
            if retry_after.isascii() and retry_after.isdecimal():
                delay = max(delay, int(retry_after))
            elif retry_after:
                retry_time = parsedate_to_datetime(retry_after)
                if retry_time.tzinfo is None:
                    retry_time = retry_time.replace(tzinfo=timezone.utc)
                delay = max(delay, retry_time.timestamp() - time())
        except (ValueError, OverflowError):
            pass

        response.close()
        log(f"ITO rate limited the request. Retrying in {delay:.0f}s.")
        if stop_event is None:
            sleep(delay)
        elif stop_event.wait(delay):
            raise CancelledError("ITO export stopped during rate-limit backoff")


class InvalidCaptchaError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__("No CAPTCHA digits found." if not code else
                         "CAPTCHA must contain ASCII digits only.")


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

    digits = read_captcha_views(image, lightest_channel, denoised, save_stage=save_stage)
    return ito_templates.refine_digits(denoised, digits)


def read_captcha_views(image, lightest_channel, denoised, *, save_stage=None):
    sample_layout = image.shape[:2] == (33, 120)
    if not sample_layout:
        prepared = prepare_ocr_image(denoised, save_stage=save_stage)
        return read_digits(prepared, 7)[0]

    columns = np.flatnonzero((denoised[5:23] < 160).sum(axis=0) >= 5)
    channel_code = read_channel_digits(image, columns, save_stage=save_stage)
    if channel_code is not None:
        return channel_code

    # Keep left-side context in the wide crop: cutting at column 15 can
    # make OCR drop the first digit. The tight crop helps with nearby noise.
    wide = prepare_ocr_image(denoised[5:26, 10:80], save_stage=save_stage, prefix="wide-")
    tight = prepare_ocr_image(denoised[7:25, 15:80], save_stage=save_stage, prefix="tight-")
    candidates = read_views(((wide, 7), (tight, 7), (tight, 8)))
    # A line/word match in the primary views can be lost when later
    # straightening turns an otherwise readable digit into another shape.
    if (len(candidates[0][0]) == 5 and candidates[0][0] == candidates[2][0]
            and candidates[0][1] > 0 and candidates[2][1] > 0):
        return candidates[0][0]

    # A five-digit result can still be wrong. Check independent views even
    # when the first pass has the expected length; confidence alone is weak
    # on these images (including confident errors and correct zero scores).
    binary = cv2.threshold(denoised, 210, 255, cv2.THRESH_BINARY)[1]
    binary_wide = prepare_ocr_image(binary[5:26, 10:85])
    binary_upright = prepare_upright_ocr_image(binary[7:25, 10:85])
    views = [
        (binary_wide, 8),
        (binary_upright, 7),
        (binary_upright, 8),
        (prepare_upright_ocr_image(denoised[5:26, 15:80]), 7),
        (prepare_upright_ocr_image(denoised[4:27, 20:85]), 7),
        (prepare_upright_ocr_image(denoised[7:25, 10:85]), 7),
        (prepare_upright_ocr_image(denoised[7:25, 10:80]), 7),
    ]
    # Some challenges place the text farther left. Estimate its horizontal
    # span from columns with substantial dark ink rather than clipping at 10.
    left_aligned = columns.size > 0 and columns[0] < 15
    if left_aligned:
        left = max(0, int(columns[0]) - 4)
        right = min(denoised.shape[1], int(columns[-1]) + 4)
        aligned = prepare_upright_ocr_image(denoised[5:23, left:right], shear=0.4)
        aligned = cv2.threshold(aligned, 190, 255, cv2.THRESH_BINARY)[1]
        views.append((aligned, 7))
    if save_stage is not None:
        for index, (view, _) in enumerate(views):
            save_stage(f"confirmation-{index}-ocr-input", view)
    readings = read_views(views)
    # For centrally placed text, retain a confident line reading that is
    # stable across right-edge changes instead of trusting a clipped ROI.
    if (not left_aligned and len(readings[5][0]) == 5
            and readings[5][0] == readings[6][0]
            and readings[5][1] > 0 and readings[6][1] > 0):
        return readings[5][0]
    adaptive_code, adaptive_fallbacks = read_adaptive_digits(
        lightest_channel, denoised, columns, save_stage=save_stage)
    if adaptive_code is not None:
        return adaptive_code
    if left_aligned and len(readings[-1][0]) == 5 and readings[-1][1] > 0:
        return readings[-1][0]
    # Binary OCR often assigns zero confidence. Require exact agreement
    # between line and word segmentation of different crops instead.
    if len(readings[0][0]) == 5 and readings[0][0] == readings[1][0]:
        return readings[0][0]
    confirmed = [(digits, confidence) for digits, confidence in readings[2:6]
                 if len(digits) == 5 and confidence > 0]
    votes = Counter(digits for digits, _ in confirmed)
    agreed = [(digits, confidence) for digits, confidence in confirmed if votes[digits] >= 2]
    if agreed:
        return max(agreed, key=lambda result: (votes[result[0]], result[1]))[0]
    if not any(len(digits) == 5 for digits, _ in candidates):
        # Wider right context recovers digits beside a noise curve. Correcting
        # the italic slant also helps when segmentation drops several digits.
        # Keep these as fallbacks: they can distort otherwise readable digits.
        expanded = prepare_ocr_image(denoised[5:26, 10:85], save_stage=save_stage,
                                     prefix="expanded-")
        upright = prepare_upright_ocr_image(denoised[7:25, 10:85])
        if save_stage is not None:
            save_stage("upright-ocr-input", upright)
        candidates.extend(read_views(((expanded, 7), (upright, 8))))

    best = max(candidates, key=lambda result: (len(result[0]) == 5, result[1]))
    if len(best[0]) != 5 or best[1] == 0:
        # Confirmation can fail while one view still recovers all digits.
        # Retain those readings when the primary passes are incomplete.
        best = max([best, *readings, *adaptive_fallbacks],
                   key=lambda result: (len(result[0]) == 5, result[1]))
    return best[0]


def read_adaptive_digits(lightest_channel, denoised, columns, *, save_stage=None):
    if not columns.size:
        return None, []
    left = max(0, int(columns[0]) - 4)
    right = min(denoised.shape[1], int(columns[-1]) + 4)
    wide = prepare_upright_ocr_image(denoised[4:27, left:right])
    tight = prepare_upright_ocr_image(denoised[7:25, left:right])
    tight_clean = prepare_upright_ocr_image(
        denoised[7:25, left:right], remove_thin_noise=True)
    left = max(0, int(columns[0]) - 9)
    right = min(denoised.shape[1], int(columns[-1]) + 8)
    raw_crop = lightest_channel[5:26, left:right]
    raw = prepare_upright_ocr_image(raw_crop)
    raw_clean = prepare_upright_ocr_image(raw_crop, remove_thin_noise=True)
    extended_left = max(0, int(columns[0]) - 8)
    extended_right = min(denoised.shape[1], int(columns[-1]) + 8)
    extended_slant = prepare_upright_ocr_image(
        denoised[5:26, extended_left:extended_right], shear=0.5)
    extended_word = prepare_upright_ocr_image(
        denoised[7:25, extended_left:extended_right])
    views = [
        (raw, 7), (raw, 8), (wide, 7), (wide, 8),
        (tight, 7), (tight, 8), (tight_clean, 8),
        (cv2.threshold(wide, 190, 255, cv2.THRESH_BINARY)[1], 8),
        (cv2.threshold(tight, 190, 255, cv2.THRESH_BINARY)[1], 7),
        (raw_clean, 7),
        (extended_slant, 7), (extended_word, 8),
    ]
    if save_stage is not None:
        for index, (view, _) in enumerate(views):
            save_stage(f"adaptive-{index}-ocr-input", view)
    readings = read_views(views)
    # Keep the adaptive line reading available even when confirmation fails;
    # it can recover a digit omitted by all fixed crops.
    fallbacks = [readings[2], readings[4], *readings[7:10]]
    # Check wider context first: two tight crops can agree because both
    # truncate the same stroke near the final digit.
    if (len(readings[10][0]) == 5 and readings[10][0] == readings[11][0]
            and readings[10][1] > 0 and readings[11][1] > 0):
        return readings[10][0], fallbacks
    # Agreement between median-filtered and raw, thin-line-cleaned ink is
    # stronger evidence than two segmenters sharing a distorted stroke.
    if (len(readings[2][0]) == 5 and readings[2][0] == readings[9][0]
            and readings[2][1] > 0 and readings[9][1] > 0):
        return readings[2][0], fallbacks
    # Raw line/word agreement is useful even when both scores are zero.
    # Filtered word agreement still needs nonzero support from both views.
    for first, second in ((0, 1), (5, 6)):
        text, confidence = readings[first]
        other, other_confidence = readings[second]
        if (len(text) == 5 and text == other
                and (first == 0 or (confidence > 0 and other_confidence > 0))):
            return text, fallbacks
    # Zero word confidence need not invalidate agreement across three
    # grayscale views when the wider line reading has positive support.
    if (len(readings[2][0]) == 5 and readings[2][0] == readings[4][0] == readings[5][0]
            and readings[2][1] > 0):
        return readings[2][0], fallbacks
    # Agreement in one crop can still be wrong. Confirm across crop heights
    # as well as line/word segmentation before overriding the fixed views.
    if len(readings[2][0]) == 5 and readings[2][0] == readings[3][0] == readings[4][0]:
        return readings[2][0], fallbacks
    # A lower raw crop avoids loops above the digits. Confirm against a
    # separately filtered crop with stronger slant correction: raw/binary
    # agreement alone can repeat the same error.
    left = max(0, int(columns[0]) - 8)
    right = min(denoised.shape[1], int(columns[-1]) + 9)
    lower = prepare_upright_ocr_image(lightest_channel[8:26, left:right])
    left = max(0, int(columns[0]) - 13)
    slanted = prepare_upright_ocr_image(denoised[5:26, left:right], shear=0.5)
    extra_views = [
        (lower, 8),
        (cv2.threshold(lower, 190, 255, cv2.THRESH_BINARY)[1], 8),
        (cv2.threshold(slanted, 190, 255, cv2.THRESH_BINARY)[1], 7),
    ]
    if save_stage is not None:
        for index, (view, _) in enumerate(extra_views):
            save_stage(f"lower-confirmation-{index}-ocr-input", view)
    extra = read_views(extra_views)
    if len(extra[0][0]) == 5 and extra[0][0] == extra[1][0] == extra[2][0]:
        return extra[0][0], fallbacks
    # Confirm the adaptive line against both its binary view and a wider,
    # independently straightened crop before replacing another reading.
    if len(readings[4][0]) == 5 and readings[4][0] == readings[8][0] == extra[2][0]:
        return readings[4][0], fallbacks
    return None, fallbacks


def read_channel_digits(image, columns, *, save_stage=None):
    if not columns.size:
        return None
    lightest = image.max(axis=2)
    # Digits are approximately neutral gray. Remove chromatic curves before
    # smoothing can merge them into digit strokes.
    neutral = lightest.copy()
    neutral[lightest.astype(np.int16) - image.min(axis=2) > 40] = 255
    neutral = cv2.medianBlur(neutral, 3)
    left = max(0, int(columns[0]) - 12)
    right = min(image.shape[1], int(columns[-1]) + 9)
    prepared = prepare_upright_ocr_image(neutral[7:25, left:right])
    binary = cv2.threshold(prepared, 180, 255, cv2.THRESH_BINARY)[1]
    denoised = cv2.medianBlur(lightest, 3)
    # Excluding upper loops must not require removing chromatic pixels:
    # color filtering itself can erase a stroke crossing a colored curve.
    body = prepare_upright_ocr_image(denoised[7:25, left:right])
    lower = prepare_ocr_image(denoised[9:24, left:right])
    views = [(prepared, 7), (binary, 8), (body, 8), (lower, 7)]
    if columns[0] < 15:
        # Thin terminal digits may fall outside the strong-ink estimate.
        # Give left-positioned text the same right context as fixed views.
        extended = prepare_ocr_image(denoised[9:24, :85])
        views.extend((cv2.threshold(extended, threshold, 255, cv2.THRESH_BINARY)[1], 8)
                     for threshold in (180, 190))
    if save_stage is not None:
        save_stage("neutral-channel", neutral)
        save_stage("neutral-ocr-input", prepared)
        save_stage("neutral-binary-ocr-input", binary)
        for index, (view, _) in enumerate(views[2:]):
            save_stage(f"body-{index}-ocr-input", view)
    readings = read_views(views)
    if (len(readings[0][0]) == 5 and readings[0][0] == readings[1][0]
            and readings[0][1] > 0 and readings[1][1] > 0):
        return readings[0][0]
    if len(readings[2][0]) == 5 and readings[2][0] == readings[3][0]:
        return readings[2][0]
    if (len(readings) == 6 and len(readings[4][0]) == 5
            and readings[4][0] == readings[5][0]
            and readings[4][1] > 0 and readings[5][1] > 0):
        return readings[4][0]
    return None


def prepare_ocr_image(image, *, save_stage=None, prefix=""):
    enlarged = cv2.resize(image, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
    bordered = cv2.copyMakeBorder(enlarged, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    if save_stage is not None:
        if prefix:
            save_stage(f"{prefix}crop", image)
        save_stage(f"{prefix}enlarged", enlarged)
        save_stage(f"{prefix}ocr-input", bordered)
    return bordered


def prepare_upright_ocr_image(image, *, shear=0.3, remove_thin_noise=False):
    prepared = prepare_ocr_image(image)
    if remove_thin_noise:
        ink = 255 - cv2.threshold(prepared, 210, 255, cv2.THRESH_BINARY)[1]
        prepared = 255 - cv2.morphologyEx(
            ink, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    height, width = prepared.shape
    transform = np.float32([[1, shear, -shear * height / 2], [0, 1, 0]])
    return cv2.warpAffine(prepared, transform, (width, height), borderValue=255)


def read_digits(image, segmentation):
    return ito_ocr.read_digits(image, segmentation, timeout=TIMEOUT)


def read_views(views):
    return list(_OCR_POOL.map(read_digits, (view for view, _ in views),
                              (mode for _, mode in views)))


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
        raise InvalidCaptchaError(code)
    return code


def report_captcha_failure(challenge_path, directory, *, page, attempt, code,
                           captcha_url, message, source):
    """Log and preserve a failed attempt; stop when its shared budget is spent."""
    label = {"server": "submitted CAPTCHA", "ocr": "OCR result",
             "manual": "manual CAPTCHA"}[source]
    diagnostic = (f"Page {page}, attempt {attempt}/{MAX_CAPTCHA_ATTEMPTS}, "
                  f"{label} {code!r}: {message}")
    if directory is not None:
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        saved = directory / f"page-{page:04d}-attempt-{attempt}.jpg"
        saved.write_bytes(challenge_path.read_bytes())
        metadata = {"page": page, "attempt": attempt,
                    "submitted_code": code if source == "server" else None,
                    "captcha_url": captcha_url, "message": message,
                    "failure_type": "server_rejection" if source == "server"
                    else f"{source}_validation"}
        if source != "server":
            metadata[f"{source}_result"] = code
        saved.with_suffix(".json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        diagnostic += f"; image saved to {saved}"
    exhausted = attempt >= MAX_CAPTCHA_ATTEMPTS
    diagnostic += "; attempt limit reached" if exhausted else "; retrying with a fresh CAPTCHA"
    log(diagnostic)
    if exhausted:
        raise ValueError(
            f"CAPTCHA failed on page {page} after {MAX_CAPTCHA_ATTEMPTS} attempts "
            f"({source}): {message}")


@dataclass(frozen=True)
class _SearchForm:
    url: str
    endpoint: str
    token: str
    captcha_url: str
    source: SearchSource = WEBSITE_SOURCE


def _open_search(session, page=1, stop_event=None, source=WEBSITE_SOURCE):
    log(f"Opening ITO search form for page {page}...")
    response = request_with_rate_limit(session.get, source.url, timeout=TIMEOUT,
                                       stop_event=stop_event)
    html = BeautifulSoup(response.content, "html.parser", parse_only=SoupStrainer("form"))
    form = html.select_one("form:has(#searchBox)")
    token = (form.select_one('#searchBox input[name="__RequestVerificationToken"]')
             or form.select_one('input[name="__RequestVerificationToken"]')) if form else None
    image = form.select_one("#imgcpatcha") if form else None
    if not (form and form.get("action") and token and token.get("value")
            and image and image.get("src")):
        raise ValueError("ITO search form is missing expected fields.")
    return _SearchForm(response.url, urljoin(response.url, form["action"]),
                       token["value"], urljoin(response.url, image["src"]), source)


def _fetch_page(session, form, website, subnet, challenge_path, page, page_size,
                manual_captcha=False, rejected_captcha_dir=None, expected_total=None,
                stop_event=None, captcha_url=None):
    captcha_url = captcha_url or form.captcha_url
    required_fields = frozenset(form.source.fields)
    failures = 0
    while True:
        _check_cancelled(stop_event)
        position = str(page) if expected_total is None else (
            f"{page}/{(expected_total + page_size - 1) // page_size}")
        retry = f", attempt {failures + 1}/{MAX_CAPTCHA_ATTEMPTS}" if failures else ""
        log(f"Requesting page {position}{retry}.")
        challenge = request_with_rate_limit(
            session.get, captcha_url, timeout=TIMEOUT,
            headers={"Cache-Control": "no-cache"}, stop_event=stop_event)
        challenge_path.write_bytes(challenge.content)
        try:
            code = read_captcha(challenge_path, manual_captcha)
        except InvalidCaptchaError as error:
            failures += 1
            report_captcha_failure(
                challenge_path, rejected_captcha_dir, page=page, attempt=failures,
                code=error.code, captcha_url=captcha_url, message=str(error),
                source="manual" if manual_captcha else "ocr")
            captcha_url = urljoin(form.url, f"/Captcha/CaptchaImage/{page % 11}")
            continue
        _check_cancelled(stop_event)
        result = request_with_rate_limit(
            session.post, form.endpoint,
            data={
                "__RequestVerificationToken": form.token,
                form.source.name_field: website, form.source.ip_field: subnet, "CaptchaCode": code,
                "Sort": "ApproveDate", "SortDir": "DESC",
                "Page": page, "PageSize": page_size,
            },
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": form.url},
            timeout=TIMEOUT, stop_event=stop_event)
        payload = result.json()
        if not isinstance(payload, dict):
            raise ValueError("ITO returned an invalid response.")
        if payload.get("Success") is False:
            failures += 1
            report_captcha_failure(
                challenge_path, rejected_captcha_dir, page=page, attempt=failures,
                code=code, captcha_url=captcha_url,
                message=payload.get("Message") or "ITO rejected the search.", source="server")
            captcha_url = urljoin(form.url, f"/Captcha/CaptchaImage/{page % 11}")
            continue
        data = payload["Data"]
        rows = data["Result"]
        total = int(data["TotalCount"])
        if total < 0 or (expected_total is not None and total != expected_total):
            raise ValueError(f"ITO returned an invalid or changed total on page {page}.")
        if (not isinstance(rows, list)
                or any(not isinstance(row, dict) or not required_fields <= row.keys()
                       for row in rows)):
            raise ValueError(f"ITO returned invalid rows on page {page}.")
        if len(rows) != min(page_size, max(0, total - (page - 1) * page_size)):
            raise ValueError(f"ITO returned an unexpected row count on page {page}.")
        if failures:
            log(f"Page {page}: CAPTCHA accepted after {failures + 1} attempts.")
        return rows, total


def _progress(page, rows, total, page_size, started):
    received = (page - 1) * page_size + len(rows)
    log(f"Received {received:,}/{total:,} rows in {monotonic() - started:.1f}s.")


def scrape(session, website, subnet, challenge_path, page_size=100,
           manual_captcha=False, rejected_captcha_dir=None):
    """Sequential API for callers that supply their own session."""
    started = monotonic()
    form = _open_search(session)
    page, expected_total = 1, None
    while True:
        captcha_url = (form.captcha_url if page == 1 else
                       urljoin(form.url, f"/Captcha/CaptchaImage/{page % 11}"))
        rows, total = _fetch_page(
            session, form, website, subnet, challenge_path, page, page_size,
            manual_captcha, rejected_captcha_dir, expected_total, captcha_url=captcha_url)
        if page == 1:
            pages = (total + page_size - 1) // page_size
            log(f"ITO reports {total:,} matches across {pages:,} pages.")
        _progress(page, rows, total, page_size, started)
        yield from rows
        if page * page_size >= total:
            return
        expected_total = total
        page += 1


def scrape_pages(website, subnet, directory, page_size=100, workers=8,
                  manual_captcha=False, rejected_captcha_dir=None, *, source=WEBSITE_SOURCE):
    """Load pages with fresh sessions and emit only a contiguous page prefix."""
    if workers < 1 or page_size < 1:
        raise ValueError("Workers and page size must be positive.")
    if manual_captcha:
        workers = 1
        log("Manual CAPTCHA entry uses one page worker.")
    directory = Path(directory)
    started = monotonic()
    stopped = Event()

    def load(page, expected_total=None):
        _check_cancelled(stopped)
        # Session, token, cookie jar and image path belong to this page only.
        with requests.Session() as session:
            form = _open_search(session, page, stopped, source)
            challenge_path = directory / f"captcha-page-{page:04d}.jpg"
            return _fetch_page(
                session, form, website, subnet, challenge_path, page, page_size,
                manual_captcha, rejected_captcha_dir, expected_total, stopped)

    # Discover the count before scheduling pages. Close this session before
    # starting workers so eight workers never become nine live sessions.
    rows, total = load(1)
    pages = (total + page_size - 1) // page_size
    log(f"ITO reports {total:,} matches across {pages:,} pages.")
    _progress(1, rows, total, page_size, started)
    yield from rows
    if pages <= 1:
        return
    if workers == 1:
        for page in range(2, pages + 1):
            rows, _ = load(page, total)
            _progress(page, rows, total, page_size, started)
            yield from rows
        return

    pool = ThreadPoolExecutor(max_workers=min(workers, pages - 1), thread_name_prefix="ito-page")
    pending = deque()
    remaining = iter(range(2, pages + 1))
    try:
        # Bound both concurrent work and completed pages waiting for the CSV.
        for _ in range(min(workers, pages - 1)):
            page = next(remaining)
            pending.append((page, pool.submit(load, page, total)))
        while pending:
            page, future = pending.popleft()
            rows, _ = future.result()
            next_page = next(remaining, None)
            if next_page is not None:
                pending.append((next_page, pool.submit(load, next_page, total)))
            _progress(page, rows, total, page_size, started)
            yield from rows
    finally:
        stopped.set()
        for _, future in pending:
            future.cancel()
        pool.shutdown(wait=True, cancel_futures=True)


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
    parser.add_argument("--workers", type=int, default=8,
                        help="Concurrent page sessions (default: 8; manual entry uses 1)")
    args = parser.parse_args()
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    subnet = args.subnet.strip()
    website = args.website.strip() or ("" if subnet else "http")

    try:
        count = 0
        with TemporaryDirectory() as directory:
            with args.output.open("x", encoding="utf-8-sig", newline="") as output:
                writer = csv.writer(output)
                writer.writerow(FIELDS)
                select_fields = itemgetter(*FIELDS)
                with closing(scrape_pages(
                        website, subnet, directory, args.page_size, workers=args.workers,
                        manual_captcha=args.manual_captcha,
                        rejected_captcha_dir=args.output.with_suffix(".captchas"))) as pages:
                    for row in pages:
                        writer.writerow(select_fields(row))
                        count += 1
    except (requests.RequestException, OSError, ValueError, KeyError, TypeError,
            AttributeError, EOFError, KeyboardInterrupt) as error:
        parser.exit(1, f"Export stopped after {count} rows: {error or 'interrupted'}\n")

    if count == 0:
        parser.exit(1, "ITO returned no matches for the supplied filters.\n")
    print(f"Saved {count} rows from the live ITO search to {args.output}")


if __name__ == "__main__":
    main()
