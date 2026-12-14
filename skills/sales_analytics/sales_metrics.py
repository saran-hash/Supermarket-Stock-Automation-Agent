"""Deterministic sales velocity and inventory coverage analytics."""
from __future__ import annotations

from datetime import date, timedelta

from storage import sqlite_store
from storage.sales_store import initialize_sales_schema


def calculate_sales_metrics(
    *,
    as_of_date: str | None = None,
    window_days: int = 30,
    db_path=None,
) -> list[dict]:
    """Calculate product-level sales velocity, trend, and days of stock.

    Average daily sales divides by every calendar day in the requested window,
    including zero-sale days. Inventory is on-hand stock only; pending inbound
    PO quantities are deliberately not added until their status is modelled here.
    """
    if window_days < 1:
        raise ValueError("window_days must be at least 1")
    end = date.fromisoformat(as_of_date) if as_of_date else date.today()
    start = end - timedelta(days=window_days - 1)
    path = initialize_sales_schema(db_path)

    with sqlite_store.connect(path) as conn:
        products = conn.execute(
            """SELECT p.sku_id, p.product_name, p.category, p.base_unit,
                      COALESCE(i.current_stock, 0) AS current_stock
               FROM products p LEFT JOIN inventory i ON i.sku_id = p.sku_id
               ORDER BY p.product_name"""
        ).fetchall()
        sales = conn.execute(
            """SELECT sku_id, SUM(quantity_sold) AS quantity
               FROM sales_transactions
               WHERE sold_at >= ? AND sold_at <= ?
               GROUP BY sku_id""",
            (start.isoformat(), end.isoformat()),
        ).fetchall()
        recent_start = end - timedelta(days=6)
        prior_start = recent_start - timedelta(days=7)
        prior = conn.execute(
            """SELECT sku_id, SUM(quantity_sold) AS quantity
               FROM sales_transactions
               WHERE sold_at >= ? AND sold_at < ?
               GROUP BY sku_id""",
            (prior_start.isoformat(), recent_start.isoformat()),
        ).fetchall()
        recent = conn.execute(
            """SELECT sku_id, SUM(quantity_sold) AS quantity
               FROM sales_transactions
               WHERE sold_at >= ? AND sold_at <= ?
               GROUP BY sku_id""",
            (recent_start.isoformat(), end.isoformat()),
        ).fetchall()

    totals = {row["sku_id"]: float(row["quantity"]) for row in sales}
    prior_totals = {row["sku_id"]: float(row["quantity"]) for row in prior}
    recent_totals = {row["sku_id"]: float(row["quantity"]) for row in recent}
    results = []
    for product in products:
        sku = product["sku_id"]
        sold = totals.get(sku, 0.0)
        avg_daily = sold / window_days
        stock = float(product["current_stock"])
        prior_avg = prior_totals.get(sku, 0.0) / 7
        recent_avg = recent_totals.get(sku, 0.0) / 7
        trend_pct = (
            round(((recent_avg - prior_avg) / prior_avg) * 100, 2)
            if prior_avg > 0 else None
        )
        results.append({
            "sku_id": sku,
            "product_name": product["product_name"],
            "category": product["category"],
            "unit": product["base_unit"],
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
            "window_days": window_days,
            "units_sold": round(sold, 3),
            "average_daily_sales": round(avg_daily, 3),
            "current_stock": round(stock, 3),
            "days_of_stock": round(stock / avg_daily, 2) if avg_daily > 0 else None,
            "previous_7_day_avg": round(prior_avg, 3),
            "recent_7_day_avg": round(recent_avg, 3),
            "sales_trend_pct": trend_pct,
            "fast_selling": avg_daily > 0 and stock / avg_daily <= 7,
        })
    return results
