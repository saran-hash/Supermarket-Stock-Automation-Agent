"""Tests for duplicate dispatch prevention and purchase receipt processing."""

import csv
import importlib
import json

import pytest

dispatch = importlib.import_module("skills.po-dispatch.dispatch_po")
receiving = importlib.import_module("skills.stock-monitor.receive_stock")


def _write_csv(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _read_csv(path):
    with path.open("r", newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


@pytest.fixture
def store_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(dispatch.storelib, "data_path", lambda *parts: tmp_path.joinpath(*parts))
    monkeypatch.setattr(dispatch.storelib, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(dispatch.sqlite_store, "DEFAULT_DB_PATH", tmp_path / "dispatch.db")
    monkeypatch.setattr(receiving.storelib, "data_path", lambda *parts: tmp_path.joinpath(*parts))
    stock = tmp_path / "inventory" / "daily_stock.csv"
    po = tmp_path / "orders" / "po_log.csv"
    _write_csv(stock, [
        {"sku_id": "SKU-OIL-SUN-001", "product_name": "Test Item", "category": "Test",
         "current_stock": "10", "base_unit": "pcs", "reorder_point": "5"}
    ], ["sku_id", "product_name", "category", "current_stock", "base_unit", "reorder_point"])
    _write_csv(po, [
        {"po_id": "PO-TEST-1", "po_date": "2026-12-10", "dealer_id": "DLR-TEST",
         "sku_id": "SKU-OIL-SUN-001", "quantity": "20", "unit": "pcs", "unit_price": "5",
         "total_amount": "100", "channel_dispatched": "email", "dispatch_status": "DISPATCHED",
         "received_quantity": "0", "line_status": "OPEN"}
    ], dispatch.LOG_FIELDS if hasattr(dispatch, "LOG_FIELDS") else [
        "po_id", "po_date", "dealer_id", "sku_id", "quantity", "unit", "unit_price",
        "total_amount", "channel_dispatched", "dispatch_status", "received_quantity", "line_status"
    ])
    return tmp_path


def test_partial_receipt_updates_stock_and_po_status(store_paths):
    result = receiving.record_receipt_csv("PO-TEST-1", "GRN-001", {"SKU-OIL-SUN-001": 7})
    stock = _read_csv(store_paths / "inventory" / "daily_stock.csv")
    po = _read_csv(store_paths / "orders" / "po_log.csv")

    assert result["status"] == "partially_received"
    assert float(stock[0]["current_stock"]) == 17
    assert float(po[0]["received_quantity"]) == 7
    assert po[0]["dispatch_status"] == "PARTIALLY_RECEIVED"


def test_final_receipt_closes_po(store_paths):
    receiving.record_receipt_csv("PO-TEST-1", "GRN-001", {"SKU-OIL-SUN-001": 7})
    result = receiving.record_receipt_csv("PO-TEST-1", "GRN-002", {"SKU-OIL-SUN-001": 13})
    po = _read_csv(store_paths / "orders" / "po_log.csv")

    assert result["status"] == "received"
    assert po[0]["dispatch_status"] == "RECEIVED"
    assert float(po[0]["received_quantity"]) == 20


def test_same_receipt_id_is_idempotent(store_paths):
    first = receiving.record_receipt_csv("PO-TEST-1", "GRN-DUP", {"SKU-OIL-SUN-001": 5})
    second = receiving.record_receipt_csv("PO-TEST-1", "GRN-DUP", {"SKU-OIL-SUN-001": 5})
    stock = _read_csv(store_paths / "inventory" / "daily_stock.csv")

    assert first["status"] == "partially_received"
    assert second["status"] == "duplicate_ignored"
    assert float(stock[0]["current_stock"]) == 15


def test_over_receipt_is_rejected_without_stock_change(store_paths):
    with pytest.raises(receiving.ReceiptError, match="Over-receipt"):
        receiving.record_receipt_csv("PO-TEST-1", "GRN-OVER", {"SKU-OIL-SUN-001": 21})
    stock = _read_csv(store_paths / "inventory" / "daily_stock.csv")
    assert float(stock[0]["current_stock"]) == 10


def test_simulated_po_cannot_be_received(store_paths):
    po_path = store_paths / "orders" / "po_log.csv"
    rows = _read_csv(po_path)
    rows[0]["dispatch_status"] = "SIMULATED"
    _write_csv(po_path, rows, list(rows[0].keys()))

    with pytest.raises(receiving.ReceiptError, match="not eligible"):
        receiving.record_receipt_csv("PO-TEST-1", "GRN-SIM", {"SKU-OIL-SUN-001": 1})


def test_receipt_cannot_include_unordered_sku(store_paths):
    with pytest.raises(receiving.ReceiptError, match="not part"):
        receiving.record_receipt_csv("PO-TEST-1", "GRN-WRONG", {"SKU-OTHER-001": 1})


def test_receipt_id_cannot_be_reused_for_another_po(store_paths):
    receipt_path = store_paths / "orders" / "receipt_log.csv"
    _write_csv(receipt_path, [
        {"receipt_id": "GRN-USED", "po_id": "PO-OTHER", "received_at": "2026-12-10",
         "sku_count": 1, "status": "APPLIED"}
    ], ["receipt_id", "po_id", "received_at", "sku_count", "status"])

    with pytest.raises(receiving.ReceiptError, match="different PO"):
        receiving.record_receipt_csv("PO-TEST-1", "GRN-USED", {"SKU-OIL-SUN-001": 1})


def test_duplicate_active_purchase_order_is_not_resent(monkeypatch, store_paths):
    plan = {
        "DLR-TEST": {
            "dealer_name": "Test Supplier",
            "preferred_channel": "email",
            "email": "orders@example.com",
            "total_order_value": 100.0,
            "items": [{
                "sku_id": "SKU-OIL-SUN-001", "product_name": "Test Item",
                "base_unit": "pcs", "quantity": 20, "unit_price": 5,
                "total_amount": 100,
            }],
        }
    }
    monkeypatch.setattr(dispatch, "generate_whatsapp_po_message", lambda *_: "PO")
    monkeypatch.setattr(dispatch, "save_notification_artifact", lambda *_: store_paths / "po.txt")
    monkeypatch.setattr(dispatch, "send_email_po", lambda *_: pytest.fail("Duplicate PO must not be sent"))

    result = dispatch.run_dispatch(dry_run=False, procurement_plan=plan)

    assert result[0]["status"] == "DUPLICATE_BLOCKED"


def test_receipt_id_cannot_be_reused_with_different_quantities(store_paths):
    receiving.record_receipt_csv("PO-TEST-1", "GRN-REUSED", {"SKU-OIL-SUN-001": 5})
    with pytest.raises(receiving.ReceiptError, match="different quantities"):
        receiving.record_receipt_csv("PO-TEST-1", "GRN-REUSED", {"SKU-OIL-SUN-001": 6})


def test_primary_receiving_api_uses_sqlite_and_refreshes_csv(store_paths):
    result = receiving.record_receipt("PO-TEST-1", "GRN-SQLITE", {"SKU-OIL-SUN-001": 7})

    assert result["status"] == "partially_received"
    stock = _read_csv(store_paths / "inventory" / "daily_stock.csv")
    po = _read_csv(store_paths / "orders" / "po_log.csv")
    assert float(stock[0]["current_stock"]) == 17
    assert po[0]["dispatch_status"] == "PARTIALLY_RECEIVED"
    db_path = receiving.sqlite_store.DEFAULT_DB_PATH
    assert receiving.sqlite_store.get_inventory(db_path)[0]["current_stock"] == 17
