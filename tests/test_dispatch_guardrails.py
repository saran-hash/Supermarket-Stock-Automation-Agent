"""Regression tests for purchase-order approval and dispatch status handling."""

import importlib
import json

import pytest

dispatch_module = importlib.import_module("skills.po-dispatch.dispatch_po")


@pytest.fixture
def sample_plan():
    return {
        "DLR-TEST": {
            "dealer_name": "Test Supplier",
            "preferred_channel": "whatsapp",
            "phone_whatsapp": "+910000000000",
            "email": "orders@example.com",
            "total_order_value": 75000.0,
            "items": [{
                "sku_id": "SKU-TEST",
                "product_name": "Test Product",
                "quantity": 10,
                "base_unit": "pcs",
                "unit_price": 7500.0,
                "total_amount": 75000.0,
            }],
        }
    }


def configure_paths(monkeypatch, tmp_path):
    def fake_data_path(*parts):
        return tmp_path.joinpath(*parts)
    monkeypatch.setattr(dispatch_module.storelib, "data_path", fake_data_path)
    monkeypatch.setattr(dispatch_module.storelib, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(dispatch_module.sqlite_store, "DEFAULT_DB_PATH", tmp_path / "test.db")


def test_live_high_value_order_is_blocked_without_approval(monkeypatch, tmp_path, sample_plan):
    configure_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(dispatch_module, "generate_whatsapp_po_message", lambda *_: "PO message")
    monkeypatch.setattr(dispatch_module, "save_notification_artifact", lambda *args: tmp_path / "po.txt")

    result = dispatch_module.run_dispatch(
        dry_run=False,
        procurement_plan=sample_plan,
    )

    assert result[0]["status"] == "APPROVAL_REQUIRED"
    assert dispatch_module.sqlite_store.get_purchase_orders(tmp_path / "test.db") == []


def test_approved_high_value_order_can_be_sent(monkeypatch, tmp_path, sample_plan):
    configure_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(dispatch_module, "generate_whatsapp_po_message", lambda *_: "PO message")
    monkeypatch.setattr(dispatch_module, "save_notification_artifact", lambda *args: tmp_path / "po.txt")
    monkeypatch.setattr(dispatch_module, "send_whatsapp_po", lambda *_: True)

    result = dispatch_module.run_dispatch(
        dry_run=False,
        procurement_plan=sample_plan,
        approved_dealer_ids={"DLR-TEST"},
    )

    assert result[0]["status"] == "DISPATCHED"
    log_text = (tmp_path / "orders" / "po_log.csv").read_text(encoding="utf-8")
    assert "DISPATCHED" in log_text


def test_failed_delivery_is_not_logged_as_dispatched(monkeypatch, tmp_path, sample_plan):
    configure_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(dispatch_module, "generate_whatsapp_po_message", lambda *_: "PO message")
    monkeypatch.setattr(dispatch_module, "save_notification_artifact", lambda *args: tmp_path / "po.txt")
    monkeypatch.setattr(dispatch_module, "send_whatsapp_po", lambda *_: False)

    result = dispatch_module.run_dispatch(
        dry_run=False,
        procurement_plan=sample_plan,
        approved_dealer_ids={"DLR-TEST"},
    )

    assert result[0]["status"] == "FAILED"
    log_text = (tmp_path / "orders" / "po_log.csv").read_text(encoding="utf-8")
    assert "FAILED" in log_text
    assert "DISPATCHED" not in log_text


def test_dry_run_previews_high_value_order_without_sending(monkeypatch, tmp_path, sample_plan):
    configure_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(dispatch_module, "generate_whatsapp_po_message", lambda *_: "PO message")
    monkeypatch.setattr(dispatch_module, "save_notification_artifact", lambda *args: tmp_path / "po.txt")

    def unexpected_send(*_args):
        pytest.fail("Dry-run must not call an external delivery adapter.")

    monkeypatch.setattr(dispatch_module, "send_whatsapp_po", unexpected_send)

    result = dispatch_module.run_dispatch(
        dry_run=True,
        procurement_plan=sample_plan,
    )

    assert result[0]["status"] == "SIMULATED"
    log_text = (tmp_path / "orders" / "po_log.csv").read_text(encoding="utf-8")
    assert "SIMULATED" in log_text
