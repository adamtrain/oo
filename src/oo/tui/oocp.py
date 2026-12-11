"""OOCP, the oo communication protocol, as `oo ui` shows it: what the agents in your
environments send each other with `oo send`, and what you send them, with somewhere to write
one under them, as a chat has."""

from __future__ import annotations

import re
import zlib
from bisect import insort
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cache
from typing import ClassVar

from rich.console import Console
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from .. import agents, render, tmux
from ..envs import Env
from . import footer

TITLE = "OOCP · messages between agents"
# What it's headed while it has only what's to do with some of your environments.
TITLE_OF = "OOCP · messages to and from {}"
# And while it has only those to or from you, of everybody's or of some environments'.
TITLE_YOURS = "OOCP · messages to and from you"
TITLE_YOURS_OF = "OOCP · messages between you and {}"
# How many messages are kept to show, and how far apart in time two copies of one message
# to several agents can have been left and still be the one message.
KEPT = 200
SAME = timedelta(minutes=5)
# How many lines a message takes until it's clicked.
BRIEF = 2
SHUT, OPEN = "▸ ", "▾ "
WHOLE = "  "  # what leads one that's always shown whole, as one to you is
NONE_YET = "No messages yet."
NONE_OF = "No messages to or from {} yet."
NONE_YOURS = "No messages to or from you yet."
NONE_YOURS_OF = "No messages between you and {} yet."
# What the line to write a message on says while it's empty.
WRITE = "Message your agents: enter sends it, tab picks who it's to"
# Who a message you write can be for: every agent, the ones in a group's environments, the
# ones in one environment, or one.
ALL, GROUP, ENV, SESSION = "all", "group", "env", "session"


# The colours a name can be given, as IRC clients give each nick one: told apart from each
# other on a dark background, and none of them the amber that's yours, which "you" is.
NAMES = (
    "#ff79c6",  # pink
    "#e07bff",  # orchid
    "#b48cff",  # violet
    "#8296ff",  # periwinkle
    "#4fa8ff",  # blue
    "#40cfff",  # sky
    "#3fe0d0",  # turquoise
    "#4cd98a",  # green
    "#a6e05a",  # lime
    "#e6e05c",  # yellow
    "#ff8a8a",  # salmon
    "#2fa36b",  # pine
    "#3b7dd8",  # cobalt
    "#c45cc4",  # plum
)
# Who's nobody in particular, or everybody, and so has no colour of their own.
NOBODY = ("everyone",)


def colour(name: str) -> str:
    """The style `name` is shown in: the same colour for it every time, wherever oo runs,
    since it comes of a checksum of the name and not Python's hash, which changes from one
    run to the next."""
    if name == agents.YOU:
        return f"bold {render.AMBER}"
    if name in NOBODY:
        return ""
    return NAMES[zlib.crc32(name.encode()) % len(NAMES)]


@dataclass(frozen=True, slots=True)
class To:
    """Who a message you write is for."""

    kind: str = ALL
    name: str = ""  # the group's name, or the environment's ID
    session: str = ""  # the one session there, by its name


@dataclass(frozen=True, slots=True)
class Choice:
    """Somebody a message can be for: what it's called, between the brackets by where you
    write, and who that comes to right now."""

    to: To
    label: str
    about: str


def _agents(count: int) -> str:
    return f"{count} agent{'' if count == 1 else 's'}"


def recipients(
    envs: Sequence[Env], found: Mapping[str, Sequence[tmux.Kept]], where: Callable[[Env], str]
) -> list[Choice]:
    """Everybody a message can be for right now, widest first: all of them, each group,
    each environment, and each session. `found` is the sessions in each environment, by its
    ID, and `where` what an environment goes by."""
    there = [(env, found[env.id]) for env in envs if env.running and found.get(env.id)]
    there.sort(key=lambda each: where(each[0]))
    total = sum(len(sessions) for _, sessions in there)
    choices = [Choice(To(), "all", _agents(total) if total else "no agent is running yet")]
    for group in sorted({env.group for env, _ in there if env.group}, key=str.lower):
        count = sum(len(sessions) for env, sessions in there if env.group == group)
        choices.append(Choice(To(GROUP, group), f"group {group}", _agents(count)))
    for env, sessions in there:
        choices.append(Choice(To(ENV, env.id), where(env), _agents(len(sessions))))
        for kept in sessions:
            doing = f" · {kept.state}" if kept.state else ""
            label = f"{where(env)} {kept.name}"
            choices.append(Choice(To(SESSION, env.id, kept.name), label, f"{kept.label}{doing}"))
    return choices


