"""Scheduled wakeups: one-off reminders and Phase-2 checks."""

from __future__ import annotations

import time
from datetime import datetime

from heare.reactive.tools.ports import Reminders

# A reminder is a one-off, not a schedule: it waits at most a month, and
# after it is due it is still worth saying for a week.
REMIND_MAX_S = 30 * 24 * 3600
REMIND_GRACE_S = 7 * 24 * 3600


_DUE_ERRORS_MODEL = {
    "invalid": "Invalid or missing wakeup time ('at' or 'in_seconds').",
    "past": "Requested wakeup time is in the past.",
    "too_far": "Requested wakeup time is too far ahead (max 30 days).",
}


def _parse_due(now: float, arguments: dict) -> tuple[float | None, str]:
    """Parse ``at`` (ISO) or ``in_seconds`` into a due timestamp or an error key."""
    at = str(arguments.get("at") or "").strip()
    if at:
        try:
            moment = datetime.fromisoformat(at)
        except ValueError:
            return None, "invalid"
        if moment.tzinfo is None:
            # A naive time is local wall time: mktime reads the zone rules for
            # that date, so a reminder still lands where the clock says after
            # the clocks change — a fixed offset would drift by an hour.
            due = time.mktime(moment.timetuple()) + moment.microsecond / 1_000_000
        else:
            due = moment.timestamp()
        if due <= now:
            return None, "past"
        if due - now > REMIND_MAX_S:
            return None, "too_far"
        return due, ""
    if arguments.get("in_seconds") is None:
        return None, "invalid"
    try:
        seconds = int(arguments.get("in_seconds"))
    except (TypeError, ValueError):
        return None, "invalid"
    if seconds <= 0:
        return None, "past"
    if seconds > REMIND_MAX_S:
        return None, "too_far"
    return now + seconds, ""


async def schedule_wakeup(store: Reminders, now: float, arguments: dict) -> str:
    """Create, list, update, or cancel a ``remind`` (verbatim) or ``check`` (Phase-2) wakeup."""
    action = str(arguments.get("action") or "list").strip().lower()
    if action == "list":
        items = store.wakeups(now) if hasattr(store, "wakeups") else store.reminders(now)
        if not items:
            return "No scheduled wakeups."
        lines = []
        for item in items:
            mode = "check" if getattr(item, "why", "reminder") == "check" else "remind"
            delta = int((item.not_before or now) - now)
            when = "due now" if delta <= 0 else f"in {max(1, delta // 60)} min"
            lines.append(f"{item.id}. [{mode}] {item.what} — {when}")
        return "Scheduled wakeups:\n" + "\n".join(lines)

    if action == "create":
        text = str(arguments.get("text") or "").strip()
        if not text:
            return "Missing 'text' for schedule_wakeup create."
        mode = str(arguments.get("mode") or "remind").strip().lower()
        if mode not in ("remind", "check"):
            return "Invalid 'mode': must be 'remind' or 'check'."
        due, err = _parse_due(now, arguments)
        if err or due is None:
            return _DUE_ERRORS_MODEL[err]
        why = "check" if mode == "check" else "reminder"
        quiet_override = bool(arguments.get("quiet_override", False))
        kwargs: dict = dict(
            what=text[:200], why=why, weight=3, about=why,
            not_before=due, until=due + REMIND_GRACE_S,
        )
        if quiet_override:
            kwargs["quiet_override"] = True
        created = store.hold(**kwargs)
        return f"Scheduled {mode} wakeup #{getattr(created, 'id', '?')}."

    if action == "cancel":
        try:
            intent_id = int(arguments.get("id"))
        except (TypeError, ValueError):
            return "Provide numeric 'id' to cancel."
        ok = store.cancel(intent_id, why=None)
        return f"Cancelled wakeup #{intent_id}." if ok else f"Wakeup #{intent_id} not found."

    if action == "update":
        try:
            intent_id = int(arguments.get("id"))
        except (TypeError, ValueError):
            return "Provide numeric 'id' to update."
        due: float | None = None
        if arguments.get("at") or arguments.get("in_seconds") is not None:
            due, err = _parse_due(now, arguments)
            if err:
                return _DUE_ERRORS_MODEL[err]
        mode = str(arguments.get("mode") or "").strip().lower()
        why = "check" if mode == "check" else ("reminder" if mode == "remind" else None)
        if not hasattr(store, "update"):
            return "Store does not support updating wakeups."
        ok = store.update(
            intent_id,
            what=str(arguments["text"]).strip() if arguments.get("text") else None,
            not_before=due,
            until=(due + REMIND_GRACE_S) if due is not None else None,
            why=why,
            quiet_override=(
                bool(arguments["quiet_override"])
                if "quiet_override" in arguments
                else None
            ),
        )
        return f"Updated wakeup #{intent_id}." if ok else f"Wakeup #{intent_id} not found."

    return f"Invalid action '{action}'. Use create, list, update, or cancel."
