"""Tests for the role_models panel feature."""

from __future__ import annotations

import shutil
from pathlib import Path

from heare.core.i18n import _
from heare.plugins import CallContext, Failed, Kernel, Ok
from heare.plugins.adapters import AllowAll, MemoryBackend

ROLE_MODELS = (
    Path(__file__).resolve().parents[2]
    / "packages" / "heare" / "heare" / "features" / "role_models"
)


class FakeSettings:
    def __init__(self) -> None:
        self.llm_provider = ""
        self.work_provider = ""
        self.work_model = ""
        self.work_cost_cap = 0.0
        self.research_provider = ""
        self.research_model = ""
        self.research_cost_cap = 0.0
        self.deepseek_api_key = "key"
        self.writes: list[tuple[str, object]] = []

    def set(self, key: str, value: object) -> None:
        self.writes.append((key, value))
        setattr(self, key, value)


def features_dir(tmp_path: Path) -> Path:
    root = tmp_path / "features"
    root.mkdir()
    shutil.copytree(
        ROLE_MODELS, root / "role_models",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return root


async def boot(tmp_path: Path, settings: FakeSettings) -> Kernel:
    kernel = Kernel(
        backend=MemoryBackend(),
        approver=AllowAll(),
        services={"settings": settings},
    )
    await kernel.boot(features_dir=features_dir(tmp_path))
    return kernel


async def test_panel_declaration_and_read_shape(tmp_path):
    settings = FakeSettings()
    kernel = await boot(tmp_path, settings)
    try:
        panel = kernel.features["role_models"]
        assert panel.about
        res = await kernel.call("role_models.panel.read", {}, ctx=CallContext(trace="r"))
        assert isinstance(res, Ok)
        view = res.value
        assert view["state"] == "ready"
        assert _("Each role follows the conversation until you pick a model.") in view["note"]
        controls = view["controls"]
        assert [c["name"] for c in controls] == [
            "work_provider", "work_model", "work_cost_cap",
            "research_provider", "research_model", "research_cost_cap",
            "reset",
        ]
        provider = controls[0]
        assert provider["kind"] == "choice"
        assert provider["options"][0]["value"] == ""
        assert any(o["value"] == "deepseek" for o in provider["options"])
        model = controls[1]
        assert model["options"][0]["value"] == ""
        assert any(o["value"] == "deepseek-v4-flash" for o in model["options"])
        cap = controls[2]
        assert cap["kind"] == "text" and cap["value"] == ""
    finally:
        await kernel.stop()


async def test_actions_update_settings_and_validate(tmp_path):
    settings = FakeSettings()
    kernel = await boot(tmp_path, settings)
    try:
        res = await kernel.call(
            "role_models.panel.act",
            {"name": "research_provider", "value": "deepseek"},
            ctx=CallContext(trace="a1"),
        )
        assert isinstance(res, Ok)
        assert settings.research_provider == "deepseek"

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "research_model", "value": "deepseek-v4-pro"},
            ctx=CallContext(trace="a2"),
        )
        assert isinstance(res, Ok) and settings.research_model == "deepseek-v4-pro"

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "research_model", "value": "not-a-model"},
            ctx=CallContext(trace="a3"),
        )
        assert isinstance(res, Failed) and "not-a-model" in res.message

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "research_provider", "value": "nope"},
            ctx=CallContext(trace="a4"),
        )
        assert isinstance(res, Failed) and "nope" in res.message

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "work_cost_cap", "value": "0.25"},
            ctx=CallContext(trace="a5"),
        )
        assert isinstance(res, Ok) and settings.work_cost_cap == 0.25

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "work_cost_cap", "value": "-1"},
            ctx=CallContext(trace="a6"),
        )
        assert isinstance(res, Failed) and _("the cost cap cannot be negative") in res.message

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "work_cost_cap", "value": "maybe"},
            ctx=CallContext(trace="a7"),
        )
        assert isinstance(res, Failed) and _("the cost cap must be a number of dollars") in res.message

        res = await kernel.call("role_models.panel.read", {}, ctx=CallContext(trace="r2"))
        assert isinstance(res, Ok)
        assert "deepseek-v4-pro" in res.value["note"]
        assert "0.25 USD" in res.value["note"]

        res = await kernel.call(
            "role_models.panel.act",
            {"name": "reset", "value": True},
            ctx=CallContext(trace="a8"),
        )
        assert isinstance(res, Ok)
        assert settings.research_provider == ""
        assert settings.research_model == ""
        assert settings.work_cost_cap == 0.0
        res = await kernel.call("role_models.panel.read", {}, ctx=CallContext(trace="r3"))
        assert isinstance(res, Ok)
        assert _("Each role follows the conversation until you pick a model.") in res.value["note"]
    finally:
        await kernel.stop()


async def test_changing_provider_clears_invalid_model(tmp_path):
    settings = FakeSettings()
    settings.research_provider = "deepseek"
    settings.research_model = "deepseek-v4-pro"
    kernel = await boot(tmp_path, settings)
    try:
        res = await kernel.call(
            "role_models.panel.act",
            {"name": "research_provider", "value": "zai"},
            ctx=CallContext(trace="p1"),
        )
        assert isinstance(res, Ok)
        assert settings.research_provider == "zai"
        assert settings.research_model == ""
    finally:
        await kernel.stop()


async def test_unknown_action_is_reported(tmp_path):
    settings = FakeSettings()
    kernel = await boot(tmp_path, settings)
    try:
        res = await kernel.call(
            "role_models.panel.act",
            {"name": "nope", "value": None},
            ctx=CallContext(trace="u1"),
        )
        assert isinstance(res, Failed) and "nope" in res.message and _("unknown action: {name}").format(name="nope") in res.message
    finally:
        await kernel.stop()
