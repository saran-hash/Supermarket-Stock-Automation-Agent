"""Multi-agent orchestrator connecting Festival Scout, Stock Monitor, and Procurement Agent."""

from __future__ import annotations

import argparse
import importlib
import sys
from pathlib import Path

try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

run_forecast = importlib.import_module("skills.festival-demand.forecast_demand").run_forecast
run_audit = importlib.import_module("skills.stock-monitor.audit_stock").run_audit
run_optimizer = importlib.import_module("skills.procurement-optimizer.select_dealer").run_optimizer
run_dispatch = importlib.import_module("skills.po-dispatch.dispatch_po").run_dispatch

try:
    import agent.guardrails as guardrails
except ImportError:
    import guardrails


class SupermarketAgentOrchestrator:
    """Coordinates the agents for a supermarket inventory replenishment cycle."""

    def run_festival_scout(self, eval_date: str | None = None) -> dict:
        print("\n>>> AGENT 1 [FESTIVAL SCOUT] Running...")
        return run_forecast(eval_date_str=eval_date)

    def run_stock_monitor(self) -> list[dict]:
        print("\n>>> AGENT 2 [STOCK MONITOR] Running...")
        return run_audit()

    def run_procurement_officer(
        self,
        dry_run: bool = False,
        auto_approve: bool = False,
        interactive: bool = False,
    ) -> list[dict]:
        """Create a plan, obtain approvals, then dispatch only that approved plan."""
        print("\n>>> AGENT 3 [PROCUREMENT OFFICER] Running...")
        plan = run_optimizer()
        if not plan:
            print("No purchase orders required at this time.")
            return []

        from agent.smart_notifier import generate_manager_approval_brief, save_notification_artifact

        approved_plan: dict = {}
        approved_dealer_ids: set[str] = set()

        for dealer_id, dealer_data in plan.items():
            order_value = float(dealer_data.get("total_order_value", 0.0))
            approved, message = guardrails.check_order_spending_limit(order_value)

            if approved:
                approved_plan[dealer_id] = dealer_data
                continue

            preview_id = f"PO-PREVIEW-{dealer_id}"
            brief = generate_manager_approval_brief(
                po_id=preview_id,
                dealer_data=dealer_data,
                spending_limit=guardrails.MAX_AUTO_ORDER_LIMIT,
            )
            brief_file = save_notification_artifact(preview_id, "manager_brief", brief)
            print(f"\n{message}\n{brief}")
            print(f"[AUDIT] Manager Brief archived to: {brief_file.name}\n")

            if auto_approve:
                print(f"[{dealer_data['dealer_name']}] Explicitly auto-approved by CLI policy.")
                approved_plan[dealer_id] = dealer_data
                approved_dealer_ids.add(dealer_id)
            elif interactive:
                try:
                    answer = input(
                        f">> Approve PO for {dealer_data['dealer_name']} "
                        f"(Rs.{order_value:,.2f})? [y/N]: "
                    ).strip().lower()
                except EOFError:
                    answer = "n"

                if answer == "y":
                    print(f"[{dealer_data['dealer_name']}] Approved by Store Manager.")
                    approved_plan[dealer_id] = dealer_data
                    approved_dealer_ids.add(dealer_id)
                else:
                    print(f"[{dealer_data['dealer_name']}] Order HELD pending approval.")
            elif dry_run:
                # A dry-run may preview a high-value PO, but can never authorize live sending.
                print(f"[{dealer_data['dealer_name']}] High-value PO included for simulation only.")
                approved_plan[dealer_id] = dealer_data
            else:
                print(f"[{dealer_data['dealer_name']}] Live order BLOCKED pending Store Manager approval.")

        if not approved_plan:
            print("No approved purchase orders to dispatch.")
            return []

        return run_dispatch(
            dry_run=dry_run,
            procurement_plan=approved_plan,
            approved_dealer_ids=approved_dealer_ids,
        )

    def run_full_lifecycle(
        self,
        eval_date: str | None = None,
        dry_run: bool = False,
        auto_approve: bool = False,
        interactive: bool = False,
    ):
        """Execute the end-to-end replenishment pipeline."""
        print("=" * 80)
        print(" [STARTING AUTONOMOUS SUPERMARKET INVENTORY REPLENISHMENT CYCLE]")
        print("=" * 80)

        self.run_festival_scout(eval_date=eval_date)
        audit_result = self.run_stock_monitor()

        if not audit_result:
            print("\n[OK] All stock levels healthy. No procurement required.")
            return []

        result = self.run_procurement_officer(
            dry_run=dry_run,
            auto_approve=auto_approve,
            interactive=interactive,
        )

        print("\n" + "=" * 80)
        print(" [REPLENISHMENT CYCLE COMPLETED]")
        print("=" * 80)
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Supermarket Autonomous Multi-Agent Orchestrator.")
    parser.add_argument("--date", type=str, help="Simulation evaluation date (YYYY-MM-DD)")
    parser.add_argument("--live", action="store_true", help="Execute live dispatch instead of dry-run")
    parser.add_argument("--auto-approve", action="store_true", help="Explicitly auto-approve high-value POs")
    parser.add_argument("--interactive", action="store_true", help="Prompt manager for high-value orders")
    args = parser.parse_args()

    orchestrator = SupermarketAgentOrchestrator()
    orchestrator.run_full_lifecycle(
        eval_date=args.date,
        dry_run=not args.live,
        auto_approve=args.auto_approve,
        interactive=args.interactive,
    )
