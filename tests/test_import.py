import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from statement_import.csv_input import InvalidStatement, parse_statement
from statement_import.service import (
    Decision,
    Receipt,
    ReferenceConflict,
    RequestKeyConflict,
    StalePreview,
    StatementImporter,
)


def statement(*records: str) -> bytes:
    return ("reference,date,amount,description\n" + "\n".join(records) + "\n").encode()


ROW = "event-001,2026-01-08,-12.50,Sample supplies"
SECOND_ROW = "event-002,2026-01-08,-12.50,Sample supplies"
FILE = statement(ROW, SECOND_ROW)


class ParsingTests(unittest.TestCase):
    def test_utf8_bom_and_windows_newlines_preserve_entries(self):
        windows_file = b"\xef\xbb\xbf" + FILE.replace(b"\n", b"\r\n")
        self.assertEqual(parse_statement(FILE), parse_statement(windows_file))
        self.assertEqual([entry.amount_cents for entry in parse_statement(FILE)], [-1250, -1250])

    def test_invalid_rows_report_record_numbers(self):
        raw = statement(
            "event-001,2026-02-30,4.00,Sample credit",
            "event-002,2026-01-08,1.234,Sample expense",
        )
        with self.assertRaises(InvalidStatement) as error:
            parse_statement(raw)
        self.assertEqual(len(error.exception.errors), 2)
        self.assertTrue(error.exception.errors[0].startswith("Record 1:"))
        self.assertTrue(error.exception.errors[1].startswith("Record 2:"))

    def test_repeated_reference_in_one_file_is_invalid(self):
        with self.assertRaisesRegex(InvalidStatement, "repeated reference"):
            parse_statement(statement(ROW, ROW))


class ImportTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / "test.sqlite3"
        self.importer = StatementImporter(self.database)

    def token(self, raw=FILE, account="demo"):
        token = self.importer.preview(account, raw).token
        self.assertIsNotNone(token)
        return token

    def count_rows(self, table):
        with closing(sqlite3.connect(self.database)) as connection:
            queries = {
                "ledger": "SELECT COUNT(*) FROM ledger_entry",
                "receipts": "SELECT COUNT(*) FROM import_receipt",
            }
            return connection.execute(queries[table]).fetchone()[0]

    def test_preview_keeps_identical_purchases_with_different_references(self):
        preview = self.importer.preview("demo", FILE)
        self.assertEqual([row.decision for row in preview.rows], [Decision.INSERT] * 2)
        self.assertEqual(self.count_rows("ledger"), 0)
        self.assertEqual(self.count_rows("receipts"), 0)
        self.assertEqual(self.importer.commit("demo", FILE, "batch-1", preview.token), Receipt(2, 0))
        self.assertEqual(self.count_rows("ledger"), 2)

    def test_identical_retry_returns_the_original_receipt(self):
        token = self.token()
        self.importer.commit("demo", FILE, "batch-1", token)
        self.assertEqual(
            self.importer.commit("demo", FILE, "batch-1", token), Receipt(2, 0, replayed=True)
        )
        self.assertEqual(self.count_rows("receipts"), 1)
        self.assertEqual(self.count_rows("ledger"), 2)

    def test_same_request_key_with_different_payload_is_rejected(self):
        self.importer.commit("demo", FILE, "batch-1", self.token())
        with self.assertRaises(RequestKeyConflict):
            self.importer.commit("demo", statement(ROW), "batch-1", "ignored")
        self.assertEqual(self.count_rows("ledger"), 2)

    def test_stale_preview_requires_a_new_review(self):
        token = self.token()
        subset = statement(ROW)
        self.importer.commit("demo", subset, "batch-0", self.token(subset))
        with self.assertRaises(StalePreview):
            self.importer.commit("demo", FILE, "batch-1", token)
        review = self.importer.preview("demo", FILE)
        self.assertEqual([row.decision for row in review.rows], [Decision.UNCHANGED, Decision.INSERT])
        self.assertEqual(self.importer.commit("demo", FILE, "batch-1", review.token), Receipt(1, 1))

    def test_conflicting_reference_blocks_the_entire_batch(self):
        self.importer.commit("demo", FILE, "batch-1", self.token())
        conflict = statement(ROW.replace("-12.50", "-13.00"), "event-003,2026-01-08,4.00,Refund")
        review = self.importer.preview("demo", conflict)
        self.assertIsNone(review.token)
        self.assertEqual(review.rows[0].decision, Decision.CONFLICT)
        self.assertEqual(review.rows[0].existing.amount_cents, -1250)
        with self.assertRaises(ReferenceConflict):
            self.importer.commit("demo", conflict, "batch-2", "ignored")
        self.assertEqual(self.count_rows("ledger"), 2)
        self.assertEqual(self.count_rows("receipts"), 1)

    def test_account_scopes_the_reference_request_key_and_token(self):
        primary_token = self.token()
        other_token = self.token(account="other")
        self.assertNotEqual(primary_token, other_token)
        self.importer.commit("demo", FILE, "batch-1", primary_token)
        self.importer.commit("other", FILE, "batch-1", other_token)
        self.assertEqual(self.count_rows("ledger"), 4)
        self.assertEqual(self.count_rows("receipts"), 2)

    def test_insert_failure_rolls_back_entries_and_receipt(self):
        with closing(sqlite3.connect(self.database)) as connection:
            connection.executescript("""
                CREATE TRIGGER simulate_write_failure BEFORE INSERT ON ledger_entry
                WHEN NEW.reference = 'event-002'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated write failure');
                END;
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "simulated write failure"):
            self.importer.commit("demo", FILE, "batch-1", self.token())
        self.assertEqual(self.count_rows("ledger"), 0)
        self.assertEqual(self.count_rows("receipts"), 0)

    def test_concurrent_requests_with_one_key_write_a_single_batch(self):
        token = self.token()
        barrier = Barrier(2, timeout=5)

        def submit():
            barrier.wait()
            return self.importer.commit("demo", FILE, "batch-1", token)

        with ThreadPoolExecutor(max_workers=2) as workers:
            a, b = (workers.submit(submit) for _ in range(2))
            results = (a.result(timeout=10), b.result(timeout=10))
        self.assertCountEqual(results, [Receipt(2, 0), Receipt(2, 0, replayed=True)])
        self.assertEqual(self.count_rows("ledger"), 2)
        self.assertEqual(self.count_rows("receipts"), 1)


if __name__ == "__main__":
    unittest.main()
