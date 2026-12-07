"""Scheduled wakeups: one-off reminders and Phase-2 checks."""

from __future__ import annotations

import time
from datetime import datetime

from heare.reactive.tools.ports import Reminders
from heare.reactive.tools.spec import ToolContext, ToolSpec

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
        seconds = int(arguments["in_seconds"])
    except (KeyError, TypeError, ValueError):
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
        raw_id = arguments.get("id")
        if raw_id is None:
            return "Provide numeric 'id' to cancel."
        try:
            intent_id = int(raw_id)
        except (TypeError, ValueError):
            return "Provide numeric 'id' to cancel."
        ok = store.cancel(intent_id, why=None)
        return f"Cancelled wakeup #{intent_id}." if ok else f"Wakeup #{intent_id} not found."

    if action == "update":
        raw_id = arguments.get("id")
        if raw_id is None:
            return "Provide numeric 'id' to update."
        try:
            intent_id = int(raw_id)
        except (TypeError, ValueError):
            return "Provide numeric 'id' to update."
        upd_due: float | None = None
        if arguments.get("at") or arguments.get("in_seconds") is not None:
            upd_due, err = _parse_due(now, arguments)
            if err:
                return _DUE_ERRORS_MODEL[err]
        mode = str(arguments.get("mode") or "").strip().lower()
        upd_why: str | None = "check" if mode == "check" else ("reminder" if mode == "remind" else None)
        if not hasattr(store, "update"):
            return "Store does not support updating wakeups."
        ok = store.update(
            intent_id,
            what=str(arguments["text"]).strip() if arguments.get("text") else None,
            not_before=upd_due,
            until=(upd_due + REMIND_GRACE_S) if upd_due is not None else None,
            why=upd_why,
            quiet_override=(
                bool(arguments["quiet_override"])
                if "quiet_override" in arguments
                else None
            ),
        )
        return f"Updated wakeup #{intent_id}." if ok else f"Wakeup #{intent_id} not found."

    return f"Invalid action '{action}'. Use create, list, update, or cancel."


async def _run_tool(arguments: dict, ctx: ToolContext) -> str:
    assert ctx.reminders is not None
    return await schedule_wakeup(ctx.reminders, ctx.now(), arguments)


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="schedule_wakeup",
        description=(
            "Schedule, list, update, or cancel a future wakeup. Use mode='remind' "
            "for a verbatim reminder to the user, or mode='check' for a silent "
            "heartbeat check that only speaks if warranted."
        ),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["create", "list", "cancel", "update"],
                    "description": "Operation to perform.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["remind", "check"],
                    "description": "remind = verbatim reminder; check = Phase-2 check.",
                },
                "id": {"type": "integer", "description": "Wakeup id for cancel/update."},
                "text": {"type": "string", "description": "Reminder or check prompt text."},
                "in_seconds": {"type": "integer", "description": "Delay in seconds from now."},
                "at": {"type": "string", "description": "ISO-8601 local or aware timestamp."},
                "quiet_override": {
                    "type": "boolean",
                    "description": "Allow a check wakeup during quiet hours.",
                },
            },
            "required": ["action"],
        },
        run=_run_tool,
        toolsets=frozenset({"voice"}),
        acknowledging=True,
        enabled=lambda ctx: ctx.reminders is not None,
    ),
)
