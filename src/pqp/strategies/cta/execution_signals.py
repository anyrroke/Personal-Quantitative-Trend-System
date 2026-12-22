"""Research execution signals (`cta-v1`). Turns the current and the previous ensemble view
into an ACTION label with reasons. Nothing is sent anywhere: these are research references for a
human, and the platform has no order route."""

from __future__ import annotations

from typing import Any

ACTIONS = ("ENTER_LONG", "ENTER_SHORT", "EXIT", "REVERSE", "HOLD", "NO_ACTION")
NOTE = "Research reference only - the platform never places orders."


def action(
    prev_direction: str | None, direction: str, references: dict[str, Any], confidence_label: str
) -> dict[str, Any]:
    p = prev_direction or "NEUTRAL"
    if direction == p:
        act = "HOLD" if direction != "NEUTRAL" else "NO_ACTION"
    elif direction == "NEUTRAL":
        act = "EXIT"
    elif p == "NEUTRAL":
        act = "ENTER_LONG" if direction == "LONG" else "ENTER_SHORT"
    else:
        act = "REVERSE"
    reasons = [f"previous view {p}, current view {direction}"]
    if confidence_label == "LOW" and act in ("ENTER_LONG", "ENTER_SHORT", "REVERSE"):
        reasons.append("LOW confidence: treat as a watch item, not a full-size entry")
    return {
        "action": act,
        "previous": p,
        "current": direction,
        "reasons": reasons,
        "entry": references.get("entry"),
        "stop": references.get("stop"),
        "exit": references.get("exit"),
        "note": NOTE,
    }
