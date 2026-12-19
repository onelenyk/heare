"""The parts the brain knows: who they are, whether they are trusted,
whether they are here, and what they may hear.

No HTTP here. The door asks and answers; the registry keeps the answers.
It was a dozen closures inside the door sharing two dicts, which is how
presence had to be woven through pairing and controls to be added at all.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import socket
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger("heare.api.registry")

# How long a part waits for the person's answer before it leaves.
APPROVAL_WAIT_S = 120.0
# How long a closed page stays on the list as away. A window is not a part
# anyone installed: every tab ever opened would otherwise stay there.
WINDOW_GONE_S = 300.0


class ChannelView:
    """A declared channel's executable view on the door's registry.

    ``say``, ``control`` and ``received`` route through the connected plugin
    runtime when the assembly has one; otherwise they emit the channel event
    themselves.  ``state`` is the declaration plus current control values.
    """

    def __init__(self, registry: "Registry", name: str) -> None:
        self._registry = registry
        self.name = name

    @property
    def feature(self) -> str:
        return str(self._registry._require_channel(self.name).get("feature", ""))

    @property
    def forms(self) -> list[str]:
        return list(self._registry._require_channel(self.name).get("forms") or [])

    @property
    def about(self) -> str:
        return str(self._registry._require_channel(self.name).get("about", ""))

    @property
    def controls(self) -> list[dict]:
        return copy.deepcopy(self.state()["controls"])

    def state(self) -> dict:
        return self._registry._channel_state(self.name)

    async def say(self, text: str) -> int:
        entry = self._registry._require_channel(self.name)
        if "output" not in entry.get("forms", []):
            raise ValueError(f"channel {self.name!r} has no output form")
        runtime = self._registry._channel_runtime
        if runtime is not None:
            return await runtime.say(self.name, str(text))
        self._registry.handle_channel_event(
            "say", {"channel": self.name, "text": str(text)}
        )
        return 0

    async def control(self, name: str, value: object) -> dict:
        entry = self._registry._require_channel(self.name)
        control_name = str(name)
        known = {
            str(control.get("name") or "")
            for control in entry.get("controls") or []
        }
        if control_name not in known:
            raise KeyError(control_name)
        runtime = self._registry._channel_runtime
        if runtime is not None:
            return await runtime.control(self.name, control_name, value)
        self._registry.handle_channel_event("control", {
            "channel": self.name,
            "name": control_name,
            "value": copy.deepcopy(value),
        })
        return self.state()

    async def received(self, text: str, **meta: object) -> int:
        entry = self._registry._require_channel(self.name)
        if "input" not in entry.get("forms", []):
            raise ValueError(f"channel {self.name!r} has no input form")
        runtime = self._registry._channel_runtime
        if runtime is not None:
            return await runtime.received(self.name, str(text), **meta)
        payload: dict = {"channel": self.name, "text": str(text)}
        for key, value in meta.items():
            if key not in payload and value is not None:
                payload[key] = copy.deepcopy(value)
        self._registry.handle_channel_event("received", payload)
        return 0


class Registry:
    def __init__(self, trusted_file: Path,
                 emit: Callable[..., object],
                 on_executor: Callable[[str, str, str, str], None] | None = None,
                 on_no_executor: Callable[[str], None] | None = None,
                 on_present: Callable[[str, bool], None] | None = None) -> None:
        """*emit* tells the page a part changed; *on_executor* is called
        when a part that does work is let in, with its pid, channel, about
        and host. *on_no_executor* is called with the pid when a part that
        used to do work loses the executor form (hands with no agent).
        *on_present* follows a part's stream: here, or away."""
        self.known: dict[str, dict] = {}
        self._trusted_file = trusted_file
        self._emit = emit
        self._on_executor = on_executor
        self._on_no_executor = on_no_executor
        self._on_present = on_present
        self._waiting: dict[str, asyncio.Event] = {}
        # How many event streams each part holds open. A part is there while
        # it listens: a closed page or a stopped body ends its stream, and the
        # last stream to end makes it "away" — nothing else says it left.
        self._listening: dict[str, int] = {}
        self._fading: dict[str, asyncio.TimerHandle] = {}
        self._channels: dict[str, dict] = {}
        self._channel_values: dict[str, dict] = {}
        self._channel_runtime: object | None = None

    # -- trust ------------------------------------------------------------

    def trusted(self) -> set[str]:
        try:
            remembered = set(json.loads(self._trusted_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            remembered = set()
        # A folder the person put in the parts directory is a yes already:
        # nothing knocks its way in, it had to be carried there by hand.
        return remembered | {pid for pid, b in self.known.items()
                             if b.get("state") == "away"}

    def remember(self, pid: str) -> None:
        self._trusted_file.parent.mkdir(parents=True, exist_ok=True)
        self._trusted_file.write_text(
            json.dumps(sorted(self.trusted() | {pid}), ensure_ascii=False),
            encoding="utf-8",
        )

    def _untrust(self, pid: str) -> None:
        try:
            remembered = set(json.loads(self._trusted_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            remembered = set()
        remembered.discard(pid)
        self._trusted_file.write_text(
            json.dumps(sorted(remembered), ensure_ascii=False), encoding="utf-8")

    # -- channels ---------------------------------------------------------

    def declare_channel(self, payload: dict) -> None:
        """Remember a channel a plugin feature declared, by its name."""
        name = str(payload.get("name") or "").strip()
        if not name:
            raise ValueError("a channel declaration needs a name")
        old = self._channels.get(name) or {}
        forms = list(old.get("forms") or [])
        for form in payload.get("forms") or []:
            if form not in forms:
                forms.append(form)
        entry = {
            "feature": str(payload.get("feature", old.get("feature", "")) or ""),
            "name": name,
            "forms": forms,
            "about": str(payload.get("about", old.get("about", "")) or ""),
            "controls": copy.deepcopy(
                list(payload.get("controls", old.get("controls", [])) or [])
            ),
        }
        self._channels[name] = entry
        values = self._channel_values.setdefault(name, {})
        for control in entry["controls"]:
            control_name = str(control.get("name") or "")
            if control_name and control_name not in values:
                values[control_name] = copy.deepcopy(control.get("value"))
        self._emit("channel", channel=name, name=name,
                   forms=list(entry["forms"]), about=entry["about"],
                   feature=entry["feature"], controls=[dict(c) for c in entry["controls"]])

    def channels(self) -> list[dict]:
        """The channel declarations, by name."""
        return [dict(self._channels[name], forms=list(self._channels[name]["forms"]),
                     controls=[dict(c) for c in self._channels[name]["controls"]])
                for name in sorted(self._channels)]

    def has_channel(self, name: str) -> bool:
        return name in self._channels

    def channel(self, name: str) -> ChannelView:
        """The executable view of one declared channel."""
        self._require_channel(name)
        return ChannelView(self, name)

    def connect_channel_runtime(self, runtime: object) -> None:
        """Bridge a plugin channel runtime to this registry's channel events."""
        self._channel_runtime = runtime
        set_sink = getattr(runtime, "set_sink", None)
        if callable(set_sink):
            set_sink(self.handle_channel_event)

    def _require_channel(self, name: str) -> dict:
        try:
            return self._channels[name]
        except KeyError:
            raise KeyError(name) from None

    def _channel_state(self, name: str) -> dict:
        entry = self._require_channel(name)
        values = self._channel_values.get(name) or {}
        controls: list[dict] = []
        for control in entry["controls"]:
            row = copy.deepcopy(control)
            control_name = str(row.get("name") or "")
            if control_name in values:
                row["value"] = copy.deepcopy(values[control_name])
            controls.append(row)
        return {
            "feature": entry["feature"],
            "name": entry["name"],
            "forms": list(entry["forms"]),
            "about": entry["about"],
            "controls": controls,
            "values": copy.deepcopy(values),
        }

    def handle_channel_event(self, event: str, payload: dict) -> None:
        """Record one channel event from the runtime and pass it to the page."""
        name = str(payload.get("channel") or "")
        if name not in self._channels:
            return
        if event == "control":
            control_name = str(payload.get("name") or "")
            if control_name:
                self._channel_values.setdefault(name, {})[control_name] = (
                    copy.deepcopy(payload.get("value"))
                )
        self._emit(event, **payload)

    async def say(self, channel: str, text: str) -> int:
        return await self.channel(channel).say(text)

    async def control(self, channel: str, name: str, value: object) -> dict:
        return await self.channel(channel).control(name, value)

    async def received(self, channel: str, text: str, **meta: object) -> int:
        return await self.channel(channel).received(text, **meta)

    def state(self, channel: str) -> dict:
        return self.channel(channel).state()

    # -- the list ---------------------------------------------------------

    def attach(self, pid: str, channel: str, forms: list, about: str,
               host: str, state: str, ui: list | None = None,
               hears: str | None = None, version: str | None = None,
               started: float | None = None, approves: bool = False,
               skills: list | None = None, name: str = "",
               machine: str | None = None) -> None:
        old = self.known.get(pid) or {}
        # A knock from a process that began at another time is the part
        # started again: counted while this brain runs, so after an update
        # it reads how often a part fell since.
        restarts = int(old.get("restarts") or 0)
        if started and old.get("started") and started != old["started"]:
            restarts += 1
        self.known[pid] = {
            "channel": channel, "forms": forms, "about": about,
            "host": host, "state": state,
            # The machine key that claimed this pid, if one did. A machine
            # may knock again for its own parts and no one else's.
            "machine": machine or old.get("machine"),
            # What the part last said it is; a manifest says nothing, so the
            # version from its last knock stays until it knocks again.
            "version": version or old.get("version"),
            "started": started or old.get("started"),
            "restarts": restarts,
            # "all" for a part that shows the whole conversation (a chat);
            # any other part hears only its own channel.
            "hears": hears or old.get("hears") or "own",
            # What the part offers to the person, and what it last reported
            # those controls are worth. Both travel to the page untouched.
            "ui": list(ui if ui is not None else old.get("ui") or []),
            "values": dict(old.get("values") or {}),
            # A part with a "yes" of its own (the panel's button). It may
            # answer the open permission with yes, only once the person let
            # the part in; see server.part_may.
            "approves": bool(approves),
            # What the hands may do with the part, as the part says it
            # (heare.api.skills), and what it is called among its kind.
            "skills": list(skills if skills is not None else old.get("skills") or []),
            "name": name or old.get("name") or channel,
        }
        if state == "approved" and "executor" in forms and self._on_executor:
            self._on_executor(pid, channel, about, host)
        if ("executor" not in forms and "executor" in (old.get("forms") or [])
                and self._on_no_executor):
            self._on_no_executor(pid)
        self._tell(self.known[pid])
        if self._on_present is not None:
            self._on_present(pid, True)

    def load(self, parts_dir: Path, host: str = "") -> None:
        """Know every part with a manifest before it knocks: away, trusted.

        A manifest is written for a part, not for a machine, and carries no
        host of its own: *host* — the brain's own name — stands in. The
        machine's raw host name is the last resort and the wrong one in a
        container, where it is a new id on every deploy and every id became
        a machine nobody owns.
        """
        try:
            files = sorted(parts_dir.glob("*/heare.json"))
        except OSError:
            return
        for path in files:
            try:
                manifest = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("not a manifest: %s", path)
                continue
            if not isinstance(manifest, dict) or not manifest.get("channel"):
                continue
            channel = str(manifest["channel"])
            local = str(manifest.get("host") or host or socket.gethostname())
            self.attach(str(manifest.get("key") or f"{channel}@{local}"), channel,
                        list(manifest.get("forms") or []),
                        str(manifest.get("about") or ""), local, "away",
                        list(manifest.get("ui") or []))

    def one_on(self, channel: str) -> tuple[str, dict] | None:
        """The single part of this channel that is not a hand, or None.

        A channel is a kind: one mouth, one pair of eyes. Hands are per pid
        and excluded, so two of them on one channel never count as each
        other's owner. Approved first, otherwise whatever is there."""
        found = [(pid, b) for pid, b in self.known.items()
                 if b.get("channel") == channel
                 and "executor" not in b.get("forms", [])]
        approved = [(pid, b) for pid, b in found if b.get("state") == "approved"]
        chosen = approved or found
        return chosen[-1] if chosen else None

    def approves(self, pid: str) -> bool:
        """Whether a trusted part may say yes to the open permission."""
        entry = self.known.get(pid) or {}
        return entry.get("state") == "approved" and bool(entry.get("approves"))

    def skilled(self) -> dict[str, dict]:
        """The parts the hands may act through: let in, here, with skills."""
        return {pid: {"channel": b["channel"], "name": b["name"], "about": b["about"],
                      "skills": [dict(s) for s in b["skills"]],
                      "values": dict(b.get("values") or {})}
                for pid, b in self.known.items()
                if b.get("state") == "approved" and b.get("skills")}

    def parts(self) -> dict[str, dict]:
        """The parts as the voice sees them: let in, here or away, with what
        each shows now (its ``head`` label). Not the hands — they are in
        ``delegate`` — and not a page's window."""
        return {pid: {"name": b["name"], "about": b["about"], "state": b["state"],
                      "now": _now(b), "skills": [dict(s) for s in b["skills"]]}
                for pid, b in self.known.items()
                if b.get("state") in ("approved", "away")
                and "executor" not in b.get("forms", [])
                and not pid.startswith("window@")}

    def works(self, pid: str) -> bool:
        """Whether a part is a let-in executor: one that may act on the others."""
        entry = self.known.get(pid) or {}
        return entry.get("state") == "approved" and "executor" in entry.get("forms", [])

    def executor_on(self, channel: str) -> bool:
        """Whether any let-in or away part of this channel does work."""
        return any(
            b.get("channel") == channel
            and b.get("state") in ("approved", "away")
            and "executor" in b.get("forms", [])
            for b in self.known.values()
        )

    def skill(self, pid: str, name: str) -> tuple[str, dict] | None:
        """A let-in part's skill by name, with the part's channel; None else."""
        entry = self.skilled().get(pid)
        found = next((s for s in entry["skills"] if s["name"] == name), None) if entry else None
        return (entry["channel"], found) if found else None

    def emit(self, kind: str, **data: object) -> None:
        self._emit(kind, **data)

    def channel_of(self, pid: str) -> str:
        entry = self.known.get(pid) or {}
        return str(entry.get("channel") or pid.split("@")[0])

    def forget(self, pid: str) -> dict | None:
        """Out of the list and out of trust; the entry it was, or None.

        A part still waiting for the person's yes is answered at once: the
        question went with it, and its knock must not stand there for two
        minutes and then fall on a name that no longer exists.
        """
        entry = self.known.pop(pid, None)
        if entry is None:
            return None
        self._untrust(pid)
        event = self._waiting.get(pid)
        if event is not None:
            event.set()
        self._tell(entry, "forgotten")
        return entry

    # -- the person's answer ----------------------------------------------

    async def answer(self, pid: str) -> str:
        """Wait for the person to decide on a pending part: its state then.

        A part forgotten while it waits is answered «forgotten», not left
        to time out on an entry that is gone."""
        event = self._waiting.setdefault(pid, asyncio.Event())
        try:
            await asyncio.wait_for(event.wait(), APPROVAL_WAIT_S)
        except TimeoutError:
            entry = self.known.get(pid)
            if entry is not None:
                entry["state"] = "expired"
        finally:
            if self._waiting.get(pid) is event:
                self._waiting.pop(pid, None)
        return str((self.known.get(pid) or {}).get("state") or "forgotten")

    def decide(self, pid: str, state: str) -> bool:
        """The person's yes or no; False when nothing of that name waits."""
        entry = self.known.get(pid)
        if entry is None or entry.get("state") != "pending":
            return False
        entry["state"] = state
        if state == "approved":
            self.remember(pid)
        event = self._waiting.get(pid)
        if event is not None:
            event.set()
        return True

    # -- presence ---------------------------------------------------------

    def listens(self, pid: str) -> None:
        """A stream opened. A part that listens again is there again,
        whatever its knock is doing: a page reloaded after a brain restart
        knocks before the brain notices its old stream ended, and that end
        must not have the last word."""
        self._listening[pid] = self._listening.get(pid, 0) + 1
        if pid in self._fading:
            self._fading.pop(pid).cancel()
        entry = self.known.get(pid)
        if entry is not None and entry.get("state") == "away":
            entry["state"] = "approved"
            self._tell(entry)
        if self._on_present is not None:
            self._on_present(pid, True)

    def left(self, pid: str) -> None:
        """A stream ended; the last one makes the part away."""
        self._listening[pid] -= 1
        if self._listening[pid]:
            return
        del self._listening[pid]
        if self._on_present is not None:
            self._on_present(pid, False)
        entry = self.known.get(pid)
        if entry is None or entry.get("state") != "approved":
            return
        entry["state"] = "away"
        self._tell(entry)
        if pid.startswith("window@"):
            self._fading[pid] = asyncio.get_running_loop().call_later(
                WINDOW_GONE_S, self._drop, pid)

    def _drop(self, pid: str) -> None:
        """A window away long enough leaves the list; its key stays, so the
        page comes back by knocking."""
        self._fading.pop(pid, None)
        entry = self.known.get(pid)
        if entry is None or entry.get("state") != "away":
            return
        del self.known[pid]
        self._tell(entry, "forgotten")

    # -- hearing ----------------------------------------------------------

    def hears(self, pid: str | None, data: dict) -> bool:
        """Whether a listener may hear an event with *data*.

        The person — the master key, a window — hears everything (*pid* is
        None). A hand hears only what is addressed to it: two hands of one
        channel on two machines must not hear each other. Every other part
        hears its own channel and what is addressed to it, unless it was let
        in as one that shows the whole conversation: the conversation is the
        person's, not every trusted part's."""
        if pid is None:
            return True
        entry = self.known.get(pid)
        if entry is None:
            return False
        if entry.get("hears") == "all":
            return True
        if "executor" in entry.get("forms", []):
            return data.get("part") == pid
        return data.get("channel") == entry["channel"] or data.get("part") == pid

    def _tell(self, entry: dict, state: str | None = None) -> None:
        self._emit("part", channel=entry["channel"], forms=entry["forms"],
                   about=entry["about"], host=entry["host"],
                   state=state or entry["state"])


def _now(entry: dict) -> str:
    """What a part shows now: the value of its head label, as last reported."""
    head = next((c for c in entry.get("ui") or [] if c.get("head")), None)
    if head is None:
        return ""
    value = (entry.get("values") or {}).get(head.get("name"), head.get("value"))
    return "" if value in (None, "", "—") else str(value)
