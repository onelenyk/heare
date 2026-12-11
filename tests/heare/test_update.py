"""A newer heare is found, fetched, checked and handed to the app."""

from __future__ import annotations

import hashlib
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from heare.api import update
from heare.api.update import Updates, UpdateError, expected_sum, read_release

DMG = b"a dmg, as far as this test knows" * 100


def _release(version="0.2.0", base="http://feed", arch="arm64", sums=True):
    assets = [{"name": f"heare-{arch}.dmg", "browser_download_url": f"{base}/heare-{arch}.dmg"}]
    if sums:
        assets.append({"name": "SHA256SUMS.txt", "browser_download_url": f"{base}/SHA256SUMS.txt"})
    return {"tag_name": f"v{version}", "body": "Що нового: копії памʼяті.",
            "html_url": "https://github.com/onelenyk/heare/releases/tag/v" + version,
            "assets": assets}


def test_a_newer_release_is_newer_and_names_this_macs_dmg():
    found = read_release(_release(), "0.1.0", "arm64")
    assert found["newer"] is True and found["latest"] == "0.2.0"
    assert found["dmg"] == "http://feed/heare-arm64.dmg"
    assert found["sums"] == "http://feed/SHA256SUMS.txt"
    assert found["notes"].startswith("Що нового")


@pytest.mark.parametrize("current", ["0.2.0", "0.3.0", "0.10.0"])
def test_the_same_or_an_older_release_is_not_newer(current):
    assert read_release(_release("0.2.0"), current, "arm64")["newer"] is False


def test_no_dmg_for_this_mac_is_said_as_none():
    found = read_release(_release(arch="arm64"), "0.1.0", "x86_64")
    assert found["newer"] is True and found["dmg"] is None


def test_a_version_that_is_not_one_is_never_newer():
    assert read_release(_release("next"), "0.1.0")["newer"] is False
    assert read_release(_release("0.2.0"), None)["newer"] is False


def test_the_sum_is_read_for_its_file_only():
    sums = f"{'a' * 64}  heare-x86_64.dmg\n{'b' * 64}  heare-arm64.dmg\n"
    assert expected_sum(sums, "heare-arm64.dmg") == "b" * 64
    assert expected_sum(sums, "heare-other.dmg") is None
    assert expected_sum("not a sum  heare-arm64.dmg", "heare-arm64.dmg") is None


class _Settings:
    def __init__(self, feed):
        self.update_feed = feed
        self.backup_external_dir = ""


async def _feed(release_for, dmg=DMG, sums=None):
    """A local GitHub: the release, the sums and the dmg."""
    async def latest(request):
        return web.json_response(release_for(str(request.url.origin())))

    async def sums_file(request):
        text = sums if sums is not None else f"{hashlib.sha256(dmg).hexdigest()}  heare-arm64.dmg\n"
        return web.Response(text=text)

    async def dmg_file(request):
        return web.Response(body=dmg)

    app = web.Application()
    app.router.add_get("/latest", latest)
    app.router.add_get("/SHA256SUMS.txt", sums_file)
    app.router.add_get("/heare-arm64.dmg", dmg_file)
    server = TestServer(app)
    await server.start_server()
    return server


def _home(tmp_path):
    home = tmp_path / ".heare"
    (home / "memory" / "journal").mkdir(parents=True)
    (home / "memory" / "journal" / "2026-10-25.jsonl").write_text("{}\n", encoding="utf-8")
    (home / "settings").mkdir()
    return home


async def test_an_update_is_found_fetched_checked_backed_up_and_handed_over(tmp_path, monkeypatch):
    monkeypatch.setenv("HEARE_PARENT_PID", "1")
    server = await _feed(lambda base: _release(base=base))
    home = _home(tmp_path)
    seen = []
    try:
        updates = Updates(_Settings(f"{server.make_url('/latest')}"), "0.1.0", home,
                          lambda kind, **f: seen.append(f["state"]), arch="arm64")
        checked = await updates.check()
        assert checked["state"] == "available" and checked["latest"] == "0.2.0"
        done = await updates.install()
    finally:
        await server.close()

    assert done["state"] == "installing" and done["version"] == "0.2.0"
    dmg = home / "cache" / "update" / "heare-0.2.0-arm64.dmg"
    assert done["dmg"] == str(dmg) and dmg.read_bytes() == DMG
    assert list((home / "backups").glob("heare-*.zip")), "a backup before the update"
    assert seen[-3:] == ["downloading", "backing_up", "installing"]
    # The new version, started by the app, says what brought it.
    after = Updates(_Settings(""), "0.2.0", home, arch="arm64")
    assert after.state["state"] == "updated" and after.state["previous"] == "0.1.0"