def _to(to: str, who: str) -> str:
    """Who a message went to, in a few words. `who` is the one agent that's known to have it."""
    if to == agents.YOU:
        return who
    if to == agents.EVERYONE:
        return "everyone"
    for wide, short in ((agents.ON_BRANCH, "branch "), (agents.IN_GROUP, "group ")):
        if to.startswith(wide):
            return short + to.removeprefix(wide)
    return to.removeprefix(agents.IN)


def _to_one(to: str) -> bool:
    """Whether a message that says it's to `to` went to every agent in one environment."""
    wider = to == agents.EVERYONE or to.startswith((agents.IN_GROUP, agents.ON_BRANCH))
    return to.startswith(agents.IN) and not wider


@dataclass(slots=True)
class Said:
    """One message: when it was sent, who by, who to, and what it says.

    Who it's from and to are each an environment, where that's known, and a session there,
    and are called what the environment's called now, from `names`. What the message
    itself called them stands for any that isn't known.
    """

    when: datetime
    said_by: str  # who it's from, as it said
    said_to: str  # and who to, in a few words
    body: str
    # Every agent known to have been given it: its environment's ID, what the environment
    # was called then, and the session.
    given: list[tuple[str, str, str]] = field(default_factory=list)
    for_you: bool = False  # a session wrote it to you
    from_you: bool = False  # you wrote it
    # The IDs of the environments it's to do with: the one it came from, if that's known,
    # and every one it was given in.
    envs: set[str] = field(default_factory=set)
    # What it comes down to, as Claude put it, for one agent's to others that's long.
    summary: str = ""
    # The environment it's from and the session there, and the one it's to and the session,
    # where it's to one environment or one session.
    by_env: str = ""
    by_session: str = ""
    to_env: str = ""
    to_session: str = ""
    # What each environment's called now, by its ID.
    names: Mapping[str, str] = field(default_factory=dict)

    @property
    def by(self) -> str:
        """Who it's from, as they're called now."""
        if self.by_env in self.names:
            return f"{self.names[self.by_env]} {self.by_session}".strip()
        return self.said_by

    @property
    def to(self) -> str:
        """Who it's to, as they're called now."""
        if self.to_env in self.names:
            return f"{self.names[self.to_env]} {self.to_session}".strip()
        return self.said_to

    @property
    def reached(self) -> list[str]:
        """Every agent known to have been given it, as they're called now."""
        return [f"{self.names.get(env, then)} {session}" for env, then, session in self.given]

    def _stamp(self, now: datetime | None = None) -> str:
        return stamp(self.when, now)

    @property
    def yours(self) -> bool:
        """Whether it's to you or from you."""
        return self.for_you or self.from_you

    def _head(self, mark: str) -> Text:
        # Each name in a colour of its own, and you in your amber, as the line to you is.
        return Text.assemble(
            (mark, render.FAINT),
            (self._stamp(), render.FAINT),
            "  ",
            (self.by, colour(self.by)),
            (" → ", render.FAINT),
            (self.to, colour(self.to)),
        )

    def brief(self, width: int = 0, console: Console | None = None) -> Text:
        """The start of it, in `BRIEF` lines of `width` at the most: what it comes down to,
        in italics, where Claude has said."""
        line = self._head(SHUT).append("  ")
        if self.summary:
            line.append(" ".join(self.summary.split()), style="italic")
        else:
            line.append(" ".join(self.body.split()))
        if console is None or width < 20:
            return line
        lines = line.wrap(console, width)
        if len(lines) <= BRIEF:
            return line
        last = lines[BRIEF - 1]
        last.rstrip()
        last.truncate(width - 1)
        last.append("…", style=render.FAINT)
        return Text("\n").join(lines[:BRIEF])

    def whole(self, mark: str = WHOLE) -> Text:
        """All of it after who it's from and to, as one to you is shown: not cut short.
        `mark` leads it, for one that a click opens all the same."""
        return self._head(mark).append("  ").append(self.body.strip())

    def full(self) -> Text:
        """All of it, as it was written: one Text, so it can be selected and copied."""
        text = self._head(OPEN).append("\n").append(self.body)
        if len(self.reached) > 1:
            text.append(f"\n\nGiven to {len(self.reached)} agents: ", style=render.FAINT)
            text.append(", ".join(self.reached), style=render.FAINT)
        return text

    def __str__(self) -> str:
        return f"✉ {self.by} → {self.to}: {' '.join(self.body.split())}"


