# Statement Import Sample

A Python and SQLite portfolio demonstration of a transaction import workflow. Preview a CSV, review how each row will affect the ledger, and confirm the reviewed plan. If the client retries after a successful write, the original receipt comes back and the ledger stays consistent.

This standalone implementation draws on a bulk-import problem from a personal finance project. The code and fixtures were created for this sample. All transactions in `examples/statement.csv` are synthetic.

## Run it

Requirements: Python 3.11 or newer. The sample uses the standard library.

```bash
scratch=$(mktemp -d)
python3 -m statement_import --db "$scratch/ledger.sqlite3" \
  preview --account demo examples/statement.csv > "$scratch/preview.json"
cat "$scratch/preview.json"

token=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["token"])' "$scratch/preview.json")
python3 -m statement_import --db "$scratch/ledger.sqlite3" \
  commit --account demo --request-key sample-batch --token "$token" examples/statement.csv

# Simulate retrying after a lost response.
python3 -m statement_import --db "$scratch/ledger.sqlite3" \
  commit --account demo --request-key sample-batch --token "$token" examples/statement.csv

python3 -m unittest discover -s tests -v
```

The first commit reports `{"inserted": 3, "unchanged": 0, "replayed": false}`. The retry reports the same counts with `replayed` set to `true`. The two identical-looking expenses have distinct references and both are inserted.

## What to review

| File | Responsibility |
| --- | --- |
| [`csv_input.py`](statement_import/csv_input.py) | Validate a bounded CSV input and represent USD amounts as integer cents. |
| [`service.py`](statement_import/service.py) | Compare incoming references against the ledger, validate the preview token, and commit entries with a receipt. |
| [`test_import.py`](tests/test_import.py) | Test duplicate decisions, stale previews, request replay, writer concurrency, and rollback. |

### Engineering decisions

- **Identity.** The source reference and sample account identify a ledger entry. A matching reference and identical fields are classified as `unchanged`. A matching reference with different fields blocks the whole file so a reviewer can resolve it. Equal amounts and dates with distinct references represent distinct entries.
- **Review.** The preview token fingerprints the parsed rows, their planned changes, and the referenced ledger entries. Commit takes SQLite’s writer lock and recalculates the plan. Any change to that plan requires a fresh preview. A preview may initialize the database schema. It creates zero entries and receipts.
- **Retry.** The `(account, request_key)` receipt is recorded in the same transaction as ledger writes. A matching request returns the previous receipt even if its preview is now stale. A different payload with the same request key reports a conflict. Two simultaneous requests with the same key still write one batch.

### Extending the design

This is a local CLI for a single currency and source references that already exist upstream. The account label scopes data in the sample. A hosted version would derive it from the authenticated user, authorize each operation, and use a transaction strategy suited to the database. Keeping the database transaction in the service lets the CSV parser and CLI remain independently testable.
