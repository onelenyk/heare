"""How a part lives: it knocks, listens, reports, and outlives the brain.

Every part had its own copy of this life — knock, take the key, report,
follow the stream, knock again when it comes back — and the copies drifted:
one did not reconnect, one fell on a call the brain dropped while it
restarted. ``live`` is that life once; a part brings what it is and the
work it does.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from importlib import metadata
from pathlib import Path
from urllib.parse import quote

import httpx

import heare
from heare import keys, lifeline, logs
from heare.core import i18n
from heare.core.i18n import _
from heare.config import Settings
from heare.core import PROTOCOL

logger = logging.getLogger("heare.part")

RETRY_S = 1.0
# A missing token is waited for, not fallen on: the app starts the keeper
# before the brain, so a part is spawned before any token exists. The wait
# doubles to a ceiling, so a home with no brain yet does not fill a log.
BORROW_WAIT_S = 5.0
BORROW_AGAIN_S = 300.0
TOKEN_WAIT_S = 1.0
TOKEN_WAIT_MAX_S = 60.0
# Cases the keeper should tell apart: a refused key is not a missing route,
# and neither is a brain that answered with an error.
EXIT_AGAIN = 1
EXIT_REFUSED = 2
EXIT_NO_ROUTE = 3
EXIT_BRAIN_ERROR = 4
EXIT_REJECTED = 5
# The brain writes to a quiet stream every 5 s (HEARTBEAT_S in the door);
# three missed beats and the stream is taken for dead and opened again.
# Longer than the door's heartbeat by a lot: Cloudflare can hold a quiet
# stream for a while, and a part that gives up in fifteen seconds re-knocks
# all day — which the pult showed as «вмикається…» on 16 November 2026.
SILENT_S = 45.0
# When this process began: the same on every knock it makes, so a knock with
# another is a part that started again.
STARTED = time.time()
# A knock answered later than this is waiting for the person; only then is
# that worth a line.
ASKING_S = 2.0


def installed() -> str | None:
    """The version a part knocks with: that of the core it lives by.

    Every distribution is released at one version, and the core cannot tell
    which part called it; a part that knows better says ``"version"`` in
    its about, and that wins.
    """
    try:
        return metadata.version("heare")
    except metadata.PackageNotFoundError:
        return None


async def _wait_for_secret(settings: Settings) -> str:
    """Wait for the brain's token; a missing file is a wait, not a fall."""
    delay = TOKEN_WAIT_S
    while True:
        try:
            return settings.secret
        except OSError:
            logs.say(_("no key ({file}) — waiting for the brain to make one").format(
                file=settings.api_token_file))
            await asyncio.sleep(delay)
            delay = min(delay * 2, TOKEN_WAIT_MAX_S)


def _trouble_for(error: httpx.HTTPStatusError) -> str:
    code = error.response.status_code
    if code in (401, 403):
        return _("the brain refused the key ({code}) — the machine may be paired with another brain").format(code=code)
    if code == 404:
        return _("the brain has no such route ({code}) — it may be another version").format(code=code)
    return _("the brain answered {code}").format(code=code)


