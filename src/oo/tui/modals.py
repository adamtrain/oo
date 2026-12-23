"""The small boxes that come up over the list: a question, your settings, a group, a name."""

from __future__ import annotations

import re
import shutil
from collections.abc import Mapping, Sequence
from typing import ClassVar

from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from .. import attention, prompts, render
from ..github import MERGE, REBASE, SITE, Remark
from ..store import Settings
from . import footer
from .oocp import ALL, ENV, GROUP, About, Choice, Done, MessageLine, Said, To, ToScreen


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


# How far in from a choice's key what it does starts. Why it can't be done goes under that,
# a little further in, after this.
KEYS = 5
WHY_NOT = "└ "


def choice(key: str, id: str, label: str, why: str = "") -> Option:
    """One thing to choose in a menu: its key, and what it does. One that can't be done is
    greyed out, with why not on a line of its own under what it does, and can't be chosen."""
    said = Text.assemble(
        (f"{key:<{KEYS}}", render.FAINT if why else "bold"),
        (label, render.FAINT if why else ""),
    )
    if why:
        said.append(f"\n{' ' * (KEYS + 1)}{WHY_NOT}", style=render.FAINT)
        said.append(why, style=f"italic {render.FAINT}")
    return Option(said, id=id, disabled=bool(why))


def heading(text: Text | str) -> Option:
    """A heading over some of a menu's choices, which the cursor goes past."""
    return Option(
        Text(text, style=f"bold {render.ACCENT}") if isinstance(text, str) else text, disabled=True
    )


class OpenScreen(ModalScreen[str | None]):
    """Where to open an environment: move to one and press Enter, or press its key.

    The first is a new Claude Code session here, on the key that brought this up: o twice.

    `pull` and `ticket` say what its pull request and its ticket are called, and `stack` how
    many pull requests are in the stack it's on, if it's on one: then all of them can be
    opened at once too. A place that can't be opened is listed all the same, greyed out,
    with why not from `missing`, and can't be chosen.
    """

    # What it gives back for each place.
    SESSION, DESKTOP, TERMINAL, EDITOR, PULL, STACK, TICKET = (
        "session",
        "desktop",
        "terminal",
        "editor",
        "pull",
        "stack",
        "ticket",
    )
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("o", f"choose('{SESSION}')", show=False),
        Binding("c", f"choose('{DESKTOP}')", show=False),
        Binding("t", f"choose('{TERMINAL}')", show=False),
        Binding("e", f"choose('{EDITOR}')", show=False),
        Binding("p,g", f"choose('{PULL}')", show=False),
        Binding("P,G", f"choose('{STACK}')", show=False),
        Binding("j", f"choose('{TICKET}')", show=False),
        Binding("escape,q", "cancel", show=False),
    ]

    def __init__(
        self,
        what: str,
        pull: str = "",
        ticket: str = "",
        missing: Mapping[str, str] | None = None,
        stack: int = 0,
    ):
        super().__init__()
        self.what = what
        self.missing = missing or {}
        # The key for each, and what it's called.
        self.places: list[tuple[str, str, str]] = [
            ("o", self.SESSION, "A new Claude Code session, here in oo ui"),
            ("c", self.DESKTOP, "The Claude desktop app"),
            ("t", self.TERMINAL, "A terminal, over SSH"),
            ("e", self.EDITOR, "Your editor"),
            ("p g", self.PULL, f"Its pull request on GitHub{f', {pull}' if pull else ''}"),
            *(
                [("P G", self.STACK, f"{everyone(stack).capitalize()} in its stack on GitHub")]
                if stack > 1
                else []
            ),
            ("j", self.TICKET, f"Its ticket{f', {ticket}' if ticket else ''}"),
        ]

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(f"Open {self.what}", classes="title", markup=False)
            yield OptionList(*(self._option(*place) for place in self.places), id="places")
            yield Static(footer.line([("enter", "open"), ("esc", "cancel")]), classes="keys")

    def _option(self, key: str, place: str, label: str) -> Option:
        return choice(key, place, label, self.missing.get(place, ""))

    def on_mount(self) -> None:
        self.query_one(OptionList).highlighted = 0

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_choose(self, place: str) -> None:
        if place in self.missing or all(place != listed for _, listed, _ in self.places):
            self.app.bell()  # there's no such thing to open
        else:
            self.dismiss(place)

    def action_cancel(self) -> None:
        self.dismiss(None)


