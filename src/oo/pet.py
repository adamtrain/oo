"""The pet `oo ui` keeps for you once you've said to in its settings: a small creature in the
corner of the list that lives on the work you get done.

It hatches from an egg a few minutes after you take it on. Every pull request of yours that
merges is a meal, and meals are what it grows up on: a baby, then a child, then grown. It gets
hungrier, and duller, as time goes by, whether or not oo is open, so it wants feeding and
playing with. It never dies: left alone, it's only ever hungry and glum till you come back.

What it is now comes of what it was when last fed and played with, and how long ago that
was, so nothing has to keep it ticking over while oo is closed.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

# How many hearts each of its needs has, when it's had all it wants.
MOST = 4
# How long after you take it on it hatches, and how long each need takes to lose a heart.
HATCH = timedelta(minutes=5)
HUNGRIER = timedelta(hours=6)
DULLER = timedelta(hours=4)
# The hearts of food a pull request that merges is, and a snack you give it.
MEAL, SNACK = 2, 1
# How many pull requests of yours have to have failing checks at once for it to be unwell.
# One or two is the way of things, and nothing to be ill over.
UNWELL_AT = 4
# What it's called until you call it something else, and the longest name it'll answer to.
NAME, LONGEST = "Pip", 12

# What it is, as it grows: how many meals it's had by the time it's each.
EGG, BABY, CHILD, GROWN = "egg", "baby", "child", "grown"
STAGES = ((BABY, 0), (CHILD, 3), (GROWN, 10))

# How it is just now, most pressing first. Eating and being fussed over last a moment.
EATING, LOVED, ASLEEP, HUNGRY, UNWELL, GLUM, EAGER, HAPPY = (
    "eating",
    "loved",
    "asleep",
    "hungry",
    "unwell",
    "glum",
    "eager",
    "happy",
)


@dataclass(frozen=True, slots=True)
class Pet:
    """Your pet, as of the last time anything happened to it."""

    name: str
    born: datetime  # when you took it on, as an egg
    food: int  # how many hearts of food it had when last fed
    fed: datetime
    fun: int  # how many hearts of fun it had when last played with
    played: datetime
    meals: int = 0  # how many of your pull requests it's eaten
    last_meal: str = ""  # the last of them, like `#7 on sam/busy`

    @property
    def hatches(self) -> datetime:
        return self.born + HATCH

    def hatched(self, now: datetime) -> bool:
        return now >= self.hatches

    def stage(self, now: datetime) -> str:
        if not self.hatched(now):
            return EGG
        return next(each for each, meals in reversed(STAGES) if self.meals >= meals)

    def to_grow(self) -> int | None:
        """How many more meals until it's the next thing it grows into. None once grown."""
        return next((meals - self.meals for _, meals in STAGES if meals > self.meals), None)

    def fullness(self, now: datetime) -> int:
        """How many hearts of food it has now."""
        return _left(self.food, self.fed, HUNGRIER, now)

    def happiness(self, now: datetime) -> int:
        """How many hearts of fun it has now."""
        return _left(self.fun, self.played, DULLER, now)

    def feed(self, now: datetime, hearts: int, meal: str = "") -> Pet:
        """It, after `hearts` of food. A `meal` is a pull request that merged, which it grows
        on. An egg eats nothing."""
        if not self.hatched(now):
            return self
        food = min(MOST, self.fullness(now) + hearts)
        if meal:
            return replace(self, food=food, fed=now, meals=self.meals + 1, last_meal=meal)
        return replace(self, food=food, fed=now)

    def cheer(self, now: datetime, hearts: int = 1) -> Pet:
        """It, after `hearts` of fun. An egg has none."""
        if not self.hatched(now):
            return self
        return replace(self, fun=min(MOST, self.happiness(now) + hearts), played=now)

    def renamed(self, name: str) -> Pet:
        return replace(self, name=clean_name(name) or self.name)

    def mood(
        self,
        now: datetime,
        *,
        awake: bool = True,
        failing: int = 0,
        eager: bool = False,
        treat: str = "",
    ) -> str:
        """How it is just now, for one that's hatched.

        It's `awake` while any environment of yours is running, unwell while as many as
        `UNWELL_AT` of the pull requests of yours that are `failing` checks, and `eager` while
        something wants a look. A `treat` is what it's in the middle of, eating or being
        fussed over, which comes first.
        """
        if treat in (EATING, LOVED):
            return treat
        if not awake:
            return ASLEEP
        if self.fullness(now) == 0:
            return HUNGRY
        if failing >= UNWELL_AT:
            return UNWELL
        if self.happiness(now) <= 1:
            return GLUM
        return EAGER if eager else HAPPY


def _left(had: int, since: datetime, every: timedelta, now: datetime) -> int:
    """What's left of `had` hearts, losing one `every` so long `since` then."""
    gone = max(now - since, timedelta(0)) // every
    return max(0, min(MOST, had) - gone)


def clean_name(name: str) -> str:
    """A name as a pet can go by it: on one line, with no space around it, and not too long."""
    return " ".join(name.split())[:LONGEST].strip()


def hatch(now: datetime, name: str = NAME) -> Pet:
    """A new pet, as an egg, which hatches wanting for nothing."""
    hatches = now + HATCH
    return Pet(clean_name(name) or NAME, now, MOST, hatches, MOST, hatches)


def to_json(pet: Pet) -> dict[str, Any]:
    return {
        "name": pet.name,
        "born": pet.born.isoformat(),
        "food": pet.food,
        "fed": pet.fed.isoformat(),
        "fun": pet.fun,
        "played": pet.played.isoformat(),
        "meals": pet.meals,
        "last_meal": pet.last_meal,
    }


def from_json(kept: dict[str, Any]) -> Pet | None:
    """The pet `kept` describes, or None if it doesn't describe one."""
    born, fed, played = (_when(kept.get(key)) for key in ("born", "fed", "played"))
    food, fun, meals = (_count(kept.get(key)) for key in ("food", "fun", "meals"))
    name, last = kept.get("name"), kept.get("last_meal")
    if born is None or fed is None or played is None or not isinstance(name, str):
        return None
    if food is None or fun is None or meals is None:
        return None
    return Pet(
        name=clean_name(name) or NAME,
        born=born,
        food=min(MOST, food),
        fed=fed,
        fun=min(MOST, fun),
        played=played,
        meals=meals,
        last_meal=last if isinstance(last, str) else "",
    )


def _count(said: Any) -> int | None:
    """A whole number, 0 or more, or None for anything else. True is a whole number to
    Python, and isn't one here."""
    return said if type(said) is int and said >= 0 else None


def _when(said: Any) -> datetime | None:
    if not isinstance(said, str):
        return None
    try:
        when = datetime.fromisoformat(said)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=UTC)
