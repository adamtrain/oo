"""Your library: pick a prompt or a swarm, fill in its blanks, and send it somewhere.

It's also where they're written: a new one, a change to one, a copy of one, or one deleted.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

from rich.cells import cell_len
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .. import prompts, render
from ..prompts import (
    BACKGROUND,
    BLANK,
    COPY,
    DESKTOP,
    EFFORT,
    EFFORTS,
    MODEL,
    MODELS,
    RUN,
    Draft,
    Prompt,
    Run,
    Unusable,
)
from . import footer
from .modals import ConfirmScreen
from .writing import PromptScreen, SwarmScreen, described, tilde

__all__ = [
    "BACKGROUND",
    "COPY",
    "DESKTOP",
    "RUN",
    "Chosen",
    "FillScreen",
    "LibraryScreen",
    "PickScreen",
]


@dataclass(frozen=True, slots=True)
class Chosen:
    """What you picked, with its blanks filled in, and where to send it."""

    run: Run
    where: str


def marked(body: str) -> Text:
    """A prompt's text with its blanks picked out."""
    text = Text(body)
    for match in BLANK.finditer(body):
        text.stylize(f"bold {render.ACCENT}", match.start(), match.end())
    return text


def entry(prompt: Prompt) -> Text:
    """A prompt or swarm on a line of a list: its title, how many agents, and what it's about."""
    label = Text(prompt.title, no_wrap=True, overflow="ellipsis")
    if prompt.agents:
        label.append(f"  {prompt.count} agents", style=render.ACCENT)
    if prompt.description:
        label.append(f"  {prompt.description}", style=render.FAINT)
    return label


