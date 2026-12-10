"""Safety policies, budget authorization gates, and sandboxing."""

from __future__ import annotations

import math
import re
from typing import Tuple

MAX_AUTO_ORDER_LIMIT = 50000.0

FORBIDDEN_COMMANDS = {
    "rm", "del", "erase", "format", "shutdown", "drop", "truncate", "chmod", "chown"
}


def check_order_spending_limit(order_value: float) -> Tuple[bool, str]:
    """Return whether an order is within the automatic dispatch budget."""
    try:
        value = float(order_value)
    except (TypeError, ValueError):
        return False, "INVALID_ORDER_VALUE: Order value must be a valid number."

    if not math.isfinite(value) or value < 0:
        return False, "INVALID_ORDER_VALUE: Order value must be finite and non-negative."

    if value > MAX_AUTO_ORDER_LIMIT:
        return (
            False,
            f"HIGH_VALUE_THRESHOLD: PO value of Rs.{value:,.2f} exceeds auto-order cap "
            f"of Rs.{MAX_AUTO_ORDER_LIMIT:,.2f}. Human approval required.",
        )
    return True, "Approved for automated dispatch."


def validate_command(cmd_str: str) -> bool:
    """Ensure agent execution does not invoke destructive system operations."""
    tokens = re.findall(r"\b\w+\b", cmd_str.lower())
    return not any(token in FORBIDDEN_COMMANDS for token in tokens)
