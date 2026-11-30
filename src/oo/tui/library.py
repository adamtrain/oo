"""Your library: pick a prompt or a task, fill in its blanks, and send it somewhere."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from .. import render
from ..prompts import BLANK, PROMPTS_VAR, Prompt, Run
from . import footer

# Where something from the library can be sent: your clipboard, a new session in the Claude
# desktop app, Claude Code itself in the environment, or, for a task, agents run by oo.
COPY, DESKTOP, RUN, AGENTS = "copy", "desktop", "run", "agents"


@dataclass(frozen=True, slots=True)
class Chosen:
    """What you picked, with its blanks filled in, and where to send it."""

    run: Run
    where: str


def _tilde(path: Path) -> str:
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


def marked(body: str) -> Text:
    """A prompt's text with its blanks picked out."""
    text = Text(body)
    for match in BLANK.finditer(body):
        text.stylize(f"bold {render.ACCENT}", match.start(), match.end())
    return text


class LibraryScreen(ModalScreen[Chosen | None]):
    """The prompts and tasks in your folder, narrowed down as you type."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", "Close"),
        Binding("down", "move(1)", show=False),
        Binding("up", "move(-1)", show=False),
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
            if not self.found:
                yield Static(
                    "Nothing there yet. Put .md or .txt files in that folder, one prompt in each. "
                    "Write {{name}} wherever you'd fill something in each time, or "
                    "{{name=usual value}} to start it off.\n\n"
                    "A file with a '## agent: name' heading over each of several prompts is a "
                    "task: every agent gets a Claude Code session of its own, all at once. End "
                    "it with '## then' and what to make of their answers, to have one more "
                    "session do that.\n\n"
                    f"Set ${PROMPTS_VAR} to keep them somewhere else.",
                    id="empty",
                    markup=False,
                )
                return
            yield Input(placeholder="Type to narrow them down", id="filter", compact=True)
            with Horizontal(id="shelves"):
                yield OptionList(id="names")
                with VerticalScroll(id="preview"):
                    yield Static("", id="body")
            yield Static(Text(f"Kept in {_tilde(self.folder)}"), classes="note")
            yield Static(
                footer.line([("↑↓", "choose"), ("enter", "use it"), ("esc", "close")]),
                classes="keys",
            )

    def on_mount(self) -> None:
        if self.found:
            self._list("")

    def _list(self, typed: str) -> None:
        """Show the prompts that have every word of `typed` somewhere in them."""
        words = typed.lower().split()
        names = self.query_one("#names", OptionList)
        names.clear_options()
        for prompt in self.found:
            about = f"{prompt.name} {prompt.title} {prompt.description}".lower()
            if all(word in about for word in words):
                label = Text(prompt.title)
                if prompt.agents:
                    label.append(f"  {prompt.count} agents", style=render.ACCENT)
                if prompt.description:
                    label.append(f"  {prompt.description}", style=render.FAINT)
                names.add_option(Option(label, id=prompt.name))
        if names.option_count:
            names.highlighted = 0
        else:
            nothing = Text(f'Nothing in {_tilde(self.folder)} matches "{typed}".', render.FAINT)
            self.query_one("#body", Static).update(nothing)

    def _highlighted(self) -> Prompt | None:
        option = self.query_one("#names", OptionList).highlighted_option
        return next((p for p in self.found if option and p.name == option.id), None)

    @on(Input.Changed, "#filter")
    def _narrow(self, event: Input.Changed) -> None:
        self._list(event.value)

    @on(OptionList.OptionHighlighted)
    def _preview(self) -> None:
        if prompt := self._highlighted():
            self.query_one("#body", Static).update(marked(prompt.body))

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

    def action_cancel(self) -> None:
        self.dismiss(None)


class FillScreen(ModalScreen[Chosen | None]):
    """One prompt or task: its blanks to fill in, how it reads, and where to send it."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Back")]
    AUTO_FOCUS = ".blank"

    def __init__(self, prompt: Prompt, about: dict[str, str], where: str = ""):
        super().__init__()
        self.prompt = prompt
        self.about = about
        self.where = where

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            yield Label(self.prompt.title, classes="title", markup=False)
            for i, blank in enumerate(self.prompt.blanks):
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
            with Horizontal(classes="buttons"):
                if self.where and self.prompt.agents:
                    # A task can be run three ways. oo's own agents get a tab each, and oo
                    # gathers what they say. Or one session of Claude Code is asked to run
                    # them as its subagents: here, or in the Claude app.
                    yield Button(f"Run {self.prompt.count} agents", variant="primary", id=AGENTS)
                    yield Button("One Claude Code session", id=RUN)
                    yield Button("Type into Claude app", id=DESKTOP)
                elif self.where:
                    yield Button("Run in environment", variant="primary", id=RUN)
                    yield Button("Type into Claude app", id=DESKTOP)
                yield Button("Copy", id=COPY, variant="default" if self.where else "primary")
            if self.where:
                yield Static(Text(f"For {self.where}"), classes="note")
            yield Static(footer.line([("tab", "next field"), ("esc", "back")]), classes="keys")

    def on_mount(self) -> None:
        self._show()
        if not self.prompt.blanks:
            self.query(Button).first().focus()

    def filled(self) -> Run:
        blanks = self.prompt.blanks
        fields = self.query(".blank").results(Input)
        return self.prompt.run({b.name: f.value for b, f in zip(blanks, fields, strict=True)})

    @on(Input.Changed)
    def _show(self) -> None:
        self.query_one("#body", Static).update(Text(self.filled().text))

    @on(Input.Submitted)
    def _next(self) -> None:
        self.focus_next()

    @on(Button.Pressed)
    def _send(self, event: Button.Pressed) -> None:
        self.dismiss(Chosen(self.filled(), event.button.id or COPY))

    def action_cancel(self) -> None:
        self.dismiss(None)
