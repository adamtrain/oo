"""The keys, on a screen of their own: ? brings up the ones that work where you are."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import ClassVar

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from .. import render
from ..prompts import CHECKS, KEYS, THREADS, TICKET
from . import footer

# A heading, and under it each key with what it does.
Section = tuple[str, Sequence[tuple[str, str]]]

# What the cursor is on in the list, and what's in the tab that's showing in the details.
ENV, GROUP, NOTHING = "env", "group", "nothing"
OVERVIEW, SESSION, AGENT, PERMISSION, QUESTION, REPORT = (
    "overview",
    "session",
    "agent",
    "permission",
    "question",
    "report",
)

# The keys that are about no environment in particular, and work in its details as in the list.
ALWAYS = (
    ("b", "What oo has run in the background, and what came of it"),
    ("L", "What oo has done since it opened, and the messages agents were sent"),
    ("C", "Clear that log, and delete the messages under the list everywhere"),
    (",", "Settings"),
    ("S", "Shut down for the day: stop everything, until you start up again"),
    ("?", "These keys"),
    ("q", "Quit. Sessions carry on in their environments."),
)
AGENTS = (
    ("x", "Stop it, or close its tab when it's done"),
    ("u", "Copy its answer"),
)
# The keys in the overview that do nothing until something in your library is on them.
ON_KEYS = {
    THREADS: ("a", "Have Claude Code address the unresolved review threads"),
    CHECKS: ("f", "Have Claude Code fix the failed checks"),
    TICKET: ("v", "Have Claude Code check the work against the ticket its branch is named for"),
}


def overview(keys: Collection[str] = ()) -> tuple[Section, ...]:
    """The keys for an environment's overview. `keys` are the ones something is on."""
    return (
        (
            "The overview",
            (
                ("↑ ↓", "Move over its pull request's unresolved review threads"),
                ("Enter", "Expand the thread the cursor is on, or collapse it"),
                *(ON_KEYS[key] for key in KEYS if key in keys),
                ("i", "Ignore a review thread until more is said in it"),
                ("r", "Check the changes again, and rewrite the summary"),
                ("u", "Copy the summary"),
            ),
        ),
    )


# What's in each kind of tab, and the keys for it.
TABS: dict[str, tuple[Section, ...]] = {
    OVERVIEW: overview(),
    SESSION: (
        (
            "This session",
            (
                ("Enter", "Go into it. Every key is then Claude Code's."),
                ("ctrl+\\", "Come back out of it, to oo's keys"),
                ("x", "End it"),
                ("u", "Copy the last link on its screen"),
            ),
        ),
    ),
    AGENT: (("This agent", (("Enter", "Answer what it has put to you"), *AGENTS)),),
    PERMISSION: (
        (
            "The tool it's asking to use",
            (("y", "Allow it"), ("a", "Allow it and the like from now on"), ("n", "Deny it")),
        ),
        ("This agent", AGENTS),
    ),
    QUESTION: (
        (
            "What it's asking you",
            (("↑ ↓", "Move over the answers"), ("Enter", "Choose one"), ("Esc", "Leave it")),
        ),
    ),
    REPORT: (("This report", (("u", "Copy it"), ("x", "Close it"))),),
}


def environment(stopped: bool) -> tuple[tuple[str, str], ...]:
    """What the keys do to an environment: the one under the cursor, or the one in the details."""
    return (
        ("o", "Open it somewhere. Again for a new Claude Code session here."),
        ("l", "Your library: send it a prompt or a swarm, or write them"),
        ("s", "Start it" if stopped else "Stop it"),
        ("d", "Delete it"),
        ("g", "Its pull request or stack on GitHub: auto-merge, update branches, open"),
        ("G", "Put it in a group of yours"),
    )


def fleet(on: str, stopped: bool = False, pet: bool = False) -> tuple[Section, ...]:
    """The keys that work in the list, with the cursor `on` an environment, a group or nothing.

    p is only there while you keep a `pet`.
    """
    under: tuple[Section, ...] = ()
    new = "Create an environment"
    library = ("l", "Your library: write prompts and swarms, or copy one")
    if on == ENV:
        its = (("Enter", "Open its details"), *environment(stopped))
        under, library = (("The environment under the cursor", its),), None
    elif on == GROUP:
        its = (("G", "Rename it"), ("d", "Delete it. Its environments stay."))
        under, new = (("The group under the cursor", its),), f"{new}, with this group chosen"
    rest = (
        ("↑ ↓", "Move"),
        ("n", new),
        library,
        ("r", "Ask Ona and GitHub again now"),
        ("m", "Write a message to your agents. Tab picks who it's to."),
        ("M", "Hide the messages agents send each other, or show them"),
        ("y", "Show only the messages to or from you, or everyone's again"),
        ("w", "Show agents' long messages to each other summed up, or as written"),
        ("h", "Hide the merged pull requests in stacks, or show them"),
        ("p", "Your pet: feed it, play with it, or give it a name") if pet else None,
        *ALWAYS,
    )
    return (*under, ("The list", tuple(key for key in rest if key)))


def details(tab: str, stopped: bool = False, keys: Collection[str] = ()) -> tuple[Section, ...]:
    """The keys that work in an environment's details, with a `tab` of some kind showing.

    `keys` are the ones in its overview that something in your library is on.
    """
    around = (
        ("[ ]", "Previous and next tab. So are Shift+Tab and Tab."),
        ("Esc", "Back to the list"),
    )
    if tab == QUESTION:
        around = around[:1]  # Esc is the question's own there
    return (
        *(overview(keys) if tab == OVERVIEW else TABS[tab]),
        ("Tabs", around),
        ("This environment", environment(stopped)),
        ("Everything else", ALWAYS),
    )


class HelpScreen(ModalScreen[None]):
    """The keys that work where you are, and what each does. Any key puts it away."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,question_mark,q", "close")]

    def __init__(self, sections: Sequence[Section]):
        super().__init__()
        self.sections = sections

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="box help", can_focus=False):
            yield Label("Keys", classes="title")
            for heading, keys in self.sections:
                yield Static(Text(heading, style=f"bold {render.ACCENT}"), classes="section")
                lines = [Text.assemble((f"{key:<8}", "bold"), what) for key, what in keys]
                yield Static(Text("\n").join(lines))
            yield Static(footer.line([("any key", "close")]), classes="keys")

    def on_key(self, event: events.Key) -> None:
        event.stop()  # or the key would go on to do what it does on the screen underneath
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