class PickScreen(ModalScreen[Prompt | None]):
    """Which of several prompts and swarms to use, when more than one would do."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,q", "cancel", show=False)]

    def __init__(self, heading: str, found: list[Prompt]):
        super().__init__()
        self.heading = heading
        self.found = found

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(self.heading, classes="title", markup=False)
            yield OptionList(*(Option(entry(prompt)) for prompt in self.found), id="picks")
            yield Static(footer.line([("enter", "use it"), ("esc", "cancel")]), classes="keys")

    def on_mount(self) -> None:
        self.query_one(OptionList).highlighted = 0

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.found[event.option_index])

    def action_cancel(self) -> None:
        self.dismiss(None)


class LibraryScreen(ModalScreen[Chosen | None]):
    """Your prompts and your swarms, each in a list of their own, narrowed down as you type.

    Typing is for narrowing them down, so what's done to them is on keys with ctrl held.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Close"),
        Binding("down", "move(1)", show=False),
        Binding("up", "move(-1)", show=False),
        Binding("ctrl+n", "new", show=False, priority=True),
        Binding("ctrl+g", "new(True)", show=False, priority=True),
        Binding("ctrl+e", "edit", show=False, priority=True),
        Binding("ctrl+y", "copy", show=False, priority=True),
        Binding("ctrl+d", "delete", show=False, priority=True),
    ]
    AUTO_FOCUS = "#filter"

    def __init__(self, found: list[Prompt], folder: Path, about: dict[str, str], where: str = ""):
        """`about` fills in blanks by name, and `where` names the environment it's all for."""
        super().__init__()
        self.found = found
        self.folder = folder
        self.about = about
        self.where = where

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            target = f" · for {self.where}" if self.where else ""
            yield Label(f"Library{target}", classes="title", markup=False)
            with Vertical(id="none"):
                yield Static("Your library is empty", classes="headline")
                yield Static(
                    "A prompt is something to ask Claude, with blanks to fill in each time "
                    "you use it. A swarm is several agents on one job at once, each with "
                    "its own part of it.",
                    markup=False,
                )
                with Horizontal(classes="buttons"):
                    yield Button("New prompt", variant="primary", id="new-prompt")
                    yield Button("New swarm", id="new-swarm")
                    yield Button("Add a few to start from", id="starters")
            yield Input(placeholder="Type to narrow them down", id="filter", compact=True)
            with Horizontal(id="shelves"):
                yield OptionList(id="names")
                with VerticalScroll(id="preview"):
                    yield Static("", id="facts")
                    yield Static("", id="body")
            yield Static(Text(f"Kept in {tilde(self.folder)}"), classes="note")
            yield Static("", classes="keys")

    def on_mount(self) -> None:
        self._shelve()

    def on_resize(self) -> None:
        self._keys()

    def _shelve(self, at: str = "", row: int = 0) -> None:
        """Show what's in the library now.

        The cursor goes to the one called `at`, shown whatever has been typed, or else to
        the one nearest `row`.
        """
        self.query_one("#none").display = not self.found
        typed = self.query_one("#filter", Input)
        typed.display = self.query_one("#shelves").display = bool(self.found)
        if at not in [prompt.name for prompt in self._matching(typed.value)]:
            # Whatever was typed would hide it, or there's nothing left to narrow down.
            with typed.prevent(Input.Changed):
                typed.value = "" if at or not self.found else typed.value
        self._list(typed.value, at, row)
        (typed if self.found else self.query_one("#new-prompt")).focus()

    def _matching(self, typed: str) -> list[Prompt]:
        """The prompts and swarms that have every word of `typed` somewhere in them."""
        words = typed.lower().split()
        return [
            prompt
            for prompt in self.found
            if all(
                word in f"{prompt.name} {prompt.title} {prompt.description}".lower()
                for word in words
            )
        ]

    def _list(self, typed: str, at: str = "", row: int = 0) -> None:
        """List what matches what's `typed`: prompts, then swarms, each under its heading.

        The cursor goes to the one called `at`, or else to the one nearest `row`.
        """
        names = self.query_one("#names", OptionList)
        names.clear_options()
        matching = self._matching(typed)
        swarms = [prompt for prompt in matching if prompt.agents]
        for heading, group in (
            ("Prompts", [p for p in matching if not p.agents]),
            ("Swarms", swarms),
        ):
            if not group:
                continue
            names.add_option(Option(Text(heading, style=f"bold {render.ACCENT}"), disabled=True))
            for prompt in group:
                label = Text("  ", no_wrap=True, overflow="ellipsis").append_text(entry(prompt))
                names.add_option(Option(label, id=prompt.name))
        if matching:
            # The headings can't be chosen, so the cursor goes to the nearest thing that can.
            listed = [names.get_option_at_index(i).id for i in range(names.option_count)]
            real = [i for i, name in enumerate(listed) if name is not None]
            names.highlighted = (
                listed.index(at) if at in listed else min(real, key=lambda i: abs(i - row))
            )
        else:
            nothing = Text(f'Nothing in {tilde(self.folder)} matches "{typed}".', render.FAINT)
            self.query_one("#facts", Static).update("")
            self.query_one("#body", Static).update(nothing)
        self._keys()

    def _keys(self) -> None:
        """Name the keys that do something now: one line for what's under the cursor, if
        anything is, and one for the library."""
        width = min(self.size.width * 95 // 100, 110) - 6
        its = [("enter", "use it"), ("ctrl+e", "change it"), ("ctrl+y", "copy it")]
        its += [("ctrl+d", "delete it")]
        always = [("ctrl+n", "new prompt"), ("ctrl+g", "new swarm"), ("esc", "close")]
        lines = [footer.line(its, width)] if self._highlighted() else []
        self.query_one(".keys", Static).update(
            Text("\n").join([*lines, footer.line(always, width)])
        )

    def _highlighted(self) -> Prompt | None:
        if not self.found:
            return None
        option = self.query_one("#names", OptionList).highlighted_option
        return next((p for p in self.found if option and p.name == option.id), None)

    @on(Input.Changed, "#filter")
    def _narrow(self, event: Input.Changed) -> None:
        self._list(event.value)

    @on(OptionList.OptionHighlighted)
    def _preview(self) -> None:
        if prompt := self._highlighted():
            facts = Text(f"{prompt.path.relative_to(self.folder)}\n", style=render.FAINT)
            self.query_one("#facts", Static).update(facts.append_text(described(prompt)))
            self.query_one("#body", Static).update(marked(prompt.body))
        self._keys()

    def action_move(self, by: int) -> None:
        if self.found:
            names = self.query_one("#names", OptionList)
            names.action_cursor_down() if by > 0 else names.action_cursor_up()

    @on(Input.Submitted, "#filter")
    @on(OptionList.OptionSelected)
    def _use(self) -> None:
        if prompt := self._highlighted():
            self.app.push_screen(FillScreen(prompt, self.about, self.where), self._filled)

    def _filled(self, chosen: Chosen | None) -> None:
        if chosen:
            self.dismiss(chosen)

    # Writing them.

    def _write(self, draft: Draft, swarm: bool, was: Path | None = None, heading: str = "") -> None:
        screen = (SwarmScreen if swarm else PromptScreen)(self.folder, draft, was, heading)
        self.app.push_screen(screen, self._written)

    def _written(self, saved: Prompt | None) -> None:
        if saved:
            self.found = prompts.library(self.folder)
            self._shelve(saved.name)

    @on(Button.Pressed, "#new-prompt")
    def _new_prompt(self) -> None:
        self.action_new()

    @on(Button.Pressed, "#new-swarm")
    def _new_swarm(self) -> None:
        self.action_new(True)

    def action_new(self, swarm: bool = False) -> None:
        self._write(Draft(), swarm)

    @on(Button.Pressed, "#starters")
    def _starters(self) -> None:
        """Put a few in the library to start from, leaving alone any that are there."""
        for draft in prompts.starters():
            with contextlib.suppress(Unusable):
                prompts.save(draft, self.folder)
        self.found = prompts.library(self.folder)
        self._shelve()

    def action_edit(self) -> None:
        if prompt := self._highlighted():
            heading = f"Changing {prompt.title}"
            self._write(Draft.of(prompt), bool(prompt.agents), prompt.path, heading)
        else:
            self.app.bell()

    def action_copy(self) -> None:
        """Start a new one from the one under the cursor, under a name that's free."""
        if prompt := self._highlighted():
            draft = Draft.of(prompt)
            name = prompts.spare(draft.name, {each.name for each in self.found})
            heading = f"A copy of {prompt.title}"
            self._write(replace(draft, name=name), bool(prompt.agents), heading=heading)
        else:
            self.app.bell()

    def action_delete(self) -> None:
        prompt = self._highlighted()
        if prompt is None:
            self.app.bell()
            return
        row = self.query_one("#names", OptionList).highlighted or 0

        def answered(yes: bool | None) -> None:
            if not yes:
                return
            try:
                prompts.remove(prompt, self.folder)
            except Unusable as e:
                self.app.notify(str(e), severity="error", markup=False)
                return
            self.found = prompts.library(self.folder)
            self._shelve(row=row)

        self.app.push_screen(
            ConfirmScreen(
                f"Delete {prompt.title} from your library?",
                f"Its file, {prompt.path.relative_to(self.folder)}, goes for good.",
                yes="Delete",
            ),
            answered,
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class FillScreen(ModalScreen[Chosen | None]):
    """One prompt or swarm: its blanks to fill in, how it reads, and where to send it.

    Where it's usually sent comes first, and the model that usually runs it and the effort
    it usually puts in are there to change for this once. A blank for a pull request's
    threads or its checks has no field: it's many lines, which oo fills in or nobody does.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Back")]
    AUTO_FOCUS = ".blank"
    # The room between a field's name and the field: the padding after a name, in the CSS.
    GAP = 2

    def __init__(self, prompt: Prompt, about: dict[str, str], where: str = ""):
        super().__init__()
        self.prompt = prompt
        self.about = about
        self.where = where
        # The blanks that are yours to fill in, and the ones that are only ever oo's to.
        blanks = prompt.blanks
        self.given = [b for b in blanks if b.name in prompts.KEYS and not b.default]
        self.blanks = [b for b in blanks if b not in self.given]

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            yield Label(self.prompt.title, classes="title", markup=False)
            for i, blank in enumerate(self.blanks):
                with Horizontal(classes="row"):
                    yield Label(blank.name, classes="name", markup=False)
                    yield Input(
                        value=blank.default or self.about.get(blank.name, ""),
                        id=f"blank-{i}",
                        classes="blank",
                        compact=True,
                    )
            with VerticalScroll(id="preview"):
                yield Static("", id="body")
            if empty := self._empty():
                yield Static(Text(empty), classes="note", id="empty")
            if self.where:
                with Vertical(id="given"):
                    with Horizontal(classes="row"):
                        yield Label("Model", classes="name")
                        yield Select[str](
                            [(model.title(), model) for model in MODELS],
                            value=self.prompt.model or MODEL,
                            allow_blank=False,
                            id="model",
                            compact=True,
                        )
                    with Horizontal(classes="row"):
                        yield Label("Effort", classes="name")
                        yield Select[str](
                            [(prompts.effort(level).capitalize(), level) for level in EFFORTS],
                            value=self.prompt.effort or EFFORT,
                            allow_blank=False,
                            id="effort",
                            compact=True,
                        )
                    if self.prompt.args:
                        # Only something that has more arguments for Claude Code shows them.
                        with Horizontal(classes="row"):
                            yield Label("Arguments", classes="name")
                            yield Input(value=self.prompt.args, id="args", compact=True)
                    if kept := self._kept():
                        yield Static(Text(kept), classes="note", id="kept")
            yield Static("", id="problem")
            with Horizontal(classes="buttons"):
                usual = self.prompt.goes(bool(self.where))
                # Where it's usually sent is first, so that's where the cursor starts.
                for where, label in sorted(self._offered(), key=lambda offer: offer[0] != usual):
                    kind = "primary" if where == usual else "default"
                    yield Button(label, variant=kind, id=where)
            if self.where:
                yield Static(Text(f"For {self.where}"), classes="note")
            yield Static(footer.line([("tab", "next field"), ("esc", "back")]), classes="keys")

    def _kept(self) -> str:
        """Which of a swarm's agents run on a model or at an effort of their own, in words.

        They keep it whatever model and effort are chosen here.
        """
        swarms = self.prompt.model or MODEL, self.prompt.effort or EFFORT
        own = [(agent.name, agent.unlike(*swarms).own) for agent in self.prompt.agents]
        said = ", ".join(f"{name} runs {its}" for name, its in own if its)
        return f"Whatever these say, {said}." if said else ""

    def _empty(self) -> str:
        """Which of the blanks that are oo's to fill in it has nothing for here, in words."""
        nothing = {
            prompts.THREADS: "unresolved review threads",
            prompts.CHECKS: "failed checks",
            prompts.TICKET: "ticket its branch is named for",
        }
        return " ".join(
            f"{{{{{blank.name}}}}} is left empty: oo knows of no {nothing[blank.name]} here."
            for blank in self.given
            if not self.about.get(blank.name)
        )

    def _offered(self) -> list[tuple[str, str]]:
        """Where it can be sent, and what the button for each says."""
        if not self.where:
            return [(COPY, "Copy")]
        # oo can run it in the background, and keep what comes of it. Or it can go to a
        # session of Claude Code, here or in the Claude app: a swarm as instructions to
        # run its agents as subagents.
        count = self.prompt.count
        return [
            (
                BACKGROUND,
                f"Run {count} agents in background" if self.prompt.agents else "Run in background",
            ),
            (RUN, "One Claude Code session" if self.prompt.agents else "Claude Code session"),
            (DESKTOP, "Type into Claude app"),
            (COPY, "Copy"),
        ]

    def on_mount(self) -> None:
        self._names()
        self._show()
        if not self.blanks:
            self.query(Button).first().focus()

    def on_resize(self) -> None:
        self._names()

    def _names(self) -> None:
        """Give the fields' names one column, wide enough for the longest of them.

        A blank's name is whatever the prompt calls it, so it can be any length. Only one
        that would take over half the box is left to wrap.
        """
        names = list(self.query(".row .name").results(Label))
        inside = min(self.app.size.width * 95 // 100, 110) - 6
        longest = max(cell_len(str(name.render())) for name in names) if names else 0
        for name in names:
            name.styles.width = max(min(longest + self.GAP, inside // 2), 10)

    def filled(
        self, args: str | None = None, model: str | None = None, effort: str | None = None
    ) -> Run:
        """It with its blanks filled in, for `model` to run at that much `effort` with
        `args`, or with its own."""
        fields = self.query(".blank").results(Input)
        values = {b.name: f.value for b, f in zip(self.blanks, fields, strict=True)}
        values |= {blank.name: self.about.get(blank.name, "") for blank in self.given}
        return self.prompt.run(values, args, model, effort)

    @on(Input.Changed)
    def _show(self) -> None:
        self.query_one("#body", Static).update(Text(self.filled("").text))
        self.query_one("#problem", Static).update("")

    @on(Input.Submitted)
    def _next(self) -> None:
        self.focus_next()

    @on(Button.Pressed)
    def _send(self, event: Button.Pressed) -> None:
        given = next((field.value for field in self.query("#args").results(Input)), None)
        model = next((str(select.value) for select in self.query("#model").results(Select)), None)
        level = next((str(select.value) for select in self.query("#effort").results(Select)), None)
        try:
            run = self.filled(given, model, level)
        except Unusable as e:
            self.query_one("#problem", Static).update(str(e))
            return
        self.dismiss(Chosen(run, event.button.id or COPY))

    def action_cancel(self) -> None:
        self.dismiss(None)
