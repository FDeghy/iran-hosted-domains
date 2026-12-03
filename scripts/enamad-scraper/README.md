# Enamad scraper

Run these commands from the repository root.

```powershell
python -m pip install -r requirements.txt
python scripts/enamad-scraper/scrape_enamad.py
```

The scraper exports the first page of the [Enamad directory](https://www.enamad.ir/DomainListForMIMT) to `enamad-websites.csv` in the repository root. The crawler reads its `domain_address` column.

Use `--all-pages` for the full directory. When Enamad requests a CAPTCHA, open the image printed in the terminal and enter the code. A rejected answer starts a fresh challenge, with up to five attempts per page. The scraper replaces its destination only after a successful export.

To export a specific batch to a separate file, run:

```powershell
python scripts/enamad-scraper/scrape_enamad.py --start-page 2 --max-pages 3 --output output/enamad-pages-2-4.csv
```

## Publishing

The publisher requires an interactive terminal and Git credentials with push access to `origin`.

```powershell
python scripts/enamad-scraper/publish_enamad.py --branch main
```

The publisher exports the full directory, then pushes a commit containing only the root CSV. Omit `--branch` to use the remote’s default branch. Pass `--max-pages N` to replace the CSV with a limited export. If the push fails after a successful scrape, retry with `--publish-only` to reuse the saved CSV.
