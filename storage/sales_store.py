"""SQLite-backed sales transaction storage and CSV ingestion helpers."""
from __future__ import annotations

import csv
import hashlib
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from storage import sqlite_store


SALES_SCHEMA = """
CREATE TABLE IF NOT EXISTS sales_transactions (
    sale_line_id TEXT PRIMARY KEY,
    transaction_id TEXT,
    sku_id TEXT NOT NULL,
    quantity_sold REAL NOT NULL CHECK (quantity_sold > 0),
    unit TEXT NOT NULL DEFAULT 'pcs',
    unit_price REAL NOT NULL DEFAULT 0 CHECK (unit_price >= 0),
    total_amount REAL NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
    sold_at TEXT NOT NULL,
    festival_name TEXT,
    is_historical INTEGER NOT NULL DEFAULT 0 CHECK (is_historical IN (0, 1)),
    source_file TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sales_sku_date
    ON sales_transactions(sku_id, sold_at);
CREATE INDEX IF NOT EXISTS idx_sales_festival
    ON sales_transactions(festival_name, sold_at);
"""


class SalesDataError(ValueError):
    """Raised when a sales row is invalid."""


def initialize_sales_schema(db_path=None):
    """Create sales tables without changing existing inventory/PO tables."""
    path = sqlite_store.ensure_database(db_path=db_path)
    with sqlite_store.connect(path) as conn:
        conn.executescript(SALES_SCHEMA)
    return path


def _parse_date(value: str) -> str:
    raw = str(value or "").strip()
    if not raw:
        raise SalesDataError("sale_date is required")
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
            try:
                return datetime.strptime(raw, fmt).date().isoformat()
            except ValueError:
                pass
    raise SalesDataError(f"Invalid sale_date: {raw}")


def _number(value, field: str, *, allow_zero: bool = True) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SalesDataError(f"{field} must be numeric") from exc
    if not math.isfinite(number) or number < 0 or (not allow_zero and number <= 0):
        raise SalesDataError(f"{field} has an invalid value")
    return number


def _sale_id(row: dict, source_file: str, line_number: int) -> str:
    supplied = str(row.get("sale_line_id") or "").strip()
    if supplied:
        return supplied
    raw = "|".join([
        str(row.get("transaction_id") or ""),
        str(row.get("sku_id") or ""),
        str(row.get("sale_date") or row.get("sold_at") or ""),
        str(row.get("quantity_sold") or ""),
        source_file,
        str(line_number),
    ])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def import_sales_csv(
    csv_path: str | Path,
    *,
    is_historical: bool = False,
    festival_name: str | None = None,
    db_path=None,
) -> dict:
    """Import transaction-level sales rows idempotently from a CSV file.

    Required columns: sku_id, quantity_sold, sale_date.
    Optional: sale_line_id, transaction_id, unit, unit_price, total_amount,
    festival_name. Re-importing the same file does not duplicate its rows.
    """
    source = Path(csv_path).expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(source)
    path = initialize_sales_schema(db_path)
    inserted = skipped = 0
    errors: list[dict] = []
    now = datetime.now(timezone.utc).isoformat()

    with source.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        required = {"sku_id", "quantity_sold", "sale_date"}
        missing = required - set(reader.fieldnames or [])
        if missing:
            raise SalesDataError(f"Missing required columns: {', '.join(sorted(missing))}")

        with sqlite_store.transaction(path) as conn:
            for line_number, raw in enumerate(reader, start=2):
                row = {str(k).strip(): (v or "").strip() for k, v in raw.items() if k}
                try:
                    sku = row.get("sku_id", "").strip()
                    if not sku:
                        raise SalesDataError("sku_id is required")
                    qty = _number(row.get("quantity_sold"), "quantity_sold", allow_zero=False)
                    unit_price = _number(row.get("unit_price") or 0, "unit_price")
                    total = _number(row.get("total_amount") or qty * unit_price, "total_amount")
                    sold_at = _parse_date(row.get("sale_date") or row.get("sold_at"))
                    sale_id = _sale_id(row, str(source), line_number)
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO sales_transactions
                        (sale_line_id, transaction_id, sku_id, quantity_sold, unit,
                         unit_price, total_amount, sold_at, festival_name,
                         is_historical, source_file, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (sale_id, row.get("transaction_id") or None, sku, qty,
                         row.get("unit") or "pcs", unit_price, total, sold_at,
                         row.get("festival_name") or festival_name,
                         1 if is_historical else 0, str(source), now),
                    )
                    if cursor.rowcount:
                        inserted += 1
                    else:
                        skipped += 1
                except (SalesDataError, sqlite3.IntegrityError) as exc:
                    errors.append({"line": line_number, "error": str(exc)})
    return {"inserted": inserted, "skipped": skipped, "errors": errors, "database": str(path)}


def record_sale(
    sku_id: str,
    quantity_sold: float,
    *,
    sale_date: str | None = None,
    unit: str = "pcs",
    unit_price: float = 0,
    transaction_id: str | None = None,
    db_path=None,
) -> str:
    """Record one live POS/manual sale line and return its id."""
    path = initialize_sales_schema(db_path)
    qty = _number(quantity_sold, "quantity_sold", allow_zero=False)
    price = _number(unit_price, "unit_price")
    sold_at = _parse_date(sale_date or datetime.now().date().isoformat())
    now = datetime.now(timezone.utc).isoformat()
    raw_id = f"{transaction_id or ''}|{sku_id}|{sold_at}|{qty}|{now}"
    sale_id = hashlib.sha256(raw_id.encode("utf-8")).hexdigest()
    with sqlite_store.transaction(path) as conn:
        conn.execute(
            """INSERT INTO sales_transactions
            (sale_line_id, transaction_id, sku_id, quantity_sold, unit,
             unit_price, total_amount, sold_at, is_historical, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (sale_id, transaction_id, sku_id.strip(), qty, unit, price,
             round(qty * price, 2), sold_at, now),
        )
    return sale_id


def get_sales_rows(
    *,
    sku_id: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    historical: bool | None = None,
    db_path=None,
) -> list[dict]:
    """Return sales rows with optional product/date/history filters."""
    path = initialize_sales_schema(db_path)
    clauses, params = [], []
    if sku_id:
        clauses.append("sku_id = ?")
        params.append(sku_id)
    if start_date:
        clauses.append("sold_at >= ?")
        params.append(_parse_date(start_date))
    if end_date:
        clauses.append("sold_at <= ?")
        params.append(_parse_date(end_date))
    if historical is not None:
        clauses.append("is_historical = ?")
        params.append(1 if historical else 0)
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    with sqlite_store.connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM sales_transactions" + where + " ORDER BY sold_at, sku_id",
            params,
        ).fetchall()
    return [dict(row) for row in rows]
