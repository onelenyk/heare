"""Skills: a part's own words for what it can do, checked for form only."""

from __future__ import annotations

import hashlib
import json

from heare.api import skills

SHOW = {"name": "show", "about": "Показати слова", "effect": "harmless",
        "params": {"type": "object", "properties": {"text": {"type": "string"}}}}
PIN = {"name": "pin3", "about": "Реле лампи", "effect": "change",
       "params": {"type": "object", "properties": {"on": {"type": "boolean"}}}}
HEAT = {"name": "temperature", "about": "Температура, °C", "effect": "read",
        "params": {"type": "object", "properties": {}}}


def test_a_skill_of_any_meaning_and_the_right_form_is_kept():
    weird = {"name": "smell", "about": "Чи пахне кавою", "effect": "read",
             "params": {"type": "object", "properties": {}}}
    assert skills.checked([SHOW, weird]) == [SHOW, weird]


def test_skills_of_a_wrong_form_are_dropped():
    bad = [
        {**SHOW, "name": "Show me"},          # not a name
        {**SHOW, "name": "x", "about": " "},  # no words
        {**SHOW, "name": "y", "effect": "explode"},
        {**SHOW, "name": "z", "params": {"type": "string"}},
        {**SHOW, "name": "w", "params": {"type": "object", "x": "a" * 5000}},
        SHOW, SHOW,                            # the second of one name
        "show", None,
    ]
    assert [s["name"] for s in skills.checked(bad)] == ["show"]
    assert skills.checked("show") == []


def test_a_skill_may_ask_its_parameter_rendered_in_a_known_form_only():
    image = {"name": "image", "about": "Картинка", "effect": "harmless",
             "params": {"type": "object", "properties": {"svg": {"type": "string"}}}}
    good = {**image, "render": {"svg": {"to": "mono", "width": 72, "height": 40, "as": "bitmap"}}}
    assert skills.checked([good])[0]["render"]["svg"]["as"] == "bitmap"
    for bad in ({"svg": {"to": "jpeg", "width": 72, "height": 40}},
                {"svg": {"to": "mono", "width": 9999, "height": 40}},
                {"photo": {"to": "mono", "width": 72, "height": 40}},
                {"svg": {"to": "mono", "width": 72, "height": 40, "as": "Not A Name"}},
                "mono"):
        assert skills.checked([{**image, "render": bad}]) == []


def test_deep_render_rules_are_checked_for_form():
    scene = {"name": "screen", "about": "Сцена", "effect": "harmless",
             "params": {"type": "object", "properties": {"scene": {"type": "object"}}}}
    rule = {"deep": True, "key": "svg", "where": {"widget": "icon"}, "to": "mono",
            "width": 16, "height": 16, "as": "bits"}
    kept = skills.checked([{**scene, "render": {"scene": [rule]}}])
    assert kept[0]["render"]["scene"][0]["where"] == {"widget": "icon"}
    for bad in ([], [{**rule, "key": "Bad Key"}], [{**rule, "where": {"a": 1}}],
                [rule] * 5 + [{**rule, "to": "jpeg"}]):
        assert skills.checked([{**scene, "render": {"scene": bad}}]) == [], bad


def test_any_new_or_changed_skill_is_a_new_trust(tmp_path):
    trust = skills.Trust(tmp_path / "part_skills.json")
    assert trust.same("oled@desk", [SHOW, PIN]) is True      # first time: kept
    assert trust.same("oled@desk", [SHOW, PIN, HEAT]) is False  # even a reading counts
    pin4 = {**PIN, "name": "pin4"}
    assert trust.same("oled@desk", [SHOW, PIN, pin4]) is False
    trust.keep("oled@desk", [SHOW, PIN, pin4])
    assert trust.same("oled@desk", [SHOW, PIN, pin4]) is True


def test_a_skill_may_ask_for_more_time_than_a_call():
    slow = {**PIN, "within": 20}
    assert skills.checked([slow])[0]["within"] == 20
    assert "within" not in skills.checked([PIN])[0]
    assert skills.checked([{**PIN, "within": None}])[0] == PIN
    for bad in (0, 0.5, 31, "20", True, [20]):
        assert skills.checked([{**PIN, "within": bad}]) == [], bad


def test_trust_given_before_time_was_a_field_still_stands():
    plain = skills.checked([SHOW, PIN])
    before = sorted((s["name"], s["effect"], json.dumps(s["params"], sort_keys=True))
                    for s in plain)
    assert skills.fingerprint(plain) == hashlib.sha256(
        json.dumps(before).encode()).hexdigest()[:16]


def test_asking_for_time_is_a_new_trust(tmp_path):
    trust = skills.Trust(tmp_path / "part_skills.json")
    assert trust.same("oled@desk", skills.checked([SHOW, PIN])) is True
    slow = skills.checked([SHOW, {**PIN, "within": 20}])
    assert trust.same("oled@desk", slow) is False
    trust.keep("oled@desk", slow)
    assert trust.same("oled@desk", slow) is True


async def test_a_skill_that_asked_for_time_is_waited_for_that_long():
    from heare.api.server import Seen

    class Registry:
        def skill(self, pid, name):
            within = {} if name == "quick" else {"within": 20}
            return ("oled", {"name": name, **within})

        def emit(self, *args, **data):
            pass

    class Calls:
        def __init__(self):
            self.seconds = []

        def open(self, pid):
            return 1, None

        async def wait(self, call_id, waiting, seconds=None):
            self.seconds.append(seconds)
            return {"ok": True, "result": 1}

    calls = Calls()
    seen = Seen(Registry(), calls)
    await seen.call("oled@desk", "slow", {})
    await seen.call("oled@desk", "quick", {})
    assert calls.seconds == [20, None]


def test_a_changed_harmless_skill_is_asked_about_again(tmp_path):
    trust = skills.Trust(tmp_path / "part_skills.json")
    assert trust.same("oled@desk", [SHOW, PIN]) is True
    wider = {**SHOW, "params": {"type": "object", "properties": {
        "text": {"type": "string"}, "size": {"type": "integer"}}}}
    assert trust.same("oled@desk", [wider, PIN]) is False


async def test_a_call_gets_its_part_s_answer_and_nobody_else_s():
    calls = skills.Calls()
    call_id, waiting = calls.open("oled@desk")
    assert calls.answer(call_id, "oled@kitchen", True, 1) is False
    assert calls.answer(call_id, "oled@desk", True, 21.5) is True
    assert await calls.wait(call_id, waiting) == {"ok": True, "result": 21.5}


async def test_a_call_nobody_answers_says_so():
    calls = skills.Calls()
    call_id, waiting = calls.open("oled@desk")
    assert await calls.wait(call_id, waiting, 0.01) == {"ok": False,
                                                        "result": "the part did not answer"}

