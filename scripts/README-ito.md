# Live ITO export

`python scripts/publish_ito.py --branch main` saves the completed export as
`output/ito-websites.csv` before starting Git operations. Git ignores this local
copy, so it remains available after a failure and does not interfere with
`git pull`.
Set its scraper concurrency with
`python scripts/publish_ito.py --branch main --workers 8` (eight is the default).
If the Git step fails, fix the error and retry with
`python scripts/publish_ito.py --branch main --publish-only`.
The retry uses the saved file. A failed scrape leaves the previous CSV intact.

```powershell
python -m pip install -r scripts/requirements-ito.txt
python scripts/scrape_ito.py --workers 8 -o ito-export.csv
```

Page loading defaults to eight workers. Page 1 discovers the total; subsequent
pages load concurrently. Every page opens a fresh session and obtains its own
form token, cookies and CAPTCHA. At most eight page sessions are active at once.
Only a bounded window of pages is queued, and CSV rows are emitted in page order.
On failure, pending work is cancelled and open sessions are closed. Existing
rate-limit backoff is preserved and can be interrupted when the export stops.
Use `--workers 1` for sequential loading. Manual CAPTCHA entry automatically runs
sequentially in the calling thread, with a fresh session for each page.

## Messenger IP export

To scrape and publish only the messenger list:

```powershell
python -X utf8 scripts/publish_ito.py --messengers-only --workers 8 --branch main
```

The completed CSV is saved as `output/ito-messengers.csv`, and its query report
as `output/ito-messengers.queries.json`. Only the CSV is published to the root of
the target branch. Website scraping is skipped. To retry a failed publication
without scraping again, add `--publish-only` while keeping `--messengers-only`.
Without `--messengers-only`, the publisher continues to export website records.

To scrape locally without publishing:

```powershell
python -X utf8 scripts/scrape_ito_messengers.py --workers 8
```

This saves `ito-messengers.csv` beside the repository's `ito-websites.csv` and
records its query plan and results in `ito-messengers.queries.json`. Names come
from the requested Iranian messengers and the current
[reference CSV](https://github.com/Chocolate4U/ito.gov.ir-Mirror/blob/main/data/Messengers.csv),
plus the sourced names and spellings in `ito-messenger-catalog.json`. The catalog
includes public messengers, team messengers and social networks with messaging;
historical and uncertain candidates are labelled separately. Each entry retains
the discovery URLs. Availability of a source does not prove a working account.
The reference's preamble is skipped before parsing the actual Persian header.

The live endpoint accepts three-character names but rejects two-character `گپ`.
Reference IP prefixes provide search seeds for all names, including short names.
Verified current official domains also supply fresh DNS IPv4 /24 substring seeds.
DNS observations (addresses, time, sources, lookup failures) are recorded in the
JSON report; historical and uncertain domains are not resolved. A DNS address,
including a shared hosting/CDN address, is only a way to search ITO, not evidence
that the address belongs exclusively to a messenger. Only live ITO rows
are exported; old reference rows are never copied into the fresh CSV. Duplicate
name/IP/network records are merged, retaining the newest returned dates. Shared
IP networks belonging to different services remain separate.

Queries run one at a time; each can use up to eight independent page sessions.
Every query has its own temporary images and failure-diagnostic directory. The
CSV is replaced atomically only after all queries finish, so a failed run keeps
the previous export. The JSON report records completed, empty and failed queries,
returned service names, alias-aware catalog service matches, and requested names
without records. An empty tariff-list result does not prove that the service is
inactive or has no operational IP addresses. This is coverage of
the specified names and IP seeds, not a guarantee of an exhaustive registry.

Tesseract and its English language data must be installed. The scraper reuses
three independent native Tesseract engines when a compatible shared library is
available. Each engine has a recognition deadline and clears image/adaptive state
between reads. CLI-only installations automatically use the existing pytesseract
path. Keep the OCR helper modules and `ito-digit-templates.npz` beside the scraper.

The glyph bank checks ambiguous five-digit results against image pixels. It
contains raster digits, not example answers, and requires no installed fonts at
runtime. A candidate replaces OCR only when its correlation score is at least
0.55 and improves the original answer by at least 0.02. These thresholds do not
guarantee accuracy on unseen challenges.

To rebuild the bank on Windows, run `python scripts/build_ito_templates.py` with
Pillow installed. The generator names its three source fonts and sizes explicitly.
Run checks with `python -m unittest discover -s tests -v`.

Local Windows / Python 3.12 / Tesseract 5.5.3 measurements on the same 40 labeled
images: the previous scraper took 68.7 seconds and launched 1,174 OCR processes,
matching 34 images. The updated scraper matched all 40; three instrumented runs
took 10.63, 11.67 and 11.57 seconds (median 11.57, approximately 5.9 times faster).
It requested 1,002 OCR views and launched no OCR subprocesses with the native
backend. These timings measure local recognition, not ITO network requests.

OCR validation failures and server rejections share five attempts per page.
Progress logs, failed images/JSON diagnostics, and manual entry remain available.
