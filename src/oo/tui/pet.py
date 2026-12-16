"""Your pet, in a box in the lower right corner of the list, and on a screen of its own where
you look after it. What it is and how it gets on is `oo.pet`'s."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from .. import render
from ..pet import (
    ASLEEP,
    BABY,
    CHILD,
    DULLER,
    EAGER,
    EATING,
    EGG,
    GLUM,
    GROWN,
    HAPPY,
    HUNGRIER,
    HUNGRY,
    LONGEST,
    LOVED,
    MOST,
    SNACK,
    UNWELL,
    Pet,
    clean_name,
)

if TYPE_CHECKING:
    from .app import FleetScreen

# What it looks like at each stage, a frame at a time, with {} where its face goes. Every
# frame is as wide as the widest, so what's beside it stays put.
WIDTH = 9
BODIES: dict[str, tuple[tuple[str, str, str], ...]] = {
    EGG: (("   __", "  /  \\", "  \\__/"), ("  __", " /  \\", " \\__/")),
    BABY: (("   ___", "  ({})", "  (___)"),),
    CHILD: (("  .---.", "  |{}|", "  /   \\"),),
    GROWN: ((" /\\_/\\", "( {} )", ' (")(")'),),
}
# Its face, a frame at a time, as it is just now. A happy one blinks now and then.
FACES: dict[str, tuple[str, ...]] = {
    HAPPY: ("^_^", "^_^", "^_^", "-_-"),
    EAGER: ("o_o", "o_O"),
    GLUM: ("._.",),
    UNWELL: ("x_x", "x.x"),
    HUNGRY: ("T_T", "T.T"),
    ASLEEP: ("-.-",),
    EATING: ("^o^", "^-^"),
    LOVED: ("^w^",),
}
# What goes up by its head, a frame at a time.
ABOVE: dict[str, tuple[str, ...]] = {
    EAGER: ("!",),
    UNWELL: ("~", " ~"),
    HUNGRY: ("?",),
    ASLEEP: ("z", "zZ"),
    EATING: ("nom", "nom nom"),
    LOVED: ("♥", " ♥"),
}
# The moods that want something done about them, which say so in amber.
WORRYING = (HUNGRY, UNWELL, GLUM)
# What it is at each stage, as a sentence goes on: Pip is a baby.
BEING = {BABY: "a baby", CHILD: "a child", GROWN: "grown up"}
# What each stage it grows into is called, as news: Pip has hatched.
NEWS = {BABY: "has hatched", CHILD: "has grown into a child", GROWN: "is all grown up"}
# Seconds each frame shows for.
FRAME = 1.0
# How wide and tall its box is, frame and all: five lines, with a border round them.
WIDE, TALL = 24, 7


def hearts(have: int, full: str, empty: str, look: str) -> Text:
    return Text.assemble((full * have, look), (empty * (MOST - have), render.FAINT))


def hours(every: timedelta) -> str:
    """`every` in whole hours, like `6 hours`."""
    n = int(every.total_seconds() // 3600)
    return f"{n} hour{'' if n == 1 else 's'}"


def until(then: datetime, now: datetime) -> str:
    """How long till `then`, in whole minutes, like `4m`. Under a minute is `1m`."""
    seconds = max(0.0, (then - now).total_seconds())
    return f"{max(1, -(-int(seconds) // 60))}m"


def drawn(pet: Pet, mood: str, now: datetime, frame: int, needs: bool = True) -> Text:
    """It as it is, with what it `needs` under it, for its box in the corner of the list."""
    stage = pet.stage(now)
    bodies = BODIES[stage]
    body = bodies[frame % len(bodies)]
    egg = stage == EGG
    face = "" if egg else FACES[mood][frame % len(FACES[mood])]
    above = () if egg else ABOVE.get(mood, ())
    beside = [
        Text(above[frame % len(above)] if above else "", style=f"bold {render.ACCENT}"),
        Text(
            EGG if egg else mood,
            style=render.AMBER if mood in WORRYING and not egg else render.FAINT,
        ),
        Text(""),
    ]
    lines = [
        Text.assemble(line.format(face).ljust(WIDTH), " ", said)
        for line, said in zip(body, beside, strict=True)
    ]
    if not needs:
        return Text("\n").join(lines)
    if egg:
        lines.append(Text(f"hatches in {until(pet.hatches, now)}", style=render.FAINT))
        return Text("\n").join(lines)
    lines.append(Text.assemble(("food ", render.FAINT), food(pet, now)))
    lines.append(Text.assemble(("fun  ", render.FAINT), fun(pet, now)))
    return Text("\n").join(lines)


def food(pet: Pet, now: datetime) -> Text:
    return hearts(pet.fullness(now), "●", "○", render.AMBER)


def fun(pet: Pet, now: datetime) -> Text:
    return hearts(pet.happiness(now), "♥", "♡", render.ERROR)


class PetBox(Static):
    """Your pet, over the lower right corner of the list. Where that is is the list's to say."""

    DEFAULT_CSS = f"""
    PetBox {{
        position: absolute; layer: pet; width: {WIDE}; height: {TALL}; padding: 0 1;
        border: round $panel; background: $surface; border-title-color: $text-muted;
    }}
    """

    def show(self, pet: Pet, mood: str, now: datetime, frame: int) -> None:
        self.border_title = pet.name
        self.update(drawn(pet, mood, now, frame))


