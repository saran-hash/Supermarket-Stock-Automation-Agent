"""Transactional SQLite storage for inventory, purchase orders, and receipts.

SQLite is part of Python's standard library. Every write workflow uses an
IMMEDIATE transaction so competing writers serialize before reading stock.
CSV files remain import/export and audit interchange formats.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Mapping


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_ROOT = Path(os.getenv("STORE_DATA_ROOT", REPO_ROOT / "data")).resolve()
DEFAULT_DB_PATH = Path(os.getenv("STORE_DB_PATH", DEFAULT_DATA_ROOT / "supermarket.db")).resolve()


SCHEMA = """
CREATE TABLE IF NOT EXISTS suppliers (
    supplier_id TEXT PRIMARY KEY,
    supplier_name TEXT NOT NULL,
    contact_person TEXT,
    preferred_channel TEXT,
    phone_whatsapp TEXT,
    email TEXT,
    payment_terms TEXT,
    rating REAL
);
CREATE TABLE IF NOT EXISTS products (
    sku_id TEXT PRIMARY KEY,
    product_name TEXT NOT NULL,
    category TEXT,
    base_unit TEXT NOT NULL DEFAULT 'pcs',
    reorder_point REAL NOT NULL DEFAULT 0 CHECK (reorder_point >= 0),
    standard_order_batch REAL NOT NULL DEFAULT 0 CHECK (standard_order_batch >= 0),
    lead_time_days INTEGER NOT NULL DEFAULT 0 CHECK (lead_time_days >= 0)
);
CREATE TABLE IF NOT EXISTS inventory (
    sku_id TEXT PRIMARY KEY REFERENCES products(sku_id),
    current_stock REAL NOT NULL CHECK (current_stock >= 0),
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_orders (
    po_id TEXT PRIMARY KEY,
    po_date TEXT NOT NULL,
    supplier_id TEXT NOT NULL REFERENCES suppliers(supplier_id),
    channel_dispatched TEXT NOT NULL,
    status TEXT NOT NULL,
    total_amount REAL NOT NULL DEFAULT 0 CHECK (total_amount >= 0),
    plan_signature TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS purchase_order_items (
    po_id TEXT NOT NULL REFERENCES purchase_orders(po_id) ON DELETE CASCADE,
    sku_id TEXT NOT NULL REFERENCES products(sku_id),
    ordered_quantity REAL NOT NULL CHECK (ordered_quantity > 0),
    unit TEXT NOT NULL,
    unit_price REAL NOT NULL CHECK (unit_price >= 0),
    total_amount REAL NOT NULL CHECK (total_amount >= 0),
    received_quantity REAL NOT NULL DEFAULT 0
        CHECK (received_quantity >= 0 AND received_quantity <= ordered_quantity),
    line_status TEXT NOT NULL DEFAULT 'OPEN',
    PRIMARY KEY (po_id, sku_id)
);
CREATE TABLE IF NOT EXISTS goods_receipts (
    receipt_id TEXT PRIMARY KEY,
    po_id TEXT NOT NULL REFERENCES purchase_orders(po_id),
    payload_hash TEXT,
    status TEXT NOT NULL DEFAULT 'APPLIED',
    received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS goods_receipt_items (
    receipt_id TEXT NOT NULL REFERENCES goods_receipts(receipt_id) ON DELETE CASCADE,
    sku_id TEXT NOT NULL REFERENCES products(sku_id),
    quantity REAL NOT NULL CHECK (quantity > 0),
    PRIMARY KEY (receipt_id, sku_id)
);
CREATE TABLE IF NOT EXISTS stock_movements (
    movement_id TEXT PRIMARY KEY,
    receipt_id TEXT NOT NULL REFERENCES goods_receipts(receipt_id),
    po_id TEXT NOT NULL REFERENCES purchase_orders(po_id),
    sku_id TEXT NOT NULL REFERENCES products(sku_id),
    quantity REAL NOT NULL CHECK (quantity > 0),
    unit TEXT NOT NULL,
    previous_stock REAL NOT NULL,
    new_stock REAL NOT NULL,
    movement_type TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_po_supplier_status
    ON purchase_orders(supplier_id, status);
CREATE INDEX IF NOT EXISTS idx_po_items_sku ON purchase_order_items(sku_id);
CREATE INDEX IF NOT EXISTS idx_movements_sku_created
    ON stock_movements(sku_id, created_at);
"""


class StorageError(ValueError):
    """Raised when a database operation violates a business rule."""


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    return Path(db_path).expanduser().resolve() if db_path else DEFAULT_DB_PATH


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=20, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 20000")
    return conn


def initialize_database(db_path: str | Path | None = None) -> Path:
    path = resolve_db_path(db_path)
    with connect(path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
    return path


@contextmanager
def transaction(db_path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """A serialized write transaction with guaranteed rollback on exceptions."""
    conn = connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists() or path.stat().st_size == 0:
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def import_csv_data(
    data_root: str | Path | None = None,
    db_path: str | Path | None = None,
) -> dict[str, int]:
    """Idempotently import the current CSV snapshot without overwriting DB rows.

    Re-running the importer never resets live inventory or overwrites records
    already migrated. Back up the CSV directory before the first import.
    """
    root = Path(data_root).expanduser().resolve() if data_root else DEFAULT_DATA_ROOT
    path = initialize_database(db_path)
    suppliers = _read_csv(root / "dealers" / "dealer_master.csv")
    products = _read_csv(root / "inventory" / "daily_stock.csv")
    po_rows = _read_csv(root / "orders" / "po_log.csv")
    counts = {"suppliers": 0, "products": 0, "inventory": 0, "purchase_orders": 0, "purchase_order_items": 0}

    with transaction(path) as conn:
        for row in suppliers:
            cur = conn.execute(
                """INSERT OR IGNORE INTO suppliers
                (supplier_id, supplier_name, contact_person, preferred_channel,
                 phone_whatsapp, email, payment_terms, rating)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (row["dealer_id"], row["dealer_name"], row.get("contact_person"),
                 row.get("preferred_channel"), row.get("phone_whatsapp"), row.get("email"),
                 row.get("payment_terms"), float(row["rating"]) if row.get("rating") else None),
            )
            counts["suppliers"] += cur.rowcount

        now = datetime.now(timezone.utc).isoformat()
        for row in products:
            cur = conn.execute(
                """INSERT OR IGNORE INTO products
                (sku_id, product_name, category, base_unit, reorder_point,
                 standard_order_batch, lead_time_days)
                VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (row["sku_id"], row["product_name"], row.get("category"), row.get("base_unit") or "pcs",
                 float(row.get("reorder_point") or 0), float(row.get("standard_order_batch") or 0),
                 int(float(row.get("lead_time_days") or 0))),
            )
            counts["products"] += cur.rowcount
            cur = conn.execute(
                "INSERT OR IGNORE INTO inventory (sku_id, current_stock, updated_at) VALUES (?, ?, ?)",
                (row["sku_id"], float(row["current_stock"]), now),
            )
            counts["inventory"] += cur.rowcount

        grouped: dict[str, list[dict[str, str]]] = {}
        for row in po_rows:
            if row.get("po_id"):
                grouped.setdefault(row["po_id"], []).append(row)

        for po_id, lines in grouped.items():
            first = lines[0]
            status_values = {line.get("dispatch_status", "UNKNOWN").upper() for line in lines}
            status = next(iter(status_values)) if len(status_values) == 1 else "PARTIALLY_RECEIVED"
            supplier_id = first.get("dealer_id", "")
            # Historical logs can refer to a supplier absent from the current master.
            conn.execute(
                """INSERT OR IGNORE INTO suppliers (supplier_id, supplier_name)
                VALUES (?, ?)""", (supplier_id, supplier_id)
            )
            total = sum(float(line.get("total_amount") or 0) for line in lines)
            signature_lines = sorted(
                (line.get("sku_id", ""), round(float(line.get("quantity") or 0), 6),
                 round(float(line.get("unit_price") or 0), 6))
                for line in lines
            )
            signature_payload = json.dumps((supplier_id, signature_lines), separators=(",", ":"))
            plan_signature = hashlib.sha256(signature_payload.encode("utf-8")).hexdigest()
            cur = conn.execute(
                """INSERT OR IGNORE INTO purchase_orders
                (po_id, po_date, supplier_id, channel_dispatched, status, total_amount, plan_signature, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (po_id, first.get("po_date") or now[:10], supplier_id,
                 first.get("channel_dispatched") or "unknown", status, total, plan_signature, now),
            )
            counts["purchase_orders"] += cur.rowcount
            for line in lines:
                sku = line.get("sku_id", "")
                if not conn.execute("SELECT 1 FROM products WHERE sku_id = ?", (sku,)).fetchone():
                    # Keep historical PO rows importable even if a SKU is no longer in stock.
                    conn.execute(
                        "INSERT INTO products (sku_id, product_name, base_unit) VALUES (?, ?, ?)",
                        (sku, sku, line.get("unit") or "pcs"),
                    )
                    conn.execute(
                        "INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES (?, 0, ?)",
                        (sku, now),
                    )
                cur = conn.execute(
                    """INSERT OR IGNORE INTO purchase_order_items
                    (po_id, sku_id, ordered_quantity, unit, unit_price, total_amount,
                     received_quantity, line_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (po_id, sku, float(line.get("quantity") or 0), line.get("unit") or "pcs",
                     float(line.get("unit_price") or 0), float(line.get("total_amount") or 0),
                     float(line.get("received_quantity") or 0), line.get("line_status") or "OPEN"),
                )
                counts["purchase_order_items"] += cur.rowcount

        # Preserve receipt identities and stock movements from existing CSV stores.
        for row in _read_csv(root / "orders" / "receipt_log.csv"):
            receipt_id, po_id = row.get("receipt_id", ""), row.get("po_id", "")
            if not receipt_id or not po_id:
                continue
            conn.execute(
                """INSERT OR IGNORE INTO goods_receipts
                (receipt_id, po_id, payload_hash, status, received_at)
                VALUES (?, ?, ?, ?, ?)""",
                (receipt_id, po_id, row.get("payload_hash") or None,
                 row.get("status") or "APPLIED", row.get("received_at") or now),
            )

        for row in _read_csv(root / "inventory" / "stock_movements.csv"):
            receipt_id, po_id, sku = row.get("receipt_id", ""), row.get("po_id", ""), row.get("sku_id", "")
            if not receipt_id or not po_id or not sku:
                continue
            if not conn.execute("SELECT 1 FROM goods_receipts WHERE receipt_id = ?", (receipt_id,)).fetchone():
                conn.execute(
                    "INSERT OR IGNORE INTO goods_receipts (receipt_id, po_id, status, received_at) VALUES (?, ?, 'APPLIED', ?)",
                    (receipt_id, po_id, row.get("received_at") or now),
                )
            conn.execute(
                "INSERT OR IGNORE INTO goods_receipt_items (receipt_id, sku_id, quantity) VALUES (?, ?, ?)",
                (receipt_id, sku, float(row.get("quantity") or 0)),
            )
            conn.execute(
                """INSERT OR IGNORE INTO stock_movements
                (movement_id, receipt_id, po_id, sku_id, quantity, unit, previous_stock,
                 new_stock, movement_type, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (row.get("movement_id") or f"MOV-{receipt_id}-{sku}", receipt_id, po_id, sku,
                 float(row.get("quantity") or 0), row.get("unit") or "pcs",
                 float(row.get("previous_stock") or 0), float(row.get("new_stock") or 0),
                 row.get("movement_type") or "PURCHASE_RECEIPT", row.get("received_at") or now),
            )
    return counts


def _receipt_payload_hash(items: Mapping[str, float]) -> tuple[dict[str, float], str]:
    normalized: dict[str, float] = {}
    for raw_sku, raw_qty in items.items():
        sku = str(raw_sku).strip()
        try:
            qty = float(raw_qty)
        except (TypeError, ValueError) as exc:
            raise StorageError(f"Invalid received quantity for {sku}.") from exc
        if not sku or not math.isfinite(qty) or qty <= 0:
            raise StorageError(f"Received quantity for {sku or raw_sku} must be a positive finite number.")
        if sku in normalized:
            raise StorageError(f"Duplicate SKU supplied in receipt: {sku}")
        normalized[sku] = qty
    payload = json.dumps(sorted(normalized.items()), separators=(",", ":"))
    return normalized, hashlib.sha256(payload.encode("utf-8")).hexdigest()


def record_receipt(
    po_id: str,
    receipt_id: str,
    received_items: Mapping[str, float],
    db_path: str | Path | None = None,
) -> dict:
    """Atomically record a full/partial receipt and update stock exactly once."""
    po_id, receipt_id = str(po_id or "").strip(), str(receipt_id or "").strip()
    if not po_id or not receipt_id:
        raise StorageError("po_id and receipt_id are required.")
    if not isinstance(received_items, Mapping) or not received_items:
        raise StorageError("received_items must contain at least one SKU and quantity.")
    items, payload_hash = _receipt_payload_hash(received_items)
    now = datetime.now(timezone.utc).isoformat()

    with transaction(db_path) as conn:
        previous = conn.execute(
            "SELECT po_id, payload_hash FROM goods_receipts WHERE receipt_id = ?", (receipt_id,)
        ).fetchone()
        if previous:
            if previous["po_id"] != po_id:
                raise StorageError("This receipt_id has already been used for a different PO.")
            if previous["payload_hash"] and previous["payload_hash"] != payload_hash:
                raise StorageError("This receipt_id was already used with different quantities.")
            return {"status": "duplicate_ignored", "po_id": po_id, "receipt_id": receipt_id}

        po = conn.execute(
            "SELECT status FROM purchase_orders WHERE po_id = ?", (po_id,)
        ).fetchone()
        if not po:
            raise StorageError(f"Purchase order not found: {po_id}")
        if po["status"] not in {"DISPATCHED", "PARTIALLY_RECEIVED"}:
            raise StorageError(f"PO {po_id} is not eligible for receiving. Current status: {po['status']}.")

        po_lines = {
            row["sku_id"]: row for row in conn.execute(
                """SELECT poi.*, i.current_stock, p.base_unit
                FROM purchase_order_items poi
                JOIN inventory i ON i.sku_id = poi.sku_id
                JOIN products p ON p.sku_id = poi.sku_id
                WHERE poi.po_id = ?""", (po_id,)
            ).fetchall()
        }
        if not po_lines:
            raise StorageError(f"Purchase order {po_id} has no valid item lines.")

        updates = []
        for sku, qty in items.items():
            line = po_lines.get(sku)
            if not line:
                raise StorageError(f"SKU {sku} is not part of purchase order {po_id}.")
            remaining = max(0.0, line["ordered_quantity"] - line["received_quantity"])
            if qty > remaining + 1e-9:
                raise StorageError(f"Over-receipt for {sku}: trying to receive {qty}, only {remaining} remains.")
            previous_stock = float(line["current_stock"])
            new_stock = round(previous_stock + qty, 3)
            updates.append((sku, qty, previous_stock, new_stock, line["unit"] or line["base_unit"]))

        conn.execute(
            "INSERT INTO goods_receipts (receipt_id, po_id, payload_hash, status, received_at) VALUES (?, ?, ?, 'APPLIED', ?)",
            (receipt_id, po_id, payload_hash, now),
        )
        for sku, qty, previous_stock, new_stock, unit in updates:
            conn.execute(
                "UPDATE inventory SET current_stock = ?, updated_at = ? WHERE sku_id = ?",
                (new_stock, now, sku),
            )
            conn.execute(
                "UPDATE purchase_order_items SET received_quantity = received_quantity + ?, line_status = CASE WHEN received_quantity + ? >= ordered_quantity - 0.000000001 THEN 'RECEIVED' ELSE 'PARTIALLY_RECEIVED' END WHERE po_id = ? AND sku_id = ?",
                (qty, qty, po_id, sku),
            )
            conn.execute(
                "INSERT INTO goods_receipt_items (receipt_id, sku_id, quantity) VALUES (?, ?, ?)",
                (receipt_id, sku, qty),
            )
            conn.execute(
                """INSERT INTO stock_movements
                (movement_id, receipt_id, po_id, sku_id, quantity, unit,
                 previous_stock, new_stock, movement_type, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PURCHASE_RECEIPT', ?)""",
                (f"MOV-{receipt_id}-{sku}", receipt_id, po_id, sku, qty, unit,
                 previous_stock, new_stock, now),
            )

        remaining = conn.execute(
            """SELECT COUNT(*) FROM purchase_order_items
            WHERE po_id = ? AND received_quantity < ordered_quantity - 0.000000001""",
            (po_id,),
        ).fetchone()[0]
        new_status = "PARTIALLY_RECEIVED" if remaining else "RECEIVED"
        conn.execute("UPDATE purchase_orders SET status = ? WHERE po_id = ?", (new_status, po_id))

    return {
        "status": new_status.lower(),
        "po_id": po_id,
        "receipt_id": receipt_id,
        "received_items": items,
        "stock_updates": {sku: new for sku, _, _, new, _ in updates},
    }




def ensure_database(data_root: str | Path | None = None, db_path: str | Path | None = None) -> Path:
    """Create the DB and import the CSV snapshot once when no DB exists yet."""
    path = resolve_db_path(db_path)
    if not path.exists():
        import_csv_data(data_root=data_root, db_path=path)
    else:
        initialize_database(path)
    return path


def _active_plan_exists(conn: sqlite3.Connection, supplier_id: str, signature: str) -> bool:
    return conn.execute(
        """SELECT 1 FROM purchase_orders
           WHERE supplier_id = ? AND plan_signature = ?
             AND status IN ('PENDING', 'DISPATCHED', 'PARTIALLY_RECEIVED') LIMIT 1""",
        (supplier_id, signature),
    ).fetchone() is not None


def create_purchase_order(
    po_id: str, po_date: str, supplier_id: str, channel: str, items: list[dict],
    total_amount: float, status: str, plan_signature: str,
    db_path: str | Path | None = None,
) -> None:
    """Persist a PO and its lines atomically; serialize duplicate-plan checks."""
    if not items:
        raise StorageError("Purchase order must contain at least one item.")
    with transaction(db_path) as conn:
        if status in {"PENDING", "DISPATCHED", "PARTIALLY_RECEIVED"} and _active_plan_exists(conn, supplier_id, plan_signature):
            raise StorageError("An identical dispatched or pending purchase order already exists.")
        conn.execute(
            "INSERT OR IGNORE INTO suppliers (supplier_id, supplier_name) VALUES (?, ?)",
            (supplier_id, supplier_id),
        )
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """INSERT INTO purchase_orders
            (po_id, po_date, supplier_id, channel_dispatched, status, total_amount, plan_signature, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (po_id, po_date, supplier_id, channel, status, float(total_amount), plan_signature, now),
        )
        for item in items:
            sku = str(item.get("sku_id", "")).strip()
            qty = float(item.get("quantity", 0))
            unit_price = float(item.get("unit_price", 0))
            unit = str(item.get("base_unit") or item.get("unit") or "pcs")
            line_total = float(item.get("total_amount", qty * unit_price))
            if not sku or not math.isfinite(qty) or qty <= 0 or not math.isfinite(unit_price) or unit_price < 0:
                raise StorageError("Purchase order contains an invalid SKU, quantity, or unit price.")
            conn.execute(
                "INSERT OR IGNORE INTO products (sku_id, product_name, base_unit) VALUES (?, ?, ?)",
                (sku, str(item.get("product_name") or sku), unit),
            )
            conn.execute(
                "INSERT OR IGNORE INTO inventory (sku_id, current_stock, updated_at) VALUES (?, 0, ?)",
                (sku, now),
            )
            conn.execute(
                """INSERT INTO purchase_order_items
                (po_id, sku_id, ordered_quantity, unit, unit_price, total_amount)
                VALUES (?, ?, ?, ?, ?, ?)""",
                (po_id, sku, qty, unit, unit_price, line_total),
            )


def update_purchase_order_status(po_id: str, status: str, db_path: str | Path | None = None) -> None:
    with transaction(db_path) as conn:
        cur = conn.execute("UPDATE purchase_orders SET status = ? WHERE po_id = ?", (status, po_id))
        if cur.rowcount != 1:
            raise StorageError(f"Purchase order not found: {po_id}")
def get_inventory(db_path: str | Path | None = None) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT p.sku_id, p.product_name, p.category, i.current_stock,
                      p.base_unit, p.reorder_point, p.standard_order_batch, p.lead_time_days
               FROM products p JOIN inventory i USING (sku_id)
               ORDER BY p.sku_id"""
        ).fetchall()
        return [dict(row) for row in rows]


def get_purchase_orders(db_path: str | Path | None = None) -> list[dict]:
    with connect(db_path) as conn:
        rows = conn.execute(
            """SELECT po.*, poi.sku_id, poi.ordered_quantity AS quantity,
                      poi.unit, poi.unit_price, poi.total_amount AS line_total,
                      poi.received_quantity, poi.line_status
               FROM purchase_orders po JOIN purchase_order_items poi USING (po_id)
               ORDER BY po.po_date DESC, po.po_id, poi.sku_id"""
        ).fetchall()
        return [dict(row) for row in rows]
