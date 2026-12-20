"""Validation and runtime edge cases for plugin declarations and channels."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from heare.kernel import CallContext, Kernel
from heare.kernel.adapters import AllowAll, MemoryBackend
from tests.heare.plugin_support import write_plugin


RUN = "async def _run(call, args):\n    return 'ok'\n\n"


class FixedClock:
    def now(self) -> float:
        return 1_760_000_000.0

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(0)


def make_kernel() -> Kernel:
    return Kernel(clock=FixedClock(), backend=MemoryBackend(), approver=AllowAll())


def write_declaration(
    root: Path,
    expression: str,
    *,
    needs: tuple[str, ...] = ("events",),
) -> None:
    indented = "\n".join(
        f"    {line}" if line else "" for line in expression.splitlines()
    )
    write_plugin(
        root,
        "probe",
        RUN + "async def setup(plugin):\n" + indented + "\n",
        needs=needs,
    )


async def settle(turns: int = 40) -> None:
    for _ in range(turns):
        await asyncio.sleep(0)


async def reject(
    tmp_path: Path,
    expression: str,
    match: str = "",
    *,
    exception: type[BaseException] | tuple[type[BaseException], ...] = ValueError,
) -> None:
    write_declaration(tmp_path, expression)
    kernel = make_kernel()
    try:
        with pytest.raises(exception, match=match):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


SKILL_BAD = [
    ("plugin.skill('Bad', about='x', run=_run)", "bad skill name"),
    ("plugin.skill('x', about='x', run=_run)", "bad skill name"),
    (
        "plugin.skill('ok_skill', about='   ', run=_run)",
        "about is required",
    ),
    (
        "plugin.skill('ok_skill', about='x', params='object', run=_run)",
        "params must be a JSON-schema object",
    ),
    (
        "plugin.skill('ok_skill', about='x',"
        " params={'type': 'string'}, run=_run)",
        "params must be a JSON-schema object",
    ),
    (
        "plugin.skill('ok_skill', about='x', run=3)",
        "run must be callable",
    ),
    (
        "plugin.skill('ok_skill', about='x', effect='remote', run=_run)",
        "effect must be one of",
    ),
    (
        "plugin.skill('ok_skill', about='x', within=0, run=_run)",
        "within must be positive",
    ),
    (
        "plugin.skill('ok_skill', about='x', within=-5, run=_run)",
        "within must be positive",
    ),
    (
        "plugin.skill('ok_skill', about='x', tier='admin', run=_run)",
        "tier must be read, write, exec or none",
    ),
    (
        "plugin.skill('ok_skill', about='x', toolsets='work', run=_run)",
        "toolsets must be a list of names",
    ),
    (
        "plugin.skill('ok_skill', about='x', toolsets=[3], run=_run)",
        "toolsets must be a list of names",
    ),
    (
        "plugin.skill('ok_skill', about='x', toolsets=['  '], run=_run)",
        "toolsets must be a list of names",
    ),
    (
        "plugin.skill('ok_skill', about='x', model='Bad-Model', run=_run)",
        "model name is invalid",
    ),
    (
        "plugin.skill('ok_skill', about='x', model=3, run=_run)",
        "model name is invalid",
    ),
]


@pytest.mark.parametrize(("expression", "match"), SKILL_BAD)
async def test_invalid_skill_declarations_are_rejected(tmp_path, expression, match):
    await reject(tmp_path, expression, match)


PROCESS_BAD = [
    ("plugin.process([])", "command must be a non-empty list of strings"),
    ("plugin.process('echo hi')", "command must be a non-empty list of strings"),
    ("plugin.process([3])", "command must be a non-empty list of strings"),
    (
        "plugin.process(['echo', ''])",
        "command must be a non-empty list of strings",
    ),
    (
        "plugin.process(['echo'], cwd=3)",
        "cwd must be a string",
    ),
    (
        "plugin.process(['echo'], env='A=1')",
        "env must be a mapping of strings",
    ),
    (
        "plugin.process(['echo'], env={'A': 1})",
        "env must be a mapping of strings",
    ),
    (
        "plugin.process(['echo'], env={1: 'x'})",
        "env must be a mapping of strings",
    ),
    (
        "plugin.process(['echo'], restart='sometimes')",
        "restart must be one of",
    ),
    (
        "plugin.process(['echo'], backoff='fast')",
        "backoff must be a number",
    ),
    (
        "plugin.process(['echo'], backoff=0)",
        "backoff must be positive",
    ),
    (
        "plugin.process(['echo'], backoff=-1)",
        "backoff must be positive",
    ),
    (
        "plugin.process(['echo'], stop_timeout='soon')",
        "stop_timeout must be a number",
    ),
    (
        "plugin.process(['echo'], stop_timeout=0)",
        "stop_timeout must be positive",
    ),
    (
        "plugin.process(['echo'], stop_timeout=-2)",
        "stop_timeout must be positive",
    ),
]


@pytest.mark.parametrize(("expression", "match"), PROCESS_BAD)
async def test_invalid_process_declarations_are_rejected(tmp_path, expression, match):
    await reject(tmp_path, expression, match)


PANEL_BAD = [
    ("plugin.panel('   ', read=_run)", "panel title is required"),
    ("plugin.panel('P', read=None)", "panel needs read"),
    ("plugin.panel('P', read=3)", "panel needs read"),
    ("plugin.panel('P', read=_run, act=3)", "panel act must be callable"),
    (
        "plugin.panel('P', read=_run, effect='weird')",
        "panel effect must be one of",
    ),
    (
        "plugin.panel('P', read=_run, order='first')",
        "invalid literal for int",
    ),
]


@pytest.mark.parametrize(("expression", "match"), PANEL_BAD)
async def test_invalid_panel_declarations_are_rejected(tmp_path, expression, match):
    await reject(tmp_path, expression, match)


ON_AND_HOOK_BAD = [
    ("plugin.on('', _run)", "may not listen to ''"),
    ("plugin.on('elsewhere.tick', _run)", "may not listen to 'elsewhere.tick'"),
    ("plugin.hook('', _run)", "hook event must be a non-empty string"),
    ("plugin.hook('   ', _run)", "hook event must be a non-empty string"),
    ("plugin.hook('exit', 3)", "hook 'exit' must be callable"),
]


@pytest.mark.parametrize(("expression", "match"), ON_AND_HOOK_BAD)
async def test_invalid_on_and_hook_declarations_are_rejected(
    tmp_path, expression, match
):
    await reject(tmp_path, expression, match, exception=(ValueError, PermissionError))


DECLARATION_BAD = [
    ("return []", "not return a declaration"),
    ("return {}", "not return a declaration"),
    ("plugin.emits('')", "emits topics must be non-empty strings"),
    ("plugin.emits(1)", "emits topics must be non-empty strings"),
    (
        "plugin.emits('stranger.topic')",
        "emits 'stranger.topic' outside its namespace",
    ),
    (
        "plugin.emits('probe.missing')",
        "emits 'probe.missing' but nobody listens",
    ),
]


@pytest.mark.parametrize(("expression", "match"), DECLARATION_BAD)
async def test_bad_declarations_and_emits_are_rejected(tmp_path, expression, match):
    await reject(tmp_path, expression, match)


VALID_PLUGIN = "async def setup(plugin):\n    pass\n"


async def test_missing_manifest_is_rejected(tmp_path):
    folder = write_plugin(tmp_path, "probe", VALID_PLUGIN)
    (folder / "plugin.toml").unlink()
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError, match="plugin.toml is required"):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


async def test_missing_module_is_rejected(tmp_path):
    folder = write_plugin(tmp_path, "probe", VALID_PLUGIN)
    (folder / "plugin.py").unlink()
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError, match="plugin.py is required"):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


MANIFEST_BAD = [
    ("id = [", "bad plugin.toml"),
    ('about = "x"\nneeds = []\n', "bad plugin id"),
    ('id = "Bad-Id"\nabout = "x"\nneeds = []\n', "bad plugin id"),
    ('id = "probe"\nabout = "x"\nneeds = []\nextra = 1\n', "unknown fields"),
    ('id = "probe"\nabout = 3\nneeds = []\n', "about must be a string"),
    ('id = "probe"\nabout = "x"\nneeds = "store"\n', "needs must be a list of strings"),
    ('id = "probe"\nabout = "x"\nneeds = [3]\n', "needs must be a list of strings"),
    ('id = "probe"\nabout = "x"\nneeds = []\nversion = 3\n', "version must be a string"),
]


@pytest.mark.parametrize(("manifest", "match"), MANIFEST_BAD)
async def test_invalid_manifest_is_rejected(tmp_path, manifest, match):
    write_plugin(tmp_path, "probe", VALID_PLUGIN, manifest=manifest)
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError, match=match):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


async def test_missing_setup_is_rejected(tmp_path):
    write_plugin(tmp_path, "probe", "VALUE = 1\n")
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError, match="async def setup"):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


async def test_duplicate_plugin_id_is_rejected(tmp_path):
    manifest = 'id = "probe"\nabout = "x"\nneeds = []\n'
    write_plugin(tmp_path, "one", VALID_PLUGIN, manifest=manifest)
    write_plugin(tmp_path, "two", VALID_PLUGIN, manifest=manifest)
    kernel = make_kernel()
    try:
        with pytest.raises(ValueError, match="declared twice"):
            await kernel.boot(plugins_dir=tmp_path)
    finally:
        await kernel.stop()


async def test_manifest_fields_load_into_plugin_state(tmp_path):
    manifest = (
        'id = "probe"\n'
        'about = "A probe plugin"\n'
        'needs = ["store"]\n'
        'version = "1.2"\n'
    )
    write_plugin(tmp_path, "foldername", VALID_PLUGIN, manifest=manifest)
    kernel = make_kernel()
    try:
        await kernel.boot(plugins_dir=tmp_path)
        state = kernel.plugins["probe"]
        assert state.id == "probe"
        assert state.path == tmp_path / "foldername"
        assert state.about == "A probe plugin"
        assert state.needs == ("store",)
        assert state.version == "1.2"
    finally:
        await kernel.stop()


CHANNEL = '''
async def setup(plugin):
    plugin.channel(
        "radio",
        forms=["input", "output"],
        about="A radio channel",
        controls=[{"name": "volume", "kind": "slider", "value": 1.0}],
    )
'''

TWO_CHANNELS = {
    "alpha": '''
async def setup(plugin):
    plugin.channel(
        "alpha-one",
        forms=["input"],
        controls=[{"name": "level", "value": 1}],
    )
''',
    "beta": '''
async def setup(plugin):
    plugin.channel("beta-two", forms=["output"])
''',
}


async def test_channel_declare_requires_name(tmp_path):
    kernel = make_kernel()
    for payload in ({}, {"name": ""}, {"name": "   "}):
        with pytest.raises(ValueError, match="needs a name"):
            kernel.channels.declare(payload)
    channel = kernel.channels.declare({"name": " radio "})
    assert channel.name == "radio"


async def test_channel_update_merges_forms_feature_controls_and_values(tmp_path):
    kernel = make_kernel()
    await kernel.boot(plugins_dir=tmp_path)
    try:
        channels = kernel.channels
        channel = channels.declare({
            "feature": "alpha",
            "name": "radio",
            "forms": ["input"],
            "about": "old",
            "controls": [
                {"name": "volume", "kind": "slider", "value": 0.5},
                {"name": "mute", "kind": "toggle", "value": False},
            ],
        })
        assert channels.get("radio") is channel
        assert channels["radio"] is channel
        assert "radio" in channels
        assert channels.state("radio")["values"] == {
            "volume": 0.5, "mute": False,
        }

        await channels.control("radio", "volume", 0.75)
        updated = channels.declare({
            "feature": "beta",
            "name": "radio",
            "forms": ["output"],
            "about": "new",
            "controls": [
                {"name": "volume", "kind": "knob", "value": 0.1},
                {"name": "gain", "value": 2},
            ],
        })
        assert updated is channel
        assert channel.forms == ["input", "output"]
        assert channel.feature == "beta"
        assert channel.about == "new"
        assert channel.controls == [
            {"name": "volume", "kind": "knob", "value": 0.75},
            {"name": "gain", "value": 2},
        ]
        assert channel.values["volume"] == 0.75
        assert channel.values["gain"] == 2

        # Re-declaring in the same form does not duplicate it, and None fields
        # leave the existing metadata and controls untouched.
        channel.update({"forms": ["input"], "about": None, "controls": None})
        assert channel.forms == ["input", "output"]
        assert channel.about == "new"
        assert channel.feature == "beta"
        assert [row["name"] for row in channel.controls] == ["volume", "gain"]
        assert channels.declarations() == channels.channels()
    finally:
        await kernel.stop()


async def test_channel_runtime_form_checks_sink_and_call_context(tmp_path):
    kernel = make_kernel()
    await kernel.boot(plugins_dir=tmp_path)
    try:
        channels = kernel.channels
        inbox = channels.declare({
            "feature": "alpha",
            "name": "inbox",
            "forms": ["input"],
        })
        speaker = channels.declare({
            "feature": "alpha",
            "name": "speaker",
            "forms": ["output"],
        })
        with pytest.raises(ValueError, match="has no output form"):
            await channels.say("inbox", "hi")
        with pytest.raises(ValueError, match="has no input form"):
            await channels.received("speaker", "hi")
        with pytest.raises(KeyError):
            await channels.control("inbox", "missing", 1)
        with pytest.raises(KeyError):
            channels.channel("missing")

        assert inbox.forms == ["input"]
        assert speaker.forms == ["output"]

        events: list[tuple[str, dict[str, Any]]] = []

        async def sink(event: str, payload: dict[str, Any]) -> None:
            events.append((event, payload))

        channels.set_sink(sink)

        seen_ctx: list[CallContext] = []
        kernel.on("say.speaker", lambda ctx, data: seen_ctx.append(ctx))
        delivered = await channels.say(
            "speaker",
            "hello",
            call=CallContext(trace="t1", channel="wrong-channel"),
        )
        await settle()
        assert delivered == 1
        assert events == [("say", {"text": "hello", "channel": "speaker"})]
        assert seen_ctx[0].channel == "speaker"
        assert seen_ctx[0].trace == "t1"

        channels.declare({
            "feature": "alpha",
            "name": "controlled",
            "forms": ["input"],
            "controls": [{"name": "volume", "value": 1.0}],
        })
        state = await channels.control("controlled", "volume", 0.5)
        assert state["values"] == {"volume": 0.5}
        assert events[-1] == (
            "control",
            {"channel": "controlled", "name": "volume", "value": 0.5},
        )

        delivered = await channels.received(
            "inbox", "over", addressed=True, extra=None, speech_ms=50.0
        )
        assert delivered == 0
        assert events[-1] == (
            "received",
            {
                "text": "over",
                "channel": "inbox",
                "addressed": True,
                "speech_ms": 50.0,
            },
        )
        assert "extra" not in events[-1][1]
    finally:
        await kernel.stop()


async def test_channel_on_validates_event_and_plugin_disposal(tmp_path):
    write_plugin(tmp_path, "radio", CHANNEL)
    kernel = make_kernel()
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()
        channel = kernel.channels.channel("radio")
        with pytest.raises(ValueError, match="event must be one of"):
            channel.on("bogus", lambda ctx, data: None)

        heard: list[dict[str, Any]] = []
        dispose = channel.on(
            "received", lambda ctx, data: heard.append(dict(data))
        )
        await channel.received("over")
        await settle()
        assert heard == [{"text": "over", "channel": "radio"}]

        dispose()
        await channel.received("ignored")
        await settle()
        assert heard == [{"text": "over", "channel": "radio"}]

        channel.on("say", lambda ctx, data: None)
        assert "say.radio" in kernel.bus.topics()
        assert kernel.unload_plugin("radio") is True
        assert "say.radio" not in kernel.bus.topics()
        assert kernel.channels.names() == []
    finally:
        await kernel.stop()


async def test_unload_plugin_removes_only_its_channels(tmp_path):
    for name, source in TWO_CHANNELS.items():
        write_plugin(tmp_path, name, source)
    kernel = make_kernel()
    try:
        await kernel.boot(plugins_dir=tmp_path)
        await settle()
        channels = kernel.channels
        assert channels.names() == ["alpha-one", "beta-two"]
        assert channels.get("alpha-one") is not None
        assert channels["beta-two"].name == "beta-two"
        assert "alpha-one" in channels
        assert channels.declarations() == channels.channels()
        assert channels.state("beta-two")["values"] == {}

        assert kernel.unload_plugin("alpha") is True
        assert channels.names() == ["beta-two"]
        assert channels.get("alpha-one") is None
        assert kernel.unload_plugin("missing") is False

        assert channels.remove_feature("beta") == 1
        assert channels.names() == []
    finally:
        await kernel.stop()
