"""Convert festival forecasts into procurement-compatible requisitions."""
from __future__ import annotations

import json
from pathlib import Path

from storage import sqlite_store
from skills.festival_demand.product_forecast import forecast_festival_demand


def build_festival_requisitions(
    festival_name: str,
    *,
    target_year: int,
    db_path=None,
    output_path: str | Path | None = None,
) -> list[dict]:
    """Subtract on-hand and confirmed inbound PO stock from forecast target stock."""
    path = sqlite_store.initialize_database(db_path)
    forecasts = forecast_festival_demand(
        festival_name, target_year=target_year, db_path=path
    )
    with sqlite_store.connect(path) as conn:
        inventory = {
            row["sku_id"]: dict(row)
            for row in conn.execute(
                """SELECT p.sku_id, p.product_name, p.category, p.base_unit,
                          i.current_stock
                   FROM products p JOIN inventory i ON i.sku_id = p.sku_id"""
            ).fetchall()
        }
        inbound = {
            row["sku_id"]: float(row["incoming_qty"])
            for row in conn.execute(
                """SELECT poi.sku_id,
                          SUM(poi.ordered_quantity - poi.received_quantity) AS incoming_qty
                   FROM purchase_order_items poi
                   JOIN purchase_orders po ON po.po_id = poi.po_id
                   WHERE po.status IN ('DISPATCHED', 'PARTIALLY_RECEIVED')
                   GROUP BY poi.sku_id"""
            ).fetchall()
        }

    requisitions = []
    for forecast in forecasts:
        sku = forecast["sku_id"]
        product = inventory.get(sku)
        if not product:
            # Do not create an order for historical SKUs absent from the live catalogue.
            continue
        on_hand = float(product["current_stock"])
        incoming = inbound.get(sku, 0.0)
        target = float(forecast["recommended_target_stock"])
        order_qty = max(0.0, target - on_hand - incoming)
        if order_qty <= 0:
            continue
        requisitions.append({
            "sku_id": sku,
            "product_name": product["product_name"],
            "category": product["category"],
            "current_stock": on_hand,
            "incoming_stock": round(incoming, 3),
            "forecast_demand": forecast["forecast_demand"],
            "target_stock": target,
            "base_unit": product["base_unit"],
            "deficit": round(max(0.0, target - on_hand - incoming), 3),
            "recommended_order_qty": round(order_qty, 3),
            "reason": f"Historical {festival_name} demand forecast for {target_year}",
        })

    if output_path:
        destination = Path(output_path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(requisitions, indent=2), encoding="utf-8")
    return requisitions
