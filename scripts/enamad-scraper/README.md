# Enamad scraper

Install the OCR dependencies and Tesseract 5 with English (`eng`) language data,
then run the scraper from the repository root. Add Tesseract to `PATH`; the
standard Windows `C:\Program Files\Tesseract-OCR` installation is also detected.

```powershell
python -m pip install -r scripts/enamad-scraper/requirements.txt
python scripts/enamad-scraper/scrape_enamad.py
```

By default the scraper exports the first page of the [Enamad directory](https://www.enamad.ir/DomainListForMIMT) to `enamad-websites.csv` in the repository root. The crawler reads the `domain_address` column. The CSV also contains the Persian business name, province, city, rating, and approval date.

Use `--all-pages` for a full local export, or `--start-page` and `--max-pages`
with a separate output path for individual batches. CAPTCHAs are recognized
automatically, including uppercase letters and digits. Unrecognized or rejected
answers trigger a fresh challenge, with at most five attempts per page. Each
answer uses the token belonging to its image. A failed scrape preserves the
previous CSV.

Each page's public rows and page number are saved together in a durable SQLite
checkpoint next to the destination: for `enamad-websites.csv`, the checkpoint is
`enamad-websites.csv.resume.sqlite3`. This uses Python's standard library and
needs no additional dependency. It also prevents two scrapers from writing the
same output concurrently.

Page fetching defaults to eight concurrent workers, like the ITO scraper.
The first requested page discovers the total before the remaining pages are
scheduled. Every page owns a fresh session, cookie jar and CAPTCHA token.
At most `--workers` sessions are active and only a bounded window of pages is
queued. Results are written in page order even when requests finish out of
order. Page-count changes are logged and scheduling follows the latest valid
response: growth adds pages and shrinkage stops unnecessary requests. An explicit
`--max-pages` limit is always respected. Already queued requests beyond a new end
are cancelled or ignored; their results are not added to the CSV.
On failure, queued work is cancelled and running sessions close after their
current request (bounded by the 30-second request timeout).

Use `--workers 1` for sequential fetching. `--manual-captcha` automatically
uses one worker and prompts in the calling thread. Python callers supplying
their own session to `export_csv` retain sequential session reuse; pass `None`
to let the scraper create independent page sessions.

```powershell
python scripts/enamad-scraper/scrape_enamad.py --start-page 2 --max-pages 10 --workers 8 --output output/enamad-pages-2-11.csv
```

### Resume after interruption

Rerun the same command after a crash, Ctrl+C, terminal closure or network/server
failure. The scraper resumes at the first page after the committed contiguous
prefix; it does not append the same checkpoint page twice. Out-of-order worker results that had
not yet been committed are fetched again. The log prints `Enamad page N saved;
next page: N+1` only after that page's transaction commits. CAPTCHA-attempt log
lines indicate requests in progress, not saved pages.

Keep the output path, `--start-page`, and `--max-pages`/`--all-pages` settings
unchanged when resuming. `--workers` and manual/automatic recognition may change.
The directory's total page count may change during a run or between attempts.
This does not require `--restart`: the scraper retains committed pages, updates
the checkpoint estimate and continues. If the next page is now beyond the
directory end, a successful empty response finishes the export while retaining
saved rows. Empty/malformed responses within the reported range are retried;
they are never treated as a successful end of the directory.
Existing checkpoints from earlier versions can be resumed with the same command.
Use `--restart` only to explicitly discard progress and start a fresh export.

Enamad provides live page-based listings rather than an immutable snapshot.
Listings can move between pages while the export runs, so count adaptation
cannot guarantee a point-in-time snapshot. Previously saved rows are retained
even if the directory later shrinks.

```powershell
# Initial run and resume use exactly the same command.
python scripts/enamad-scraper/scrape_enamad.py --all-pages --workers 8
# Resume with less server load, keeping the same range and output.
python scripts/enamad-scraper/scrape_enamad.py --all-pages --workers 2
# Explicitly discard unfinished progress and start over.
python scripts/enamad-scraper/scrape_enamad.py --all-pages --restart
```

The final CSV is rebuilt from the checkpoint only after all requested pages are
saved, then flushed and atomically replaced. An error during finalization can
also be resumed without refetching the pages. A completed checkpoint stays next
to the CSV (and is ignored by Git); the next normal invocation clears its saved
pages and starts a fresh scrape. Never delete or copy a checkpoint while its
scraper is running. Keep an unfinished checkpoint to retain progress. Progress
from older versions that deleted their temporary CSV cannot be reconstructed.

### Temporary server failures

Timeouts, connection failures, HTTP 408/429/5xx, empty/non-JSON API responses,
and unusable JSON responses retry the whole page up to three times (four
attempts in total). The latter includes missing/invalid page counts, malformed
listing rows, and incomplete or invalidly encoded CAPTCHA challenges. A page
count must still be a positive integer; a bad value is not replaced with the
cached count and cannot advance the checkpoint. Errors include the actual
`getDomainList.page` value and its type to distinguish missing, null, zero, and
malformed responses.
Each retry opens a new session and obtains fresh CAPTCHA tokens. Backoff starts
at 2, 4 and 8 seconds, honoring a longer `Retry-After` delay when present. Ctrl+C
or worker cancellation interrupts backoff. Other HTTP errors, explicit server
rejections and local OCR/configuration errors stop immediately. A server
response that remains malformed after four attempts also stops; it keeps the checkpoint and identifies
the actual page, endpoint/status when available, and attempt count in the error.
By default, it never skips a failed page to publish an incomplete export.

### Persistently empty pages inside the directory

The live server can return a successful `result=1` response with an empty
`applicantDomainsList` for a page inside its reported range, while neighboring
pages contain listings. This was observed on page 7529: pages 7528 and 7530 had
30 rows each, but 7529 was empty even with fresh sessions and no-cache requests.
That is not a reliable end-of-directory signal, and the scraper cannot recover
records the server does not return.

The default remains strict: retry four times, keep progress and stop. If you
accept an export with such server-empty pages, add `--allow-empty-pages` to the
same scraper or publisher command. Keep the existing checkpoint and range;
`--restart` is not needed.

```powershell
python scripts/enamad-scraper/publish_enamad.py --workers 8 --allow-empty-pages
# Or scrape without publishing:
python scripts/enamad-scraper/scrape_enamad.py --all-pages --workers 8 --allow-empty-pages
```

With this option, a page must return a valid, successful empty list in **all
four attempts**, each using a fresh session in CLI mode. The scraper then logs
a warning, records that page as `[]` in the checkpoint, advances to the next
page and continues. It does not interpret it as the end or invent CSV rows.
If the page returns listings during the retries, those rows are saved normally.
Malformed metadata, missing lists, failed requests, or mixed error/empty results
are never accepted by this option.

A warning at finalization lists the confirmed-empty page numbers; they remain
auditable in the checkpoint's `pages` table where `rows='[]'`. These pages may
represent missing server data, so this option explicitly allows publishing a
potentially incomplete export. Resuming an unfinished checkpoint containing
confirmed-empty pages requires the same opt-in. A completed checkpoint is still
reset on the next fresh scrape; preserve a copy if you need its audit history.
An entirely empty export never replaces the previous CSV. To recheck recorded
empty pages with strict validation, start a fresh run with `--restart`.

### Recognition

The fast path matches the five glyph cells in the observed 90x40 layout against
the bundled `scripts/enamad-glyph-templates.npz`. The bank is loaded once and
covers `0-9` and `A-Z`. Matching ignores the two erased horizontal rows but
preserves the center pixels that distinguish `O` from `0` and the descender of
`Q`. It decodes bytes directly in memory and performs no subprocess or temporary
file operations. Keep the shared OCR modules in the parent `scripts` directory when
running this scraper.

If the layout changes or a match is uncertain, it tries three bounded Tesseract
passes after thresholding and closing the gaps. It reuses ITO's thread-local
native engine with a separate alphabet; installations without a compatible
Tesseract library use the command-line fallback. Changed fonts or layouts can
still reduce accuracy; server rejection remains authoritative.

For manual entry, use `--manual-captcha`. This mode needs only the root
`requirements.txt` dependencies and an interactive terminal. Open the image at
the path printed by the scraper and enter its text.

```powershell
python scripts/enamad-scraper/scrape_enamad.py --manual-captcha
python -m unittest discover -s tests -p test_enamad_captcha.py
python -m scripts.build_enamad_templates
```

The rebuild command uses only the labeled training images. The separate
validation images exercise recognition without permitting a Tesseract fallback.
See `tests/fixtures/enamad-captchas/README.md` for sample provenance.

## Publishing

Run the publisher with Git credentials that can push to `origin`. It invokes the
scraper with automatic CAPTCHA recognition.

```powershell
python scripts/enamad-scraper/publish_enamad.py --branch main
```

The publisher also accepts `--workers N`, `--restart` and `--allow-empty-pages` and forwards them to the
scraper. Rerunning the same publisher command resumes its unfinished scrape
automatically; it only publishes after the full requested export succeeds.

The publisher scrapes all pages, saves the root CSV, and pushes a commit containing only that file. Omit `--branch` to use the remote’s default branch. Pass `--max-pages N` to publish a limited export. A limited export replaces the published CSV with that batch.

If Git fails after the scrape, the root CSV remains available. Retry the push with `python scripts/enamad-scraper/publish_enamad.py --branch main --publish-only`.
