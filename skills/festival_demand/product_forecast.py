"""Product-level festival forecasts from tagged historical sales transactions."""
from __future__ import annotations

from collections import defaultdict

from storage.sales_store import initialize_sales_schema
from storage import sqlite_store


def forecast_festival_demand(
    festival_name: str,
    *,
    target_year: int,
    safety_stock_pct: float = 0.10,
    db_path=None,
) -> list[dict]:
    """Forecast total units per SKU using prior tagged festival seasons.

    Each historical row must be marked is_historical=1 and carry festival_name.
    Per-year SKU totals are weighted linearly by recency (oldest weight 1).
    This is a transparent baseline, not a machine-learning forecast.
    """
    name = str(festival_name or "").strip()
    if not name:
        raise ValueError("festival_name is required")
    if target_year < 1900:
        raise ValueError("target_year must be a valid year")
    if not 0 <= safety_stock_pct <= 1:
        raise ValueError("safety_stock_pct must be between 0 and 1")

    path = initialize_sales_schema(db_path)
    with sqlite_store.connect(path) as conn:
        rows = conn.execute(
            """SELECT sku_id, CAST(substr(sold_at, 1, 4) AS INTEGER) AS sales_year,
                      SUM(quantity_sold) AS quantity
               FROM sales_transactions
               WHERE is_historical = 1
                 AND lower(trim(festival_name)) = lower(?)
                 AND CAST(substr(sold_at, 1, 4) AS INTEGER) < ?
               GROUP BY sku_id, sales_year
               ORDER BY sales_year, sku_id""",
            (name, target_year),
        ).fetchall()

    yearly: dict[str, dict[int, float]] = defaultdict(dict)
    for row in rows:
        yearly[row["sku_id"]][int(row["sales_year"])] = float(row["quantity"])

    forecasts = []
    for sku, year_values in yearly.items():
        years = sorted(year_values)
        weights = {year: index + 1 for index, year in enumerate(years)}
        total_weight = sum(weights.values())
        weighted_demand = sum(year_values[year] * weights[year] for year in years) / total_weight
        forecast = round(weighted_demand, 2)
        buffer_qty = round(forecast * safety_stock_pct, 2)
        forecasts.append({
            "sku_id": sku,
            "festival_name": name,
            "target_year": target_year,
            "historical_years": years,
            "historical_sales_by_year": {str(y): round(year_values[y], 2) for y in years},
            "forecast_demand": forecast,
            "safety_stock_pct": safety_stock_pct,
            "recommended_target_stock": round(forecast + buffer_qty, 2),
            "forecast_method": "recency_weighted_historical_average",
        })
    return sorted(forecasts, key=lambda item: item["sku_id"])
