"""Command-line importer for historical or daily POS sales CSV files."""
from __future__ import annotations

import argparse
import json

from storage.sales_store import import_sales_csv


def main():
    parser = argparse.ArgumentParser(description="Import sales transactions into SQLite.")
    parser.add_argument("csv_file", help="Path to the sales CSV file")
    parser.add_argument("--historical", action="store_true", help="Mark rows as historical sales")
    parser.add_argument("--festival", help="Festival name to associate with every imported row")
    args = parser.parse_args()
    result = import_sales_csv(
        args.csv_file,
        is_historical=args.historical,
        festival_name=args.festival,
    )
    print(json.dumps(result, indent=2))
    if result["errors"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
