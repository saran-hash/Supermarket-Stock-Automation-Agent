from storage import sqlite_store
from storage.sales_store import record_sale
from skills.sales_analytics.sales_metrics import calculate_sales_metrics


def _seed_product(db_path, stock=60):
    sqlite_store.initialize_database(db_path)
    with sqlite_store.transaction(db_path) as conn:
        conn.execute(
            "INSERT INTO products (sku_id, product_name, category, base_unit) VALUES ('SKU-1', 'Rice', 'Staples', 'kg')"
        )
        conn.execute(
            "INSERT INTO inventory (sku_id, current_stock, updated_at) VALUES ('SKU-1', ?, '2026-12-14')",
            (stock,),
        )


def test_velocity_and_days_of_stock(tmp_path):
    db = tmp_path / "metrics.db"
    _seed_product(db, stock=60)
    for day in range(1, 11):
        record_sale("SKU-1", 3, sale_date=f"2026-12-{day:02d}", db_path=db)

    result = calculate_sales_metrics(as_of_date="2026-12-10", window_days=10, db_path=db)[0]
    assert result["units_sold"] == 30
    assert result["average_daily_sales"] == 3
    assert result["days_of_stock"] == 20
    assert result["fast_selling"] is False


def test_fast_selling_flag_and_trend(tmp_path):
    db = tmp_path / "fast.db"
    _seed_product(db, stock=12)
    for day in range(1, 8):
        record_sale("SKU-1", 1, sale_date=f"2026-12-{day:02d}", db_path=db)
    for day in range(8, 15):
        record_sale("SKU-1", 3, sale_date=f"2026-12-{day:02d}", db_path=db)

    result = calculate_sales_metrics(as_of_date="2026-12-14", window_days=14, db_path=db)[0]
    assert result["fast_selling"] is True
    assert result["sales_trend_pct"] == 200


def test_no_sales_has_no_divide_by_zero(tmp_path):
    db = tmp_path / "empty.db"
    _seed_product(db)
    result = calculate_sales_metrics(as_of_date="2026-12-14", db_path=db)[0]
    assert result["average_daily_sales"] == 0
    assert result["days_of_stock"] is None


def test_invalid_window_rejected(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="window_days"):
        calculate_sales_metrics(window_days=0, db_path=tmp_path / "invalid.db")
