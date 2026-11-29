"""SQLite schema and connection helpers."""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS trials (
    trial_id        TEXT PRIMARY KEY,
    test_string_id  TEXT NOT NULL,
    test_rated_kw   REAL NOT NULL,
    before_date     TEXT NOT NULL,
    after_date      TEXT NOT NULL,
    group_size      INTEGER NOT NULL,
    min_pairs       INTEGER NOT NULL,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    CHECK (before_date < after_date),
    CHECK (min_pairs >= 1 AND min_pairs <= 96),
    CHECK (group_size >= 1),
    CHECK (test_rated_kw > 0)
);

CREATE TABLE IF NOT EXISTS candidates (
    trial_id        TEXT NOT NULL REFERENCES trials(trial_id) ON DELETE CASCADE,
    string_id       TEXT NOT NULL,
    rated_kw        REAL NOT NULL,
    PRIMARY KEY (trial_id, string_id),
    CHECK (rated_kw > 0)
);

CREATE TABLE IF NOT EXISTS cleanings (
    cleaning_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    string_id     TEXT NOT NULL,
    cleaned_date  TEXT NOT NULL,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (string_id, cleaned_date)
);

CREATE TABLE IF NOT EXISTS readings (
    reading_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    string_id      TEXT NOT NULL,
    reading_date   TEXT NOT NULL,
    quarter_index  INTEGER NOT NULL,
    energy_kwh     REAL NOT NULL,
    reported_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    UNIQUE (string_id, reading_date, quarter_index),
    CHECK (quarter_index >= 0 AND quarter_index < 96),
    CHECK (energy_kwh >= 0)
);

CREATE TABLE IF NOT EXISTS reports (
    report_id          TEXT PRIMARY KEY,
    trial_id           TEXT NOT NULL REFERENCES trials(trial_id) ON DELETE CASCADE,
    inputs_fingerprint TEXT NOT NULL,
    payload            TEXT NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    published_at       TEXT,
    invalidated_at     TEXT
);

CREATE INDEX IF NOT EXISTS idx_cleanings_string ON cleanings(string_id, cleaned_date);
CREATE INDEX IF NOT EXISTS idx_readings_string ON readings(string_id, reading_date);
CREATE INDEX IF NOT EXISTS idx_reports_trial ON reports(trial_id, created_at);
"""


def db_path() -> Path:
    return Path(os.environ.get("PV_DB_PATH", "data/pv.db"))


def connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
