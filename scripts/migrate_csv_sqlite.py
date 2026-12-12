"""Import legacy CSV data into SQLite or export SQLite data back to CSV."""
from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from storage.sqlite_store import (
    DEFAULT_DB_PATH,
    DEFAULT_DATA_ROOT,
    connect,
    import_csv_data,
    initialize_database,
)


def _write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def export_csv_data(data_root: str | Path = DEFAULT_DATA_ROOT, db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, int]:
    """Export mutable SQLite tables to CSV snapshots (overwrites those CSV files)."""
    root = Path(data_root).expanduser().resolve()
    initialize_database(db_path)
    with connect(db_path) as conn:
        inventory = [dict(r) for r in conn.execute(
            """SELECT p.sku_id, p.product_name, p.category, i.current_stock, p.base_unit,
                      p.reorder_point, p.standard_order_batch, p.lead_time_days
               FROM products p JOIN inventory i USING (sku_id) ORDER BY p.sku_id"""
        )]
        suppliers = [dict(r) for r in conn.execute(
            """SELECT supplier_id AS dealer_id, supplier_name AS dealer_name, contact_person,
                      preferred_channel, phone_whatsapp, email, payment_terms, rating
               FROM suppliers ORDER BY supplier_id"""
        )]
        orders = [dict(r) for r in conn.execute(
            """SELECT po.po_id, po.po_date, po.supplier_id AS dealer_id, poi.sku_id,
                      poi.ordered_quantity AS quantity, poi.unit, poi.unit_price,
                      poi.total_amount, po.channel_dispatched, po.status AS dispatch_status,
                      poi.received_quantity, poi.line_status
               FROM purchase_orders po JOIN purchase_order_items poi USING (po_id)
               ORDER BY po.po_date, po.po_id, poi.sku_id"""
        )]
        receipts = [dict(r) for r in conn.execute(
            """SELECT gr.receipt_id, gr.po_id, gr.received_at,
                      COUNT(gri.sku_id) AS sku_count, gr.status, gr.payload_hash
               FROM goods_receipts gr
               LEFT JOIN goods_receipt_items gri USING (receipt_id)
               GROUP BY gr.receipt_id
               ORDER BY gr.received_at"""
        )]
        movements = [dict(r) for r in conn.execute(
            """SELECT movement_id, receipt_id, po_id, created_at AS received_at, sku_id,
                      quantity, unit, previous_stock, new_stock, movement_type
               FROM stock_movements ORDER BY created_at"""
        )]

    _write_csv(root / "inventory" / "daily_stock.csv", inventory, [
        "sku_id", "product_name", "category", "current_stock", "base_unit",
        "reorder_point", "standard_order_batch", "lead_time_days",
    ])
    _write_csv(root / "dealers" / "dealer_master.csv", suppliers, [
        "dealer_id", "dealer_name", "contact_person", "preferred_channel",
        "phone_whatsapp", "email", "payment_terms", "rating",
    ])
    _write_csv(root / "orders" / "po_log.csv", orders, [
        "po_id", "po_date", "dealer_id", "sku_id", "quantity", "unit", "unit_price",
        "total_amount", "channel_dispatched", "dispatch_status", "received_quantity", "line_status",
    ])
    _write_csv(root / "orders" / "receipt_log.csv", receipts, [
        "receipt_id", "po_id", "received_at", "sku_count", "status", "payload_hash",
    ])
    _write_csv(root / "inventory" / "stock_movements.csv", movements, [
        "movement_id", "receipt_id", "po_id", "received_at", "sku_id", "quantity",
        "unit", "previous_stock", "new_stock", "movement_type",
    ])
    return {
        "inventory": len(inventory), "suppliers": len(suppliers), "purchase_order_lines": len(orders),
        "receipts": len(receipts), "stock_movements": len(movements),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Import CSV snapshots into SQLite or export SQLite tables to CSV.")
    parser.add_argument("direction", choices=("import", "export"))
    parser.add_argument("--data-root", type=Path, default=DEFAULT_DATA_ROOT)
    parser.add_argument("--db-path", type=Path, default=DEFAULT_DB_PATH)
    args = parser.parse_args()

    if args.direction == "import":
        counts = import_csv_data(args.data_root, args.db_path)
    else:
        counts = export_csv_data(args.data_root, args.db_path)
    for table, count in counts.items():
        print(f"{table}: {count}")


if __name__ == "__main__":
    main()
