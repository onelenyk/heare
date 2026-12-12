"""The five kinds of part, and exactly what the core asks of each.

Everything that touches the world is one of these: an input, an output,
a model, a memory, an executor. The core knows the forms and nothing
behind them — not that one input is a microphone, not which company's
model is answering, not which agent is doing the work. A new thing is
connected properly when it has the form and passes the form's test
(``tests/heare/forms.py``).

A channel (voice, text, a screen) is not a sixth kind: it is one object
that is an input, an output, or both.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable, Protocol

from heare.core.i18n import _

# The version of the wire a part and the brain speak. Both ends read it from
# here, so they cannot disagree about which number is theirs.
PROTOCOL = 2

# What a yes may never keep: keys, secrets and the machine's trust store.
_RESTRICTED = re.compile(
    r"(?:^|[\s/\\'\"=:(])(?:\.ssh(?:[/\\\s'\"):]|$)|\.env(?:\.[\w.-]+)?(?:$|[\s'\"):,])|"
    r"id_rsa(?:$|[\s'\".,):])|id_ed25519(?:$|[\s'\".,):])|"
    r"id_ecdsa(?:$|[\s'\".,):])|id_dsa(?:$|[\s'\".,):])|"
    r"\.netrc(?:$|[\s'\".,):])|\.npmrc(?:$|[\s'\".,):])|"
    r"\.pypirc(?:$|[\s'\".,):])|\.git-credentials(?:$|[\s'\".,):])|"
    r"\.aws(?:[/\\\s'\"):]|$)|\.gnupg(?:[/\\\s'\"):]|$)|\.kube(?:[/\\\s'\"):]|$)|"
    r"kubeconfig(?:$|[\s'\".,):]))|"
    r"\.heare[/\\](?:machine|memory)(?:$|[/\\\s'\".,):])|keychain", re.IGNORECASE)

# A result is redacted by its content too: a command that did not name a
# secret can still print one (``security``, ``printenv``, a config file).
_SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|"
    r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|"
    r"\bgsk_[A-Za-z0-9]{20,}\b|"
    r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b|"
    r"\bsk-[A-Za-z0-9_-]{16,}\b|"
    r"\b[0-9]{6,}:[A-Za-z0-9_-]{20,}\b|"
    r"(?<![A-Za-z0-9])(?:api[_-]?key|secret|token|password|passwd|private[_-]?key)"
    r"(?![A-Za-z0-9])\s*[:=]\s*['\"]?[A-Za-z0-9_./+=-]{12,}",
    re.IGNORECASE)


def restricted(detail: str) -> bool:
    """Whether a detail touches a path that is always asked and never kept."""
    return bool(_RESTRICTED.search(detail))


def public_result(arguments: object, result: object) -> str:
    """What may stay in the trace: secrets are replaced, the model still sees them."""
    text = str(result)
    if restricted(str(arguments)) or _SECRET_TEXT.search(text):
        return _("redacted: secret material was not kept")
    return text[:4000]


@dataclass(frozen=True)
class Message:
    """One finished thing said to the assistant.

    ``person`` decides the lane. The person's own words — spoken, typed,
    clicked — interrupt whatever is happening. Everything else — an
    executor's result, a reminder — waits until nobody is talking.
    """

    text: str
    channel: str
    person: bool = True
    # Where to answer; empty means the channel it arrived on.
    reply_on: str = ""
    # How long the voice lasted, when it was a voice. A nod is short.
    speech_ms: float | None = None
    # False when it was said in the room and nothing marks it as meant
    # for the assistant. The assistant then decides for itself whether
    # there is anything worth saying, and may say nothing.
    addressed: bool = True
    # Said exactly as written, without asking the model: a question the
    # code needs answered, not one the model should rephrase.
    verbatim: bool = False
    at: float = field(default_factory=time.time)
    origin: str = ""


class Port(Protocol):
    """What the core hands an input: three things it may report."""

    def started(self, channel: str) -> None:
        """The person began. Nothing is known yet about what they will say."""

    def heard(self, message: Message) -> None:
        """The person finished a turn, or something else has a message."""

    def nothing(self, channel: str) -> None:
        """What began was not a turn after all: a cough, a breath."""

    def note(self, channel: str, key: str, value: object) -> None:
        """A fact about the surroundings that has changed — «playing»:
        what is making sound now. Not a message: nothing is answered, the
        core simply knows it from here on. The channel is the part that
        reported it, so two parts may speak of the same key without one
        erasing the other."""

    def overheard(self, channel: str, text: str) -> None:
        """Something was said and understood, but not to the assistant.
        It is not answered — and it is shown, because silence with no
        reason looks exactly like being deaf."""

    def said_over(self, channel: str, text: str, speech_ms: float, long: bool) -> bool:
        """What was said over a reply, as soon as it is known and before
        the turn is complete. The core answers whether it is a turn: a nod
        is not, and the reply carries on; anything else ends the reply now
        rather than a turn's wait later."""


