"""SQLite storage. One file (jobs.db) holds the saved searches, every job ever
found, which search found it in which run, and your applied/rejected marks."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id          INTEGER PRIMARY KEY,
    query       TEXT NOT NULL,
    time_window TEXT NOT NULL DEFAULT 'd',
    enabled     INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'manual'   -- 'manual' (typed) or 'builder' (generated)
);
CREATE TABLE IF NOT EXISTS settings (           -- small key/value store (search builder lists)
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    key               TEXT PRIMARY KEY,   -- canonical dedupe key, e.g. ashby:zapier:<uuid>
    url               TEXT NOT NULL,      -- link to the posting
    title             TEXT NOT NULL,
    company           TEXT NOT NULL,
    board             TEXT NOT NULL,
    snippet           TEXT,
    google_age        TEXT,               -- e.g. "11 hours ago", as the search engine reported it
    status            TEXT NOT NULL DEFAULT 'open'
                      CHECK (status IN ('open', 'applied', 'rejected')),
    first_seen        TEXT NOT NULL,
    last_seen         TEXT NOT NULL,
    first_run_id      INTEGER,
    status_changed_at TEXT,
    company_slug      TEXT NOT NULL DEFAULT '',   -- for matching redirect-link copies
    title_slug        TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS runs (
    id            INTEGER PRIMARY KEY,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    searches_run  INTEGER DEFAULT 0,
    raw_results   INTEGER DEFAULT 0,
    skipped       INTEGER DEFAULT 0,
    errors        TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS matches (
    job_key   TEXT NOT NULL REFERENCES jobs(key),
    search_id INTEGER NOT NULL,
    run_id    INTEGER NOT NULL REFERENCES runs(id),
    PRIMARY KEY (job_key, search_id, run_id)
);
CREATE TABLE IF NOT EXISTS fetches (       -- raw results per search call, reused as a cache
    id          INTEGER PRIMARY KEY,
    query       TEXT NOT NULL,
    time_window TEXT NOT NULL,
    signature   TEXT NOT NULL,              -- provider settings (country, pages) at fetch time
    fetched_at  TEXT NOT NULL,
    results     TEXT NOT NULL               -- JSON list
);
CREATE INDEX IF NOT EXISTS idx_fetches_lookup ON fetches(query, time_window, signature, fetched_at);
CREATE TABLE IF NOT EXISTS search_done (     -- a search ran to its last page in a run
    search_id INTEGER NOT NULL,
    run_id    INTEGER NOT NULL,
    done_at   TEXT NOT NULL,
    PRIMARY KEY (search_id, run_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_matches_run ON matches(run_id);
"""

def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that newer versions need to a database made by an older one."""
    from .dedupe import board_and_company, title_slug
    if "source" not in {r[1] for r in conn.execute("PRAGMA table_info(searches)")}:
        conn.execute("ALTER TABLE searches ADD COLUMN source TEXT NOT NULL DEFAULT 'manual'")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}
    for col in ("company_slug", "title_slug"):
        if col not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
    for row in conn.execute("SELECT key, title FROM jobs WHERE title_slug = ''").fetchall():
        _, company = board_and_company(row[0])
        conn.execute("UPDATE jobs SET company_slug=?, title_slug=? WHERE key=?",
                     (company, title_slug(row[1], company), row[0]))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_match ON jobs(board, title_slug)")


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.commit()
    return conn
