"""Record full or partial supplier receipts and update inventory safely.

The current project uses CSV files as its local datastore. This module validates
all receipt lines before writing and uses temporary files for each CSV update.
For multi-user production deployments, migrate these transactions to SQLite or
PostgreSQL so inventory, PO, and receipt changes can share a database transaction.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import hashlib
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

import sys

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
import storelib
from storage import sqlite_store

PO_FIELDS = [
    "po_id", "po_date", "dealer_id", "sku_id", "quantity", "unit",
    "unit_price", "total_amount", "channel_dispatched", "dispatch_status",
    "received_quantity", "line_status",
]
MOVEMENT_FIELDS = [
    "movement_id", "receipt_id", "po_id", "received_at", "sku_id",
    "quantity", "unit", "previous_stock", "new_stock", "movement_type",
]


class ReceiptError(ValueError):
    """Raised when a goods receipt is invalid or cannot be applied."""


def _read_csv(path: Path) -> tuple[list[dict], list[str]]:
    if not path.exists() or path.stat().st_size == 0:
        return [], []
    with path.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        return list(reader), list(reader.fieldnames or [])


def _atomic_write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def record_receipt_csv(
    po_id: str,
    receipt_id: str,
    received_items: Mapping[str, float],
) -> dict:
    """Apply a receipt to an actually dispatched PO.

    Args:
        po_id: Existing purchase-order identifier.
        receipt_id: Unique supplier receipt / goods-received-note identifier.
        received_items: Mapping of canonical SKU IDs to quantities received now.

    A receipt_id is idempotent: re-submitting the same ID cannot add stock twice.
    Partial deliveries are supported; received quantity cannot exceed ordered
    quantity. Only PO rows with DISPATCHED or PARTIALLY_RECEIVED status qualify.
    """
    po_id = str(po_id or "").strip()
    receipt_id = str(receipt_id or "").strip()
    if not po_id:
        raise ReceiptError("po_id is required.")
    if not receipt_id:
        raise ReceiptError("receipt_id is required for idempotent processing.")
    if not isinstance(received_items, Mapping) or not received_items:
        raise ReceiptError("received_items must contain at least one SKU and quantity.")

    stock_path = storelib.data_path("inventory", "daily_stock.csv")
    po_path = storelib.data_path("orders", "po_log.csv")
    movement_path = storelib.data_path("inventory", "stock_movements.csv")
    receipt_path = storelib.data_path("orders", "receipt_log.csv")

    po_rows, _ = _read_csv(po_path)
    if not po_rows:
        raise ReceiptError("Purchase-order log is empty or missing.")

    receipt_rows, _ = _read_csv(receipt_path)
    payload_for_hash = json.dumps(
        sorted((str(storelib.norm_sku(str(sku))), float(qty)) for sku, qty in received_items.items()),
        separators=(",", ":"),
    )
    payload_hash = hashlib.sha256(payload_for_hash.encode("utf-8")).hexdigest()
    if any(row.get("receipt_id") == receipt_id for row in receipt_rows):
        existing = next(row for row in receipt_rows if row.get("receipt_id") == receipt_id)
        if existing.get("po_id") != po_id:
            raise ReceiptError("This receipt_id has already been used for a different PO.")
        if existing.get("payload_hash") and existing["payload_hash"] != payload_hash:
            raise ReceiptError("This receipt_id was already used with different quantities.")
        return {
            "status": "duplicate_ignored",
            "po_id": po_id,
            "receipt_id": receipt_id,
            "message": "Receipt was already processed; inventory was not changed again.",
        }

    po_lines = [row for row in po_rows if row.get("po_id") == po_id]
    if not po_lines:
        raise ReceiptError(f"Purchase order not found: {po_id}")

    statuses = {row.get("dispatch_status", "").upper() for row in po_lines}
    if not statuses.issubset({"DISPATCHED", "PARTIALLY_RECEIVED"}):
        raise ReceiptError(
            f"PO {po_id} is not eligible for receiving. Current status: {', '.join(sorted(statuses))}."
        )

    stock_rows, stock_fields = _read_csv(stock_path)
    if not stock_rows:
        raise ReceiptError("Inventory file is empty or missing.")
    stock_by_sku = {row.get("sku_id"): row for row in stock_rows}
    if len(stock_by_sku) != len(stock_rows):
        raise ReceiptError("Inventory contains duplicate SKU rows; resolve them before receiving.")

    normalized_received: dict[str, float] = {}
    for raw_sku, raw_qty in received_items.items():
        sku = storelib.norm_sku(str(raw_sku))
        try:
            qty = float(raw_qty)
        except (TypeError, ValueError):
            raise ReceiptError(f"Invalid received quantity for {raw_sku}.")
        if qty <= 0 or not __import__("math").isfinite(qty):
            raise ReceiptError(f"Received quantity for {raw_sku} must be a positive finite number.")
        if sku in normalized_received:
            raise ReceiptError(f"Duplicate SKU supplied in receipt: {sku}")
        normalized_received[sku] = qty

    po_line_by_sku = {}
    for row in po_lines:
        sku = row.get("sku_id", "")
        if sku in po_line_by_sku:
            raise ReceiptError(f"PO contains duplicate line for SKU {sku}; combine lines first.")
        po_line_by_sku[sku] = row

    # Validate every line and calculate the resulting stock before changing files.
    stock_updates = {}
    line_received_updates = {}
    now = datetime.now(timezone.utc).isoformat()
    movements = []
    for sku, qty in normalized_received.items():
        if sku not in po_line_by_sku:
            raise ReceiptError(f"SKU {sku} is not part of purchase order {po_id}.")
        if sku not in stock_by_sku:
            raise ReceiptError(f"SKU {sku} is missing from daily_stock.csv.")

        po_line = po_line_by_sku[sku]
        ordered = float(po_line.get("quantity") or 0)
        already_received = float(po_line.get("received_quantity") or 0)
        remaining = max(0.0, ordered - already_received)
        if qty > remaining + 1e-9:
            raise ReceiptError(
                f"Over-receipt for {sku}: trying to receive {qty}, only {remaining} remains."
            )

        stock_row = stock_by_sku[sku]
        previous = float(stock_row["current_stock"])
        updated = round(previous + qty, 3)
        stock_updates[sku] = updated
        line_received_updates[sku] = round(already_received + qty, 3)
        movements.append({
            "movement_id": f"MOV-{receipt_id}-{sku}",
            "receipt_id": receipt_id,
            "po_id": po_id,
            "received_at": now,
            "sku_id": sku,
            "quantity": qty,
            "unit": po_line.get("unit", stock_row.get("base_unit", "")),
            "previous_stock": previous,
            "new_stock": updated,
            "movement_type": "PURCHASE_RECEIPT",
        })

    for sku, updated in stock_updates.items():
        stock_by_sku[sku]["current_stock"] = updated

    for row in po_lines:
        sku = row.get("sku_id", "")
        row.setdefault("received_quantity", "0")
        row.setdefault("line_status", "OPEN")
        if sku in line_received_updates:
            row["received_quantity"] = line_received_updates[sku]
        ordered = float(row.get("quantity") or 0)
        received = float(row.get("received_quantity") or 0)
        row["line_status"] = "RECEIVED" if received >= ordered - 1e-9 else (
            "PARTIALLY_RECEIVED" if received > 0 else "OPEN"
        )

    all_received = all(
        float(row.get("received_quantity") or 0) >= float(row.get("quantity") or 0) - 1e-9
        for row in po_lines
    )
    new_po_status = "RECEIVED" if all_received else "PARTIALLY_RECEIVED"
    for row in po_lines:
        row["dispatch_status"] = new_po_status

    receipt_rows.append({
        "receipt_id": receipt_id,
        "po_id": po_id,
        "received_at": now,
        "sku_count": len(normalized_received),
        "status": "APPLIED",
        "payload_hash": payload_hash,
    })
    movement_rows, _ = _read_csv(movement_path)
    movement_rows.extend(movements)

    # All validation is complete. Each file replacement is atomic individually.
    _atomic_write_csv(stock_path, stock_rows, stock_fields or list(stock_rows[0].keys()))
    _atomic_write_csv(po_path, po_rows, PO_FIELDS)
    _atomic_write_csv(movement_path, movement_rows, MOVEMENT_FIELDS)
    _atomic_write_csv(
        receipt_path,
        receipt_rows,
        ["receipt_id", "po_id", "received_at", "sku_count", "status", "payload_hash"],
    )

    return {
        "status": new_po_status.lower(),
        "po_id": po_id,
        "receipt_id": receipt_id,
        "received_items": normalized_received,
        "stock_updates": stock_updates,
        "message": "Receipt recorded and inventory updated.",
    }


def record_receipt(
    po_id: str,
    receipt_id: str,
    received_items: Mapping[str, float],
) -> dict:
    """Record a receipt through SQLite, then refresh CSV interchange snapshots."""
    try:
        db_path = sqlite_store.ensure_database(data_root=storelib.DATA_ROOT)
        result = sqlite_store.record_receipt(po_id, receipt_id, received_items, db_path)
        from scripts.migrate_csv_sqlite import export_csv_data
        export_csv_data(data_root=storelib.DATA_ROOT, db_path=db_path)
        return result
    except sqlite_store.StorageError as exc:
        raise ReceiptError(str(exc)) from exc


def main() -> None:
    parser = argparse.ArgumentParser(description="Record received goods against a dispatched PO.")
    parser.add_argument("--po-id", required=True)
    parser.add_argument("--receipt-id", required=True)
    parser.add_argument(
        "--items-json",
        required=True,
        help="JSON object mapping SKU IDs to quantities, e.g. '{\"SKU-OIL-SUN-001\": 20}'",
    )
    args = parser.parse_args()
    try:
        items = json.loads(args.items_json)
        result = record_receipt(args.po_id, args.receipt_id, items)
        print(json.dumps(result, indent=2))
    except (ReceiptError, json.JSONDecodeError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