async def test_a_failed_external_copy_does_not_cancel_the_update(tmp_path, monkeypatch):
    monkeypatch.setenv("HEARE_PARENT_PID", "1")
    server = await _feed(lambda base: _release(base=base))
    home = _home(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    settings = _Settings(f"{server.make_url('/latest')}")
    settings.backup_external_dir = str(outside)

    def broken(*_args, **_kwargs):
        raise OSError("the share went away")

    monkeypatch.setattr("heare.api.backup.shutil.copyfile", broken)
    try:
        updates = Updates(settings, "0.1.0", home, arch="arm64")
        await updates.check()
        done = await updates.install()
    finally:
        await server.close()

    assert done["state"] == "installing" and done["version"] == "0.2.0"
    assert list((home / "backups").glob("heare-*.zip")), "the local archive is still made"
    assert (home / "cache" / "update" / "installing.json").is_file()
    assert list(outside.iterdir()) == []


async def test_a_dmg_that_does_not_match_its_sum_is_not_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("HEARE_PARENT_PID", "1")
    server = await _feed(lambda base: _release(base=base), sums=f"{'0' * 64}  heare-arm64.dmg\n")
    home = _home(tmp_path)
    try:
        updates = Updates(_Settings(f"{server.make_url('/latest')}"), "0.1.0", home, arch="arm64")
        await updates.check()
        done = await updates.install()
    finally:
        await server.close()
    assert done["state"] == "failed" and "не збігається" in done["error"]
    assert not list((home / "cache" / "update").glob("*.dmg"))
    assert not (home / "backups").exists()


async def test_nothing_is_installed_when_there_is_nothing_newer(tmp_path, monkeypatch):
    monkeypatch.setenv("HEARE_PARENT_PID", "1")
    server = await _feed(lambda base: _release("0.1.0", base=base))
    try:
        updates = Updates(_Settings(f"{server.make_url('/latest')}"), "0.1.0", _home(tmp_path))
        assert (await updates.check())["state"] == "current"
        with pytest.raises(UpdateError):
            await updates.install()
    finally:
        await server.close()


async def test_a_brain_the_app_did_not_start_sends_to_the_release_page(tmp_path, monkeypatch):
    monkeypatch.delenv("HEARE_PARENT_PID", raising=False)
    server = await _feed(lambda base: _release(base=base))
    try:
        updates = Updates(_Settings(f"{server.make_url('/latest')}"), "0.1.0", _home(tmp_path))
        checked = await updates.check()
        assert checked["can_install"] is False and checked["page"].endswith("v0.2.0")
        with pytest.raises(UpdateError, match="сторінки релізу"):
            await updates.install()
    finally:
        await server.close()


async def test_a_feed_that_does_not_answer_is_said_and_nothing_breaks(tmp_path):
    updates = Updates(_Settings("http://127.0.0.1:9/latest"), "0.1.0", _home(tmp_path))
    checked = await updates.check()
    # «failed», not «idle»: a check that was tried and did not answer must
    # look different from one that never ran, or the page shows nothing.
    assert checked["error"] and checked["state"] == "failed"


def test_the_feed_is_githubs_unless_the_settings_name_another(tmp_path):
    assert Updates(_Settings(""), "0.1.0", tmp_path).feed == update.FEED
    assert Updates(_Settings("http://x/latest"), "0.1.0", tmp_path).feed == "http://x/latest"


def test_the_app_saying_it_failed_is_shown(tmp_path):
    updates = Updates(_Settings(""), "0.1.0", tmp_path)
    (tmp_path / "cache" / "update").mkdir(parents=True)
    (tmp_path / "cache" / "update" / "installing.json").write_text(json.dumps({"to": "0.2.0"}))
    failed = updates.failed("тека Applications не записувана")
    assert failed["state"] == "failed" and "Applications" in failed["error"]
    assert not (tmp_path / "cache" / "update" / "installing.json").exists()


def _released(updates, version="0.2.0"):
    raw = {"tag_name": f"v{version}", "assets": [
        {"name": "heare-arm64.dmg", "browser_download_url": "https://x/heare-arm64.dmg"},
        {"name": "SHA256SUMS.txt", "browser_download_url": "https://x/SHA256SUMS.txt"}]}
    updates._raw = raw
    updates.state.update(state="available", latest=version)


def test_a_machine_is_told_its_version_only_once_the_owner_asked(tmp_path):
    updates = Updates(_Settings(""), "0.2.0", tmp_path)
    _released(updates)
    assert updates.for_machine("machine@mac", "0.1.0", "arm64") == {}
    updates.ask_machine("machine@mac")
    told = updates.for_machine("machine@mac", "0.1.0", "arm64")
    assert told == {"version": "0.2.0", "dmg": "https://x/heare-arm64.dmg",
                    "sums": "https://x/SHA256SUMS.txt", "name": "heare-arm64.dmg"}
    assert updates.state["machines"]["machine@mac"]["state"] == "taking"
    # Another machine was not asked; another kind of Mac has no dmg here.
    assert updates.for_machine("machine@other", "0.1.0", "arm64") == {}
    assert updates.for_machine("machine@mac", "0.1.0", "x86_64") == {}


def test_a_machine_on_the_version_is_done_and_a_failure_is_kept(tmp_path):
    updates = Updates(_Settings(""), "0.2.0", tmp_path)
    _released(updates)
    updates.ask_machine("machine@mac")
    updates.machine_failed("machine@mac", "could not open the dmg")
    assert updates.state["machines"]["machine@mac"] == {
        **updates.state["machines"]["machine@mac"], "state": "failed", "error": "could not open the dmg"}
    assert updates.for_machine("machine@mac", "0.2.0", "arm64") == {}
    assert "machine@mac" not in updates.state["machines"]


def test_nothing_is_asked_of_a_machine_before_a_release_is_known(tmp_path):
    updates = Updates(_Settings(""), "0.2.0", tmp_path)
    with pytest.raises(update.UpdateError):
        updates.ask_machine("machine@mac")


def test_the_owners_word_for_a_machine_outlives_a_brain_restart(tmp_path):
    updates = Updates(_Settings(""), "0.2.0", tmp_path)
    _released(updates)
    updates.ask_machine("machine@mac")
    again = Updates(_Settings(""), "0.2.0", tmp_path)
    assert again.machines["machine@mac"]["to"] == "0.2.0"
    assert again.state["machines"]["machine@mac"]["state"] == "asked"
    _released(again)
    assert again.for_machine("machine@mac", "0.1.0", "arm64")["version"] == "0.2.0"
    again.for_machine("machine@mac", "0.2.0", "arm64")
    assert Updates(_Settings(""), "0.2.0", tmp_path).machines == {}


def test_a_spoiled_file_of_asks_is_no_asks(tmp_path):
    (tmp_path / "cache" / "update").mkdir(parents=True)
    (tmp_path / "cache" / "update" / "machines.json").write_text("{not json", encoding="utf-8")
    assert Updates(_Settings(""), "0.2.0", tmp_path).machines == {}


def test_a_machines_progress_is_shown_with_its_ask_and_dropped(tmp_path):
    updates = Updates(_Settings(""), "0.2.0", tmp_path)
    _released(updates)
    updates.ask_machine("machine@mac")
    updates.progress("machine@mac", 1024, 2048)
    assert updates.state["machines"]["machine@mac"]["progress"] == {"received": 1024, "total": 2048}
    # A number the app could not know is ignored, not fatal.
    updates.progress("machine@mac", "x", 2048)
    assert updates.state["machines"]["machine@mac"]["progress"] == {"received": 1024, "total": 2048}
    # The owner's new word starts clean; a failure keeps no number.
    updates.ask_machine("machine@mac")
    assert "progress" not in updates.state["machines"]["machine@mac"]
    updates.progress("machine@mac", 10, 20)
    updates.machine_failed("machine@mac", "why")
    assert "progress" not in updates.state["machines"]["machine@mac"]
    # A machine that was not asked has nowhere to put it.
    assert updates.state == updates.progress("machine@other", 1, 2)
