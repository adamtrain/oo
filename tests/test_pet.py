from __future__ import annotations

from datetime import UTC, datetime, timedelta

from rich.text import Text

from oo import pet
from oo.pet import Pet, hatch
from oo.tui import pet as box

BORN = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
HATCHED = BORN + pet.HATCH


def test_a_new_pet_is_an_egg_that_hatches_wanting_for_nothing():
    egg = hatch(BORN)
    assert egg.name == "Pip" and egg.stage(BORN) == pet.EGG
    assert egg.stage(HATCHED - timedelta(seconds=1)) == pet.EGG
    assert egg.stage(HATCHED) == pet.BABY
    assert egg.fullness(HATCHED) == egg.happiness(HATCHED) == pet.MOST
    # It wants for nothing while it's an egg either.
    assert egg.fullness(BORN) == egg.happiness(BORN) == pet.MOST
    assert hatch(BORN, "  Mr   Whiskers  ").name == "Mr Whiskers"
    assert hatch(BORN, "   ").name == "Pip"


def test_it_gets_hungrier_and_duller_as_time_goes_by_but_never_less_than_empty():
    pip = hatch(BORN)
    assert pip.fullness(HATCHED + timedelta(hours=5, minutes=59)) == 4
    assert pip.fullness(HATCHED + timedelta(hours=6)) == 3
    assert pip.fullness(HATCHED + timedelta(hours=18)) == 1
    assert pip.fullness(HATCHED + timedelta(days=30)) == 0
    assert pip.happiness(HATCHED + timedelta(hours=4)) == 3
    assert pip.happiness(HATCHED + timedelta(days=30)) == 0


def test_feeding_fills_it_up_and_only_pull_requests_make_it_grow():
    pip = hatch(BORN)
    later = HATCHED + timedelta(days=2)
    assert pip.fullness(later) == 0
    snacked = pip.feed(later, pet.SNACK)
    assert snacked.fullness(later) == 1 and snacked.meals == 0
    fed = snacked.feed(later, pet.MEAL, "#7 on sam/busy")
    assert fed.fullness(later) == 3 and fed.meals == 1 and fed.last_meal == "#7 on sam/busy"
    assert fed.feed(later, pet.MEAL, "#8 on sam/idle").fullness(later) == pet.MOST
    # It grows on what it's eaten: a baby, then a child at 3 meals, and grown at 10.
    assert fed.stage(later) == pet.BABY and fed.to_grow() == 2
    for n in range(2, 11):
        fed = fed.feed(later, pet.MEAL, f"#{n}")
        if n == 3:
            assert fed.stage(later) == pet.CHILD and fed.to_grow() == 7
    assert fed.stage(later) == pet.GROWN and fed.to_grow() is None
    # It goes on getting hungry from when it was last fed.
    assert fed.fullness(later + timedelta(hours=6)) == pet.MOST - 1


def test_an_egg_neither_eats_nor_plays():
    egg = hatch(BORN)
    assert egg.feed(BORN, pet.MEAL, "#7") == egg
    assert egg.cheer(BORN) == egg


def test_playing_cheers_it_up_as_far_as_it_goes():
    pip = hatch(BORN)
    later = HATCHED + timedelta(hours=13)
    assert pip.happiness(later) == 1
    assert pip.cheer(later).happiness(later) == 2
    assert pip.cheer(later, 9).happiness(later) == pet.MOST


def test_how_it_is_comes_of_what_it_needs_and_how_your_work_stands():
    pip = hatch(BORN)
    now = HATCHED
    assert pip.mood(now) == pet.HAPPY
    assert pip.mood(now, eager=True) == pet.EAGER
    # It takes four pull requests failing their checks to make it unwell: fewer is life.
    assert pip.mood(now, failing=3, eager=True) == pet.EAGER
    assert pip.mood(now, failing=4, eager=True) == pet.UNWELL
    assert pip.mood(now, failing=9) == pet.UNWELL
    assert pip.mood(now, awake=False, failing=4) == pet.ASLEEP
    # What it's in the middle of comes first, even asleep.
    assert pip.mood(now, awake=False, treat=pet.EATING) == pet.EATING
    glum = HATCHED + timedelta(hours=12)
    assert pip.mood(glum) == pet.GLUM
    starving = HATCHED + timedelta(days=2)
    assert pip.mood(starving, failing=4) == pet.HUNGRY