class Aim:
    """One pull request the GitHub menu can be aimed at: what it's called there, what each
    thing would do to it that goes either way, and why any can't be done."""

    def __init__(
        self,
        label: str,
        doing: Mapping[str, str] | None = None,
        missing: Mapping[str, str] | None = None,
    ):
        self.label = label
        self.doing = doing or {}
        self.missing = missing or {}


class GitHubScreen(ModalScreen[tuple[str, int | None] | None]):
    """What to do about an environment's pull request on GitHub: move to one and press
    Enter, or press its key. Gives back what's to be done, and to which of `aims`.

    `doing` says what each would do as things stand, for the ones that go either way. One
    that can't be done is listed all the same, greyed out, with why not from `missing`, and
    can't be chosen.

    Where its pull request is one of a stack there's one of `aims` for each in the stack,
    starting `at` its own: ← and → move between them, or a number picks one. Each key in
    capitals does its thing to the whole stack, by `whole`, and gives back no aim.
    """

    DEFAULT_CSS = """
    /* Headings are greyed out only by their look: being out of the cursor's way is all. */
    GitHubScreen OptionList > .option-list--option-disabled { color: $text; }
    """

    # What it gives back for each.
    MERGE, UPDATE, LEAVE, OPEN = "merge", "update", "leave", "open"
    # How the ones for the whole stack are told apart from the rest.
    ALL = "+all"
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("a", f"choose('{MERGE}')", show=False),
        Binding("m", f"choose('{UPDATE}')", show=False),
        Binding("u", f"choose('{LEAVE}')", show=False),
        Binding("o,p", f"choose('{OPEN}')", show=False),
        Binding("A", f"choose('{MERGE}{ALL}')", show=False),
        Binding("M", f"choose('{UPDATE}{ALL}')", show=False),
        Binding("U", f"choose('{LEAVE}{ALL}')", show=False),
        Binding("O,P", f"choose('{OPEN}{ALL}')", show=False),
        Binding("left", "aim(-1)", show=False),
        Binding("right", "aim(1)", show=False),
        *(Binding(str(n), f"aim_at({n - 1})", show=False) for n in range(1, 10)),
        Binding("escape,g,q", "cancel", show=False),
    ]

    def __init__(
        self,
        what: str,
        doing: Mapping[str, str] | None = None,
        missing: Mapping[str, str] | None = None,
        *,
        aims: list[Aim] | None = None,
        at: int = 0,
        whole: Aim | None = None,
    ):
        super().__init__()
        self.what = what
        self.aims = aims or [Aim("", doing, missing)]
        self.at = at
        self.whole = whole if len(self.aims) > 1 else None

    @property
    def doing(self) -> Mapping[str, str]:
        return self.aims[self.at].doing

    @property
    def missing(self) -> Mapping[str, str]:
        return self.aims[self.at].missing

    @property
    def things(self) -> list[tuple[str, str, str]]:
        """The key for each, the thing, and what it does, to the one it's aimed at and
        then, for a stack, to the whole of it."""
        doing = self.doing
        things = [
            ("a", self.MERGE, doing.get(self.MERGE) or "Have GitHub merge it once it can"),
            ("m", self.UPDATE, "Update its branch from its base"),
            (
                "u",
                self.LEAVE,
                doing.get(self.LEAVE) or "Stop oo updating its branch when its checks fail",
            ),
            ("o p", self.OPEN, "Open it on GitHub, in your browser"),
        ]
        if self.whole is not None:
            all, n = self.whole.doing, everyone(len(self.aims))
            things += [
                ("A", self.MERGE + self.ALL, all.get(self.MERGE) or "Have GitHub merge them all"),
                ("M", self.UPDATE + self.ALL, "Update the branches of those whose checks failed"),
                (
                    "U",
                    self.LEAVE + self.ALL,
                    all.get(self.LEAVE) or "Stop oo updating their branches",
                ),
                ("O P", self.OPEN + self.ALL, f"Open {n} on GitHub, in your browser"),
            ]
        return things

    def _why_not(self, thing: str) -> str:
        if thing.endswith(self.ALL):
            return self.whole.missing.get(thing.removesuffix(self.ALL), "") if self.whole else ""
        return self.missing.get(thing, "")

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(self.what, classes="title", markup=False)
            yield OptionList(*self._options(), id="things")
            keys = [("enter", "do it"), ("esc", "cancel")]
            if self.whole is not None:
                keys = [("← →", "another"), *keys]
            yield Static(footer.line(keys), classes="keys")

    def _aims(self) -> Text:
        """The heading over what's done to one of the stack: which one that is, picked out
        from the rest of it, bottom first."""
        said = Text("This pull request", style=f"bold {render.ACCENT}")
        for i, aim in enumerate(self.aims):
            said.append("  ")
            if i == self.at:
                said.append(f"[{aim.label}]", style="bold")
            else:
                said.append(f" {aim.label} ", style=render.FAINT)
        return said

    def _options(self) -> list[Option]:
        things = [choice(*thing, self._why_not(thing[1])) for thing in self.things]
        if self.whole is None:
            return things
        return [
            heading(self._aims()),
            *things[:4],
            Option(Text(""), disabled=True),
            heading("The whole stack"),
            *things[4:],
        ]

    def on_mount(self) -> None:
        self._first()

    def _first(self) -> None:
        """Put the cursor on the first thing that can be done."""
        options = self.query_one(OptionList)
        able = [
            i for i in range(options.option_count) if not options.get_option_at_index(i).disabled
        ]
        options.highlighted = able[0] if able else None

    def action_aim(self, by: int) -> None:
        self.action_aim_at(self.at + by)

    def action_aim_at(self, at: int) -> None:
        if self.whole is None or not 0 <= at < len(self.aims):
            self.app.bell()
            return
        self.at = at
        options = self.query_one(OptionList)
        was = options.highlighted
        options.clear_options()
        options.add_options(self._options())
        if was is not None and not options.get_option_at_index(was).disabled:
            options.highlighted = was
        else:
            self._first()

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.action_choose(event.option.id or "")

    def action_choose(self, thing: str) -> None:
        if thing.endswith(self.ALL) and self.whole is None:
            thing = thing.removesuffix(self.ALL)  # with no stack, a capital is the same
        if self._why_not(thing):
            self.app.bell()  # it can't be done as things stand
        elif thing.endswith(self.ALL):
            self.dismiss((thing.removesuffix(self.ALL), None))
        else:
            self.dismiss((thing, self.at))

    def action_cancel(self) -> None:
        self.dismiss(None)