def fingerprint(package: str = "") -> str:
    """The code a part runs: its own package and the core, so that an update
    of the voice does not ask about the hands' keys. A checkout has no list
    of files to read: there it is every source of the namespace."""
    digest = hashlib.sha256()
    files: list[tuple[str, Path]] = []
    try:
        for name in ("heare", package):
            if name:
                found = metadata.distribution(name)
                files += [(str(f), Path(str(found.locate_file(f))))
                          for f in found.files or [] if f.suffix == ".py"]
    except metadata.PackageNotFoundError:
        files = []
    files = [(name, path) for name, path in files if path.is_file()]
    if len(files) < 2:
        files = [(str(path.relative_to(root)), path) for root in heare.__path__
                 for path in Path(root).rglob("*.py")]
    for name, path in sorted(files):
        digest.update(name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


async def borrow(wire: "Wire", names: Sequence[str], code: str,
                 version: str | None) -> bool:
    """Ask the brain for keys once; True when none is left waiting.

    A brain that refuses or waits takes the loan back, so a no holds at
    once. Keys travel only over TLS or inside this machine."""
    if not wire.base.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        logs.say(_("keys are not borrowed over plain http: {base}").format(base=wire.base))
        return True
    done = True
    for name in names:
        try:
            answer = await wire.client.post(
                f"{wire.base}/api/keys/ask",
                json={"key": name, "fingerprint": code, "version": version or ""})
            answer.raise_for_status()
            given = answer.json()
        except httpx.HTTPError as exc:
            logger.warning("could not ask for %s: %s", name, exc)
            done = False
            continue
        keys.lend(name, given.get("value"))
        if given.get("waiting"):
            done = False
    return done


async def _keep_borrowing(wire: "Wire", names: Sequence[str], code: str,
                          version: str | None) -> None:
    said = False
    while True:
        done = await borrow(wire, names, code, version)
        if not done and not said:
            logs.say(_("waiting for the keys to be allowed on the page…"))
        said = not done
        await asyncio.sleep(BORROW_WAIT_S if not done else BORROW_AGAIN_S)


async def knock(client: httpx.AsyncClient | httpx.Client, base: str,
                about: dict) -> dict:
    """Knock until the brain answers; say only what the person must know.

    A brain that is not up yet is waited for, not a reason to die: the
    keeper starts the brain and the parts together, and a part that fell
    on that race was only started again. A knock trusted at once says
    nothing; one still unanswered after a moment is waiting for the person
    on the page, and that is said once.
    """
    url = f"{base}/api/bodies"
    said_down = False
    while True:
        asking = asyncio.ensure_future(
            client.post(url, json=about) if isinstance(client, httpx.AsyncClient)
            else asyncio.to_thread(client.post, url, json=about))
        try:
            done, _pending = await asyncio.wait({asking}, timeout=ASKING_S)
            if not done:
                logs.say(_("waiting to be approved on the page…"))
            answer = await asking
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if not said_down:
                logs.say(_("the brain does not answer at {base} yet — waiting").format(base=base))
                said_down = True
            await asyncio.sleep(RETRY_S)
            continue
        answer.raise_for_status()
        return answer.json()


async def follow(base: str, secret: str, channel: str | None,
                 on_event: Callable[[dict], None],
                 on_open: Callable[[], None] | None = None,
                 refused: asyncio.Future[int] | None = None) -> None:
    """Read the brain's stream forever, handing this channel's events over
    (every event, when *channel* is None).

    A brain that restarts is not a reason to die: the stream is opened
    again a second later, which is what makes a body a beacon. A brain
    that no longer knows this part is: its key went with the trust, no
    retry will bring it back, so the stream ends and *refused* takes the
    exit code the keeper parks the part on.
    """
    while True:
        opened, events, last = None, 0, None
        try:
            timeout = httpx.Timeout(None, connect=5.0, read=SILENT_S)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                    "GET", f"{base}/api/events?token={quote(secret, safe='')}"
                ) as response:
                    if response.status_code in (401, 403, 404):
                        if refused is not None and not refused.done():
                            refused.set_result(
                                EXIT_NO_ROUTE if response.status_code == 404 else EXIT_REFUSED)
                        return
                    if on_open is not None:
                        try:
                            on_open()
                        except Exception:  # noqa: BLE001 — the stream will try again
                            logger.exception("the knock on reconnect failed")
                    opened = last = time.monotonic()
                    async for line in response.aiter_lines():
                        last = time.monotonic()
                        if not line.startswith("data: "):
                            continue
                        try:
                            event = json.loads(line[6:])
                        except ValueError:
                            continue
                        events += 1
                        if (channel is None or event.get("channel") == channel
                                or event.get("kind") == "call_cancel"):
                            on_event(event)
        except (httpx.HTTPError, OSError) as exc:
            logger.warning("the stream broke: %s", broke(exc, opened, last, events))
        await asyncio.sleep(RETRY_S)


