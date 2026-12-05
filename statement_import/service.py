"""Preview statements and commit one reviewed plan atomically."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from .csv_input import Entry, parse_statement


SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_entry (
    account TEXT NOT NULL,
    reference TEXT NOT NULL,
    posted_on TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents != 0),
    description TEXT NOT NULL,
    PRIMARY KEY (account, reference)
);
CREATE TABLE IF NOT EXISTS import_receipt (
    account TEXT NOT NULL,
    request_key TEXT NOT NULL,
    payload_digest TEXT NOT NULL,
    inserted INTEGER NOT NULL,
    unchanged INTEGER NOT NULL,
    PRIMARY KEY (account, request_key)
);
"""
SAFE_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class Decision(StrEnum):
    INSERT = "insert"
    UNCHANGED = "unchanged"
    CONFLICT = "conflict"


@dataclass(frozen=True, slots=True)
class ReviewRow:
    entry: Entry
    decision: Decision
    existing: Entry | None


@dataclass(frozen=True, slots=True)
class Preview:
    rows: tuple[ReviewRow, ...]
    token: str | None


@dataclass(frozen=True, slots=True)
class Receipt:
    inserted: int
    unchanged: int
    replayed: bool = False


class StalePreview(ValueError):
    """The approved file or a referenced ledger entry changed."""


class ReferenceConflict(ValueError):
    """A ledger reference already exists with different details."""


class RequestKeyConflict(ValueError):
    """A completed request key was reused with different input."""


class StatementImporter:
    def __init__(self, database: str | Path) -> None:
        self.database = database
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)

    def preview(self, account: str, raw: bytes) -> Preview:
        _validate_label(account, "account")
        entries = parse_statement(raw)
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            return _preview(account, _review_rows(db, account, entries))

    def commit(self, account: str, raw: bytes, request_key: str, token: str) -> Receipt:
        _validate_label(account, "account")
        _validate_label(request_key, "request key")
        entries = parse_statement(raw)
        payload_digest = _digest([asdict(entry) for entry in entries])

        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT payload_digest, inserted, unchanged FROM import_receipt "
                "WHERE account = ? AND request_key = ?",
                (account, request_key),
            ).fetchone()
            if prior is not None:
                if prior[0] != payload_digest:
                    raise RequestKeyConflict("Request key already used for a different file")
                return Receipt(prior[1], prior[2], replayed=True)

            review = _preview(account, _review_rows(db, account, entries))
            if review.token is None:
                raise ReferenceConflict("Existing ledger entries disagree with this file")
            if token != review.token:
                raise StalePreview("File or ledger changed after preview. Run preview again.")

            pending = [row.entry for row in review.rows if row.decision == Decision.INSERT]
            db.executemany(
                "INSERT INTO ledger_entry (account, reference, posted_on, amount_cents, description) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (account, entry.reference, entry.posted_on, entry.amount_cents, entry.description)
                    for entry in pending
                ],
            )
            receipt = Receipt(inserted=len(pending), unchanged=len(entries) - len(pending))
            db.execute(
                "INSERT INTO import_receipt (account, request_key, payload_digest, inserted, unchanged) "
                "VALUES (?, ?, ?, ?, ?)",
                (account, request_key, payload_digest, receipt.inserted, receipt.unchanged),
            )
            return receipt

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.database, timeout=5)


def _review_rows(
    db: sqlite3.Connection, account: str, entries: tuple[Entry, ...]
) -> tuple[ReviewRow, ...]:
    rows = []
    for entry in entries:
        match = db.execute(
            "SELECT reference, posted_on, amount_cents, description FROM ledger_entry "
            "WHERE account = ? AND reference = ?",
            (account, entry.reference),
        ).fetchone()
        existing = Entry(*match) if match else None
        if existing is None:
            decision = Decision.INSERT
        elif existing == entry:
            decision = Decision.UNCHANGED
        else:
            decision = Decision.CONFLICT
        rows.append(ReviewRow(entry, decision, existing))
    return tuple(rows)


def _preview(account: str, rows: tuple[ReviewRow, ...]) -> Preview:
    if any(row.decision == Decision.CONFLICT for row in rows):
        return Preview(rows, token=None)
    return Preview(rows, token=_digest([1, account, [asdict(row) for row in rows]]))


def _digest(data: object) -> str:
    canonical = json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validate_label(value: str, field: str) -> None:
    if not SAFE_LABEL.fullmatch(value):
        raise ValueError(f"Invalid {field}. Use 1–64 letters, digits, dots, dashes or underscores.")
