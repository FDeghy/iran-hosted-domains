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

Page fetching defaults to eight concurrent workers, like the ITO scraper.
The first requested page discovers the total before the remaining pages are
scheduled. Every page owns a fresh session, cookie jar and CAPTCHA token.
At most `--workers` sessions are active and only a bounded window of pages is
queued. Results are written in page order even when requests finish out of
order. A changed page count aborts the export so the previous CSV is retained.
On failure, queued work is cancelled and running sessions close after their
current request (bounded by the 30-second request timeout).

Use `--workers 1` for sequential fetching. `--manual-captcha` automatically
uses one worker and prompts in the calling thread. Python callers supplying
their own session to `export_csv` retain sequential session reuse; pass `None`
to let the scraper create independent page sessions.

```powershell
python scripts/enamad-scraper/scrape_enamad.py --start-page 2 --max-pages 10 --workers 8 --output output/enamad-pages-2-11.csv
```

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

The publisher also accepts `--workers N` and forwards it to the scraper.

The publisher scrapes all pages, saves the root CSV, and pushes a commit containing only that file. Omit `--branch` to use the remote’s default branch. Pass `--max-pages N` to publish a limited export. A limited export replaces the published CSV with that batch.

If Git fails after the scrape, the root CSV remains available. Retry the push with `python scripts/enamad-scraper/publish_enamad.py --branch main --publish-only`.