def broke(exc: BaseException, opened: float | None, last: float | None,
          events: int, now: float | None = None) -> str:
    """Why a stream ended, never empty. 2 November: 74 breaks in a day all
    read "the stream broke: " — httpx timeouts carry no text, so the type is
    said, then how long the stream lived and how long it had been silent.
    The text loses the stream's URL: it carries the token."""
    text = re.sub(r"token=[^&\s'\"]+", "token=…", str(exc)).strip()
    why = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    if opened is None:
        return f"{why} (before it opened)"
    now = time.monotonic() if now is None else now
    return f"{why} (after {now - opened:.0f} s, silent {now - (last or opened):.0f} s, {events} events)"


async def report(client: httpx.AsyncClient, base: str, channel: str,
                 values: dict) -> None:
    """Tell the brain what the part's controls are worth now."""
    try:
        answer = await client.post(f"{base}/api/input", json={
            "channel": channel, "kind": "state", "values": dict(values),
            "v": PROTOCOL})
        answer.raise_for_status()
    except httpx.HTTPError as exc:
        logger.warning("could not report the state: %s", exc)


class _Trouble(logging.Handler):
    """The part's last error, put on its card: a person sees that it is
    unwell without opening a log."""

    def __init__(self, wire: Wire) -> None:
        super().__init__(logging.ERROR)
        self._wire = wire
        self._loop = asyncio.get_running_loop()

    def emit(self, record: logging.LogRecord) -> None:
        text = " ".join(record.getMessage().split())[:160]
        trouble = f"{time.strftime('%d.%m %H:%M', time.localtime(record.created))} {text}"
        # Errors are logged from worker threads too; the wire is the loop's.
        self._loop.call_soon_threadsafe(self._wire.report, {"trouble": trouble})
        self._loop.call_soon_threadsafe(
            self._wire.log, "trouble", text, "error")


CallId = int | str
CancelAction = Callable[[], None] | asyncio.Task


def _event_call_id(event: dict) -> CallId | None:
    """The call a cancel event names; both protocol spellings are read."""
    value = event.get("id")
    if value is None:
        value = event.get("call_id")
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return value if value != "" else None


class Cancels:
    """A part's work in flight, by the call id the brain gave it.

    A worker registers a task or a callback under the id of a ``call``
    event. When a ``call_cancel`` for that id arrives from the part's
    stream the task is cancelled or the callback runs once; an id nobody
    registered is ignored. Entries leave when a task ends, when the call
    is forgotten, when the stream reconnects, or when the part exits, so
    finished and cancelled calls keep nothing behind.
    """

    def __init__(self) -> None:
        self._by_id: dict[CallId, list[CancelAction]] = {}

    def __len__(self) -> int:
        return sum(len(actions) for actions in self._by_id.values())

    def __contains__(self, call_id: object) -> bool:
        return call_id in self._by_id

    def add(self, call_id: CallId, action: CancelAction) -> None:
        """Stop *action* when the brain cancels *call_id*."""
        if isinstance(action, asyncio.Task):
            if action.done():
                return
            action.add_done_callback(
                lambda _task, key=call_id, kept=action: self._discard(key, kept))
        elif not callable(action):
            raise TypeError("a cancel action is a task or a callback")
        self._by_id.setdefault(call_id, []).append(action)

    def forget(self, call_id: CallId) -> None:
        """The call is done: stop tracking whatever was registered for it."""
        self._by_id.pop(call_id, None)

    def cancel(self, call_id: CallId) -> bool:
        """Cancel *call_id* once; False when nothing is registered for it."""
        actions = self._by_id.pop(call_id, None)
        if not actions:
            return False
        for action in actions:
            self._stop(call_id, action)
        return True

    def cancel_all(self) -> None:
        """Stop everything registered: the stream those calls came on is gone."""
        pending = [(call_id, action)
                   for call_id, actions in self._by_id.items()
                   for action in actions]
        self._by_id.clear()
        for call_id, action in pending:
            self._stop(call_id, action)

    async def close(self) -> None:
        """Cancel every registered action and wait for cancelled tasks."""
        pending = [(call_id, action)
                   for call_id, actions in self._by_id.items()
                   for action in actions]
        self._by_id.clear()
        tasks: list[asyncio.Task] = []
        for call_id, action in pending:
            self._stop(call_id, action)
            if isinstance(action, asyncio.Task) and not action.done():
                tasks.append(action)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _discard(self, call_id: CallId, action: CancelAction) -> None:
        actions = self._by_id.get(call_id)
        if actions is None:
            return
        for index, kept in enumerate(actions):
            if kept is action:
                del actions[index]
                break
        if not actions:
            self._by_id.pop(call_id, None)

    @staticmethod
    def _stop(call_id: CallId, action: CancelAction) -> None:
        if isinstance(action, asyncio.Task):
            if not action.done():
                action.cancel()
            return
        try:
            action()
        except Exception:  # noqa: BLE001 — one callback cannot stop the others
            logger.exception("cancel callback for call %s failed", call_id)


