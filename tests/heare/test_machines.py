"""The machines the brain keeps: what a keeper says, and what was asked."""

from __future__ import annotations

from heare.api.machines import AWAY_AFTER_S, Machines


def report(**over: object) -> dict:
    data = {
        "name": "mac",
        "version": "0.9.10",
        "platform": "darwin",
        "arch": "arm64",
        "load": [0.4, 0.5, 0.6],
        "disk_free": 32_000_000_000,
        "disk_total": 500_000_000_000,
        "parts": [{
            "name": "voice", "label": "Voice", "what": "listens and speaks",
            "channel": "voice", "on": True, "state": "running", "why": "",
        }],
    }
    data.update(over)
    return data


def test_a_report_is_kept_and_read_back(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    assert machines.report("machine@mac", report(), now=100.0) == {"desired": {}, "restart": []}

    view = machines.view({}, now=110.0)
    assert [machine["name"] for machine in view] == ["mac"]
    machine = view[0]
    assert machine["state"] == "online"
    assert machine["version"] == "0.9.10"
    assert machine["load"] == [0.4, 0.5, 0.6]
    assert machine["parts"][0]["label"] == "Voice"
    assert machine["parts"][0]["on"] is True


def test_a_machine_that_stopped_talking_is_away(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    assert machines.view({}, now=100.0)[0]["state"] == "online"
    assert machines.view({}, now=100.0 + 600)[0]["state"] == "away"


def test_what_the_person_asked_for_comes_back(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    assert machines.desire("machine@mac", "voice", False)
    assert machines.report("machine@mac", report(), now=200.0) == {
        "desired": {"voice": False}, "restart": []}


def test_the_wish_and_the_truth_are_both_visible(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    machines.desire("machine@mac", "voice", False)

    part = machines.view({}, now=110.0)[0]["parts"][0]
    assert part["on"] is True, "the keeper has not turned it off yet"
    assert part["desired"] is False, "the person's wish is kept apart"


def test_a_browser_page_does_not_make_a_machine_online(tmp_path):
    """The app was closed, the tab was open, and every part still said
    «вмикається…»: a page is a part, not the machine (17 November 2026)."""
    machines = Machines(tmp_path / "machines.json")
    page = {"window@Chrome-abcd": {
        "state": "approved", "machine": "machine@mac", "channel": "web",
        "name": "page", "host": "mac", "version": "0.9.29"}}

    assert machines.view(page, now=100.0) == [], "a page is not a machine"

    kept = machines.view({**page, "voice@mac": {
        "state": "approved", "machine": "machine@mac", "channel": "voice",
        "name": "Voice", "host": "mac"}}, now=100.0)[0]
    assert kept["state"] == "online", "a part the keeper runs is the machine"


def test_a_report_survives_a_restart(tmp_path):
    path = tmp_path / "machines.json"
    machines = Machines(path)
    machines.report("machine@mac", report(), now=100.0)
    machines.desire("machine@mac", "eyes", True)

    again = Machines(path)
    assert again.wanted("machine@mac") == {"eyes": True}
    assert again.view({}, now=110.0)[0]["version"] == "0.9.10"


def test_a_broken_file_is_a_brain_that_heard_nobody(tmp_path):
    path = tmp_path / "machines.json"
    path.write_text("{ not json", encoding="utf-8")
    assert Machines(path).view({}, now=0.0) == []


def test_an_unknown_field_is_dropped(tmp_path):
    path = tmp_path / "machines.json"
    path.write_text('[{"pid": "machine@mac", "from_the_future": true, '
                    '"parts": [{"name": "voice", "evil": "x"}]}]', encoding="utf-8")
    part = Machines(path).view({}, now=0.0)[0]["parts"][0]
    assert part["name"] == "voice" and "evil" not in part


def test_a_part_name_is_not_a_path(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    assert not machines.desire("machine@mac", "../voice", True)
    assert not machines.desire("machine@mac", "voice/x", True)


def test_a_part_on_the_wire_appears_without_a_report(tmp_path):
    known = {"voice@mac": {
        "channel": "voice", "forms": ["input", "output"], "about": "microphone",
        "host": "mac", "state": "approved", "version": "0.9.10",
        "machine": None, "name": "Voice",
    }}
    machine = Machines(tmp_path / "machines.json").view(known, now=1.0)[0]
    assert machine["reported"] is False
    assert machine["state"] == "online"
    assert machine["parts"][0]["online"] is True
    assert machine["parts"][0]["pids"] == ["voice@mac"]


def test_a_restart_is_said_once(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    assert machines.restart("machine@mac", "voice")
    first = machines.report("machine@mac", report(), now=200.0)
    assert first["restart"] == ["voice"]
    second = machines.report("machine@mac", report(), now=300.0)
    assert second["restart"] == [], "a restart outlived the report that carried it"


def test_a_name_for_the_page_is_not_a_new_key(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    assert machines.rename("machine@mac", "Мак Назара")
    machine = machines.view({}, now=110.0)[0]
    assert machine["alias"] == "Мак Назара" and machine["pid"] == "machine@mac"


def test_a_forgotten_machine_leaves_no_card(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    machines.report("machine@mac", report(), now=100.0)
    assert machines.forget("machine@mac")
    assert machines.view({}, now=110.0) == []
    assert not machines.forget("machine@mac")


def test_a_part_that_cannot_run_here_keeps_its_reason(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    data = report()
    data["parts"] = [{"name": "eyes", "label": "Eyes", "channel": "eyes",
                      "on": False, "state": "off", "why": "",
                      "why_not": "only on a Mac"}]
    machines.report("machine@mac", data, now=100.0)

    part = machines.view({}, now=110.0)[0]["parts"][0]
    assert part["on"] is False
    assert part["why_not"] == "only on a Mac", \
        "the page cannot say why a part is off if the reason is dropped"


def test_a_paired_machine_is_listed_before_it_reports(tmp_path):
    machines = Machines(tmp_path / "machines.json").view(
        {}, now=0.0, paired=("machine@ghost",))
    assert machines[0]["name"] == "ghost"
    assert machines[0]["reported"] is False
    assert machines[0]["parts"] == []


def test_a_paired_machine_can_be_named_before_it_reports(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    assert machines.rename("machine@ghost", "Комора")
    assert machines.view({}, now=0.0, paired=("machine@ghost",))[0]["alias"] == "Комора"


def test_a_stale_report_is_not_marked_as_freshly_reported(tmp_path):
    machines = Machines(tmp_path / "machines.json")
    data = report(parts=[{"name": "voice", "channel": "voice", "on": True, "state": "running"}])
    machines.report("machine@mac", data, now=100.0)

    fresh = machines.view({}, now=110.0)[0]
    assert fresh["reported"] is True
    assert fresh["parts"][0]["reported"] is True

    stale = machines.view({}, now=100.0 + AWAY_AFTER_S + 5.0)[0]
    assert stale["state"] == "away"
    assert stale["reported"] is False
    assert stale["parts"][0]["reported"] is False
