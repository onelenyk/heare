"""What the person meant, kept out of the core: spoken consent."""

from __future__ import annotations

from heare.reactive.agent.language import uk


def test_a_yes_said_with_a_particle_on_the_way_is_still_a_yes():
    assert uk.consent("Та можна, можна.") is True
    assert uk.consent("Ну так") is True
    assert uk.consent("Та ні") is False
    assert uk.consent("ну") is None
    assert uk.consent("Ну давай, глянь ще пошту і календар") is None
