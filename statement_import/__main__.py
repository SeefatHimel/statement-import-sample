"""Run the preview and commit workflow from a terminal."""

import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path

from .csv_input import MAX_BYTES, InvalidStatement
from .service import StatementImporter


def main() -> int:
    parser = argparse.ArgumentParser(description="Preview and import a synthetic USD statement")
    parser.add_argument("--db", type=Path, required=True, help="Path to a local SQLite database")
    commands = parser.add_subparsers(dest="command", required=True)

    for name in ("preview", "commit"):
        command = commands.add_parser(name)
        command.add_argument("--account", required=True)
        command.add_argument("file", type=Path)
        if name == "commit":
            command.add_argument("--token", required=True, help="Token from the reviewed preview")
            command.add_argument("--request-key", required=True, help="Reuse this key on retries")

    args = parser.parse_args()
    try:
        with args.file.open("rb") as file:
            raw = file.read(MAX_BYTES + 1)
        importer = StatementImporter(args.db)
        if args.command == "preview":
            review = importer.preview(args.account, raw)
            print(json.dumps(asdict(review), indent=2))
            return 0 if review.token else 2
        receipt = importer.commit(args.account, raw, args.request_key, args.token)
        print(json.dumps(asdict(receipt), indent=2))
        return 0
    except InvalidStatement as exc:
        print(json.dumps({"error": "InvalidStatement", "details": exc.errors}), file=sys.stderr)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