class Wire:
    """A part's line to the brain, once the part is let in."""

    def __init__(self, client: httpx.AsyncClient, base: str, channel: str,
                 pid: str, secret: str, name: str = "") -> None:
        self.client, self.base = client, base
        self.channel, self.pid, self.secret = channel, pid, secret
        # What the assistant is called, as the brain said when it let us in.
        self.name = name
        self.values: dict = {}
        self.cancels = Cancels()
        self._sending: set[asyncio.Task] = set()

    async def post(self, path: str, body: dict | None = None,
                   timeout: float | None = None) -> httpx.Response:
        """A call that outlives a brain restart: while the brain is away the
        call waits and is made again, instead of ending the part.

        A *timeout* bounds one call — a skill that hung; none is given where
        the wait is the person's, which has no ceiling but their own."""
        said = False
        body = {"v": PROTOCOL, **(body or {})}
        while True:
            try:
                return await self.client.post(f"{self.base}{path}", json=body,
                                              timeout=timeout)
            except httpx.TransportError as exc:
                if not said:
                    logger.warning("the brain is away (%s); waiting", exc)
                    said = True
                await asyncio.sleep(RETRY_S)

    def report(self, values: dict | None = None) -> None:
        """Tell the brain what the controls are worth, without waiting.
        The last values are kept: a brain that restarts is told them again."""
        if values is not None:
            self.values.update(values)
        task = asyncio.create_task(
            report(self.client, self.base, self.channel, self.values))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    def log(self, kind: str, message: str, level: str = "info") -> None:
        """Tell the brain a process event about this part: a stream broke,
        a skill was refused, the camera is gone. No conversation words — a
        part's own diagnostics, shown on the page. Sent without waiting;
        a brain that is away loses the line rather than holding the part."""
        task = asyncio.create_task(self._log(kind, message, level))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    async def _log(self, kind: str, message: str, level: str) -> None:
        try:
            answer = await self.client.post(f"{self.base}/api/input", json={
                "v": PROTOCOL, "channel": self.channel, "kind": "log",
                "log": {"kind": kind, "level": level, "message": message}})
            answer.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("could not report the log: %s", exc)

    async def settle(self) -> None:
        await asyncio.gather(*self._sending, return_exceptions=True)


