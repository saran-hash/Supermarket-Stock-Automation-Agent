from storage.sales_store import import_sales_csv
from skills.festival_demand.product_forecast import forecast_festival_demand


def test_weighted_festival_forecast_uses_product_level_history(tmp_path):
    csv_file = tmp_path / "diwali.csv"
    csv_file.write_text(
        "sku_id,quantity_sold,sale_date,festival_name\n"
        "SKU-RICE,100,2023-10-20,Diwali\n"
        "SKU-RICE,200,2024-11-01,Diwali\n"
        "SKU-RICE,400,2025-10-20,Diwali\n"
        "SKU-OIL,50,2025-10-20,Diwali\n"
        "SKU-RICE,999,2026-10-20,Diwali\n",
        encoding="utf-8",
    )
    db = tmp_path / "forecast.db"
    import_sales_csv(csv_file, is_historical=True, db_path=db)

    result = forecast_festival_demand("diwali", target_year=2026, db_path=db)

    rice = next(row for row in result if row["sku_id"] == "SKU-RICE")
    assert rice["historical_sales_by_year"] == {"2023": 100, "2024": 200, "2025": 400}
    assert rice["forecast_demand"] == 283.33
    assert rice["recommended_target_stock"] == 311.66
    assert all(row["target_year"] == 2026 for row in result)


def test_forecast_rejects_invalid_inputs(tmp_path):
    import pytest
    with pytest.raises(ValueError, match="festival_name"):
        forecast_festival_demand("", target_year=2026, db_path=tmp_path / "empty.db")
    with pytest.raises(ValueError, match="safety_stock_pct"):
        forecast_festival_demand("Pongal", target_year=2026, safety_stock_pct=2, db_path=tmp_path / "empty.db")


def test_no_historical_data_returns_empty_list(tmp_path):
    assert forecast_festival_demand(
        "Pongal", target_year=2026, db_path=tmp_path / "none.db"
    ) == []
