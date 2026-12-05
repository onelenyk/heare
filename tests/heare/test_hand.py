"""The hands' life (heare.hand): claiming, stopping, failing."""

from __future__ import annotations

import asyncio
import logging

import httpx

from heare import hand


class Wire:
    """The brain's door as the part sees it: answers by path, calls recorded."""

    def __init__(self, answers: dict[str, list[httpx.Response]]) -> None:
        self.answers = answers
        self.posted: list[tuple[str, dict | None]] = []
        self.reports: list[dict] = []

    async def post(self, path: str, body: dict | None = None) -> httpx.Response:
        self.posted.append((path, body))
        for prefix, queue in self.answers.items():
            if path.startswith(prefix) and queue:
                return queue.pop(0)
        return httpx.Response(200, json={})

    def report(self, values: dict | None = None) -> None:
        self.reports.append(dict(values or {}))


class Hand:
    def __init__(self, does=None) -> None:
        self.does = does or (lambda task, desk: "Готово.")
        self.tasks: list[str] = []

    async def __call__(self, job, desk):
        self.tasks.append(job.request)
        return self.does(job.request, desk)


async def take(wire, work, **hooks):
    return await hand.take(wire, work, **hooks)


def _results(wire: Wire) -> list[dict]:
    return [body for path, body in wire.posted if "/result" in path]


async def test_no_work_is_not_a_loop_of_requests():
    wire = Wire({"/api/executor/claim": [httpx.Response(200, json={})]})
    assert await take(wire, Hand()) is False
    assert await take(Wire({"/api/executor/claim": [httpx.Response(403, text="no")]}),
                      Hand()) is False
    assert hand.IDLE_S >= 1.0


async def test_work_is_done_and_its_result_sent():
    wire = Wire({"/api/executor/claim": [httpx.Response(200, json={"id": 4, "request": "блимни"})]})
    h = Hand()

    assert await take(wire, h) is True

    assert h.tasks == ["блимни"]
    assert _results(wire) == [{"status": "done", "result": "Готово."}]


async def test_a_failing_model_is_a_sentence_not_a_traceback():
    def broken(task, desk):
        raise httpx.HTTPStatusError("401 Unauthorized for url https://x/?key=secret",
                                    request=httpx.Request("POST", "https://x"),
                                    response=httpx.Response(401))

    wire = Wire({"/api/executor/claim": [httpx.Response(200, json={"id": 1, "request": "x"})]})
    await take(wire, Hand(broken), failed=lambda exc: f"Failed: {exc.response.status_code}.")

    said = _results(wire)[0]["result"]
    assert said == "Failed: 401."
    assert "secret" not in said


async def test_a_stop_is_heard_through_the_step_and_nothing_more_is_done():
    wire = Wire({"/api/executor/7/step": [httpx.Response(200, json={"stopped": True})]})
    desk = hand.Desk(wire, hand.Job(7, "x"))

    desk.step("думаю")
    await asyncio.gather(*desk._steps)

    assert desk.stopped is True


async def test_a_step_after_a_brain_restart_stops_the_hand():
    wire = Wire({"/api/executor/7/step": [httpx.Response(404, text="no such job")]})
    desk = hand.Desk(wire, hand.Job(7, "x"))

    desk.step("думаю")
    await asyncio.gather(*desk._steps)

    assert desk.stopped is True

    # A question for a job the brain has forgotten is a stop, not a failure
    # that keeps the hand working and then drops its result.
    wire = Wire({
        "/api/executor/claim": [httpx.Response(200, json={"id": 8, "request": "x"})],
        "/api/executor/8/ask": [httpx.Response(404, text="no such job")],
        "/api/executor/8/result": [httpx.Response(404, text="no such job")],
    })

    async def asks(job, desk):
        await desk.ask("що робити?")
        return "не мало статися"

    assert await take(wire, asks) is True
    assert _results(wire) == [{"status": "stopped", "result": "Stopped."}]


async def test_a_refused_result_is_logged_not_swallowed(caplog):
    wire = Wire({
        "/api/executor/claim": [httpx.Response(200, json={"id": 9, "request": "x"})],
        "/api/executor/9/result": [httpx.Response(404, text="no such job")],
    })

    with caplog.at_level(logging.WARNING, logger="heare.hand"):
        assert await take(wire, Hand()) is True

    assert any("refused the result for job 9" in record.message
               for record in caplog.records)