def stamp(when: datetime, now: datetime | None = None) -> str:
    """When something was, to the minute, with the day too where it wasn't today."""
    when, now = when.astimezone(), (now or datetime.now(UTC)).astimezone()
    day = "" if when.date() == now.date() else f"{when:%b} {when.day} "
    return f"{day}{when:%H:%M}"


@dataclass(frozen=True, slots=True)
class Done:
    """Something oo said it did, when, and what more it said of it, for L to show.

    `line` starts with its mark, as ✓ or !, and a space: the time goes after the mark, as it
    does after a message's, so the two line up in the log.
    """

    line: Text
    detail: str = ""
    when: datetime = field(default_factory=lambda: datetime.now(UTC))

    def shown(self, now: datetime | None = None) -> Text:
        marked = len(self.line.plain) > 1 and self.line.plain[1] == " "
        mark, rest = (self.line[:2], self.line[2:]) if marked else (Text("  "), self.line)
        when = stamp(self.when, now)
        text = Text.assemble(mark, (when, render.FAINT), "  ", rest)
        if self.detail:
            text.append(f"\n{' ' * (2 + len(when) + 2)}{self.detail}", style=render.FAINT)
        return text

    def __str__(self) -> str:
        return self.line.plain + (f"\n  {self.detail}" if self.detail else "")


