"""Tool definitions and deterministic executors for the Fully Agentic LLM Harness."""

from __future__ import annotations

import glob
import importlib
import json
import sys
from datetime import date as date_type
from pathlib import Path
from typing import Any

import pandas as pd

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))
import storelib
from storage import sqlite_store

run_forecast = importlib.import_module("skills.festival-demand.forecast_demand").run_forecast
run_audit = importlib.import_module("skills.stock-monitor.audit_stock").run_audit
run_optimizer = importlib.import_module("skills.procurement-optimizer.select_dealer").run_optimizer
run_dispatch = importlib.import_module("skills.po-dispatch.dispatch_po").run_dispatch
build_festival_requisitions = importlib.import_module("skills.sales_analytics.festival_replenishment").build_festival_requisitions


def tool_forecast_demand(date: str | None = None, lookahead_days: int = 14) -> dict[str, Any]:
    """Scan upcoming festivals and calculate category demand surge multipliers."""
    target_date = date or date_type.today().isoformat()
    res = run_forecast(eval_date_str=target_date, lookahead_days=lookahead_days)
    return {
        "status": "success",
        "eval_date": target_date,
        "active_events": res.get("active_events", []),
        "category_multipliers": res.get("category_multipliers", {}),
    }


def tool_audit_inventory() -> dict[str, Any]:
    """Audit store inventory against baseline and festival-adjusted reorder points."""
    requisitions = run_audit()
    return {"status": "success", "flagged_items_count": len(requisitions), "requisitions": requisitions}


def tool_optimize_procurement() -> dict[str, Any]:
    """Evaluate wholesale supplier catalogs and select optimal vendors for low-stock items."""
    plan = run_optimizer()
    summary = []
    total_spend = 0.0
    for dealer_id, data in plan.items():
        total_spend += data.get("total_order_value", 0.0)
        summary.append({
            "dealer_id": dealer_id,
            "dealer_name": data.get("dealer_name"),
            "items_count": len(data.get("items", [])),
            "order_value": data.get("total_order_value"),
            "preferred_channel": data.get("preferred_channel"),
            "items": data.get("items", []),
        })
    return {
        "status": "success",
        "total_suppliers": len(plan),
        "total_procurement_value": round(total_spend, 2),
        "procurement_plan": summary,
    }



def tool_optimize_festival_procurement(festival_name: str, target_year: int) -> dict[str, Any]:
    """Build product-level festival requisitions from historical sales and optimize suppliers."""
    requisition_path = storelib.data_path("orders", "festival_requisitions.json")
    requisitions = build_festival_requisitions(
        festival_name,
        target_year=target_year,
        output_path=requisition_path,
    )
    plan = run_optimizer(requisitions_path=str(requisition_path))
    return {
        "status": "success",
        "festival_name": festival_name,
        "target_year": target_year,
        "requisition_count": len(requisitions),
        "requisitions": requisitions,
        "procurement_plan": plan,
    }


def tool_dispatch_orders(dry_run: bool = True) -> dict[str, Any]:
    """Dispatch only eligible POs; high-value live orders require manager approval."""
    orders = run_dispatch(dry_run=dry_run)
    blocked = sum(order.get("status") == "APPROVAL_REQUIRED" for order in orders)
    failed = sum(order.get("status") == "FAILED" for order in orders)
    return {
        "status": "partial" if blocked or failed else "success",
        "mode": "simulation" if dry_run else "live",
        "dispatched_count": sum(order.get("status") in {"DISPATCHED", "SIMULATED"} for order in orders),
        "blocked_count": blocked,
        "failed_count": failed,
        "orders": orders,
    }


def tool_inspect_stock_levels(product_or_sku: str = "") -> dict[str, Any]:
    """Inspect current warehouse and on-shelf stock counts for a product or category."""
    db_path = sqlite_store.ensure_database(data_root=storelib.DATA_ROOT)
    inventory_rows = sqlite_store.get_inventory(db_path)
    if not inventory_rows:
        return {"status": "error", "message": "SQLite inventory is empty"}
    df = pd.DataFrame(inventory_rows)
    if product_or_sku:
        query = product_or_sku.lower()
        matched = df[
            df["product_name"].astype(str).str.lower().str.contains(query, na=False)
            | df["sku_id"].astype(str).str.lower().str.contains(query, na=False)
            | df["category"].astype(str).str.lower().str.contains(query, na=False)
        ]
    else:
        matched = df
    return {"status": "success", "matched_count": len(matched), "items": matched.to_dict(orient="records")}