def everyone(n: int) -> str:
    """How `n` of a stack, all of it, is said: `both`, or `all 3`."""
    return "both" if n == 2 else f"all {n}"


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
                "reaction of yours. So is one with comments like those under it. A bot's "
                "only count once Claude has found something in them for you to do.",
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
        name, value = event.select.id, event.value
        if name in self.CHOICES and isinstance(value, str) and value in self.CHOICES[name]:
            self.query_one(f"#{name}-about", Static).update(self.CHOICES[name][value][1])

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
                yield Checkbox(
                    "Take merged pull requests out of their stacks",
                    value=self.settings.unstack,
                    id="unstack",
                    compact=True,
                )
                yield Static(
                    "On, once one in a GitHub stack of yours has merged, oo has GitHub unstack "
                    "it and keeps the rest stacked together. GitHub can only do that by taking "
                    "the stack apart, so oo makes a new one of the rest, and keeps at it if "
                    "that fails. It waits while any are in a merge queue or set to auto-merge, "
                    "and leaves a stack with anyone else's open pull requests in it alone.",
                    classes="hint",
                    markup=False,
                )
                yield Label("Where your tickets live")
                yield Input(
                    self.settings.ticket_url,
                    placeholder="Like https://example.atlassian.net/browse/{}",
                    id="ticket-url",
                    compact=True,
                )
                yield Static(
                    "The address of a ticket, with {} where its name goes. It's what opens "
                    "for the ticket a branch is named for, like FDE-390 for sam/fde-390-1. "
                    "Left empty, $OO_TICKET_URL says where, if it's set.",
                    classes="hint",
                    markup=False,
                )
                yield Label("Where Zippy is")
                yield Input(
                    self.settings.zippy,
                    placeholder="Like https://zippy.example.com",
                    id="zippy",
                    compact=True,
                )
                yield Static(
                    "The address of Zippy's site, for a merge queue that's Zippy's and not "
                    "GitHub's: oo asks it where your pull requests are in the queue, and how "
                    "long that is, from inside a running environment. Left empty, oo goes by "
                    "the link in Zippy's comment under a pull request, which is only there "
                    "while it's in the queue.",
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
                yield Checkbox("Keep a pet", value=self.settings.pet, id="pet", compact=True)
                yield Static(
                    "On, an egg is put in the lower right corner of the list, and hatches "
                    "into a pet that lives on your pull requests: each that merges is a meal. "
                    "It gets hungry and bored as time goes by, sleeps while nothing of yours "
                    "is running, and is unwell while 4 or more of your pull requests have "
                    "failing checks. Off, it goes, and a new one starts from an egg when "
                    "this is next on.",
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
        tickets = self.query_one("#ticket-url", Input).value.strip()
        if tickets and not tickets.startswith(("https://", "http://")):
            said = "Where your tickets live wants an address that starts with https://."
            self.query_one("#problem", Static).update(said)
            return
        where = self.query_one("#zippy", Input).value.strip().rstrip("/")
        if where and not SITE.fullmatch(where):
            said = (
                "Where Zippy is wants the address of a site alone, like https://zippy.example.com."
            )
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
                ticket_url=tickets,
                zippy=where,
                messages=self.settings.messages,  # m's to turn, in the list
                gists=self.settings.gists,  # and w's
                merged=self.settings.merged,  # and h's
                unstack=self.query_one("#unstack", Checkbox).value,
                pet=self.query_one("#pet", Checkbox).value,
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

    Ones oo has set aside itself are here too: a program's, with nothing in them judged to
    want anything of you. Those start out chosen, and leaving one out brings it back.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "done", "Done")]

    def __init__(self, threads: list[Remark]):
        super().__init__()
        self.threads = threads
        self.chosen = {thread.id for thread in threads if thread.ignored or thread.aside}

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide threads"):
            yield Label("Review threads to ignore", classes="title")
            yield Static(
                "An ignored thread isn't counted or listed as unresolved, until more is "
                "said in it. oo sets aside a bot's thread itself when Claude finds nothing "
                "in it for you to do: stop ignoring one to bring it back.",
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
                        (self._mark(thread), render.AMBER),
                        (thread.where or "general", "bold"),
                        (f"  {thread.author}  ", render.FAINT),
                        first[:120],
                    ),
                    id=f"thread-{i}",
                )
            )
        listed.highlighted = min(cursor, max(listed.option_count - 1, 0))

    def _mark(self, thread: Remark) -> str:
        """Whether a thread is out of the count, and whose doing that is: yours or oo's."""
        if thread.id not in self.chosen:
            return "           "
        return "set aside  " if thread.aside else "ignored    "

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


