# Sales Tracking and Historical Demand Workflow

## End-to-end festival planning

Run a dry-run first:

```bash
python scripts/run_festival_cycle.py Diwali --year 2027
```

The runner:
1. Uses historical transactions tagged with the festival.
2. Forecasts demand per SKU using a recency-weighted historical average.
3. Adds the configured safety-stock percentage (default 10%).
4. Subtracts current on-hand stock and outstanding quantities on dispatched/partially received POs.
5. Sends remaining requisitions to the existing supplier optimizer.
6. Previews PO dispatch in dry-run mode.

Live dispatch is opt-in:

```bash
python scripts/run_festival_cycle.py Diwali --year 2027 --live
```

The existing dispatch spending/approval gates remain active. Do not use live mode until supplier contacts, quantities, prices, and approval policies have been tested.

## Daily sales ingestion and analytics

Import a POS CSV each day:

```bash
python scripts/import_sales.py /path/to/daily_pos_export.csv
python scripts/analyze_sales.py --window-days 30
```

Import old festival data:

```bash
python scripts/import_sales.py /path/to/diwali_2025.csv --historical --festival Diwali
python scripts/import_sales.py /path/to/diwali_2024.csv --historical --festival Diwali
```

For daily automation on a Linux host, configure cron to run the import after the POS export is available. Example (adjust paths and time for the store):

```cron
15 2 * * * cd /opt/supermarket-stock && .venv/bin/python scripts/import_sales.py /data/pos/daily_sales.csv >> /var/log/store-sales-import.log 2>&1
30 2 * * * cd /opt/supermarket-stock && .venv/bin/python scripts/analyze_sales.py --window-days 30 >> /var/log/store-sales-analytics.log 2>&1
```

Cron is an operational deployment step, not a hosted scheduler included in this repository. Keep the SQLite database on persistent local storage and back it up. A POS export should have stable transaction/line identifiers; the CSV importer is idempotent when the source file and row order remain stable.

## Important data assumptions

- Use canonical `sku_id` values matching the product master.
- Historical festival records must be tagged with a consistent festival name.
- Import a complete festival selling window for each year, not arbitrary date ranges.
- The current forecast is a transparent baseline; validate it against actual demand before relying on it for purchase decisions.
- Sales records do not directly decrement inventory in this module. Inventory adjustments should be driven by a verified POS-to-stock reconciliation workflow to avoid double-counting.
- Incoming stock counts only quantities remaining on dispatched or partially received purchase orders.
