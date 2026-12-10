"""Transactional SQLite storage regression tests."""
from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from storage import sqlite_store as db


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "supermarket.db"
    db.initialize_database(path)
    with db.transaction(path) as conn:
        conn.execute(
            "INSERT INTO suppliers (supplier_id, supplier_name) VALUES ('SUP-1', 'Supplier One')"
        )
        conn.execute(
            """INSERT INTO products
               (sku_id, product_name, category, base_unit, reorder_point, standard_order_batch, lead_time_days)
               VALUES ('SKU-1', 'Test Product', 'Test', 'pcs', 5, 10, 2)"""
        )
        conn.execute(
            "INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES ('SKU-1', 10, '2026-12-10T00:00:00Z')"
        )
    return path


def _add_po(path: Path, po_id: str, quantity: float = 10, status: str = "DISPATCHED") -> None:
    with db.transaction(path) as conn:
        conn.execute(
            """INSERT INTO purchase_orders
               (po_id, po_date, supplier_id, channel_dispatched, status, total_amount, created_at)
               VALUES (?, '2026-12-10', 'SUP-1', 'email', ?, ?, '2026-12-10T00:00:00Z')""",
            (po_id, status, quantity * 2),
        )
        conn.execute(
            """INSERT INTO purchase_order_items
               (po_id, sku_id, ordered_quantity, unit, unit_price, total_amount)
               VALUES (?, 'SKU-1', ?, 'pcs', 2, ?)""",
            (po_id, quantity, quantity * 2),
        )


def _stock(path: Path) -> float:
    with db.connect(path) as conn:
        return conn.execute("SELECT current_stock FROM inventory WHERE sku_id='SKU-1'").fetchone()[0]


def test_receipt_updates_stock_and_po_atomically(database):
    _add_po(database, "PO-1")
    result = db.record_receipt("PO-1", "GRN-1", {"SKU-1": 4}, database)

    assert result["status"] == "partially_received"
    assert _stock(database) == 14
    with db.connect(database) as conn:
        line = conn.execute(
            "SELECT received_quantity, line_status FROM purchase_order_items WHERE po_id='PO-1'"
        ).fetchone()
        po = conn.execute("SELECT status FROM purchase_orders WHERE po_id='PO-1'").fetchone()
        assert tuple(line) == (4, "PARTIALLY_RECEIVED")
        assert po["status"] == "PARTIALLY_RECEIVED"


def test_final_receipt_marks_po_received(database):
    _add_po(database, "PO-1")
    db.record_receipt("PO-1", "GRN-1", {"SKU-1": 4}, database)
    result = db.record_receipt("PO-1", "GRN-2", {"SKU-1": 6}, database)

    assert result["status"] == "received"
    with db.connect(database) as conn:
        assert conn.execute("SELECT status FROM purchase_orders WHERE po_id='PO-1'").fetchone()[0] == "RECEIVED"


def test_duplicate_receipt_is_idempotent(database):
    _add_po(database, "PO-1")
    db.record_receipt("PO-1", "GRN-1", {"SKU-1": 4}, database)
    result = db.record_receipt("PO-1", "GRN-1", {"SKU-1": 4}, database)

    assert result["status"] == "duplicate_ignored"
    assert _stock(database) == 14
    with db.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 1


def test_receipt_id_cannot_be_reused_with_different_payload(database):
    _add_po(database, "PO-1")
    db.record_receipt("PO-1", "GRN-1", {"SKU-1": 4}, database)
    with pytest.raises(db.StorageError, match="different quantities"):
        db.record_receipt("PO-1", "GRN-1", {"SKU-1": 5}, database)
    assert _stock(database) == 14


def test_over_receipt_does_not_change_stock(database):
    _add_po(database, "PO-1")
    with pytest.raises(db.StorageError, match="Over-receipt"):
        db.record_receipt("PO-1", "GRN-1", {"SKU-1": 11}, database)
    assert _stock(database) == 10


def test_simulated_po_cannot_be_received(database):
    _add_po(database, "PO-SIM", status="SIMULATED")
    with pytest.raises(db.StorageError, match="not eligible"):
        db.record_receipt("PO-SIM", "GRN-SIM", {"SKU-1": 1}, database)
    assert _stock(database) == 10


