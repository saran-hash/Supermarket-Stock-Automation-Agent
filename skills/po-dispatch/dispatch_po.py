"""Deterministic skill to format and safely dispatch purchase orders."""

from __future__ import annotations

import argparse
import csv
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))
import storelib

from agent.guardrails import check_order_spending_limit
from agent.smart_notifier import generate_whatsapp_po_message, save_notification_artifact
from agent.channels.whatsapp import send_whatsapp_po
from agent.channels.email_delivery import send_email_po


LOG_FIELDS = [
    "po_id", "po_date", "dealer_id", "sku_id", "quantity", "unit",
    "unit_price", "total_amount", "channel_dispatched", "dispatch_status",
    "received_quantity", "line_status",
]


def _plan_signature(dealer_id: str, items: list[dict]) -> tuple:
    """Stable comparable signature for a dealer's item quantities and prices."""
    lines = []
    for item in items:
        lines.append((
            str(item.get("sku_id", "")),
            round(float(item.get("quantity", 0)), 6),
            round(float(item.get("unit_price", 0)), 6),
        ))
    return dealer_id, tuple(sorted(lines))


def _active_duplicate_exists(po_log_path: Path, dealer_id: str, items: list[dict]) -> bool:
    """Return True when an identical live PO is already awaiting/partially received."""
    if not po_log_path.exists() or po_log_path.stat().st_size == 0:
        return False
    try:
        with po_log_path.open("r", newline="", encoding="utf-8-sig") as file:
            rows = list(csv.DictReader(file))
    except (OSError, csv.Error):
        return False

    target = _plan_signature(dealer_id, items)
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("dispatch_status", "").upper() not in {"DISPATCHED", "PARTIALLY_RECEIVED"}:
            continue
        grouped.setdefault(row.get("po_id", ""), []).append(row)

    for po_rows in grouped.values():
        if not po_rows or po_rows[0].get("dealer_id") != dealer_id:
            continue
        existing_items = [{
            "sku_id": row.get("sku_id", ""),
            "quantity": row.get("quantity", 0),
            "unit_price": row.get("unit_price", 0),
        } for row in po_rows]
        try:
            if _plan_signature(dealer_id, existing_items) == target:
                return True
        except (TypeError, ValueError):
            continue
    return False


