"""Parse and validate sample statement files before accessing the ledger."""

import csv
import io
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal


HEADER = ("reference", "date", "amount", "description")
MAX_BYTES = 128 * 1024
MAX_ROWS = 1_000
REFERENCE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
AMOUNT = re.compile(r"-?[0-9]{1,10}(?:\.[0-9]{1,2})?")


@dataclass(frozen=True, slots=True)
class Entry:
    reference: str
    posted_on: str
    amount_cents: int
    description: str


class InvalidStatement(ValueError):
    def __init__(self, *errors: str) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def parse_statement(raw: bytes) -> tuple[Entry, ...]:
    if len(raw) > MAX_BYTES:
        raise InvalidStatement("CSV exceeds the 128 KiB limit")

    try:
        data = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidStatement("CSV must be encoded as UTF-8") from exc

    reader = csv.reader(io.StringIO(data, newline=""), strict=True)
    entries: list[Entry] = []
    errors: list[str] = []
    references: set[str] = set()

    try:
        if tuple(next(reader, ())) != HEADER:
            raise InvalidStatement(f"Expected header: {','.join(HEADER)}")

        for number, row in enumerate(reader, 1):
            if number > MAX_ROWS:
                raise InvalidStatement(f"CSV exceeds {MAX_ROWS} records")
            try:
                entry = _entry(row)
                if entry.reference in references:
                    raise ValueError("repeated reference in the same file")
            except ValueError as exc:
                errors.append(f"Record {number}: {exc}")
                continue
            references.add(entry.reference)
            entries.append(entry)
    except csv.Error as exc:
        raise InvalidStatement(f"Malformed CSV near line {reader.line_num}") from exc

    if errors:
        raise InvalidStatement(*errors)
    if not entries:
        raise InvalidStatement("CSV must contain at least one record")
    return tuple(entries)


def _entry(row: list[str]) -> Entry:
    if len(row) != len(HEADER):
        raise ValueError("expected four columns")
    reference, posted_on, amount, description = (field.strip() for field in row)
    if not REFERENCE.fullmatch(reference):
        raise ValueError("invalid reference")
    try:
        if not DATE.fullmatch(posted_on):
            raise ValueError()
        date.fromisoformat(posted_on)
    except ValueError as exc:
        raise ValueError("expected a valid date in YYYY-MM-DD format") from exc
    if not AMOUNT.fullmatch(amount):
        raise ValueError("expected a signed USD amount with at most two decimals")
    cents = int(Decimal(amount) * 100)
    if cents == 0:
        raise ValueError("amount must be nonzero")
    if not 1 <= len(description) <= 120 or not description.isprintable():
        raise ValueError("description must contain 1–120 printable characters")
    return Entry(reference, posted_on, cents, description)