class Input(Protocol):
    name: str

    async def run(self, port: Port) -> None:
        """Deliver messages until cancelled. When a turn is over is the
        input's own business: silence for a voice, Enter for text."""


class Output(Protocol):
    name: str
    # What it can do beyond saying and stopping. "pause": hold a reply
    # and carry on with it, which is what makes a nod not an interruption.
    abilities: frozenset[str]

    @property
    def speaking(self) -> bool: ...

    async def say(self, pieces: AsyncIterator[str]) -> str:
        """Deliver a reply as it is written. Returns ``"done"``, or
        ``"stopped"`` when it was cut. Raises when nothing could be
        delivered at all — the core then says so instead."""

    def pause(self) -> None: ...

    def resume(self) -> None: ...

    def stop(self) -> None: ...


class Surface(Protocol):
    """Optional, on any output: something the model can write on directly.

    Speaking needs no verb — the reply *is* the speech. A surface gives
    the model the same directness for something that is not speech: it is
    offered the surface's verbs in every turn and is told, in every
    prompt, what is on it now. A verb here returns a
    short sentence to say, used only when the model drew without a word.
    """

    def verbs(self) -> list[tuple[dict, object]]:
        """``(schema, async run(arguments) -> str)`` for each verb."""

    def context(self) -> str:
        """What is on the surface now, short enough for every prompt."""


class Tools(Protocol):
    """The catalog of abilities the model may call, kept outside the core."""

    def verbs(self) -> dict[str, tuple[dict, Callable[[dict], Awaitable[str]]]]: ...

    def acknowledging(self) -> set[str]: ...

    def read_only(self, name: str) -> bool:
        """Whether a call changes nothing, so its result can go back to
        the model as a native tool result instead of being spoken."""
        ...

    def lookup(self, name: str) -> bool:
        """Whether a call finds something out — or keeps the person's own
        reminder — so its result may go back to the model in the same turn.
        """
        ...


class Model(Protocol):
    def reply(self, messages: list[dict], verbs: list[dict]) -> AsyncIterator[dict]:
        """Events as they come: ``{"type": "delta", "text": …}`` and
        ``{"type": "tool_call", "name": …, "arguments": {…}}``."""


class Memory(Protocol):
    async def keep(self, role: str, text: str, channel: str,
                   fields: dict | None = None) -> None:
        """Write one side of one turn down. Always, not when a model thinks to.
        ``fields`` are what the turn learned about itself — how long it took,
        whether it failed — kept beside the text, not instead of it."""

    async def recall(self, query: str, when: str = "") -> str:
        """What was said before, as one finished sentence to say aloud."""

    async def always(self) -> str:
        """What belongs in every prompt: who the person is, what was agreed."""


class Desk(Protocol):
    """What the core hands an executor for the length of one task."""

    # The task goes on from the last one: the executor keeps its context.
    follows: bool
    # The person's own words, before the task was written out for an executor.
    asked: str

    def step(self, text: str) -> None:
        """What it is doing now, in a few words. This is what makes work visible."""

    async def permit(self, what: str, kind: str = "change", detail: str = "") -> bool:
        """Ask before acting: ``"read"`` is free, ``"change"`` the person's to
        allow, ``"judge"`` weighed by the gate first; ``detail``: in full."""


