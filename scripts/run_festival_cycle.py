"""End-to-end historical festival procurement cycle (dry-run by default)."""
from __future__ import annotations

import argparse
import json
import importlib

import storelib
from skills.sales_analytics.festival_replenishment import build_festival_requisitions

run_optimizer = importlib.import_module(
    "skills.procurement-optimizer.select_dealer"
).run_optimizer
run_dispatch = importlib.import_module(
    "skills.po-dispatch.dispatch_po"
).run_dispatch


def run_festival_cycle(festival_name: str, target_year: int, *, live: bool = False) -> dict:
    """Forecast, build requisitions, optimize suppliers and preview/dispatch POs.

    Live dispatch requires explicit opt-in and remains subject to the existing
    dispatch approval/spending guardrails.
    """
    requisition_path = storelib.data_path("orders", "festival_requisitions.json")
    requisitions = build_festival_requisitions(
        festival_name, target_year=target_year, output_path=requisition_path
    )
    plan = run_optimizer(requisitions_path=str(requisition_path)) if requisitions else {}
    orders = run_dispatch(dry_run=not live) if plan else []
    return {
        "festival_name": festival_name,
        "target_year": target_year,
        "mode": "live" if live else "dry_run",
        "requisitions": requisitions,
        "procurement_plan": plan,
        "dispatch_results": orders,
    }


def main():
    parser = argparse.ArgumentParser(description="Run historical festival procurement planning.")
    parser.add_argument("festival", help="Festival name, e.g. Diwali")
    parser.add_argument("--year", type=int, required=True)
    parser.add_argument(
        "--live", action="store_true",
        help="Enable live dispatch; existing approval and spending guardrails still apply",
    )
    args = parser.parse_args()
    result = run_festival_cycle(args.festival, args.year, live=args.live)
    print(json.dumps(result, indent=2, default=str))


if __name__ == "__main__":
    main()
