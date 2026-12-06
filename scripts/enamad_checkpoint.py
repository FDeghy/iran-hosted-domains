"""Transactional, single-writer page checkpoints for the Enamad CSV export."""

import json
import sqlite3


class ExportCheckpoint:
    def __init__(self, output, start_page, max_pages, fields, source, *, restart=False,
                 allow_empty_pages=False):
        self.path = output.with_name(output.name + ".resume.sqlite3")
        self.start_page = start_page
        self.max_pages = max_pages
        self.fields = fields
        self.restart = restart
        self.allow_empty_pages = allow_empty_pages
        self.config = json.dumps({"version": 1, "output": str(output.resolve()),
                                  "start_page": start_page, "max_pages": max_pages,
                                  "fields": list(fields), "source": source}, sort_keys=True)
        self.database = None

    def __enter__(self):
        try:
            database = self.database = sqlite3.connect(self.path, timeout=0)
            # Retain this lock between page commits. A second scraper must not
            # share the checkpoint or replace the same output concurrently.
            database.execute("PRAGMA locking_mode=EXCLUSIVE")
            database.execute("PRAGMA synchronous=FULL")
            database.execute("BEGIN EXCLUSIVE")
            database.execute("CREATE TABLE IF NOT EXISTS state "
                             "(id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, "
                             "total INTEGER, completed INTEGER NOT NULL)")
            database.execute("CREATE TABLE IF NOT EXISTS pages "
                             "(page INTEGER PRIMARY KEY, rows TEXT NOT NULL)")
            state = database.execute("SELECT config, total, completed FROM state WHERE id=1").fetchone()
            if state is not None and (state[2] not in (0, 1) or (
                    state[1] is not None and (not isinstance(state[1], int)
                                              or state[1] < 1))):
                raise ValueError(f"Invalid Enamad checkpoint state: {self.path}")
            if state is None or self.restart or state[2]:
                database.execute("DELETE FROM pages")
                database.execute("DELETE FROM state")
                database.execute("INSERT INTO state VALUES (1, ?, NULL, 0)", (self.config,))
                self.total = None
            else:
                if state[0] != self.config:
                    raise ValueError(f"Enamad checkpoint options differ: {self.path}. "
                                     "Use the original range/output or --restart.")
                self.total = state[1]
            count, first, last = database.execute(
                "SELECT COUNT(*), MIN(page), MAX(page) FROM pages").fetchone()
            self.next_page = self.start_page + count
            if count and (first != self.start_page or last != self.next_page - 1
                          or self.total is None or last > self.last_page):
                raise ValueError(f"Invalid Enamad checkpoint page range: {self.path}")
            if not self.allow_empty_pages and self.empty_pages():
                raise ValueError(f"Enamad checkpoint contains confirmed-empty pages: {self.path}. "
                                 "Use --allow-empty-pages to continue or --restart to recheck them.")
            database.commit()
            return self
        except sqlite3.Error as error:
            self.close()
            if "locked" in str(error).lower() or "busy" in str(error).lower():
                raise ValueError(f"Enamad checkpoint is in use: {self.path}") from error
            raise ValueError(f"Invalid Enamad checkpoint {self.path}: {error}") from error
        except BaseException:
            self.close()
            raise

    @property
    def last_page(self):
        if self.total is None:
            return None
        return (self.total if self.max_pages is None else
                min(self.total, self.start_page + self.max_pages - 1))

    def save(self, page, total, rows):
        if page != self.next_page or not isinstance(total, int) or total < 1:
            raise ValueError(f"Invalid Enamad checkpoint update for page {page}")
        record_page = bool(rows) or (self.allow_empty_pages and page <= total)
        if (rows and page > total) or (not record_page and (page <= total or page == self.start_page)):
            raise ValueError(f"Invalid Enamad checkpoint rows for page {page}")
        # A shrinking directory may end before our durable prefix. Retain the
        # saved data and clamp the end to that prefix. An out-of-range empty
        # response updates only the boundary; opted-in in-range empty pages
        # are recorded explicitly using the existing checkpoint format.
        total = max(total, page - 1)
        # The data and its completed page number are one durable transaction.
        with self.database:
            if record_page:
                self.database.execute("INSERT INTO pages VALUES (?, ?)",
                                      (page, json.dumps(rows, ensure_ascii=False)))
            self.database.execute("UPDATE state SET total=? WHERE id=1", (total,))
        self.total = total
        if record_page:
            self.next_page += 1

    def empty_pages(self):
        return [page for page, in self.database.execute(
            "SELECT page FROM pages WHERE rows='[]' ORDER BY page")]

    def rows(self):
        for page, data in self.database.execute("SELECT page, rows FROM pages ORDER BY page"):
            try:
                rows = json.loads(data)
                if (not isinstance(rows, list) or (not rows and not self.allow_empty_pages) or any(
                        not isinstance(row, list) or len(row) != len(self.fields) for row in rows)):
                    raise ValueError("Invalid row layout")
            except ValueError as error:
                raise ValueError(f"Invalid Enamad checkpoint rows on page {page}") from error
            yield from rows

    def complete(self):
        # Mark done only after the final CSV has been flushed and replaced.
        # Keep the DB file so its lock cannot race with another process opening
        # it. The next run clears a completed checkpoint and starts fresh.
        with self.database:
            self.database.execute("UPDATE state SET completed=1 WHERE id=1")

    def close(self):
        if self.database is not None:
            self.database.close()
            self.database = None

    def __exit__(self, *args):
        self.close()
