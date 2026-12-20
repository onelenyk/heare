"""Executable channel declarations: say, control, state and channel events.

A feature declares a channel in its declaration (``{"channel": {...}}``); the
kernel keeps it here as a small runtime view.  Events leave on the bus under
the reserved surface topics ``received.<channel>``, ``say.<channel>`` and
``control.<channel>`` so feature callbacks see them, and an optional sink (the
door's registry when assembled) is told about the same events.
"""

from __future__ import annotations

import copy
import inspect
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from heare.plugins.context import CallContext, Handler

CHANNEL_EVENTS = ("received", "say", "control")
CHANNEL_PREFIXES = tuple(f"{event}." for event in CHANNEL_EVENTS)


def channel_topic(event: str, channel: str) -> str:
    return f"{event}.{channel}"


class Channel:
    """One declared channel, bound to its runtime."""

    def __init__(self, runtime: "Channels", declaration: dict[str, Any]) -> None:
        self._runtime = runtime
        self.name = str(declaration["name"])
        self.feature = str(declaration.get("feature") or "")
        self.forms = list(declaration.get("forms") or [])
        self.about = str(declaration.get("about") or "")
        self._controls = [
            copy.deepcopy(control)
            for control in declaration.get("controls") or []
        ]
        self._values: dict[str, Any] = {}
        self._merge_values()

    def _merge_values(self) -> None:
        for control in self._controls:
            name = str(control.get("name") or "")
            if name and name not in self._values:
                self._values[name] = copy.deepcopy(control.get("value"))

    def update(self, declaration: dict[str, Any]) -> None:
        forms = list(self.forms)
        for form in declaration.get("forms") or []:
            if form not in forms:
                forms.append(form)
        self.forms = forms
        if declaration.get("about") is not None:
            self.about = str(declaration.get("about") or "")
        if declaration.get("controls") is not None:
            self._controls = [
                copy.deepcopy(control)
                for control in declaration.get("controls") or []
            ]
            self._merge_values()
        if declaration.get("feature"):
            self.feature = str(declaration["feature"])

    @property
    def controls(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for control in self._controls:
            row = copy.deepcopy(control)
            name = str(row.get("name") or "")
            if name in self._values:
                row["value"] = copy.deepcopy(self._values[name])
            rows.append(row)
        return rows

    @property
    def values(self) -> dict[str, Any]:
        return copy.deepcopy(self._values)

    def declaration(self) -> dict[str, Any]:
        return {
            "feature": self.feature,
            "name": self.name,
            "forms": list(self.forms),
            "about": self.about,
            "controls": self.controls,
        }

    def state(self) -> dict[str, Any]:
        """The declaration with the values its controls currently hold."""
        return {
            "feature": self.feature,
            "name": self.name,
            "forms": list(self.forms),
            "about": self.about,
            "controls": self.controls,
            "values": self.values,
        }

    async def say(self, text: str, *,
                  call: CallContext | None = None) -> int:
        return await self._runtime.say(self.name, text, call=call)

    async def control(self, name: str, value: Any, *,
                      call: CallContext | None = None) -> dict[str, Any]:
        return await self._runtime.control(self.name, name, value, call=call)

    async def received(self, text: str, *, call: CallContext | None = None,
                       **meta: Any) -> int:
        return await self._runtime.received(self.name, text, call=call, **meta)

    def on(self, event: str, handler: Handler) -> Callable[[], None]:
        """Subscribe a callback to this channel's received/say/control."""
        if event not in CHANNEL_EVENTS:
            raise ValueError(f"event must be one of {CHANNEL_EVENTS}")
        dispose = self._runtime.kernel.bus.on(
            self.feature or f"channel:{self.name}",
            channel_topic(event, self.name),
            handler,
        )
        state = self._runtime.kernel.features.get(self.feature)
        if state is not None:
            state.disposers.append(dispose)
        return dispose


class Channels:
    """The kernel service holding every declared channel."""

    def __init__(self, kernel: Any) -> None:
        self.kernel = kernel
        self._channels: dict[str, Channel] = {}
        self._sink: Callable[[str, dict[str, Any]], Any] | None = None

    def declare(self, payload: dict[str, Any]) -> Channel:
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("a channel declaration needs a name")
        declaration = {
            "feature": str(payload.get("feature") or ""),
            "name": name,
            "forms": list(payload.get("forms") or []),
            "about": str(payload.get("about") or ""),
            "controls": list(payload.get("controls") or []),
        }
        existing = self._channels.get(name)
        if existing is not None:
            existing.update(declaration)
            return existing
        channel = Channel(self, declaration)
        self._channels[name] = channel
        return channel

    def set_sink(self, sink: Callable[[str, dict[str, Any]], Any] | None) -> None:
        self._sink = sink

    def get(self, name: str) -> Channel | None:
        return self._channels.get(name)

    def channel(self, name: str) -> Channel:
        try:
            return self._channels[name]
        except KeyError:
            raise KeyError(name) from None

    def __getitem__(self, name: str) -> Channel:
        return self.channel(name)

    def __contains__(self, name: str) -> bool:
        return name in self._channels

    def names(self) -> list[str]:
        return sorted(self._channels)

    def remove_feature(self, feature: str) -> int:
        """Drop channels declared by *feature* (used when a feature reloads)."""
        names = [
            name for name, channel in self._channels.items()
            if channel.feature == feature
        ]
        for name in names:
            self._channels.pop(name, None)
        return len(names)

    def declarations(self) -> list[dict[str, Any]]:
        return [self._channels[name].declaration() for name in self.names()]


    def channels(self) -> list[dict[str, Any]]:
        return self.declarations()

    def state(self, name: str) -> dict[str, Any]:
        return self.channel(name).state()

    def _ctx(self, channel: Channel,
             call: CallContext | None) -> CallContext:
        if call is not None:
            return replace(call, channel=channel.name)
        return CallContext(
            trace=self.kernel.new_trace(),
            feature=channel.feature,
            channel=channel.name,
        )

    async def _dispatch(self, event: str, channel: Channel,
                        payload: dict[str, Any], ctx: CallContext) -> int:
        delivered = await self.kernel.bus.post(
            channel_topic(event, channel.name), payload, ctx=ctx
        )
        sink = self._sink
        if sink is not None:
            result = sink(event, dict(payload))
            if inspect.isawaitable(result):
                await result
        return delivered

    async def say(self, channel: str, text: str, *,
                  call: CallContext | None = None) -> int:
        target = self.channel(channel)
        if "output" not in target.forms:
            raise ValueError(f"channel {target.name!r} has no output form")
        payload = {"text": str(text), "channel": target.name}
        return await self._dispatch(
            "say", target, payload, self._ctx(target, call)
        )

    async def control(self, channel: str, name: str, value: Any, *,
                      call: CallContext | None = None) -> dict[str, Any]:
        target = self.channel(channel)
        control_name = str(name)
        known = {
            str(control.get("name") or "")
            for control in target._controls
        }
        if control_name not in known:
            raise KeyError(control_name)
        target._values[control_name] = copy.deepcopy(value)
        payload = {
            "channel": target.name,
            "name": control_name,
            "value": copy.deepcopy(value),
        }
        await self._dispatch(
            "control", target, payload, self._ctx(target, call)
        )
        return target.state()

    async def received(self, channel: str, text: str, *,
                       call: CallContext | None = None,
                       **meta: Any) -> int:
        target = self.channel(channel)
        if "input" not in target.forms:
            raise ValueError(f"channel {target.name!r} has no input form")
        payload: dict[str, Any] = {
            "text": str(text),
            "channel": target.name,
        }
        for key, value in meta.items():
            if key not in payload and value is not None:
                payload[key] = copy.deepcopy(value)
        return await self._dispatch(
            "received", target, payload, self._ctx(target, call)
        )
