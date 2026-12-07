"""List and merge open attention plans."""

from __future__ import annotations

from typing import Any

from heare.core.i18n import _
from heare.reactive.tools.spec import ToolContext, ToolSpec


async def _run_plans(arguments: dict[str, Any], ctx: ToolContext) -> str:
    plans = ctx.plans.plans() if ctx.plans is not None else []
    if not plans:
        return "Nothing is on your mind."
    return "\n".join(
        f"{plan['id']} · {plan['label']} ({plan.get('state', 'alive')}, "
        f"said {plan['said']})"
        for plan in plans
    )


async def _run_merge_plans(arguments: dict[str, Any], ctx: ToolContext) -> str:
    if ctx.plans is None:
        return _("No plans are open.")
    keep = str(arguments.get("keep") or "")
    drop = str(arguments.get("drop") or "")
    label = str(arguments.get("label") or "")
    return _("Merged.") if ctx.plans.merge_plans(keep, drop, label) else _("No such plan.")


TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="plans",
        description=(
            "List the unfinished things you are carrying: id, label, and state. "
            "Call it when the person asks what is on your mind, or before "
            "merging two entries that may be the same thing said in different words."
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        run=_run_plans,
        toolsets=frozenset({"voice", "minimal"}),
        read_only=True,
        enabled=lambda ctx: ctx.plans is not None,
    ),
    ToolSpec(
        name="merge_plans",
        description=(
            "Fold two entries from plans into one when they are the same "
            "unfinished thing — the person may have said it twice in other "
            "words or with typos. Keep one, drop the other. Use only when you "
            "are sure; a wrong merge forgets a real thing."
        ),
        parameters={
            "type": "object",
            "properties": {
                "keep": {
                    "type": "string",
                    "description": "The id of the entry to keep, from plans.",
                },
                "drop": {
                    "type": "string",
                    "description": "The id of the entry to fold into it.",
                },
                "label": {
                    "type": "string",
                    "description": (
                        "The label the merged entry should carry — the clearer "
                        "wording, not a typo. Leave it out to keep the label of "
                        "the entry you keep."
                    ),
                },
            },
            "required": ["keep", "drop"],
        },
        run=_run_merge_plans,
        toolsets=frozenset({"voice"}),
        acknowledging=True,
        enabled=lambda ctx: ctx.plans is not None,
    ),
)
