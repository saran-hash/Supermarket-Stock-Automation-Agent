"""Autonomous ReAct / Tool-Calling Agent Harness for Supermarket Replenishment."""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from agent.llm_client import call_llm_with_tools, get_api_key, get_model
from agent.tools import AGENT_TOOLS_SCHEMA, execute_tool

SYSTEM_INSTRUCTIONS = """You are the Autonomous Supermarket Replenishment Intelligence Copilot.

Operating rules:
1. Never invent stock levels, demand multipliers, prices, or supplier rankings. Use deterministic tools.
2. Use forecast_demand, audit_inventory, optimize_procurement, inspect_stock_levels, and inspect_dealer_quotes as appropriate.
3. A live purchase order above Rs. 50,000 requires explicit manager approval. The dispatch tool enforces this independently; never claim a blocked order was sent.
4. Explain supplier choices, business rationale, and actual dispatch statuses.
5. Prefer a dry-run unless the user clearly requests live dispatch and all approval requirements are met.
"""


class AgenticSupermarketHarness:
    """ReAct loop driving deterministic supermarket skills."""

    def __init__(self, model: str | None = None, max_iterations: int = 8):
        self.model = model or get_model()
        self.max_iterations = max_iterations
        self.history: list[dict[str, Any]] = [{"role": "system", "content": SYSTEM_INSTRUCTIONS}]

    def _fallback_autonomous_planner(self, goal: str) -> str:
        """Run a deterministic workflow when no LLM API key is configured."""
        print("[HARNESS HEURISTIC PLANNER] Analyzing goal and executing autonomous workflow...")
        goal_lower = goal.lower()
        log = []

        if any(word in goal_lower for word in ("festival", "diwali", "forecast", "replenish", "order")):
            target_date = date.today().isoformat()
            f_res = json.loads(execute_tool("forecast_demand", {"date": target_date}))
            events = [event.get("event", "Unknown event") for event in f_res.get("active_events", [])]
            log.append(f"• Demand Scout detected upcoming event: {', '.join(events) or 'None'}. Applied category multipliers.")

        if any(word in goal_lower for word in ("audit", "stock", "replenish", "order")):
            a_res = json.loads(execute_tool("audit_inventory", {}))
            log.append(f"• Stock Monitor audited inventory and flagged {a_res.get('flagged_items_count', 0)} deficit items.")

        if any(word in goal_lower for word in ("procure", "dealer", "vendor", "replenish", "order")):
            o_res = json.loads(execute_tool("optimize_procurement", {}))
            log.append(
                f"• Procurement Optimizer selected suppliers across {o_res.get('total_suppliers', 0)} vendors. "
                f"Total spend: Rs. {o_res.get('total_procurement_value', 0.0):,.2f}."
            )

        if any(word in goal_lower for word in ("dispatch", "send", "replenish", "order")):
            d_res = json.loads(execute_tool("dispatch_orders", {"dry_run": True}))
            log.append(
                f"• Dispatch preview: {d_res.get('dispatched_count', 0)} simulated, "
                f"{d_res.get('blocked_count', 0)} awaiting approval, {d_res.get('failed_count', 0)} failed."
            )

        report = "\n".join(log) or "No workflow tools were needed for this request."
        return (
            f"**Autonomous Replenishment Cycle Completed (Local Planner)**\n\n{report}\n\n"
            "*Set OPENROUTER_API_KEY in .env to enable conversational LLM reasoning.*"
        )

    def run_goal(self, goal: str, verbose: bool = True) -> str:
        """Execute a goal using the LLM tool-calling loop or deterministic fallback."""
        if verbose:
            print(f'\n[GOAL RECEIVED]: "{goal}"')
            print("=" * 80)

        if not get_api_key():
            if verbose:
                print("[NOTE] OPENROUTER_API_KEY not found; using local deterministic executor.\n")
            return self._fallback_autonomous_planner(goal)

        self.history.append({"role": "user", "content": goal})

        for step in range(self.max_iterations):
            if verbose:
                print(f"\n--- [AGENTIC ITERATION {step + 1}/{self.max_iterations}] ---")

            response = call_llm_with_tools(
                messages=self.history,
                tools=AGENT_TOOLS_SCHEMA,
                temperature=0.1,
            )
            if not response:
                print("[WARN] LLM API returned no response.")
                return self._fallback_autonomous_planner(goal)

            self.history.append(response)
            tool_calls = response.get("tool_calls", [])
            content = response.get("content")

            if content and verbose:
                print(f"\n[AGENT THOUGHT]:\n{content}\n")

            if not tool_calls:
                if verbose:
                    print("=" * 80)
                    print("[GOAL COMPLETED]")
                return content or "Task finished."

            for tool_call in tool_calls:
                function = tool_call.get("function", {})
                function_name = function.get("name", "")
                raw_args = function.get("arguments", "{}")
                try:
                    arguments = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    if not isinstance(arguments, dict):
                        raise ValueError("Tool arguments must be a JSON object.")
                except (TypeError, ValueError, json.JSONDecodeError):
                    arguments = {}

                if verbose:
                    print(f"[INVOKING SKILL]: {function_name} {arguments}")

                result = execute_tool(function_name, arguments)
                self.history.append({
                    "role": "tool",
                    "tool_call_id": tool_call.get("id", f"call_{function_name}"),
                    "name": function_name,
                    "content": result,
                })
                if verbose:
                    print(f"[SKILL RESULT]: {result[:250]}{'...' if len(result) > 250 else ''}")

        return "Reached maximum iteration limit before final completion."