def tool_inspect_dealer_quotes(product_or_sku: str = "") -> dict[str, Any]:
    """Inspect supplier price lists, MOQs, pack sizes, and delivery latency."""
    price_dir = storelib.data_path("dealers", "price_lists")
    dealer_master = storelib.data_path("dealers", "dealer_master.csv")
    dealers_df = pd.read_csv(dealer_master).set_index("dealer_id") if dealer_master.exists() else None

    target_sku = storelib.norm_sku(product_or_sku) if product_or_sku else ""
    quotes = []
    for filename in glob.glob(str(price_dir / "*.csv")):
        dealer_id = Path(filename).stem
        price_df = pd.read_csv(filename)
        if target_sku:
            price_df = price_df[price_df["sku_id"] == target_sku]
        for _, row in price_df.iterrows():
            dealer_name = (
                dealers_df.loc[dealer_id]["dealer_name"]
                if dealers_df is not None and dealer_id in dealers_df.index
                else dealer_id
            )
            quotes.append({
                "dealer_id": dealer_id,
                "dealer_name": dealer_name,
                "sku_id": row["sku_id"],
                "unit_price": row["unit_price"],
                "moq": row.get("min_order_qty", 1),
                "pack_size": row.get("pack_size", ""),
                "lead_time_days": row.get("lead_time_days", 3),
            })
    return {"status": "success", "target_sku": target_sku, "quotes": quotes}


TOOL_REGISTRY = {
    "forecast_demand": tool_forecast_demand,
    "audit_inventory": tool_audit_inventory,
    "optimize_procurement": tool_optimize_procurement,
    "dispatch_orders": tool_dispatch_orders,
    "inspect_stock_levels": tool_inspect_stock_levels,
    "inspect_dealer_quotes": tool_inspect_dealer_quotes,
}

AGENT_TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "forecast_demand",
            "description": "Scans upcoming holidays and calculates category demand multipliers.",
            "parameters": {
                "type": "object",
                "properties": {
                    "date": {"type": "string", "description": "Optional evaluation date in YYYY-MM-DD format; defaults to today."},
                    "lookahead_days": {"type": "integer", "description": "Number of days ahead to scan."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "audit_inventory",
            "description": "Audits inventory against reorder points and flags deficit items.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "optimize_procurement",
            "description": "Evaluates supplier price lists, MOQs, pack sizes, and lead times.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dispatch_orders",
            "description": "Creates purchase-order artifacts and dispatches eligible orders. Live POs above the configured auto-order cap are blocked unless explicitly approved through the manager approval workflow. Never use dry_run=false to bypass approval.",
            "parameters": {
                "type": "object",
                "properties": {
                    "dry_run": {"type": "boolean", "description": "True simulates dispatch; False attempts live delivery. Defaults to True."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_stock_levels",
            "description": "Queries inventory counts and reorder thresholds for a product, SKU, or category.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_or_sku": {"type": "string", "description": "Product name, SKU, or category; empty means all."}
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_dealer_quotes",
            "description": "Queries supplier prices, MOQs, pack sizes, and lead times for a product.",
            "parameters": {
                "type": "object",
                "properties": {
                    "product_or_sku": {"type": "string", "description": "Product name or SKU."}
                },
                "required": ["product_or_sku"],
            },
        },
    },
]


def execute_tool(tool_name: str, args: dict[str, Any]) -> str:
    """Execute a registered tool deterministically and return JSON string result."""
    func = TOOL_REGISTRY.get(tool_name)
    if not func:
        return json.dumps({"status": "error", "message": f"Unknown tool: {tool_name}"})
    try:
        result = func(**args)
        return json.dumps(result, indent=2, default=str)
    except Exception as exc:
        return json.dumps({"status": "error", "message": str(exc)})
