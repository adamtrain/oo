"""The keys, on a screen of their own: ? brings it up wherever oo's keys work."""

from __future__ import annotations

from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from .. import render
from . import footer

# What the list's keys do to the environment the cursor is on. The same keys do the same
# things in an environment's details, to that environment.
ENVIRONMENT = (
    ("t", "SSH into it, in a terminal over what you're looking at"),
    ("l", "Your library: send it a prompt or a swarm, or write them"),
    ("c", "Open it in the Claude desktop app"),
    ("o", "Open it in your editor"),
    ("p", "Open its pull request in your browser"),
    ("m", "Update its pull request's branch, once checks have failed"),
    ("M", "Leave it out when oo updates branches itself, or put it back"),
    ("s", "Stop it if it's running, or start it if it's stopped"),
    ("d", "Delete it, once you've said yes"),
    ("g", "Put it in a group of yours"),
    ("j", "Open the ticket its branch is named for"),
)
# The library's own keys. Typing narrows it down, so they're on keys with ctrl held.
LIBRARY = (
    ("Enter", "Use the one under the cursor"),
    ("ctrl+n", "Write a new prompt"),
    ("ctrl+g", "Put together a new swarm of agents"),
    ("ctrl+e", "Change the one under the cursor"),
    ("ctrl+y", "Start a new one from a copy of it"),
    ("ctrl+d", "Delete it, once you've said yes"),
)
ALWAYS = (
    (",", "Settings"),
    ("?", "These keys"),
    ("q", "Quit. Sessions carry on in their environments."),
)
SECTIONS = {
    "list": (
        ("The list", (("Enter", "Open the environment's details"), ("↑ ↓", "Move"))),
        ("The environment under the cursor", ENVIRONMENT),
        (
            "A group's heading",
            (
                ("g", "Rename the group"),
                ("d", "Delete it. Its environments stay."),
                ("n", "Create an environment, with this group chosen in the form"),
            ),
        ),
        ("In your library", LIBRARY),
        (
            "Everything else",
            (
                ("n", "Create an environment"),
                ("b", "What oo has run in the background, and what came of it"),
                ("r", "Ask Ona and GitHub again now"),
                ("L", "Everything oo has done since it opened"),
                *ALWAYS,
            ),
        ),
    ),
    "details": (
        (
            "Tabs",
            (
                ("[ ]", "Previous and next tab"),
                ("n", "New Claude Code session"),
                ("Enter", "Go into the tab. In a session, every key is then Claude Code's."),
                ("ctrl+\\", "Come back out of a session, to oo's keys"),
                ("x", "End the session or agent in the tab, once you've said yes"),
                ("u", "Copy the tab's summary, last link, answer or report"),
                ("r", "Check the changes again, and rewrite the summary"),
                ("Esc", "Back to the list"),
            ),
        ),
        ("This environment", ENVIRONMENT),
        (
            "Its pull request's unresolved review threads, in the first tab",
            (
                ("↑ ↓", "Move over them"),
                ("Enter", "Expand the one the cursor is on to all that was said, or collapse it"),
                ("a", "Have Claude Code address the unresolved review threads"),
                ("f", "Have Claude Code fix the failed checks"),
                ("i", "Ignore a review thread until more is said in it"),
            ),
        ),
        (
            "When an agent asks to use a tool",
            (("y", "Allow it"), ("a", "Allow it and the like from now on"), ("n", "Deny it")),
        ),
        ("In your library", LIBRARY),
        ("Everything else", ALWAYS),
    ),
}


class HelpScreen(ModalScreen[None]):
    """Every key that works where you are, and what it does. Any key puts it away."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape,question_mark,q", "close")]

    def __init__(self, where: str):
        super().__init__()
        self.where = where

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="box help", can_focus=False):
            yield Label("Keys", classes="title")
            for heading, keys in SECTIONS[self.where]:
                yield Static(Text(heading, style=f"bold {render.ACCENT}"), classes="section")
                lines = [Text.assemble((f"{key:<8}", "bold"), what) for key, what in keys]
                yield Static(Text("\n").join(lines))
            yield Static(footer.line([("any key", "close")]), classes="keys")

    def on_key(self) -> None:
        self.dismiss(None)

    def action_close(self) -> None:
        self.dismiss(None)
