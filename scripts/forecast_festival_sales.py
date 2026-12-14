"""Generate a product-level forecast from historical festival sales."""
from __future__ import annotations

import argparse
import json

from skills.festival_demand.product_forecast import forecast_festival_demand


def main():
    parser = argparse.ArgumentParser(description="Forecast product demand for a festival.")
    parser.add_argument("festival", help="Festival name, e.g. Diwali")
    parser.add_argument("--year", type=int, required=True, help="Target festival year")
    parser.add_argument("--safety-stock-pct", type=float, default=0.10)
    args = parser.parse_args()
    result = forecast_festival_demand(
        args.festival, target_year=args.year, safety_stock_pct=args.safety_stock_pct
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