@cache
def _named(name: str) -> re.Pattern[str]:
    """`name` as a word of its own, not part of a longer branch or name."""
    return re.compile(rf"(?<![\w/.-]){re.escape(name)}(?![\w/-])", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class About:
    """Whose messages and doings to show: one environment's, a group's, or everybody's.
    `ids` are the environments', and `names` what a line of the log may call them."""

    label: str = ""  # nothing for everybody's
    ids: frozenset[str] = frozenset()
    names: tuple[str, ...] = ()

    @property
    def everybody(self) -> bool:
        return not self.label

    def heard(self, said: Said) -> bool:
        """Whether `said` is to do with these environments: from or to any of them."""
        return self.everybody or bool(self.ids & said.envs)

    def done(self, line: str) -> bool:
        """Whether a line of the log is about these environments: names one of them."""
        return self.everybody or any(_named(name).search(line) for name in self.names)


def about(label: str, envs: Sequence[Env], prefix: str, *more: str) -> About:
    """What's to do with `envs`, called `label`, and also with what's in `more`."""
    names: dict[str, None] = dict.fromkeys(more)
    for env in envs:
        for name in (env.branch, env.short_branch(prefix), env.name or "", env.id[:8]):
            if name:
                names[name] = None
    return About(label, frozenset(env.id for env in envs), tuple(names))


def abouts(
    envs: Sequence[Env],
    groups: Mapping[str, str],
    where: Callable[[Env], str],
    prefix: str,
    old: Mapping[str, Sequence[str]] | None = None,
) -> list[About]:
    """Every way the log can be narrowed: to nothing, each group, and each environment.
    `groups` is the group of each environment that's in one, by its ID, and `old` what
    each has been called before now, which the log may call it."""
    old = old or {}
    found = [About()]
    for group in sorted(set(groups.values()), key=str.lower):
        members = [env for env in envs if groups.get(env.id) == group]
        more = [name for env in members for name in old.get(env.id, [])]
        found.append(about(f"group {group}", members, prefix, group, *more))
    for env in sorted(envs, key=where):
        found.append(about(where(env), [env], prefix, *old.get(env.id, [])))
    return found


class Heard:
    """Every message the watches on your environments have told of, oldest first, each once."""

    def __init__(self) -> None:
        self.said: list[Said] = []
        self._told: set[tuple[str, str, str]] = set()
        self._wide: dict[str, Said] = {}
        self._since = datetime.min.replace(tzinfo=UTC)  # what was sent before this is cleared
        # What each environment's called now, by its ID, which every message goes by.
        self.names: dict[str, str] = {}

    def clear(self, since: datetime) -> None:
        """Forget the messages told of so far, and have any sent before `since` that a watch
        tells of later stay forgotten with them."""
        self.said.clear()
        self._wide.clear()
        self._since = since

    def take(
        self,
        env_id: str,
        where: str,
        mailed: tmux.Mailed,
        sender: Callable[[str], str | None] = lambda _: None,
    ) -> Said | None:
        """Take in a message a session in the environment at `where` was sent. Returns it if
        it's new: not one already told of, and not one more agent's copy of a message that
        went to several, which is added to who that one reached. `sender` is the ID of the
        environment a message says it's from, as it names it, if that's one of yours: its
        name says, for one sent by an oo that puts it there."""
        key = (env_id, mailed.session, mailed.id)
        read = agents.read(mailed.text)
        if key in self._told or read is None:
            return None
        self._told.add(key)
        when = mailed.when or datetime.now(UTC)
        if when < self._since:
            return None
        if mailed.session == tmux.FOR_PERSON:
            said = Said(when, read.by, "you", read.body, for_you=True, envs={env_id})
            said.by_env, said.by_session, said.names = env_id, read.session, self.names
            insort(self.said, said, key=lambda each: each.when)
            del self.said[:-KEPT]
            return said if said in self.said else None
        who = f"{where} {mailed.session}"
        given = (env_id, where, mailed.session)
        wide = read.to != agents.YOU
        same = self._wide.get(mailed.text) if wide else None
        # The same words to an agent that has had them are the same thing said again.
        if same and given not in same.given and abs(same.when - when) < SAME:
            same.given.append(given)
            same.envs.add(env_id)
            return None
        said = Said(when, read.by, _to(read.to, who), read.body, [given], envs={env_id})
        said.from_you = not read.sender
        said.names = self.names
        if not wide:
            said.to_env, said.to_session = env_id, mailed.session
        elif _to_one(read.to):
            said.to_env = env_id  # every agent in the one environment, this one
        if read.sender and (found := mailed.sender or sender(read.sender)):
            said.envs.add(found)
            said.by_env, said.by_session = found, read.session
        if wide:
            self._wide[mailed.text] = said
        insort(self.said, said, key=lambda each: each.when)
        del self.said[:-KEPT]
        return said if said in self.said else None


class MessageLine(Static):
    """One message: the start of it, until it's clicked, and then all of it. One to you is
    all of it all along. Shown as written rather than as Claude put it, it isn't cut short
    before it's clicked either."""

    DEFAULT_CSS = """
    MessageLine { height: auto; }
    MessageLine.-shut { max-height: 2; }
    MessageLine:hover { background: $boost; }
    MessageLine.-for-you { border-left: outer $warning; background: $warning 12%; }
    MessageLine.-for-you:hover { background: $warning 22%; }
    """

    def __init__(self, said: Said, gist: bool = True):
        super().__init__(classes="-for-you" if said.for_you else "-shut" if gist else "")
        self.said = said
        self.open = False
        self.gist = gist  # whether it shows as Claude put it, where Claude has

    def on_mount(self) -> None:
        self._show()

    def on_resize(self) -> None:
        if not self.open and self.gist:
            self._show()  # cut short to fit, again

    def _show(self) -> None:
        cut = self.gist and not (self.open or self.said.for_you)
        self.set_class(cut, "-shut")
        if cut:
            self.update(self.said.brief(self.size.width, self.app.console))
        elif self.open:
            self.update(self.said.full())
        else:
            self.update(self.said.whole(WHOLE if self.said.for_you else SHUT))

    def again(self) -> None:
        """Show it anew: it may have a gist since, or who it's from or to a new name."""
        self._show()

    def toggle(self) -> None:
        if self.said.for_you:
            return  # it's shown whole already
        self.open = not self.open
        self._show()

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if self.screen.get_selected_text():
            return  # it was dragged over, to select some of it, not clicked
        self.toggle()


class ToScreen(ModalScreen[Choice | None]):
    """Who a message is for: a list to move over, widest first. Enter chooses, and Tab moves
    down it as it does over names in a chat."""

    # Each on one line, so the list lines up: a long one is cut short instead.
    DEFAULT_CSS = """
    ToScreen OptionList { text-wrap: nowrap; text-overflow: ellipsis; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", show=False),
        Binding("tab", "move(1)", show=False, priority=True),
        Binding("shift+tab", "move(-1)", show=False, priority=True),
    ]

    def __init__(self, choices: Sequence[Choice], current: To, heading: str = "Who it's to"):
        super().__init__()
        self.choices = list(choices)
        self.current = current
        self.heading = heading

    def compose(self) -> ComposeResult:
        with Vertical(classes="box fit"):
            yield Label(self.heading, classes="title")
            options = [
                Option(self._prompt(i, lit=False), id=f"to{i}") for i in range(len(self.choices))
            ]
            yield OptionList(*options, id="to-whom")
            keys = [("↑ ↓", "move"), ("enter", "choose"), ("esc", "leave it as it was")]
            yield Static(footer.line(keys), classes="keys")

    def _prompt(self, i: int, lit: bool) -> Text:
        """Choice `i`. Who it comes to is greyed out, but not under the cursor, where grey
        can't be read on it."""
        choice = self.choices[i]
        wide = max(len(each.label) for each in self.choices)
        return Text.assemble(
            (f"<{choice.label}>".ljust(wide + 4), "bold"),
            (choice.about, "" if lit else render.FAINT),
            ("  ✓" if choice.to == self.current else ""),
        )

    def on_mount(self) -> None:
        listed = self.query_one(OptionList)
        at = next((i for i, c in enumerate(self.choices) if c.to == self.current), 0)
        listed.highlighted = at
        listed.focus()

    @on(OptionList.OptionHighlighted)
    def _lit(self, event: OptionList.OptionHighlighted) -> None:
        listed = event.option_list
        for i in range(len(self.choices)):
            listed.replace_option_prompt_at_index(i, self._prompt(i, lit=i == event.option_index))

    def action_move(self, by: int) -> None:
        listed = self.query_one(OptionList)
        listed.highlighted = ((listed.highlighted or 0) + by) % len(self.choices)

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(self.choices[int((event.option.id or "to0").removeprefix("to"))])

    def action_cancel(self) -> None:
        self.dismiss(None)


class Write(Input):
    """The line a message is written on. Tab asks who it's for, and Esc leaves it."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("tab", "whom", show=False),
        Binding("escape", "leave", show=False),
    ]

    def action_whom(self) -> None:
        self.post_message(Messages.Whom())

    def action_leave(self) -> None:
        self.post_message(Messages.Left())


class Messages(Vertical):
    """The messages, newest at the bottom, under the list of environments, and under them
    a line to write one on. A message opens and closes on a click, and the wheel scrolls."""

    DEFAULT_CSS = """
    Messages {
        height: 1fr; padding: 0 1; border-top: solid $panel;
        border-title-align: right; border-title-color: $text-muted;
    }
    Messages #said { height: 1fr; }
    Messages #none-yet { color: $text-muted; }
    Messages #say { height: 1; }
    Messages #to { width: auto; margin-right: 1; color: $text-muted; }
    Messages #to.-on { color: $primary; text-style: bold; }
    Messages Write { width: 1fr; }
    """

    class Sent(Message):
        """You've written a message, and sent it."""

        def __init__(self, to: To, said: str):
            super().__init__()
            self.to = to
            self.said = said

    class Whom(Message):
        """You've asked who a message can be for."""

    class Left(Message):
        """You've done with writing, for now."""

    def __init__(self, id: str | None = None):
        super().__init__(id=id)
        self.to = Choice(To(), "all", "")
        self.about = About()  # whose are showing
        self.yours = False  # whether only those to or from you are
        self.gists = True  # whether those Claude has put in a line or two show that way

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="said", can_focus=False):
            yield Static(NONE_YET, id="none-yet", markup=False)
        with Horizontal(id="say"):
            yield Static(f"<{self.to.label}>", id="to", markup=False)
            yield Write(placeholder=WRITE, max_length=agents.LIMIT, compact=True, id="write")

    def on_mount(self) -> None:
        self.border_title = TITLE
        # Kept at the bottom as messages come, as a chat is, until you scroll up, and again
        # once you're back down at the bottom.
        self.query_one("#said", VerticalScroll).anchor()

    def show(self, about: About) -> None:
        """Show only the messages to do with `about`, or all of them."""
        if about == self.about:
            return
        self.about = about
        self._narrowed()

    def only_yours(self, yours: bool) -> None:
        """Show only the messages to or from you, of those to do with whose are, or all."""
        if yours == self.yours:
            return
        self.yours = yours
        self._narrowed()

    def _narrowed(self) -> None:
        about = self.about
        if self.yours:
            title = TITLE_YOURS if about.everybody else TITLE_YOURS_OF.format(about.label)
        else:
            title = TITLE if about.everybody else TITLE_OF.format(about.label)
        self.border_title = title
        for none in self.query("#none-yet").results(Static):
            none.update(self._none())  # it says whose there are none of
        self.again()
        self.query_one("#said", VerticalScroll).scroll_end(animate=False)

    def gist(self, gists: bool) -> None:
        """Show the messages Claude has put in a line or two that way, or as written."""
        if gists == self.gists:
            return
        self.gists = gists
        for line in self.query(MessageLine):
            line.gist = gists
            line.again()

    def _shows(self, said: Said) -> bool:
        return self.about.heard(said) and (said.yours or not self.yours)

    def again(self) -> None:
        """Have the messages that are showing be the ones to do with whose are: one more
        environment may have been given one since."""
        for line in self.query(MessageLine):
            line.display = self._shows(line.said)
        self._none_yet()

    def _none_yet(self) -> None:
        """Say there are none, while there are none showing, and not once there are."""
        scroll = self.query_one("#said", VerticalScroll)
        some = any(line.display for line in scroll.query(MessageLine))
        if some:
            scroll.query("#none-yet").remove()
        elif not scroll.query("#none-yet"):
            none = Static(self._none(), id="none-yet", markup=False)
            if scroll.children:
                scroll.mount(none, before=0)
            else:
                scroll.mount(none)

    def _none(self) -> str:
        label = self.about.label
        if self.yours:
            return NONE_YOURS if self.about.everybody else NONE_YOURS_OF.format(label)
        return NONE_YET if self.about.everybody else NONE_OF.format(label)

    def add(self, said: Said, heard: Heard) -> None:
        """Show a message `heard` has just taken in, where it falls among the others, if
        it's to do with whose are showing."""
        scroll = self.query_one("#said", VerticalScroll)
        lines = {id(line.said): line for line in self.query(MessageLine)}
        for line in lines.values():
            if not any(line.said is each for each in heard.said):
                line.remove()  # it's older than what's kept
        after = heard.said[heard.said.index(said) + 1 :]
        following = next((lines[id(each)] for each in after if id(each) in lines), None)
        line = MessageLine(said, self.gists)
        line.display = self._shows(said)
        scroll.mount(line, before=following)
        self._none_yet()

    def clear(self) -> None:
        """Take every message away, leaving what's shown while there are none."""
        scroll = self.query_one("#said", VerticalScroll)
        scroll.query(MessageLine).remove()
        self._none_yet()

    @property
    def writing(self) -> bool:
        """Whether what you type is going on the line a message is written on."""
        return self.query_one(Write).has_focus

    def write(self) -> None:
        """Put what's typed next on the line a message is written on."""
        self.query_one(Write).focus()

    def choose(self, choice: Choice | None) -> None:
        """Have what's written next go to `choice`. None leaves it going where it was."""
        if choice is not None:
            self.to = choice
            self.query_one("#to", Static).update(f"<{choice.label}>")

    def on_descendant_focus(self) -> None:
        self.query_one("#to").add_class("-on")

    def on_descendant_blur(self) -> None:
        self.query_one("#to").remove_class("-on")

    @on(Input.Submitted)
    def _sent(self, event: Input.Submitted) -> None:
        event.stop()
        if said := event.value.strip():
            self.post_message(self.Sent(self.to.to, said))
            event.input.value = ""