class PetScreen(ModalScreen[None]):
    """Your pet, close up: how it's getting on, and what you can do for it."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "done", "Done")]
    DEFAULT_CSS = """
    PetScreen .box.pet { width: 76; }
    PetScreen #pet-top { height: auto; }
    PetScreen #pet-look { width: 20; height: auto; }
    PetScreen #pet-about { width: 1fr; height: auto; }
    PetScreen .row { margin-top: 1; margin-bottom: 0; }
    PetScreen #pet-name { background: $panel; padding: 0 1; }
    """

    def __init__(self, fleet: FleetScreen):
        super().__init__()
        self.fleet = fleet

    def compose(self) -> ComposeResult:
        pet = self.fleet.pet
        with Vertical(classes="box pet"):
            yield Label("Your pet", classes="title")
            with Horizontal(id="pet-top"):
                yield Static("", id="pet-look")
                yield Static("", id="pet-about")
            with Horizontal(classes="row"):
                yield Label("Name", classes="name")
                yield Input(
                    pet.name if pet else "",
                    placeholder="What it answers to",
                    max_length=LONGEST,
                    id="pet-name",
                    compact=True,
                )
            with Horizontal(classes="buttons"):
                yield Button("Give it a snack", id="snack")
                yield Button("Play with it", id="play")
                yield Button("Done", variant="primary", id="done")

    def on_mount(self) -> None:
        self.show()
        self.set_interval(FRAME, self.show)

    def show(self) -> None:
        """Draw it as it is now. Once it's gone, as it is when you stop keeping one, so is this."""
        pet = self.fleet.pet
        if pet is None:
            if self.is_current:
                self.dismiss(None)
            return
        now = datetime.now(UTC)
        self.query_one("#pet-look", Static).update(
            drawn(pet, self.fleet.pet_mood(now), now, self.fleet.pet_frame(), needs=False)
        )
        self.query_one("#pet-about", Static).update(about(pet, now))
        egg = not pet.hatched(now)
        self.query_one("#snack", Button).disabled = egg or pet.fullness(now) == MOST
        self.query_one("#play", Button).disabled = egg or pet.happiness(now) == MOST

    @on(Button.Pressed, "#snack")
    def _snack(self) -> None:
        if pet := self.fleet.pet:
            self.fleet.tend(pet.feed(datetime.now(UTC), SNACK), EATING)
            self.show()

    @on(Button.Pressed, "#play")
    def _play(self) -> None:
        if pet := self.fleet.pet:
            self.fleet.tend(pet.cheer(datetime.now(UTC)), LOVED)
            self.show()

    @on(Input.Submitted, "#pet-name")
    @on(Button.Pressed, "#done")
    def action_done(self) -> None:
        """Put it away, calling it what you've typed. Nothing at all leaves its name be."""
        pet = self.fleet.pet
        name = clean_name(self.query_one("#pet-name", Input).value)
        if pet is not None and name and name != pet.name:
            self.fleet.tend(pet.renamed(name))
        self.dismiss(None)


def about(pet: Pet, now: datetime) -> Text:
    """How it's getting on, in a few lines."""
    name = pet.name
    if not pet.hatched(now):
        return Text(
            f"{name} is still an egg. It hatches in {until(pet.hatches, now)}, and then "
            "every pull request of yours that merges is a meal for it."
        )
    stage = pet.stage(now)
    grow = pet.to_grow()
    meals = (
        f"It's eaten {pet.meals} pull request{'' if pet.meals == 1 else 's'}, the last "
        f"{pet.last_meal}."
        if pet.meals and pet.last_meal
        else f"It's eaten {pet.meals} pull request{'' if pet.meals == 1 else 's'}."
        if pet.meals
        else "It hasn't eaten a pull request yet."
    )
    if grow is not None:
        after = {BABY: CHILD, CHILD: GROWN}[stage]
        meals += f" {grow} more and it's {BEING[after]}."
    return Text("\n").join(
        [
            Text(f"{name} is {BEING[stage]}, hatched {render.ago(pet.hatches, now)}."),
            Text(""),
            Text.assemble(("Food ", "bold"), food(pet, now)),
            Text(
                "Every pull request of yours that merges is a meal, and snacks fill it up "
                f"too. It loses a heart every {hours(HUNGRIER)}.",
                style=render.FAINT,
            ),
            Text(""),
            Text.assemble(("Fun  ", "bold"), fun(pet, now)),
            Text(
                "Playing with it cheers it up, and so does a pull request of yours being "
                f"approved. It loses a heart every {hours(DULLER)}.",
                style=render.FAINT,
            ),
            Text(""),
            Text(meals),
        ]
    )
