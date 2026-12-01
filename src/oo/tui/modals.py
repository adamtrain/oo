"""The small boxes that come up over the list: a question, your settings, a group, a name."""

from __future__ import annotations

import shutil
from typing import ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .. import attention, prompts, render
from ..github import MERGE, REBASE, Remark
from ..store import Settings
from . import footer


class ConfirmScreen(ModalScreen[bool]):
    """A yes-or-no question, answered with a key.

    Where saying yes loses something, which `caution` spells out, it takes a capital Y: a
    key you have to mean, so that a y typed out of habit does nothing. A `note` is something
    worth knowing that isn't a loss.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "answer(False)", "Yes"),
        Binding("Y", "answer(True)", "Yes"),
        Binding("n,escape", "cancel", "No"),
    ]

    def __init__(self, question: str, caution: str = "", yes: str = "Yes", note: str = ""):
        super().__init__()
        self.question = question
        self.caution = caution
        self.yes = yes
        self.note = note

    @property
    def key(self) -> str:
        """The key that says yes."""
        return "Y" if self.caution else "y"

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(self.question, classes="title", markup=False)
            if self.caution:
                yield Label(self.caution, classes="caution", markup=False)
            if self.note:
                yield Label(self.note, classes="note", markup=False)
            yield Static(
                footer.line([(self.key, self.yes.lower()), ("n", "cancel")]), classes="keys"
            )

    def action_answer(self, capital: bool) -> None:
        if self.caution and not capital:
            self.app.bell()  # it wants the capital
        else:
            self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)


# Where an environment can be opened, as OpenScreen gives each back.
SESSION, DESKTOP, TERMINAL, EDITOR, PULL, TICKET = (
    "session",
    "desktop",
    "terminal",
    "editor",
    "pull",
    "ticket",
)


class OpenScreen(ModalScreen[str | None]):
    """Where to open an environment: move to one and press Enter, or press its key.

    `pull` and `ticket` say what its pull request and its ticket are called. One it doesn't
    have is listed all the same, greyed out and saying so, and can't be chosen.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("n", f"choose('{SESSION}')", show=False),
        Binding("c", f"choose('{DESKTOP}')", show=False),
        Binding("t", f"choose('{TERMINAL}')", show=False),
        Binding("e", f"choose('{EDITOR}')", show=False),
        Binding("p,g", f"choose('{PULL}')", show=False),
        Binding("j", f"choose('{TICKET}')", show=False),
        Binding("escape,o,q", "cancel", show=False),
    ]

    def __init__(self, what: str, pull: str = "", ticket: str = ""):
        super().__init__()
        self.what = what
        # The key for each, what it's called, and why it can't be chosen if it can't.
        self.places: list[tuple[str, str, str, str]] = [
            ("n", SESSION, "A new Claude Code session, here in oo", ""),
            ("c", DESKTOP, "The Claude desktop app", ""),
            ("t", TERMINAL, "A terminal, over SSH", ""),
            ("e", EDITOR, "Your editor", ""),
            (
                "p",
                PULL,
                f"Pull request {pull} on GitHub" if pull else "Its pull request on GitHub",
                "" if pull else "it has none",
            ),
            (
                "j",
                TICKET,
                f"Ticket {ticket}" if ticket else "Its ticket",
                "" if ticket else "its branch isn't named for one",
            ),
        ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(f"Open {self.what} in", classes="title", markup=False)
            yield OptionList(
                *(
                    Option(
                        Text.assemble(
                            (f"{key}  ", render.FAINT if missing else "bold"),
                            (label, render.FAINT if missing else ""),
                            (f"  {missing}" if missing else "", render.FAINT),
                        ),
                        id=place,
                        disabled=bool(missing),
                    )
                    for key, place, label, missing in self.places
                ),
                id="places",
            )
            yield Static(
                footer.line([("enter", "open"), ("p g", "pull request"), ("esc", "cancel")]),
                classes="keys",
            )

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_choose(self, place: str) -> None:
        if any(missing for _, known, _, missing in self.places if known == place):
            self.app.bell()  # it has no such thing to open
        else:
            self.dismiss(place)

    def action_cancel(self) -> None:
        self.dismiss(None)


class SettingsScreen(ModalScreen[Settings | None]):
    """What oo ui does of its own accord, for you to turn on or off. It's kept on this machine."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    # What each drop-down offers: what a choice is called, and what choosing it does. Only the
    # chosen one's is shown under it, so it says what you've got and not what you might have.
    CHOICES: ClassVar[dict[str, dict[str, tuple[str, str]]]] = {
        "review-threads": {
            attention.COUNT: (
                "Only count them",
                "A pull request's unresolved threads show in its Review column and that's "
                "all: they never flag it as wanting you.",
            ),
            attention.NEW: (
                "Flag comments that are new to me",
                "A pull request is flagged as wanting you when its threads have comments "
                "new to you: someone else's, made since you last commented on it, with no "
                "reaction of yours. So is one with comments like those under it, unless a "
                "bot wrote them.",
            ),
            attention.BLOCK: (
                "Treat them as blocking",
                "Any unresolved thread flags a pull request as wanting you, and it isn't "
                "called ready to merge until they're resolved.",
            ),
        },
    }

    def __init__(self, settings: Settings):
        super().__init__()
        self.settings = settings

    def _choice(self, name: str, value: str) -> ComposeResult:
        """A drop-down, and under it what the choice made in it does."""
        offered = self.CHOICES[name]
        yield Select[str](
            [(label, key) for key, (label, _) in offered.items()],
            value=value,
            allow_blank=False,
            id=name,
            compact=True,
        )
        yield Static(offered[value][1], id=f"{name}-about", classes="hint", markup=False)

    @on(Select.Changed)
    def _chosen(self, event: Select.Changed) -> None:
        name = event.select.id
        if name in self.CHOICES and event.value in self.CHOICES[name]:
            self.query_one(f"#{name}-about", Static).update(self.CHOICES[name][event.value][1])

    def compose(self) -> ComposeResult:
        with Vertical(classes="box settings"):
            yield Label("Settings", classes="title")
            with VerticalScroll(id="all", can_focus=False):
                yield Checkbox(
                    "Keep bk signed in on every running environment",
                    value=self.settings.keep_bk,
                    id="keep-bk",
                    compact=True,
                )
                about = (
                    "oo copies your Buildkite CLI token into each running environment, and again "
                    "whenever it runs out and bk here has renewed it."
                )
                if not shutil.which("bk"):
                    about += (
                        " bk isn't installed on this machine, so this does nothing until it is."
                    )
                yield Static(about, classes="hint", markup=False)
                yield Checkbox(
                    "Go to what I start from the library",
                    value=self.settings.follow,
                    id="follow",
                    compact=True,
                )
                yield Static(
                    "On, starting a Claude Code session from your library takes you to it. "
                    "Off, you stay where you were, and the list shows it running.",
                    classes="hint",
                    markup=False,
                )
                yield Label("Unresolved review threads")
                yield from self._choice("review-threads", self.settings.threads)
                yield Label("Checks that block a merge without being required")
                yield Input(
                    ", ".join(self.settings.blocking),
                    placeholder="Their names, with commas between",
                    id="blocking",
                    compact=True,
                )
                yield Static(
                    "Their names, with commas between. Only the checks a merge waits on are "
                    "counted: the ones GitHub says are required, and these. A pull request "
                    "with none of either has all of its checks counted.",
                    classes="hint",
                    markup=False,
                )
                yield Checkbox(
                    "Update a pull request's branch when its checks fail",
                    value=self.settings.auto_update,
                    id="auto-update",
                    compact=True,
                )
                yield Static(
                    "On, when a check its merge waits on fails on a pull request of yours, oo "
                    "has GitHub update its branch from its base, which runs its checks again. "
                    "A draft is left alone, and so is one with conflicts, and one you've said "
                    "to leave out.",
                    classes="hint",
                    markup=False,
                )
                yield Label("Updates running before a pull request is left to you")
                yield Input(
                    str(self.settings.max_updates),
                    placeholder="A whole number",
                    id="max-updates",
                    compact=True,
                )
                yield Static(
                    "How many times oo updates one pull request's branch itself, with its "
                    "checks failing again after each, before it stops. 0 is as many as it "
                    "takes.",
                    classes="hint",
                    markup=False,
                )
                yield Checkbox(
                    "Rebase to update a branch, rather than merge",
                    value=self.settings.update_method == REBASE,
                    id="rebase",
                    compact=True,
                )
                yield Static(
                    "Off, its base is merged in, which leaves approvals standing. On, it's "
                    "rebased onto its base, which rewrites its commits: approvals from before "
                    "count as stale here, and GitHub may dismiss them.",
                    classes="hint",
                    markup=False,
                )
                yield Label("Arguments for Claude Code")
                yield Input(
                    self.settings.claude_args,
                    placeholder="Like --permission-mode acceptEdits",
                    id="claude-args",
                    compact=True,
                )
                yield Static(
                    "Given to every Claude Code oo ui runs in an environment, after any in "
                    "$OO_CLAUDE_ARGS.",
                    classes="hint",
                    markup=False,
                )
            yield Static("", id="problem")
            with Horizontal(classes="buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Cancel", id="cancel")

    def on_resize(self) -> None:
        # The settings scroll when there are more than fit, with the buttons always in sight.
        self.query_one("#all").styles.max_height = max(3, self.size.height * 95 // 100 - 9)

    @on(Button.Pressed, "#save")
    def _save(self) -> None:
        named = self.query_one("#blocking", Input).value.split(",")
        args = self.query_one("#claude-args", Input).value.strip()
        try:
            prompts.arguments(args)
        except prompts.Unusable as e:
            self.query_one("#problem", Static).update(str(e))
            return
        most = self.query_one("#max-updates", Input).value.strip()
        if not (most.isascii() and most.isdigit()):
            said = "How many updates to make before stopping wants a whole number, 0 or more."
            self.query_one("#problem", Static).update(said)
            return
        self.dismiss(
            Settings(
                keep_bk=self.query_one("#keep-bk", Checkbox).value,
                follow=self.query_one("#follow", Checkbox).value,
                threads=str(self.query_one("#review-threads", Select).value),
                blocking=tuple(name.strip() for name in named if name.strip()),
                claude_args=args,
                auto_update=self.query_one("#auto-update", Checkbox).value,
                update_method=REBASE if self.query_one("#rebase", Checkbox).value else MERGE,
                max_updates=int(most),
            )
        )

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ThreadsScreen(ModalScreen[set[str] | None]):
    """A pull request's unresolved review threads, for you to say which to ignore.

    An ignored thread is treated as if it weren't there, until someone says more in it.
    It's for the ones that want no answer and shouldn't be resolved either. Gives back the
    IDs of the ones to ignore.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "done", "Done")]

    def __init__(self, threads: list[Remark]):
        super().__init__()
        self.threads = threads
        self.chosen = {thread.id for thread in threads if thread.ignored}

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide threads"):
            yield Label("Review threads to ignore", classes="title")
            yield Static(
                "An ignored thread isn't counted or listed as unresolved, until more is "
                "said in it.",
                classes="note",
                markup=False,
            )
            yield OptionList(id="threads")
            yield Static(
                footer.line([("enter", "ignore it, or stop ignoring it"), ("esc", "done")]),
                classes="keys",
            )

    def on_mount(self) -> None:
        self._put()

    def _put(self, cursor: int = 0) -> None:
        listed = self.query_one(OptionList)
        listed.clear_options()
        for i, thread in enumerate(self.threads):
            first = next(iter(thread.body.strip().splitlines()), "")
            listed.add_option(
                Option(
                    Text.assemble(
                        ("ignored  " if thread.id in self.chosen else "         ", render.AMBER),
                        (thread.where or "general", "bold"),
                        (f"  {thread.author}  ", render.FAINT),
                        first[:120],
                    ),
                    id=f"thread-{i}",
                )
            )
        listed.highlighted = min(cursor, max(listed.option_count - 1, 0))

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        thread = self.threads[event.option_index]
        self.chosen ^= {thread.id}
        self._put(event.option_index)

    def action_done(self) -> None:
        self.dismiss(self.chosen)


