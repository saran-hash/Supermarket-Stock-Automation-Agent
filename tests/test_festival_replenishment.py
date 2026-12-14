from storage import sqlite_store
from storage.sales_store import import_sales_csv
from skills.sales_analytics.festival_replenishment import build_festival_requisitions


def test_festival_requisitions_subtract_stock_and_inbound_po(tmp_path):
    db = tmp_path / "replenishment.db"
    sqlite_store.initialize_database(db)
    with sqlite_store.transaction(db) as conn:
        conn.execute("INSERT INTO products (sku_id, product_name, category, base_unit) VALUES ('SKU-1', 'Rice', 'Staples', 'kg')")
        conn.execute("INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES ('SKU-1', 100, '2026-01-01')")
        conn.execute("INSERT INTO suppliers (supplier_id, supplier_name) VALUES ('SUP-1', 'Supplier')")
        conn.execute("""INSERT INTO purchase_orders
            (po_id, po_date, supplier_id, channel_dispatched, status, total_amount, created_at)
            VALUES ('PO-1', '2026-01-01', 'SUP-1', 'email', 'DISPATCHED', 100, '2026-01-01')""")
        conn.execute("""INSERT INTO purchase_order_items
            (po_id, sku_id, ordered_quantity, unit, unit_price, total_amount, received_quantity)
            VALUES ('PO-1', 'SKU-1', 100, 'kg', 1, 100, 20)""")

    csv_file = tmp_path / "history.csv"
    csv_file.write_text(
        "sku_id,quantity_sold,sale_date,festival_name\n"
        "SKU-1,100,2024-10-01,Diwali\n"
        "SKU-1,200,2025-10-01,Diwali\n",
        encoding="utf-8",
    )
    import_sales_csv(csv_file, is_historical=True, db_path=db)

    rows = build_festival_requisitions("Diwali", target_year=2026, db_path=db)
    assert len(rows) == 1
    assert rows[0]["current_stock"] == 100
    assert rows[0]["incoming_stock"] == 80
    assert rows[0]["forecast_demand"] == 166.67
    assert rows[0]["recommended_order_qty"] == 3.34


def test_no_requisition_when_stock_covers_forecast(tmp_path):
    db = tmp_path / "covered.db"
    sqlite_store.initialize_database(db)
    with sqlite_store.transaction(db) as conn:
        conn.execute("INSERT INTO products (sku_id, product_name, category, base_unit) VALUES ('SKU-1', 'Rice', 'Staples', 'kg')")
        conn.execute("INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES ('SKU-1', 500, '2026-01-01')")
    csv_file = tmp_path / "history.csv"
    csv_file.write_text(
        "sku_id,quantity_sold,sale_date,festival_name\nSKU-1,100,2024-10-01,Diwali\n",
        encoding="utf-8",
    )
    import_sales_csv(csv_file, is_historical=True, db_path=db)
    assert build_festival_requisitions("Diwali", target_year=2026, db_path=db) == []