def run_dispatch(
    dry_run: bool = False,
    procurement_plan: dict | None = None,
    approved_dealer_ids: Iterable[str] | None = None,
) -> list[dict]:
    """Dispatch eligible orders.

    A live order above MAX_AUTO_ORDER_LIMIT is never sent unless its dealer ID
    is explicitly included in approved_dealer_ids by the manager approval flow.
    Dry-run mode can preview such orders but never sends anything externally.
    """
    plan_path = storelib.data_path("orders", "procurement_plan.json")
    po_log_path = storelib.data_path("orders", "po_log.csv")

    if procurement_plan is None:
        if not plan_path.exists():
            print(f"Error: Procurement plan not found at {plan_path}. Run procurement-optimizer first.")
            return []
        with open(plan_path, "r", encoding="utf-8") as file:
            plan = json.load(file)
    else:
        plan = procurement_plan

    if not isinstance(plan, dict) or not plan:
        print("No dealers or items in the procurement plan.")
        return []

    approved_ids = set(approved_dealer_ids or [])
    today = datetime.now()
    today_str = today.strftime("%Y-%m-%d")
    today_compact = today.strftime("%Y%m%d")
    results: list[dict] = []
    log_rows: list[dict] = []

    print("\n" + "=" * 90)
    print(" [PURCHASE ORDER DISPATCH] " + ("[DRY-RUN SIMULATION]" if dry_run else "[LIVE DISPATCH]"))
    print("=" * 90)

    for dealer_id, dealer_data in plan.items():
        if not isinstance(dealer_data, dict):
            continue

        try:
            total_value = float(dealer_data.get("total_order_value", 0))
        except (TypeError, ValueError):
            total_value = float("nan")

        within_limit, limit_message = check_order_spending_limit(total_value)
        explicitly_approved = dealer_id in approved_ids

        if not within_limit and not dry_run and not explicitly_approved:
            print(f"[BLOCKED] {dealer_id}: {limit_message}")
            results.append({
                "dealer_id": dealer_id,
                "dealer_name": dealer_data.get("dealer_name", dealer_id),
                "total_value": total_value,
                "status": "APPROVAL_REQUIRED",
                "message": limit_message,
            })
            continue

        dealer_name = dealer_data.get("dealer_name", dealer_id)
        items = dealer_data.get("items", [])

        if not isinstance(items, list) or not items:
            results.append({
                "dealer_id": dealer_id,
                "dealer_name": dealer_name,
                "total_value": total_value,
                "status": "FAILED",
                "message": "Purchase order must contain at least one item.",
            })
            continue

        if not dry_run and _active_duplicate_exists(po_log_path, dealer_id, items):
            print(f"[DUPLICATE BLOCKED] An identical live PO for {dealer_name} is still open.")
            results.append({
                "dealer_id": dealer_id,
                "dealer_name": dealer_name,
                "total_value": total_value,
                "status": "DUPLICATE_BLOCKED",
                "message": "An identical dispatched or partially received PO already exists.",
            })
            continue

        po_id = f"PO-{today_compact}-{uuid.uuid4().hex[:6].upper()}"
        channel = str(dealer_data.get("preferred_channel", "")).strip().lower()
        phone = dealer_data.get("phone_whatsapp", "")
        email = dealer_data.get("email", "")
        if channel not in {"whatsapp", "email"}:
            status = "FAILED"
            error_message = "Invalid or missing channel/items in procurement plan."
            print(f"[FAILED] {dealer_name}: {error_message}")
            results.append({
                "po_id": po_id, "dealer_id": dealer_id, "dealer_name": dealer_name,
                "total_value": total_value, "status": status, "message": error_message,
            })
            continue

        message = generate_whatsapp_po_message(po_id, dealer_data)
        artifact_path = save_notification_artifact(po_id, "po_message", message)
        print(f"\n* {po_id} -> {dealer_name} ({dealer_id})")
        print(f"  Channel: {channel.upper()} | Total: Rs.{total_value:,.2f}")

        if dry_run:
            status = "SIMULATED"
            print(f"  [Simulation] Message saved to {artifact_path.name}")
        elif channel == "whatsapp":
            status = "DISPATCHED" if phone and send_whatsapp_po(phone, message) else "FAILED"
        else:
            status = (
                "DISPATCHED"
                if email and send_email_po(email, f"Official Purchase Order: {po_id}", message)
                else "FAILED"
            )

        if status == "FAILED":
            print("  [ERROR] Delivery could not be confirmed. Check channel credentials and logs.")
        else:
            print(f"  [OK] {status}")

        for item in items:
            log_rows.append({
                "po_id": po_id,
                "po_date": today_str,
                "dealer_id": dealer_id,
                "sku_id": item.get("sku_id", ""),
                "quantity": item.get("quantity", ""),
                "unit": item.get("base_unit", ""),
                "unit_price": item.get("unit_price", ""),
                "total_amount": item.get("total_amount", ""),
                "channel_dispatched": f"{channel}-dryrun" if dry_run else channel,
                "dispatch_status": status,
                "received_quantity": 0,
                "line_status": "OPEN",
            })

        results.append({
            "po_id": po_id,
            "dealer_id": dealer_id,
            "dealer_name": dealer_name,
            "channel": channel,
            "total_value": total_value,
            "items_count": len(items),
            "status": status,
            "message_artifact": str(artifact_path),
        })

    if log_rows:
        po_log_path.parent.mkdir(parents=True, exist_ok=True)
        file_exists = po_log_path.exists() and po_log_path.stat().st_size > 0
        # Preserve old log entries while migrating the CSV schema for receiving.
        existing_rows = []
        if file_exists:
            with open(po_log_path, "r", newline="", encoding="utf-8-sig") as file:
                reader = csv.DictReader(file)
                existing_rows = list(reader)
        for row in existing_rows:
            row.setdefault("received_quantity", "0")
            row.setdefault("line_status", "OPEN")
        with open(po_log_path, "w", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=LOG_FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(existing_rows)
            writer.writerows(log_rows)

    print("\n" + "-" * 90)
    print(
        f"Processed {len(results)} order(s): "
        f"{sum(r.get('status') == 'DISPATCHED' for r in results)} sent, "
        f"{sum(r.get('status') == 'SIMULATED' for r in results)} simulated, "
        f"{sum(r.get('status') == 'APPROVAL_REQUIRED' for r in results)} awaiting approval, "
        f"{sum(r.get('status') == 'FAILED' for r in results)} failed."
    )
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Safely dispatch purchase orders.")
    parser.add_argument("--dry-run", action="store_true", help="Simulate without external delivery")
    args = parser.parse_args()
    run_dispatch(dry_run=args.dry_run)