@dataclass(frozen=True)
class Outcome:
    status: str
    text: str


class Executor(Protocol):
    id: str  # the part's pid on the wire, or its name for a local executor
    name: str
    about: str  # one line a model can choose by: what this one is good for
    machine: str  # where it lives; empty when unknown

    async def run(self, task: str, desk: Desk) -> str | Outcome:
        """Do the task and return what came of it. Being cancelled is how
        it is told to stop, and it must stop. An ``Outcome`` says it failed
        or was stopped; words alone mean it was done."""


class Gate(Protocol):
    """Weighs one action against what the person asked: (allowed, why)."""

    async def decide(self, task: Task, talk: list[dict], what: str,
                     detail: str) -> tuple[bool, str]: ...


class Delegator(Protocol):
    """Turns a request into a task for somebody, and a result into news."""

    async def assign(
        self, request: str, history: list[dict], executors: list[Executor]
    ) -> tuple[str, str]:
        """Who should do it, and the task in full as they should read it."""

    async def brief(self, task: Task) -> str:
        """The result, cut down to what is worth saying aloud."""


@dataclass
class Task:
    """One piece of delegated work, visible from start to end."""

    id: int
    request: str
    executor: str
    status: str = "running"  # running · done · failed · stopped
    step: str = ""
    result: str = ""
    # The words the executor was given; not in `view`, which every event carries.
    brief: str = ""
    # A yes is kept per action (``approved``); a no holds for the task.
    allowed: bool | None = None
    approved: set[tuple[str, str]] = field(default_factory=set)
    follows: bool = False
    started: float = field(default_factory=time.time)
    ended: float | None = None
    origin: str = ""
    hand: str = ""
    explicit: bool = False
    verb: str = ""  # an order a hand knows by name, not a sentence to route
    session: str = ""  # which of its sessions a hand should go on with
    run_id: str = ""  # the part's own name for this run
    plan: str = ""  # the run's plan, one step a line

    def view(self) -> dict:
        return {
            "id": self.id, "request": self.request, "executor": self.executor,
            "status": self.status, "step": self.step, "result": self.result,
            "allowed": self.allowed, "follows": self.follows,
            "started": self.started, "ended": self.ended,
            "run_id": self.run_id, "plan": self.plan,
        }


@dataclass
class Permission:
    """A question waiting for the person's yes or no."""

    id: int
    task: int
    executor: str
    what: str
    why: str = ""  # the gate's reason for asking, when it was the gate
    # The exact thing being allowed, and how much it can touch: never empty
    # for a write or an exec.
    detail: str = ""
    tier: str = "write"

    def view(self) -> dict:
        return {"id": self.id, "task": self.task, "executor": self.executor,
                "what": self.what, "why": self.why,
                "detail": self.detail, "tier": self.tier}


# What a permission may touch, and how long a yes lasts. The words the wire,
# the core and the page all agree on.
TIERS = ("read", "write", "exec")
SCOPES = ("once", "task", "session")
_KIND_TIERS = {"read": "read", "change": "write", "exec": "exec"}


def tier_for(kind: str, tier: str = "") -> str:
    """The tier of an action, from an explicit tier or the older kind."""
    if tier in TIERS:
        return tier
    return _KIND_TIERS.get(kind, "write")


def ask_detail(tier: str, what: str, detail: str = "") -> str:
    """The exact thing being allowed; a write or exec never asks blank."""
    if detail:
        return detail
    return what if tier in ("write", "exec") else ""


def grant_key(executor: str, tier: str, what: str, detail: str = "") -> str:
    """One session-wide yes, for one executor, tier and exact action."""
    return f"{executor}|{tier}|{what}|{detail}"


@dataclass
class Question:
    """An executor asking the person something mid-work, in words."""

    id: int
    task: int
    executor: str
    text: str

    def view(self) -> dict:
        return {"id": self.id, "task": self.task, "executor": self.executor,
                "text": self.text}
