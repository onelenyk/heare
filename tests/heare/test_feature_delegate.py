"""Tests for the delegate plugin feature."""

from __future__ import annotations

from pathlib import Path

from heare.kernel import Failed, Failure, Kernel, Ok


class _Delegate:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str, bool]] = []
        self.result = "done"
        self.error: Exception | None = None

    async def run(
        self, tasks: list[str], *, profile: str = "work", background: bool = False
    ) -> str:
        self.calls.append((tasks, profile, background))
        if self.error is not None:
            raise self.error
        return self.result


def _plugins_dir(tmp_path: Path) -> Path:
    plugins = (
        Path(__file__).resolve().parents[2]
        / "packages" / "heare" / "heare" / "plugins"
    )
    target = tmp_path / "plugins"
    target.mkdir()
    (target / "delegate").symlink_to(plugins / "delegate", target_is_directory=True)
    return target


async def _boot(tmp_path: Path, delegate: _Delegate) -> Kernel:
    kernel = Kernel(services={"delegate": delegate})
    await kernel.boot(plugins_dir=_plugins_dir(tmp_path))
    return kernel


async def test_invalid_tasks_are_rejected_before_calling_the_service(tmp_path):
    delegate = _Delegate()
    kernel = await _boot(tmp_path, delegate)
    try:
        cases = [
            ({}, "Failed: provide 1 to 3 non-empty tasks."),
            ({"tasks": []}, "Failed: provide 1 to 3 non-empty tasks."),
            ({"tasks": [" "]},
             "Failed: every entry in 'tasks' must be a non-empty string."),
            ({"tasks": "  "}, "Failed: provide 1 to 3 non-empty tasks."),
            ({"task": ""}, "Failed: provide 1 to 3 non-empty tasks."),
            ({"tasks": ["a", "b", "c", "d"]},
             "Failed: provide 1 to 3 non-empty tasks."),
            ({"tasks": ["a", ""]},
             "Failed: every entry in 'tasks' must be a non-empty string."),
            ({"tasks": ["a", 3]},
             "Failed: every entry in 'tasks' must be a non-empty string."),
            ({"tasks": 5}, "Failed: provide 1 to 3 non-empty tasks."),
        ]
        for args, expected in cases:
            result = await kernel.call("delegate.delegate_task", args)
            assert result == Ok(expected), args
        assert delegate.calls == []
    finally:
        await kernel.stop()


async def test_service_receives_normalized_tasks_and_options(tmp_path):
    delegate = _Delegate()
    delegate.result = "Report"
    kernel = await _boot(tmp_path, delegate)
    try:
        result = await kernel.call(
            "delegate.delegate_task",
            {
                "tasks": ["  one  ", "two"],
                "profile": " research ",
                "background": True,
            },
        )
        assert result == Ok("Report")
        assert delegate.calls == [(["one", "two"], "research", True)]

        result = await kernel.call("delegate.delegate_task", {"task": " solo "})
        assert result == Ok("Report")
        assert delegate.calls[-1] == (["solo"], "work", False)

        result = await kernel.call(
            "delegate.delegate_task",
            {"tasks": " single ", "profile": "   ", "background": 0},
        )
        assert result == Ok("Report")
        assert delegate.calls[-1] == (["single"], "work", False)
    finally:
        await kernel.stop()


async def test_service_value_error_is_returned_as_failed_text(tmp_path):
    delegate = _Delegate()
    delegate.error = ValueError("no worker available")
    kernel = await _boot(tmp_path, delegate)
    try:
        result = await kernel.call(
            "delegate.delegate_task", {"tasks": ["do it"]}
        )
        assert result == Ok("Failed: no worker available")
        assert delegate.calls == [(["do it"], "work", False)]
    finally:
        await kernel.stop()


async def test_unexpected_service_error_is_a_failed_call(tmp_path):
    delegate = _Delegate()
    delegate.error = RuntimeError("boom")
    kernel = await _boot(tmp_path, delegate)
    try:
        result = await kernel.call(
            "delegate.delegate_task", {"tasks": ["do it"]}
        )
        assert isinstance(result, Failed)
        assert result.kind == Failure.ERROR
        assert result.message == "boom"
    finally:
        await kernel.stop()