def test_database_rolls_back_stock_receipt_and_movement_on_failure(database):
    _add_po(database, "PO-1")
    with db.transaction(database) as conn:
        conn.execute(
            """CREATE TRIGGER force_movement_failure BEFORE INSERT ON stock_movements
               BEGIN SELECT RAISE(ABORT, 'forced movement failure'); END"""
        )

    with pytest.raises(Exception, match="forced movement failure"):
        db.record_receipt("PO-1", "GRN-ROLLBACK", {"SKU-1": 3}, database)

    assert _stock(database) == 10
    with db.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM goods_receipts").fetchone()[0] == 0
        assert conn.execute(
            "SELECT received_quantity FROM purchase_order_items WHERE po_id='PO-1'"
        ).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 0


def test_concurrent_receipts_do_not_lose_stock_updates(database):
    _add_po(database, "PO-A", quantity=10)
    _add_po(database, "PO-B", quantity=10)

    def receive(args):
        po_id, receipt_id = args
        return db.record_receipt(po_id, receipt_id, {"SKU-1": 5}, database)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(receive, [("PO-A", "GRN-A"), ("PO-B", "GRN-B")]))

    assert all(result["status"] == "partially_received" for result in results)
    assert _stock(database) == 20
    with db.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM stock_movements").fetchone()[0] == 2


def test_csv_import_is_idempotent_and_does_not_reset_live_stock(tmp_path):
    data_root = tmp_path / "legacy"
    (data_root / "inventory").mkdir(parents=True)
    (data_root / "dealers").mkdir(parents=True)
    (data_root / "orders").mkdir(parents=True)
    with (data_root / "inventory" / "daily_stock.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "sku_id", "product_name", "category", "current_stock", "base_unit",
            "reorder_point", "standard_order_batch", "lead_time_days",
        ])
        writer.writeheader()
        writer.writerow({
            "sku_id": "SKU-1", "product_name": "Test Product", "category": "Test",
            "current_stock": 10, "base_unit": "pcs", "reorder_point": 5,
            "standard_order_batch": 10, "lead_time_days": 2,
        })
    with (data_root / "dealers" / "dealer_master.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["dealer_id", "dealer_name"])
        writer.writeheader()
        writer.writerow({"dealer_id": "SUP-1", "dealer_name": "Supplier One"})
    with (data_root / "orders" / "po_log.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[
            "po_id", "po_date", "dealer_id", "sku_id", "quantity", "unit",
            "unit_price", "total_amount", "channel_dispatched", "dispatch_status",
        ])
        writer.writeheader()
        writer.writerow({
            "po_id": "PO-CSV", "po_date": "2026-12-10", "dealer_id": "SUP-1",
            "sku_id": "SKU-1", "quantity": 5, "unit": "pcs", "unit_price": 2,
            "total_amount": 10, "channel_dispatched": "email", "dispatch_status": "SIMULATED",
        })

    path = tmp_path / "import.db"
    first = db.import_csv_data(data_root, path)
    with db.transaction(path) as conn:
        conn.execute("UPDATE inventory SET current_stock = 99 WHERE sku_id='SKU-1'")
    second = db.import_csv_data(data_root, path)

    assert first["products"] == 1 and first["purchase_orders"] == 1
    assert second["products"] == 0 and second["purchase_orders"] == 0
    assert _stock(path) == 99


def test_sqlite_export_writes_inventory_and_supplier_csv_snapshots(tmp_path):
    from scripts.migrate_csv_sqlite import export_csv_data

    path = tmp_path / "export.db"
    db.initialize_database(path)
    with db.transaction(path) as conn:
        conn.execute("INSERT INTO suppliers (supplier_id, supplier_name) VALUES ('SUP-1', 'Supplier One')")
        conn.execute("INSERT INTO products (sku_id, product_name, base_unit) VALUES ('SKU-1', 'Test Product', 'pcs')")
        conn.execute("INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES ('SKU-1', 42, '2026-12-10')")
    result = export_csv_data(tmp_path / "csv", path)

    with (tmp_path / "csv" / "inventory" / "daily_stock.csv").open(encoding="utf-8-sig", newline="") as handle:
        inventory_rows = list(csv.DictReader(handle))
    with (tmp_path / "csv" / "dealers" / "dealer_master.csv").open(encoding="utf-8-sig", newline="") as handle:
        supplier_rows = list(csv.DictReader(handle))

    assert result["inventory"] == 1
    assert result["suppliers"] == 1
    assert inventory_rows[0]["current_stock"] == "42.0"
    assert supplier_rows[0]["dealer_id"] == "SUP-1"