# What the log's search looks for while nothing's typed in it.
LOOK_FOR = "Search: a few letters of each word you're after, in order"
WORD = re.compile(r"\S+")


def found(search: str, text: str) -> list[tuple[int, int]] | None:
    """Where in `text` what's searched for is, as spans to light up, or None if it isn't.

    Each word searched for has to be in one word of `text`: as it's typed if it's there,
    or else as its letters in order with others between, as `bsy` is in `sam/busy`.
    """
    spans: list[tuple[int, int]] = []
    for term in search.lower().split():
        spans_of = None
        for word in WORD.finditer(text):
            lowered = word.group().lower()
            if (at := lowered.find(term)) >= 0:
                spans_of = [(word.start() + at, word.start() + at + len(term))]
                break
            letters, i = [], 0
            for at, char in enumerate(lowered):
                if i < len(term) and char == term[i]:
                    letters.append((word.start() + at, word.start() + at + 1))
                    i += 1
            if i == len(term):
                spans_of = letters
                break
        if spans_of is None:
            return None
        spans.extend(spans_of)
    return spans


class Search(Input):
    """What the log is searched for. Esc stops searching it."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "leave", show=False)]

    def action_leave(self) -> None:
        if isinstance(self.screen, LogScreen):
            self.screen.leave_search()


# The keys that move over the log, and how: by lines, by pages, or to an end. Vim's letters
# move it too, as they do in a pager.
SCROLLS = {
    "up": ("scroll_relative", -1),
    "k": ("scroll_relative", -1),
    "down": ("scroll_relative", 1),
    "j": ("scroll_relative", 1),
    "pageup": ("scroll_page_up", None),
    "b": ("scroll_page_up", None),
    "pagedown": ("scroll_page_down", None),
    "space": ("scroll_page_down", None),
    "home": ("scroll_home", None),
    "g": ("scroll_home", None),
    "end": ("scroll_end", None),
    "G": ("scroll_end", None),
}
# The keys that put it away: L again, as it was opened, as well as Esc and q.
CLOSES = {"escape", "q", "L"}


class LogScreen(ModalScreen[None]):
    """Everything oo has said it did since it opened, and every message your agents were
    sent in that time, oldest first, each with when. A message is its first two lines until
    it's clicked. What's done while it's open comes in at the bottom, and it follows along
    unless it's been scrolled up.

    The arrows, Page Up and Down, Home and End move over it, or j, k, space, b, g and G.
    / searches it, and Tab narrows it to what's to do with one environment or group: one
    of `abouts`. Esc, q or L puts it away, once there's nothing searched for to let go of.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab", "whose", show=False, priority=True),
    ]
    AUTO_FOCUS = None  # the search, only once it's asked for

    def __init__(
        self, history: list[Done | Said], abouts: Sequence[About] = (), gists: bool = True
    ):
        super().__init__()
        self.history = history
        self.gists = gists  # whether messages Claude has put in a line or two show that way
        self.abouts = list(abouts) or [About()]
        self.about = About()
        self.search = ""
        self.last: Done | Said | None = None  # the newest that's been looked at to show
        self.matched = 0  # how many of them showed

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide log"):
            yield Label("What oo has done", classes="title", id="log-title")
            search = Search(placeholder=LOOK_FOR, compact=True, id="search", disabled=True)
            search.display = False
            yield search
            yield VerticalScroll(id="entries", can_focus=False)
            keys = [("↑↓ pgup pgdn", "scroll"), ("/", "search"), ("tab", "whose")]
            if any(isinstance(entry, Said) for entry in self.history):
                keys.append(("click", "open a message"))
            keys.append(("esc", "close"))
            yield Static(footer.line(keys), classes="keys")

    async def on_mount(self) -> None:
        # Kept at the bottom as what's new comes in, until it's scrolled up, and again once
        # it's scrolled back down.
        self.scroller.anchor()
        await self._fill()
        self.set_interval(1, self._more)

    @property
    def scroller(self) -> VerticalScroll:
        return self.query_one("#entries", VerticalScroll)

    def _shown(self, entry: Done | Said) -> Text | Said | None:
        """`entry` as it shows, with what's searched for lit up, or None if it doesn't."""
        if isinstance(entry, Said):
            if not self.about.heard(entry):
                return None
            words = f"{entry.by} {entry.to} {entry.summary} {entry.body}"
            return entry if found(self.search, words) is not None else None
        if not self.about.done(str(entry)):
            return None
        lit = entry.shown()
        spans = found(self.search, lit.plain)
        if spans is None:
            return None
        for start, end in spans:
            lit.stylize("reverse", start, end)
        return lit

    def _widgets(self, entries: Sequence[Done | Said]) -> list[Static]:
        """What shows of `entries`: those that are done a block at a time, between messages."""
        widgets: list[Static] = []
        lines: list[Text] = []
        for entry in entries:
            shown = self._shown(entry)
            if shown is None:
                continue
            self.matched += 1
            if isinstance(shown, Text):
                lines.append(shown)
                continue
            if lines:
                widgets.append(Static(Text("\n").join(lines), classes="history"))
                lines = []
            widgets.append(MessageLine(shown, self.gists))
        if lines:
            widgets.append(Static(Text("\n").join(lines), classes="history"))
        return widgets

    def _title(self) -> None:
        title = Text("What oo has done")
        if not self.about.everybody:
            title.append(f" · {self.about.label}")
        narrowed = self.search or not self.about.everybody
        if self.history:
            count = f"{self.matched} of {len(self.history)}" if narrowed else str(self.matched)
            title.append(f"  {count}", style=f"not bold {render.FAINT}")
        self.query_one("#log-title", Label).update(title)

    async def _fill(self) -> None:
        """Show what's to do with whose it's narrowed to, and has what's searched for, from
        the bottom."""
        entries = self.scroller
        entries.remove_children()
        self.matched = 0
        self.last = self.history[-1] if self.history else None
        widgets = self._widgets(self.history)
        if not widgets:
            narrowed = self.search or not self.about.everybody
            if narrowed and self.history:
                ways = ["esc lets go of the search"] if self.search else []
                ways += [] if self.about.everybody else ["tab shows everybody's"]
                said = f"Nothing that matches: {', and '.join(ways)}."
            else:
                said = "Nothing yet. What oo does, and the messages agents send, show up here."
            widgets.append(Static(said, classes="history note", id="nothing"))
        await entries.mount_all(widgets)
        self._title()
        entries.scroll_end(animate=False)

    async def _more(self) -> None:
        """Show what's been done since it was last looked at."""
        if not self.history or self.history[-1] is self.last:
            return
        # Any it's seen may have gone off the top since: what's new comes after its last.
        at = next(
            (i + 1 for i in range(len(self.history) - 1, -1, -1) if self.history[i] is self.last),
            0,
        )
        self.last = self.history[-1]
        widgets = self._widgets(self.history[at:])
        if widgets:
            for nothing in self.query("#nothing"):
                await nothing.remove()
            await self.scroller.mount_all(widgets)
        self._title()

    def action_whose(self) -> None:
        """Ask whose doings and messages to show: everybody's, a group's, or one's."""
        choices = []
        for each in self.abouts:
            if each.everybody:
                choices.append(Choice(To(ALL), "everything", "all oo has done"))
            else:
                kind = GROUP if each.label.startswith("group ") else ENV
                count = len(each.ids)
                held = f"{count} environment{'' if count == 1 else 's'}" if kind == GROUP else ""
                choices.append(Choice(To(kind, each.label), each.label, held))
        current = next(c.to for c, a in zip(choices, self.abouts, strict=True) if a == self.about)

        def chosen(choice: Choice | None) -> None:
            if choice is not None:
                self.about = self.abouts[choices.index(choice)]
                self.call_next(self._fill)

        self.app.push_screen(ToScreen(choices, current, "Whose to show"), chosen)

    @on(Input.Changed, "#search")
    async def _searched(self, event: Input.Changed) -> None:
        self.search = event.value
        await self._fill()

    @on(Input.Submitted, "#search")
    def _searching_done(self, event: Input.Submitted) -> None:
        event.stop()
        self.set_focus(None)  # what's searched for stays, and keys are the log's again

    def leave_search(self) -> None:
        """Stop searching: show everything again, and put the search away."""
        search = self.query_one("#search", Search)
        search.value = ""
        search.display, search.disabled = False, True
        self.set_focus(None)

    def on_key(self, event: events.Key) -> None:
        search = self.query_one("#search", Search)
        if search.has_focus and search.display:
            return  # it's being typed in
        event.stop()  # or the key would go on to do what it does on the screen underneath
        if event.character == "/":
            search.display, search.disabled = True, False
            search.focus()
        elif event.key in SCROLLS:
            how, by = SCROLLS[event.key]
            if how == "scroll_relative":
                self.scroller.scroll_relative(y=by, animate=False)
            else:
                getattr(self.scroller, how)(animate=False)
        elif event.key in CLOSES:
            if event.key == "escape" and search.display:
                self.leave_search()  # Esc lets go of what's searched for before it closes
            else:
                self.dismiss(None)
