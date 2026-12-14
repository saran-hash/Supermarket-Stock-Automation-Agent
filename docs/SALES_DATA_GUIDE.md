# Sales Data Foundation

The sales module stores transaction-level sales in SQLite while keeping inventory, purchase orders, and receipts in the existing transactional store.

## CSV format

Required columns: `sku_id`, `quantity_sold`, `sale_date`.

Optional columns: `sale_line_id`, `transaction_id`, `unit`, `unit_price`, `total_amount`, `festival_name`.

Use canonical SKU identifiers from the product catalogue. Dates may use ISO (`YYYY-MM-DD`), `DD-MM-YYYY`, or `DD/MM/YYYY` format.

## Import

Historical festival data:

```bash
python scripts/import_sales.py path/to/festival_sales.csv --historical --festival Diwali
```

Daily POS export:

```bash
python scripts/import_sales.py path/to/daily_sales.csv
```

Imports are idempotent for a stable source file and line ordering. The importer reports invalid rows rather than silently dropping them. It does not modify on-hand inventory; sales and stock movements remain separate records.

## Python API

- `initialize_sales_schema(db_path=None)`
- `import_sales_csv(csv_path, is_historical=False, festival_name=None, db_path=None)`
- `record_sale(sku_id, quantity_sold, ...)`
- `get_sales_rows(sku_id=None, start_date=None, end_date=None, historical=None)`

The sales table is initialized additively and does not alter the existing SQLite inventory/PO schema.
