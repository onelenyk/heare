"""Tests for mic-aware chat/voice routing and the speak tool."""

from __future__ import annotations

import asyncio
import sys
import types
from unittest.mock import MagicMock

import pytest

from heare.brain import voice_hears
from heare.channels.voice.device import AudioIO
from heare.channels.voice.hearing import EarWatch, read
from heare.core.forms import Message
from heare.core.state import State
from heare.reactive.tools import Toolbox
from heare.voice import UI, _Speaker
from tests.heare.plugin_support import ChatStub, boot_plugin_features
from tests.heare.test_api import _close, _open


@pytest.mark.asyncio
async def test_speak_tool_invokes_callback(tmp_path):
    chat = ChatStub()
    toolbox = Toolbox()
    await boot_plugin_features(
        toolbox, tmp_path, ("send_message", "speak"), {"chat": chat}
    )
    verbs = toolbox.verbs()
    assert "speak" in verbs
    assert "send_message" in verbs

    _, run_speak = verbs["speak"]
    assert await run_speak({"text": "   "}) == "Empty text ignored."
    assert chat.spoken == []

    assert await run_speak({"text": "Привіт, голос!"}) == "Spoken aloud."
    assert chat.spoken == ["Привіт, голос!"]


def test_a_muted_speaker_is_not_heard():
    """`speak` must not claim sound the body reported it will not play."""
    assert voice_hears(types.SimpleNamespace(values={"speaker": False})) is False
    assert voice_hears(types.SimpleNamespace(values={"speaker": True})) is True
    # A body that has not reported yet is audible: the reply is the norm.
    assert voice_hears(types.SimpleNamespace(values={})) is True
    assert voice_hears(object()) is True


@pytest.mark.asyncio
async def test_message_routes_reply_on_by_mic_state(tmp_path):
    room, client, auth, _ = await _open(tmp_path)
    heard: list[Message] = []
    room.core.hear = MagicMock(side_effect=heard.append)
    room.core.outputs["voice"] = MagicMock()
    try:
        r1 = await client.post("/api/message", json={"text": "куку", "mic": True}, headers=auth)
        assert r1.status == 200
        assert heard[-1].reply_on == "voice"

        r2 = await client.post("/api/message", json={"text": "тихо", "mic": False}, headers=auth)
        assert r2.status == 200
        assert heard[-1].reply_on == ""

        r3 = await client.post(
            "/api/message",
            json={"text": "напиши", "mic": True, "reply_on": "screen"},
            headers=auth,
        )
        assert r3.status == 200
        assert heard[-1].reply_on == ""
    finally:
        await _close(room, client)


@pytest.mark.asyncio
async def test_audio_io_starts_with_input_disabled_and_toggles_stream(monkeypatch):
    created_in: list[MagicMock] = []
    created_out: list[MagicMock] = []

    def make_input(**_kwargs):
        s = MagicMock()
        created_in.append(s)
        return s

    def make_output(**_kwargs):
        s = MagicMock()
        created_out.append(s)
        return s

    fake_sd = types.SimpleNamespace(
        RawInputStream=make_input,
        RawOutputStream=make_output,
    )
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    device = AudioIO()
    await device.start(input_enabled=False)
    try:
        assert created_in == []
        assert len(created_out) == 1
        created_out[0].start.assert_called_once()
        assert device.input_open is False
        assert device.mute_input_user is True

        hearing = read(device, muted=device.mute_input_user)
        assert hearing.deaf is False
        assert EarWatch().feed(hearing, now=100.0) is None

        assert await device.set_input_enabled(True) is True
        assert len(created_in) == 1
        created_in[0].start.assert_called_once()
        assert device.input_open is True
        assert device.mute_input_user is False

        assert await device.set_input_enabled(False) is True
        created_in[0].stop.assert_called_once()
        created_in[0].close.assert_called_once()
        assert device.input_open is False
        assert device.mute_input_user is True
    finally:
        await device.stop()


@pytest.mark.asyncio
async def test_voice_defaults_paused_and_speaker_applies_mic_async(tmp_path):
    by_name = {item["name"]: item for item in UI}
    assert by_name["mic"]["value"] is False
    assert by_name["mode"]["value"] == "paused"

    calls: list[bool] = []
    voice = MagicMock()
    voice.controls = {"mic": False, "speaker": True, "volume": 1.0}

    async def set_mic(enabled: bool) -> None:
        calls.append(enabled)
        voice.controls["mic"] = enabled

    voice.set_mic = set_mic
    port = MagicMock()
    speaker = _Speaker(voice, port)
    speaker.feed({"channel": "voice", "kind": "control", "name": "mic", "value": True})
    await asyncio.sleep(0)

    assert calls == [True]
    port.state.assert_called_once()
    assert port.state.call_args[0][0]["mic"] is True
    assert port.state.call_args[0][0]["mode"] == "hearing"
