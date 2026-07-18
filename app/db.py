"""
Database connection management.

Uses SQLite for zero-setup portability (works for the assignment demo
and the test suite without any external services). The schema is plain
SQL (schema.sql) so porting to Postgres/MySQL for production is a
matter of swapping the connector and a few type declarations
(TEXT -> UUID/VARCHAR, REAL -> NUMERIC) -- see README "Trade-offs".
"""

import os
import sqlite3
from contextlib import contextmanager

SCHEMA_PATH = os.path.join(os.path.dirname(__file__), "schema.sql")


def get_connection(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, isolation_level=None)  # autocommit off; we manage txns
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    with open(SCHEMA_PATH, "r") as f:
        conn.executescript(f.read())


@contextmanager
def transaction(conn: sqlite3.Connection):
    """
    Explicit transaction context manager.

    All business operations that touch more than one row (e.g. mark a
    sale's advance as transferred AND write a ledger entry) run inside
    one of these so that a crash mid-operation can never leave the
    ledger and the sale table inconsistent.
    """
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
