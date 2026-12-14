from pathlib import Path

import pytest

from storage.sales_store import (
    SalesDataError,
    get_sales_rows,
    import_sales_csv,
    initialize_sales_schema,
    record_sale,
)


def test_historical_csv_import_and_idempotency(tmp_path):
    csv_file = tmp_path / "festival.csv"
    csv_file.write_text(
        "transaction_id,sku_id,quantity_sold,unit,unit_price,sale_date,festival_name\n"
        "T-1,SKU-RICE,5,kg,60,2025-10-10,Diwali\n"
        "T-2,SKU-OIL,2,pcs,140,10-10-2025,Diwali\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "test.db"

    first = import_sales_csv(csv_file, is_historical=True, db_path=db_path)
    second = import_sales_csv(csv_file, is_historical=True, db_path=db_path)

    assert first["inserted"] == 2
    assert first["errors"] == []
    assert second["inserted"] == 0
    assert second["skipped"] == 2
    rows = get_sales_rows(historical=True, db_path=db_path)
    assert len(rows) == 2
    assert rows[0]["festival_name"] == "Diwali"


def test_record_live_sale_is_not_historical(tmp_path):
    db_path = tmp_path / "live.db"
    sale_id = record_sale("SKU-1", 3, unit_price=12.5, sale_date="2026-12-14", db_path=db_path)

    rows = get_sales_rows(db_path=db_path)
    assert len(rows) == 1
    assert rows[0]["sale_line_id"] == sale_id
    assert rows[0]["total_amount"] == 37.5
    assert rows[0]["is_historical"] == 0


def test_invalid_rows_reported_without_importing(tmp_path):
    csv_file = tmp_path / "bad.csv"
    csv_file.write_text(
        "sku_id,quantity_sold,sale_date\nSKU-1,-2,2026-01-01\nSKU-2,1,not-a-date\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "bad.db"

    result = import_sales_csv(csv_file, db_path=db_path)

    assert result["inserted"] == 0
    assert len(result["errors"]) == 2
    assert get_sales_rows(db_path=db_path) == []


def test_missing_required_columns_raise(tmp_path):
    csv_file = tmp_path / "missing.csv"
    csv_file.write_text("sku_id,quantity_sold\nSKU-1,2\n", encoding="utf-8")

    with pytest.raises(SalesDataError, match="Missing required columns"):
        import_sales_csv(csv_file, db_path=tmp_path / "missing.db")


def test_sales_date_filtering(tmp_path):
    db_path = tmp_path / "dates.db"
    record_sale("SKU-1", 1, sale_date="2026-12-01", db_path=db_path)
    record_sale("SKU-1", 2, sale_date="2026-12-10", db_path=db_path)

    rows = get_sales_rows(
        sku_id="SKU-1", start_date="2026-12-05", end_date="2026-12-31", db_path=db_path
    )
    assert len(rows) == 1
    assert rows[0]["quantity_sold"] == 2