async def live(about: dict, work: Callable[[Wire], Awaitable[int | None]], *,
               on_event: Callable[[dict], None] | None = None,
               on_reconnect: Callable[[], None] | None = None,
               hello: str = "", settings: Settings | None = None,
               client: httpx.AsyncClient | None = None) -> int:
    """Let a part in and keep it in while *work* runs; the part's exit code.

    *about* is the knock: channel, forms, about, key, host, ui, and
    ``"hears": "all"`` for a part that shows the whole conversation. Events
    of the part's channel go to *on_event*. Each time the stream comes back
    the part knocks again and repeats its last report, so a brain that
    restarted knows it — without the part noticing anything.
    """
    settings = settings or Settings()
    # What this part says to the person follows the language on the page.
    i18n.choose(lambda: str(settings.language))
    # A part lives only as long as its keeper: if the keeper is killed the
    # process is reparented and leaves, instead of holding the keys and the
    # ports against the next keeper (heare.lifeline, as for the brain).
    lifeline.watch()
    base = settings.base
    secret = await _wait_for_secret(settings)
    about = {"v": PROTOCOL, "version": installed(), "started": STARTED, **about}
    owned = client is None
    client = client or httpx.AsyncClient(timeout=None)
    client.headers["X-Heare-Token"] = secret
    try:
        try:
            answer = await knock(client, base, about)
        except httpx.HTTPStatusError as exc:
            logs.say(_trouble_for(exc))
            code = exc.response.status_code
            if code in (401, 403):
                return EXIT_REFUSED
            if code == 404:
                return EXIT_NO_ROUTE
            return EXIT_BRAIN_ERROR
        except httpx.HTTPError as exc:
            logs.say(_("the brain does not answer at {base}: {why}").format(base=base, why=exc))
            return EXIT_AGAIN
        if not answer.get("approved"):
            logs.say(_("the brain did not approve: {why}").format(why=answer.get("why") or _("rejected")))
            return EXIT_REJECTED
        if answer.get("token"):
            secret = answer["token"]
            client.headers["X-Heare-Token"] = secret
        if hello:
            logs.say(hello)
        # The language is chosen on the brain's page; a part elsewhere follows.
        spoken = str(answer.get("language") or "")
        if spoken and str(settings.url) and spoken != str(settings.language):
            settings.set("language", spoken)
        wire = Wire(client, base, about["channel"],
                    str(answer.get("pid") or about.get("key") or ""), secret,
                    str(answer.get("name") or ""))
        # The brain's own machine shares its store: nothing to borrow there.
        needs = [str(name) for name in about.get("keys") or []]
        lending = None
        if needs and str(settings.url):
            code = await asyncio.to_thread(fingerprint, str(about.get("package") or ""))
            lending = asyncio.create_task(
                _keep_borrowing(wire, needs, code, about.get("version")))
        opened = False
        trouble = _Trouble(wire)
        logging.getLogger().addHandler(trouble)

        def on_stream_event(event: dict) -> None:
            if isinstance(event, dict) and event.get("kind") == "call_cancel":
                call_id = _event_call_id(event)
                if call_id is not None:
                    wire.cancels.cancel(call_id)
            # Existing workers still see every event, cancel included.
            if on_event is not None:
                on_event(event)

        async def again() -> None:
            try:
                await client.post(f"{base}/api/bodies", json=about)
            except httpx.HTTPError as exc:
                logger.warning("could not knock again: %s", exc)
                return
            if wire.values:
                wire.report()

        def on_open() -> None:
            nonlocal opened
            if opened:
                # Call ids belonged to the stream that just ended.
                wire.cancels.cancel_all()
                if on_reconnect is not None:
                    try:
                        on_reconnect()
                    except Exception:  # noqa: BLE001 — the stream will try again
                        logger.exception("the reconnect hook failed")
                asyncio.create_task(again())
            opened = True

        channel = None if about.get("hears") == "all" else about["channel"]
        # A revoked key ends the stream; the part ends with it, so the
        # keeper parks it instead of the process knocking forever.
        refused: asyncio.Future[int] = asyncio.get_running_loop().create_future()
        following = asyncio.create_task(follow(
            base, secret, channel, on_stream_event, on_open,
            refused=refused))
        working = asyncio.ensure_future(work(wire))
        try:
            done, _pending = await asyncio.wait(
                {working, refused}, return_when=asyncio.FIRST_COMPLETED)
            if working in done:
                return int(working.result() or 0)
            return refused.result()
        finally:
            logging.getLogger().removeHandler(trouble)
            following.cancel()
            if lending is not None:
                lending.cancel()
            working.cancel()
            await wire.cancels.close()
            await asyncio.gather(following, working, return_exceptions=True)
            await wire.settle()
    finally:
        if owned:
            await client.aclose()