def test_it_keeps_as_json_and_what_isnt_a_pet_is_none():
    pip = hatch(BORN, "Pip").feed(HATCHED, pet.MEAL, "#7 on sam/busy").renamed("Bean")
    assert pet.from_json(pet.to_json(pip)) == pip
    assert pet.from_json({}) is None
    kept = pet.to_json(pip)
    assert pet.from_json({**kept, "food": True}) is None
    assert pet.from_json({**kept, "meals": -1}) is None
    assert pet.from_json({**kept, "born": "yesterday"}) is None
    assert pet.from_json({**kept, "name": 7}) is None
    # More hearts than there are is as many as there are, and a time with no zone is UTC.
    bloated = pet.from_json({**kept, "food": 99, "fed": "2026-12-01T09:05:00"})
    assert bloated is not None and bloated.food == pet.MOST and bloated.fed == HATCHED
    assert pip.renamed("   ").name == "Bean"
    assert pip.renamed("A name that goes on and on").name == "A name that"


def drawn(pip: Pet, mood: str, now: datetime, frame: int = 0) -> list[str]:
    return [line.rstrip() for line in box.drawn(pip, mood, now, frame).plain.splitlines()]


def test_its_box_shows_it_with_what_it_needs_under_it():
    egg = hatch(BORN)
    assert drawn(egg, pet.HAPPY, BORN + timedelta(seconds=30)) == [
        "   __",
        "  /  \\    egg",
        "  \\__/",
        "hatches in 5m",
    ]
    pip = hatch(BORN)
    assert drawn(pip, pet.ASLEEP, HATCHED + timedelta(hours=6)) == [
        "   ___    z",
        "  (-.-)   asleep",
        "  (___)",
        "food ●●●○",
        "fun  ♥♥♥♡",
    ]
    grown = pip
    for n in range(10):
        grown = grown.feed(HATCHED, pet.MEAL, f"#{n}")
    assert drawn(grown, pet.HAPPY, HATCHED, frame=3)[:3] == [
        " /\\_/\\",
        "( -_- )   happy",
        ' (")(")',
    ]
    # Every face fits every body, so what's beside it stays put, and all of it fits the box.
    for bodies in box.BODIES.values():
        for body in bodies:
            for faces in box.FACES.values():
                assert all(len(line.format(face)) <= box.WIDTH for line in body for face in faces)
    for mood in box.FACES:
        for frame in range(4):
            assert all(len(line) <= 22 for line in drawn(grown, mood, HATCHED, frame))
    # What worries it is in amber.
    hungry = box.drawn(pip, pet.HUNGRY, HATCHED, 0)
    word = next(span for span in hungry.spans if hungry.plain[span.start : span.end] == "hungry")
    assert str(word.style) == "#eb9a12"
    assert isinstance(box.about(pip, HATCHED), Text)


def test_close_up_it_says_how_its_getting_on():
    egg = hatch(BORN)
    assert box.about(egg, BORN).plain.startswith("Pip is still an egg. It hatches in 5m")
    pip = hatch(BORN)
    said = box.about(pip, HATCHED + timedelta(hours=2)).plain
    assert said.startswith("Pip is a baby, hatched 2h ago.")
    assert "It loses a heart every 6 hours." in said and "every 4 hours." in said
    assert said.endswith("It hasn't eaten a pull request yet. 3 more and it's a child.")
    fed = pip.feed(HATCHED, pet.MEAL, "#7 on sam/busy")
    assert box.about(fed, HATCHED).plain.endswith(
        "It's eaten 1 pull request, the last #7 on sam/busy. 2 more and it's a child."
    )
    for n in range(9):
        fed = fed.feed(HATCHED, pet.MEAL, f"#{n}")
    said = box.about(fed, HATCHED).plain
    assert "Pip is grown up" in said and said.endswith("10 pull requests, the last #8.")