# What choosing no group at all is called in the list of them.
NONE = "none"


class GroupScreen(ModalScreen[str | None]):
    """Which group an environment goes in: one you have, a new one, or none.

    Dismisses with the group's name, with nothing for no group, or with None if you back out.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, what: str, names: list[str], current: str | None):
        super().__init__()
        self.what = what
        self.names = names
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label(f"A group for {self.what}", classes="title", markup=False)
            options = [
                Option(
                    Text.assemble((name, "bold"), ("  ✓" if name == self.current else "")),
                    id=f"g{i}",
                )
                for i, name in enumerate(self.names)
            ]
            none = Text("No group" + ("  ✓" if not self.current else ""), style=render.FAINT)
            yield OptionList(*options, Option(none, id=NONE), id="groups")
            yield Input(placeholder="Or a new group's name", id="new", compact=True)

    def on_mount(self) -> None:
        # With no groups yet, the only thing to do is name one.
        self.query_one("#new" if not self.names else "#groups").focus()

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        picked = event.option.id or NONE
        self.dismiss("" if picked == NONE else self.names[int(picked.removeprefix("g"))])

    @on(Input.Submitted)
    def _named(self, event: Input.Submitted) -> None:
        if event.value.strip():
            self.dismiss(event.value.strip())

    def action_cancel(self) -> None:
        self.dismiss(None)


class NameScreen(ModalScreen[str | None]):
    """A name to type, starting from the one it has."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, name: str = ""):
        super().__init__()
        self.heading = title
        self.was = name

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label(self.heading, classes="title", markup=False)
            yield Input(value=self.was, id="name", compact=True)

    @on(Input.Submitted)
    def _named(self, event: Input.Submitted) -> None:
        self.dismiss(event.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class LogScreen(ModalScreen[None]):
    """Everything oo has said it did since it opened, oldest first. Any key puts it away."""

    def __init__(self, history: list[str]):
        super().__init__()
        self.history = history

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="box wide", can_focus=False):
            yield Label("What oo has done", classes="title")
            said = "\n".join(self.history) or "Nothing yet."
            yield Static(Text(said), id="history")
            yield Static(footer.line([("any key", "close")]), classes="keys")

    def on_mount(self) -> None:
        self.query_one(VerticalScroll).scroll_end(animate=False)

    def on_key(self) -> None:
        self.dismiss(None)
