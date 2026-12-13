"""Models per role: delegated and background roles (work, research, analyst, factcheck) and a cap."""

from __future__ import annotations

from typing import TYPE_CHECKING

from heare.core.i18n import N_, _
from heare.features import Feature, Features
from heare.providers import PROVIDERS

if TYPE_CHECKING:
    from heare.brain import Brain

_ROLES = {
    "work": N_("work"),
    "research": N_("research"),
    "analyst": N_("analyst"),
    "factcheck": N_("factcheck"),
}


def _main(brain: Brain) -> str:
    default = next(iter(PROVIDERS), "deepseek")
    return str(getattr(brain.settings, "llm_provider", "") or default).lower()


def _providers(brain: Brain, current: str) -> list[dict[str, str]]:
    names = []
    for name, cfg in PROVIDERS.items():
        if (getattr(brain.settings, cfg.api_key_attr, None)
                or name in (_main(brain), current)):
            names.append(name)
    if not names:
        names = [_main(brain)]
    return [{"value": "", "label": _("same as conversation")}] + [
        {"value": name, "label": PROVIDERS[name].display_name} for name in names
    ]


def _models(provider: str, current: str) -> list[dict[str, str]]:
    cfg = PROVIDERS.get(provider)
    names = list(cfg.model_whitelist) if cfg and cfg.model_whitelist else []
    if cfg and not names:
        names = [cfg.default_model]
    if current and current not in names:
        names.append(current)
    return [{"value": "", "label": _("provider default")}] + [
        {"value": name, "label": name} for name in names
    ]


def _allowed(provider: str, model: str) -> bool:
    cfg = PROVIDERS.get(provider)
    if cfg is None:
        return False
    return not cfg.model_whitelist or model in cfg.model_whitelist


def _cap(value: object) -> float:
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        raise ValueError(_("the cost cap must be a number of dollars")) from None
    if number < 0:
        raise ValueError(_("the cost cap cannot be negative"))
    return round(number, 6)


def build(brain: Brain, features: Features) -> Feature:
    def read() -> dict[str, object]:
        controls: list[dict[str, object]] = []
        for role, label in _ROLES.items():
            provider = str(getattr(brain.settings, f"{role}_provider", "") or "")
            model = str(getattr(brain.settings, f"{role}_model", "") or "")
            cap = _cap(getattr(brain.settings, f"{role}_cost_cap", 0.0) or 0.0)
            effective = provider or _main(brain)
            controls += [
                {"kind": "choice", "name": f"{role}_provider",
                 "label": f"{_(label)} · {_('provider')}",
                 "value": provider, "options": _providers(brain, provider)},
                {"kind": "choice", "name": f"{role}_model",
                 "label": f"{_(label)} · {_('model')}",
                 "value": model, "options": _models(effective, model)},
                {"kind": "text", "name": f"{role}_cost_cap",
                 "label": f"{_(label)} · {_('cost cap, USD')}",
                 "value": "" if not cap else f"{cap:g}", "hint": _("0 — no cap")},
                {"kind": "button", "name": f"reset_{role}", "label": _("reset")},
            ]
        chosen = []
        for role, label in _ROLES.items():
            provider = str(getattr(brain.settings, f"{role}_provider", "") or "")
            model = str(getattr(brain.settings, f"{role}_model", "") or "")
            cap = _cap(getattr(brain.settings, f"{role}_cost_cap", 0.0) or 0.0)
            if not provider and not model and not cap:
                continue
            said = f"{_(label)}: {model or _('provider default')}"
            if cap:
                said += f" ({cap:g} USD)"
            chosen.append(said)
        return {
            "state": "ready",
            "note": (" · ".join(chosen) if chosen
                     else _("Each role follows the conversation until you pick a model.")),
            "controls": controls,
        }

    async def write(name: str, value: object) -> None:
        if name.startswith("reset_"):
            role = name[len("reset_"):]
            if role not in _ROLES:
                raise ValueError(_("unknown role: {role}").format(role=role))
            for field in ("provider", "model"):
                brain.settings.set(f"{role}_{field}", "")
            brain.settings.set(f"{role}_cost_cap", 0.0)
            return
        for role in _ROLES:
            if name == f"{role}_provider":
                provider = str(value or "").strip().lower()
                if provider and provider not in PROVIDERS:
                    raise ValueError(_("unknown provider: {provider}").format(
                        provider=provider))
                brain.settings.set(name, provider)
                model = str(getattr(brain.settings, f"{role}_model", "") or "")
                if model and not _allowed(provider or _main(brain), model):
                    brain.settings.set(f"{role}_model", "")
                return
            if name == f"{role}_model":
                model = str(value or "").strip()
                provider = str(getattr(brain.settings, f"{role}_provider", "")
                               or _main(brain))
                if model and not _allowed(provider, model):
                    raise ValueError(_("{model} is not allowed for {provider}").format(
                        model=model, provider=provider))
                brain.settings.set(name, model)
                return
            if name == f"{role}_cost_cap":
                brain.settings.set(name, _cap(value))
                return
        raise ValueError(_("unknown action: {name}").format(name=name))

    return Feature(
        id="role_models",
        title=N_("Models per role"),
        about=N_("Pick models and cost caps for background loops: work, analyst, and factcheck."),
        group="work",
        order=20,
        read=read,
        write=write,
    )
