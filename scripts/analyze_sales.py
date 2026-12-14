"""Print product sales velocity and stock coverage as JSON."""
from __future__ import annotations

import argparse
import json

from skills.sales_analytics.sales_metrics import calculate_sales_metrics


def main():
    parser = argparse.ArgumentParser(description="Calculate sales velocity and days of stock.")
    parser.add_argument("--as-of", help="End date YYYY-MM-DD; defaults to today")
    parser.add_argument("--window-days", type=int, default=30)
    args = parser.parse_args()
    print(json.dumps(
        calculate_sales_metrics(as_of_date=args.as_of, window_days=args.window_days),
        indent=2,
    ))


if __name__ == "__main__":
    main()
