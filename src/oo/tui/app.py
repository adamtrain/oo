"""The full-screen list: your environments, kept up to date, with a key for each thing you'd do."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, ClassVar

from rich.style import Style
from rich.text import Text
from textual import on
from textual.actions import SkipAction
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.color import Color
from textual.containers import Container, Horizontal
from textual.coordinate import Coordinate
from textual.message import Message
from textual.notifications import SeverityLevel
from textual.screen import Screen
from textual.theme import Theme
from textual.timer import Timer
from textual.widgets import DataTable, Static

from .. import (
    agents,
    attention,
    claude,
    gist,
    github,
    judge,
    ona,
    prompts,
    render,
    ssh,
    stacks,
    store,
    tmux,
    zippy,
)
from ..buildkite import Keeper, Kept
from ..cli import ACTIVE
from ..envs import Env, branch_prefix, by_branch, clean_group, matches
from ..github import BranchStatus, GitHubError, NoGh, PullRequest
from ..groups import fitted
from ..groups import move as move_groups
from ..ona import OnaError
from ..pet import EATING, HAPPY, LOVED, MEAL, Pet, hatch
from ..store import Groups, Ran, Settings
from . import clipboard, footer, help, links, oocp, ops, pr
from .asleep import AsleepScreen, ShutDownScreen, Stake
from .details import DetailsScreen
from .help import HelpScreen
from .library import BACKGROUND, COPY, DESKTOP, RUN, Chosen, LibraryScreen
from .modals import (
    Aim,
    ConfirmScreen,
    GitHubScreen,
    GroupScreen,
    LogScreen,
    NameScreen,
    OpenScreen,
    SettingsScreen,
    everyone,
)
from .new import NewScreen
from .oocp import (
    About,
    Choice,
    Done,
    Heard,
    MessageLine,
    Messages,
    Said,
    To,
    ToScreen,
    about,
    abouts,
    recipients,
)
from .pet import FRAME, NEWS, PetBox, PetScreen
from .pet import TALL as PET_TALL
from .pet import WIDE as PET_WIDE
from .results import ResultsScreen
from .syncs import GITHUB, ONA, ZIPPY, Syncs
from .terminal import TerminalScreen
from .writing import tilde

# Seconds between asking Ona for the list, and between asking GitHub about its branches.
# GitHub is asked no more often than that of oo's own accord, since it's been known to
# struggle: only r asks it sooner, and the minute starts again from then. A turn that comes
# round while the last is still going is skipped.
REFRESH = 10.0
GITHUB_EVERY = 60.0
# Seconds between looks at whether GitHub's turn has come, and at how long it's been since
# a sync that's behind last worked, which the corner under the list counts up.
TICK = 1.0
# How often oo forgets what it keeps that nothing wants any more, and how many lines of what
# it's done it goes on holding.
SWEEP_EVERY = 15 * 60.0
HISTORY = 2000
# How long the gist of a message is kept for, once it's been sent.
GISTS_FOR = timedelta(days=30)
# How long before oo opened a message can have been sent and still count as sent while it
# was open, for the clocks of two machines never quite agree.
RECENT = timedelta(seconds=30)
# How much of what a session writes to you comes up as a notification, in characters.
TOLD = 240
# Seconds between the keeper's own looks at whether bk needs signing in anywhere, and how old
# the list on screen can get before it asks Ona what's running for itself.
KEEP_EVERY = REFRESH
STALE_AFTER = 2 * REFRESH
# Seconds a session can be missing from an environment that goes on running before oo takes
# it to have ended by itself, and not with an environment that's on its way down.
GONE_AFTER = 60.0
# How many times oo tries to start an environment's sessions again, how long it waits
# between tries, and how long each gets.
REVIVE_TRIES, REVIVE_IN = 3, 5.0

# What turns at the end of the strip while something's under way, and how fast.
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
SPIN_EVERY = 0.1
# The fewest lines the list has while the messages under it are showing.
LIST_LEAST = 3
# How long your pet goes on eating, or being fussed over, and how wide the list has to be
# for it to have room in its lower right corner.
TREAT_FOR = 4.0
PET_ROOM = 90

FLAG = "▲"
# What follows main in the list for an environment made this recently. It's on main for being
# only just made, and may be off it already: Ona is a while saying where a new one has gone.
NEW, NEW_FOR = " (new)", timedelta(minutes=5)
# What the PR column says for a branch that has no pull request.
NO_PR = "-"
# What the key of a group's heading in the list starts with, ahead of the group's name.
GROUP = "group:"
# What can be changed about how a pull request merges: it's to merge once it can, or isn't
# any more, or it comes out of GitHub's merge queue. Merging once it can is GitHub doing it
# itself, or where the merge queue isn't GitHub's own, the queue's box on it being ticked.
ON, OFF, OUT = "on", "off", "out"
# Seconds after oo updates the branch of a pull request that had the merge queue's box ticked
# in which it ticks the box again, if the queue unticks it for the new commit.
RETICK_FOR = 5 * 60.0
# Seconds a stack has to look the same before oo takes what's merged out of it, and how many
# times it tries that with each before leaving it be until oo next opens.
SETTLE_FOR = 45.0
UNSTACK_TRIES = 3
# How a stack looked, and since when, on the monotonic clock.
StackSeen = tuple[tuple[stacks.Layer, ...], float]
# Two pull requests oo remembers as stacked: the upper's address, then the number of the one
# that's open and of the one that's merged.
Tie = tuple[str, int, int]
# The columns a narrow pane does without, in the order they go.
SPARE = ("Agents", "Attention", "PR attention", "Review", "Active", "CI", "Changes")
# What the columns whose headings aren't their names are headed. The divider has what's
# about an environment to its left, and what's about a pull request to its right.
LABELS = {"flag": "", "divider": "", "PR attention": "Attention"}
# What the divider is on an environment's own row, an arm from it to its pull request, and
# with no line down, so as not to look bound to the next.
ALONE = "──"
# What the divider is on a stack's rows, bracketing them: on the first, the ones between and
# the last. A row past the stack's pull requests, with only an environment, has no arm.
OPENS, AMID, CLOSES = "┌─", "├─", "└─"
ARMLESS, ARMLESS_CLOSES = "│", "└"
# What marks a pull request in a stack as the one an environment's branch is on.
OWN = " ◂"
# What joins an environment to the heading of the group it's under: all but the last, and the last.
BRANCH, LAST = "├─ ", "└─ "


def listed(pulls: Iterable[stacks.Layer | int]) -> str:
    """Pull requests by number, as they're said: `#5`, `#5 and #7`, or `#5, #7 and #9`."""
    said = [f"#{pull if isinstance(pull, int) else pull.number}" for pull in pulls]
    return " and ".join([", ".join(said[:-1]), said[-1]] if len(said) > 1 else said)


def ssh_command(env: Env) -> list[str]:
    """The command that connects to `env`. ona starts it first if it's stopped, and says so."""
    return ["ona", "environment", "ssh", env.id]


class EnvTable(DataTable):
    """The list itself. Enter is its own key, so this is where the footer learns what it does.

    Environments on one stack of pull requests share rows: theirs down the left, a row
    each, and the stack's pull requests down the right. The cursor is on one environment
    all the same. It covers that environment's cells and its own pull request's, and the
    rest of the stack's more faintly. It never stops on a row with no environment.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("enter", "select_cursor", show=False)]

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.split: int | None = None  # the divider's column, past which is a pull request's
        self.owns: dict[int, int] = {}  # each environment's row in a stack, to its own's
        self.spans: dict[int, range] = {}  # each row in a stack, to the stack's rows
        self.lands: dict[int, int] = {}  # each row with no environment, to the one it stands for

    def lay_out(
        self,
        split: int | None,
        owns: dict[int, int],
        spans: dict[int, range],
        lands: dict[int, int],
    ) -> None:
        """Say how the rows go together, as `draw` has laid them out."""
        if (split, owns, spans, lands) != (self.split, self.owns, self.spans, self.lands):
            self.split, self.owns, self.spans, self.lands = split, owns, spans, lands
            self._clear_caches()
            self.refresh()

    def _should_highlight(
        self, cursor: Coordinate, target_cell: Coordinate, type_of_cursor: Any
    ) -> bool:
        own = self.owns.get(cursor.row)
        if type_of_cursor != "row" or own is None or self.split is None:
            return super()._should_highlight(cursor, target_cell, type_of_cursor)
        row, column = target_cell
        return row == (cursor.row if column <= self.split else own)

    def _render_cell(
        self,
        row_index: int,
        column_index: int,
        base_style: Style,
        width: int,
        cursor: bool = False,
        hover: bool = False,
    ) -> Any:
        rows = self.spans.get(self.cursor_row)
        right = self.split is not None and column_index > self.split
        if rows and right and not cursor and row_index in rows and self.cursor_row in self.owns:
            base_style = base_style + self._faint()
        return super()._render_cell(row_index, column_index, base_style, width, cursor, hover)

    def _faint(self) -> Style:
        """The cursor's colour, most of the way back to the table's."""
        under = self.background_colors[1]
        cursor = self.get_component_rich_style("datatable--cursor").bgcolor
        if cursor is None:
            return Style()
        return Style(bgcolor=Color.from_rich_color(cursor).blend(under, 0.65).rich_color)

    def watch_cursor_coordinate(
        self, old_coordinate: Coordinate, new_coordinate: Coordinate
    ) -> None:
        to = self.lands.get(new_coordinate.row)
        if to is not None and to < self.row_count and to not in self.lands:
            self.cursor_coordinate = Coordinate(to, new_coordinate.column)
            return
        super().watch_cursor_coordinate(old_coordinate, new_coordinate)
        if self.spans:
            self.refresh()  # more rows than the two the cursor moved between

    def _step(self, by: int) -> None:
        row = self.cursor_row + by
        while row in self.lands:
            row += by
        if 0 <= row < self.row_count:
            self._set_hover_cursor(False)
            self.cursor_coordinate = Coordinate(row, self.cursor_column)
            if row in self.spans:
                self.call_after_refresh(self._show_stack, row)

    def _show_stack(self, row: int) -> None:
        """Scroll the stack the environment on `row` is on into view, where there's room."""
        if (rows := self.spans.get(row)) and rows[-1] < self.row_count:
            whole = self._get_row_region(row).union(self._get_row_region(rows[-1]))
            self.scroll_to_region(
                whole, animate=False, spacing=self._get_fixed_offset(), force=True
            )
            self._scroll_cursor_into_view()

    def action_cursor_up(self) -> None:
        if self.lands and self.show_cursor and self.cursor_type == "row":
            self._step(-1)
        else:
            super().action_cursor_up()

    def action_cursor_down(self) -> None:
        if self.lands and self.show_cursor and self.cursor_type == "row":
            self._step(1)
        else:
            super().action_cursor_down()


class Tended(Message):
    """What the keeper did in a round, on its way to the screen."""

    def __init__(self, kept: Kept):
        super().__init__()
        self.kept = kept


class _Say:
    """Turns what an operation reports into lines in the list's log, from whatever thread."""

    def __init__(self, screen: FleetScreen):
        self.screen = screen

    def ok(self, message: str, note: str = "") -> None:
        self.screen.on_ui(self.screen.log_line, render.success_line(message, note))

    def warn(self, message: str, detail: str | None = None) -> None:
        self.screen.on_ui(self.screen.log_line, render.warning_line(message), detail)
        self.screen.on_ui(self.screen.toast, message, "warning")

    def fail(self, message: str, detail: str | None = None) -> None:
        self.screen.on_ui(self.screen.log_line, render.error_line(message), detail)
        self.screen.on_ui(self.screen.toast, message, "error")

    def doing(self, message: str, seconds: float | None = None) -> None:
        self.screen.on_ui(self.screen.show_working, message, seconds)


class FleetScreen(Screen[None]):
    # The line along the bottom names the ones that apply where the cursor is, and ? lists
    # them all.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("o", "open", show=False),
        Binding("l", "library", show=False),
        Binding("b", "results", show=False),
        Binding("s", "start_stop", show=False),
        Binding("d", "delete", show=False),
        Binding("n", "new", show=False),
        Binding("g", "github", show=False),
        Binding("G", "group", show=False),
        Binding("comma", "settings", show=False),
        Binding("question_mark", "help", show=False),
        Binding("L", "log", show=False),
        Binding("C", "clear", show=False),
        Binding("m", "write", show=False),
        Binding("M", "messages", show=False),
        Binding("y", "yours", show=False),
        Binding("w", "gists", show=False),
        Binding("h", "merged", show=False),
        Binding("r", "reload", show=False),
        Binding("S", "shut_down", show=False),
        Binding("p", "pet", show=False),
        Binding("q", "leave", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.envs: list[Env] = []
        self.github: dict[str, BranchStatus] | None = None  # None until GitHub has answered
        # That as the list shows it: without the merged ones in stacks, if they're hidden.
        self._shows: Mapping[str, BranchStatus] = {}
        self.say = _Say(self)
        self.settings = Settings.load()
        # Read off the environments' names on Ona, each time Ona lists them.
        self.groups = Groups()
        self.keeper = Keeper()
        self.keeper.off = not self.settings.keep_bk
        self.threads: list[threading.Thread] = []
        # What's been sent to the background, oldest first, here and in earlier sittings.
        self.ran: list[Ran] = store.load_ran()
        self._home = threading.get_ident()
        self.keeping: threading.Thread | None = None  # what keeps bk signed in, when it's on
        self._nudge = threading.Event()  # set to have the keeper look now
        self._leaving = threading.Event()
        self._listed = 0.0  # when Ona last gave us the list, on the monotonic clock
        self._loading = False
        self._load_began = 0.0  # when Ona was last asked for the list, on the monotonic clock
        self._again = False  # whether to ask again once what's being asked has answered
        self._asking: dict[str, None] = {}  # who's being asked just now: Ona, GitHub or Zippy
        self._spinner: Timer | None = None
        self._frame = 0
        self._answered = False  # whether Ona has ever given us the list
        self._problem = ""  # why the list couldn't be refreshed, while it can't
        self._no_gh = False
        # When GitHub is next to be asked, on the monotonic clock, and whether it's being
        # asked now. Then when each kind of sync last worked, for once one hasn't.
        self._github_due = 0.0
        self._github_going = False
        self._github_problem = ""
        self.syncs = Syncs()
        self._headings: list[str] = []
        self._shown: list[str] = []  # the IDs in the table, top to bottom
        # What each row stands for: an environment's ID, or a group's heading. A row of a
        # stack with no environment stands for the one the cursor goes to from it.
        self._stands: list[str] = []
        # The row a message you write was last aimed at by the cursor, so it's aimed again
        # only once the cursor moves, and a pick with tab stays until then.
        self._writing_to: str | None = None
        self._bk_warned: set[str] = set()
        # Everything oo has said it did, a line each, oldest first. L shows the lot.
        self.history: list[Done | Said] = []
        # What the agents in your environments have sent each other, as the watches tell it.
        self.heard = Heard()
        # When you last cleared them. Every message from before then is deleted in each
        # environment as it's watched, and kept out of the list until it's gone.
        self.cleared = store.load_cleared()
        if self.cleared:
            self.heard.clear(self.cleared)
        self._opened = datetime.now(UTC)
        self._working: Text | None = None  # what's under way just now, if anything is
        self._deleting: set[str] = set()  # the environments you've had oo delete, till they go
        # The pull requests you've said to leave out when oo updates branches of its own
        # accord, by address. Then the commit each one's branch was last updated from, and
        # how many times running oo has updated each without being asked.
        self.manual: set[str] = store.load_manual()
        # What each pull request seen in a stack was stacked on, by address, until it's done.
        self.stacked: dict[str, str] = store.load_stacked()
        self._updated: dict[str, str] = {}
        # The commit of its base that each one's branch already had all of, when GitHub
        # said there was nothing to update it with: it's updated once its base moves on.
        self._caught_up: dict[str, str] = {}
        # What you've changed about a pull request's merging, by address, and when: an
        # answer GitHub was asked for before then doesn't know of it.
        self._ours: dict[str, tuple[float, dict[str, Any]]] = {}
        self._tries: dict[str, int] = {}
        # The pull requests that had the merge queue's box ticked when oo updated their
        # branches, by address: the commit each was at then, the one it's been at since,
        # once GitHub has said, and when that was. A queue that isn't GitHub's lets go of
        # one that's pushed to, and oo ticks its box again.
        self._reticks: dict[str, tuple[str, str, float]] = {}
        # The pull requests whose box you've unticked, by address, and when: such a queue
        # is a while letting go of one, and its doing so then isn't news.
        self._let_go: dict[str, float] = {}
        # The stacks with something merged to take out of them, by repository and number,
        # each with how it looks and since when: it's only touched once it's settled. Then
        # how many times that has failed for each, and whether it's being seen to now.
        self._stacks_seen: dict[tuple[stacks.Repo, int], StackSeen] = {}
        self._stacks_failed: dict[tuple[stacks.Repo, int], int] = {}
        self._unstacking = False
        # The comments programs have left that are with Claude to be judged just now, by ID.
        self._judging: set[str] = set()
        self._judge_warned = False
        # The messages waiting on Claude for their gist, by their key, and whether some are
        # with it now. Once it can't be asked, the rest are read as they were written.
        self._ungisted: dict[str, list[Said]] = {}
        # Every name each environment has gone by while oo's been open, for the ID of the
        # environment a message from it under an old one is from.
        self._went_by: dict[str, str] = {}
        self._gisting = False
        self._gist_warned = False
        self._swept: float | None = None  # when oo last forgot what nothing wants, if it has
        # The watch kept on the Claude Code sessions of each running environment, by its ID.
        self._watches: dict[str, tmux.Watch] = {}
        # The sessions last heard running in each environment, by its ID, kept between runs:
        # one that Ona has started since has lost them, and they're started again. Then when
        # each one that a listing has since lacked was first missed, the ones you've ended,
        # the environments whose sessions are being started again, and the ones where that
        # couldn't be done.
        self.left: dict[str, store.Left] = store.load_left()
        self._missed: dict[tuple[str, str], float] = {}
        self._ended: set[tuple[str, str]] = set()
        self._reviving: set[str] = set()
        self._unrevived: set[str] = set()
        self.ssh_setup = threading.Lock()
        # What was stopped when you shut down for the day, while oo is shut down. Until
        # you start up again it asks nothing of Ona, GitHub or any environment.
        self.asleep: store.Asleep | None = store.load_asleep()
        # Your pet, while you keep one. Then what it's in the middle of, eating or being
        # fussed over, with when that's over on the monotonic clock, and what it had grown
        # into when last shown, for news of its growing.
        self.pet: Pet | None = None
        self._treat: tuple[str, float] = ("", 0.0)
        self._pet_stage: str | None = None
        self._flagged = 0  # how many environments in the list want a look

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static("", id="strip")
            yield Static("", id="asking")
        with Container(id="listing"):
            yield EnvTable(id="envs", cursor_type="row")
            box = PetBox(id="pet")
            box.display = False
            yield box
        messages = Messages(id="mail")
        messages.display = self.settings.messages
        messages.gists = self.settings.gists
        yield messages
        yield Static("", id="detail")
        yield Static("", id="hints")

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self.query_one(EnvTable).focus()
        self._spinner = self.set_interval(SPIN_EVERY, self._spin, pause=True)
        self.reload()
        self.set_interval(REFRESH, self._refresh)
        self.set_interval(TICK, self._tick)
        if self.settings.pet:
            # One whose file has gone, or can't be read, is a new egg.
            self.pet = store.load_pet() or hatch(datetime.now(UTC))
            store.save_pet(self.pet)
        self.show_pet()
        self.set_interval(FRAME, self.show_pet)
        self.keeping = threading.Thread(target=self._keep, daemon=True)
        self.keeping.start()
        if self.asleep is not None:
            # It was shut down when it was last closed, and still is.
            self.app.push_screen(AsleepScreen(self, self.asleep))

    def on_unmount(self) -> None:
        self._leaving.set()
        self._nudge.set()
        for watch in self._watches.values():
            watch.stop()

    # Threads: everything that waits on ona, gh, bk or ssh runs off to one side, and comes
    # back through `on_ui` to touch the screen.

    def spawn(self, work: Callable[[], None]) -> None:
        """Run `work` in the background. It dies with oo, rather than keeping it from quitting."""
        thread = threading.Thread(target=work, daemon=True)
        self.threads = [t for t in self.threads if t.is_alive()] + [thread]
        thread.start()

    def on_ui(self, callback: Callable[..., Any], *args: Any) -> None:
        """Call `callback` where it's safe to touch the screen, from whatever thread this is."""
        if threading.get_ident() == self._home:
            callback(*args)
            return
        # It fails once oo is on its way out, when there's no screen left to touch.
        with contextlib.suppress(Exception):
            self.app.call_from_thread(callback, *args)

    def job(self, work: Callable[[], Any], then: Callable[[Any], None] | None = None) -> None:
        """Do `work` in the background, report how it went, and hand what it made to `then`."""

        def run() -> None:
            try:
                made = work()
            except ops.ERRORS as e:
                self.say.fail(*ops.problem(e))
                return
            except ops.Failed as e:
                self.say.fail(str(e), e.detail)
                return
            except Exception as e:
                self.say.fail("Something went wrong in oo itself.", repr(e))
                return
            finally:
                self.say.doing("")
                self.on_ui(self.reload)
            if then:
                self.on_ui(then, made)

        self.spawn(run)

    # Keeping the list up to date.

    def reload(self) -> None:
        if not self._loading and self.asleep is None:
            self._loading = True
            self._load_began = time.monotonic()
            self.spawn(self._load)

    def action_reload(self) -> None:
        """Ask Ona and GitHub again now, with GitHub's next turn a minute from now."""
        self._list_again()
        self._sync_github(at_once=True)

    def _list_again(self) -> None:
        """Ask Ona again now. If it's being asked already, that may be with what's since
        changed, so it's asked once more when it's done."""
        self._again = self._loading
        self._unrevived.clear()  # sessions that couldn't be started again are tried again
        self.reload()

    def _catch_up(self) -> None:
        if self._again:
            self._again = False
            self.reload()

    def _watch_sessions(self) -> None:
        """Keep a watch on the Claude Code sessions of each running environment, and no other.

        That's how sessions an earlier oo left running show up in this one, and how the list
        hears what each session's hooks say, as they say it. A watch that has ended, because
        the connection dropped or couldn't be made, is started again the next time Ona
        answers.
        """
        running = {env.id: env for env in self.envs if env.running}
        for env_id in [env_id for env_id in self._watches if env_id not in running]:
            self._watches.pop(env_id).stop()
            self.oo.found.pop(env_id, None)  # its sessions ended when it stopped
            if details := self.oo.details.get(env_id):
                details.lose_kept()
        for env_id, env in running.items():
            if env_id not in self._watches:
                watch = self._watches[env_id] = tmux.Watch(env_id, self.cleared)
                # It's there for as long as the environment runs, so it isn't one of the
                # threads the list is waiting to hear back from.
                threading.Thread(target=self._watch, args=(env, watch), daemon=True).start()

    def _watch(self, env: Env, watch: tmux.Watch) -> None:
        """Pass on what a watch says for as long as it lasts. Runs off to one side."""
        try:
            with self.ssh_setup:
                ops.ensure_ssh(env.id)
            for found in watch.listings(partial(self.on_ui, self.message_heard, env.id)):
                self.on_ui(self.sessions_heard, env, found)
        except ops.ERRORS:
            pass  # what was known about it stands
        finally:
            self.on_ui(self._watch_over, env.id, watch)

    # What agents send each other, which Claude puts in a line or two for the messages
    # under the list and the log. Until it has, they show the start of what was written.

    def _gist_some(self) -> None:
        """Have Claude give the newest messages waiting their gist, off to one side, if it
        isn't already busy with some and they're to be shown that way."""
        if self._gisting or not self._ungisted or not self.settings.gists:
            return
        newest = sorted(self._ungisted.items(), key=lambda each: each[1][-1].when)
        due = [(k, s[0].by, s[0].to, s[0].body) for k, s in newest[-gist.AT_ONCE :]]
        self._gisting = True
        self.spawn(partial(self._gist, due))

    def _gist(self, due: list[tuple[str, str, str, str]]) -> None:
        """Ask Claude. Runs off to one side."""
        try:
            found = gist.gist(due)
        except gist.GistError as e:
            self.on_ui(self._gist_failed, str(e))
            return
        self.on_ui(self._gisted, {k for k, *_ in due}, found)

    def _gist_failed(self, why: str) -> None:
        self._gisting = False
        self._ungisted.clear()
        if not self._gist_warned:  # once a sitting is enough
            self._gist_warned = True
            said = "Couldn't have Claude put your agents' messages in a line or two"
            self.log_line(render.warning_line(said), why)

    def _gisted(self, asked: set[str], found: dict[str, str]) -> None:
        """Show each message's gist where it is, keep it, and go on to the next ones. One
        Claude gave none of is read as it was written."""
        self._gisting = False
        changed: list[Said] = []
        for k in asked:
            for said in self._ungisted.pop(k, []):
                if k in found:
                    said.summary = found[k]
                    changed.append(said)
                    self.oo.gists[k] = (said.when.isoformat(), found[k])
        if found:
            store.save_gists(self.oo.gists, gist.ASKED)
        for screen in self.app.screen_stack:
            for line in screen.query(MessageLine):
                if any(line.said is said for said in changed):
                    line.again()
        self._gist_some()

    def _sender(self, named: str) -> str | None:
        """The ID of the environment a message says it's from, as its sender named it: now,
        or since oo opened."""
        found = matches(self.envs, named, branch_prefix())
        return found[0].id if len(found) == 1 else self._went_by.get(named)

    def _names(self, env: Env) -> list[str]:
        """Every name `env` can be called by right now."""
        prefix = branch_prefix()
        named = [agents.address(env, self.envs, prefix), env.branch, env.short_branch(prefix)]
        return [name for name in [*named, env.name or ""] if name]

    def _renamed(self) -> None:
        """Have the messages call each environment what it's called now, and remember what
        it's been called, for one sent under a name it's since dropped."""
        names = self.heard.names
        was = dict(names)
        for env in self.envs:
            names[env.id] = agents.address(env, self.envs, branch_prefix())
            for name in self._names(env):
                self._went_by[name] = env.id
        if names != was:
            for screen in self.app.screen_stack:
                for line in screen.query(MessageLine):
                    line.again()

    def _old_names(self) -> dict[str, list[str]]:
        """What each environment's been called since oo opened, besides what it is now."""
        now = {env.id: set(self._names(env)) for env in self.envs}
        old: dict[str, list[str]] = {}
        for name, env_id in self._went_by.items():
            if name not in now.get(env_id, {name}):
                old.setdefault(env_id, []).append(name)
        return old

    def _about(self) -> About:
        """Whose messages to show under the list: those to do with the environment the
        cursor is on, or every one in the group whose heading it's on."""
        prefix = branch_prefix()
        old = self._old_names()
        if env := self.selected:
            return about(render.names([env]), [env], prefix, *old.get(env.id, []))
        chosen = self._under_cursor()
        if not chosen.startswith(GROUP):
            return About()
        if group := self.selected_group:
            members = [e for e in self.envs if self.groups.of.get(e.id) == group]
            more = [name for e in members for name in old.get(e.id, [])]
            return about(f"the group {group}", members, prefix, group, *more)
        members = [e for e in self.envs if e.id not in self.groups.of]
        more = [name for e in members for name in old.get(e.id, [])]
        return about("environments in no group", members, prefix, *more)

    def _watch_over(self, env_id: str, watch: tmux.Watch) -> None:
        if self._watches.get(env_id) is watch:
            del self._watches[env_id]

    def message_heard(self, env_id: str, mailed: tmux.Mailed) -> None:
        """Take in a message a session in an environment was sent: show it under the list,
        and put it in the log if it was sent while oo was open."""
        env = next((env for env in self.envs if env.id == env_id), None)
        where = agents.address(env, self.envs, branch_prefix()) if env else env_id[:8]
        said = self.heard.take(env_id, where, mailed, self._sender)
        messages = self.query_one(Messages)
        if said is None:
            messages.again()  # it may have been one more copy, given somewhere else
            return
        self._want_gist(said)
        messages.add(said, self.heard)
        if said.when >= self._opened - RECENT:
            self.history.append(said)
            del self.history[:-HISTORY]
            if said.for_you:
                self.toast(" ".join(said.body.split())[:TOLD], title=f"{said.by} to you")

    def _want_gist(self, said: Said) -> None:
        """Give `said` the gist kept for it, or have Claude asked for one, if it wants one.
        Claude's only asked while they're to be shown that way."""
        if said.summary or not gist.wanted(said.by, said.to, said.body):
            return
        found = gist.key(said.said_by, said.said_to, said.body)
        if found in self.oo.gists:
            said.summary = self.oo.gists[found][1]
        elif not self._gist_warned:
            waiting = self._ungisted.setdefault(found, [])
            if not any(each is said for each in waiting):
                waiting.append(said)
            self._gist_some()

    def action_gists(self) -> None:
        """Show what agents send each other that's long as Claude puts it in a line or two,
        or as it was written. It's remembered."""
        self.settings = replace(self.settings, gists=not self.settings.gists)
        self.settings.save()
        if self.settings.gists:
            for said in self.heard.said:  # ones heard while it was off may want theirs
                self._want_gist(said)
        self.query_one(Messages).gist(self.settings.gists)
        way = "as Claude sums them up" if self.settings.gists else "as they were written"
        self.toast(f"Agents' long messages to each other show {way}.")

    def action_merged(self) -> None:
        """Hide the pull requests in stacks that have merged, or show them again. It's
        remembered. It's only what's shown: they're in their stacks all the same."""
        self.settings = replace(self.settings, merged=not self.settings.merged)
        self.settings.save()
        self.draw()
        now = "show again" if self.settings.merged else "are hidden, until you press h again"
        self.toast(f"Merged pull requests in stacks {now}.")

    def action_messages(self) -> None:
        """Put the messages under the list away, or bring them back. It's remembered."""
        self.settings = replace(self.settings, messages=not self.settings.messages)
        self.settings.save()
        messages = self.query_one(Messages)
        if messages.writing:
            self.query_one(EnvTable).focus()
        messages.display = self.settings.messages
        self._place_mail()
        self._keys()

    def action_yours(self) -> None:
        """Show only the messages to or from you under the list, or all of them again,
        showing the messages if they're put away."""
        messages = self.query_one(Messages)
        if not self.settings.messages:
            self.action_messages()
            messages.only_yours(True)
        else:
            messages.only_yours(not messages.yours)

    def _place_mail(self) -> None:
        """Fix where the messages start, two thirds of the way down what the list, the
        messages and the detail under them share, as if the detail were as tall as it gets.
        The detail is as tall as there is to say, so the messages give it what it takes,
        and their top stays put. Put away, they leave the list all of it."""
        listing = self.query_one("#listing")
        if not self.settings.messages:
            listing.styles.height = "1fr"
        else:
            tallest = self.query_one("#detail", Static).styles.max_height
            room = self.size.height - 2  # less the line at the top and the keys at the bottom
            room -= int(tallest.value) if tallest else 0
            listing.styles.height = max(room * 2 // 3, LIST_LEAST)
        self.call_after_refresh(self.show_pet)  # in the corner of the list as it now is

    def action_write(self) -> None:
        """Go to where a message to your agents is written, showing it if it's put away."""
        if not self.settings.messages:
            self.action_messages()
        self.query_one(Messages).write()

    def _called(self, env: Env) -> str:
        return agents.address(env, self.envs, branch_prefix())

    def _aim(self) -> None:
        """Have a message you write go to what the cursor's on: the environment, or every
        one in the group whose heading it's on, or all of them on any other row. Only once
        it's moved onto another row, so what you picked with tab stays until then. While it's
        still going there, what that's called is kept up with."""
        messages = self.query_one(Messages)
        if group := self.selected_group:
            choice = Choice(To(oocp.GROUP, group), f"group {group}", "")
        elif env := self.selected:
            choice = Choice(To(oocp.ENV, env.id), self._called(env), "")
        else:
            choice = Choice(To(), "all", "")
        row = self._under_cursor()
        if row != self._writing_to or messages.to.to == choice.to:
            self._writing_to = row
            messages.choose(choice)

    @on(Messages.Whom)
    def _whom(self) -> None:
        messages = self.query_one(Messages)
        choices = recipients(self.envs, self.oo.found, self._called)
        self.app.push_screen(ToScreen(choices, messages.to.to), messages.choose)

    @on(Messages.Left)
    def _written(self) -> None:
        self.query_one(EnvTable).focus()

    @on(Messages.Sent)
    def _send(self, sent: Messages.Sent) -> None:
        """Send what you wrote to whoever it's for, among the sessions that are running."""
        to = sent.to
        running = [env for env in self.envs if env.running]
        targets, wording, only, command = running, agents.EVERYONE, "", "oo send --all"
        if to.kind == oocp.GROUP:
            targets = [env for env in running if env.group == to.name]
            wording = f"{agents.IN_GROUP}{to.name}"
            command = f"oo send --group {agents.quoted(to.name)}"
        elif to.kind in (oocp.ENV, oocp.SESSION):
            targets = [env for env in running if env.id == to.name]
            where = self._called(targets[0]) if targets else ""
            wording, command = f"{agents.IN}{where}", f"oo send {agents.quoted(where)}"
            if to.kind == oocp.SESSION:
                wording, only, command = agents.YOU, to.session, f"{command} -s {to.session}"
        if not targets:
            none = "Nothing is running" if to.kind == oocp.ALL else "Nothing it's for is running"
            self.say.warn(f"{none}, so there's no session to send your message to.")
            return
        self.job(partial(ops.send, targets, wording, only, sent.said, self.say, f'{command} "…"'))

    def on_descendant_focus(self) -> None:
        self._keys()  # what the keys do depends on whether a message is being written

    def on_descendant_blur(self) -> None:
        self._keys()

    def sessions_heard(self, env: Env, found: list[tmux.Kept]) -> None:
        """Take in what `env` has just said of its sessions, and say so if one newly wants you."""
        if self.asleep is not None:
            return  # the last a watch says as it's hung up, when there's nothing left to tell
        was = self.oo.found.get(env.id, [])
        before = {kept.name: kept.state for kept in was}
        self.oo.found[env.id] = found
        self._remember(env.id)
        details = self.oo.details.get(env.id)
        for kept in found:
            newly = kept.state == tmux.WAITING and before.get(kept.name) != tmux.WAITING
            if newly and not (details and details.in_kept(kept.name)):
                self.toast(f"{kept.label} wants you in {render.names([env])}.", "warning")
        if details:
            details.take(found)
        # Most looks find nothing new, and the list needn't be drawn again for those.
        if [(k.name, k.label, k.state) for k in found] != [(k.name, k.label, k.state) for k in was]:
            self.draw()

    def session_gone(self, env: Env, name: str, for_good: bool = False) -> None:
        """A session in `env` has ended, so it has nothing more to say.

        `for_good` is that it was ended on purpose: you ended it, or Claude Code exited. It
        isn't one to start again, then. One that went any other way may have gone with its
        environment, which is known once the environment has gone on running without it.
        """
        found = self.oo.found.get(env.id, [])
        self.oo.found[env.id] = [kept for kept in found if kept.name != name]
        if for_good:
            self._ended.add((env.id, name))
            self._missed.pop((env.id, name), None)
            left = self.left.get(env.id)
            if left and any(kept.name == name for kept in left.sessions):
                left.sessions = [kept for kept in left.sessions if kept.name != name]
                if not left.sessions:
                    del self.left[env.id]
                store.save_left(self.left)
        self.draw()

    # Sessions that outlive their environment being stopped: what each environment had is
    # kept, and started again once Ona has started the environment since.

    def _remember(self, env_id: str) -> None:
        """Keep what an environment last said of its sessions, for when it's next started,
        and start again the ones it lost by being stopped since they were kept."""
        env = next((e for e in self.envs if e.id == env_id), None)
        heard = env_id in self.oo.found and env_id not in self._reviving
        if env is None or not env.running or not heard or self.asleep is not None:
            return
        found = self.oo.found[env_id]
        there = {kept.name for kept in found}
        left = self.left.get(env_id)
        was = left.sessions if left else []
        if left and left.started and env.started and left.started != env.started:
            # Ona has started it since, so what it had then and hasn't now went with the stop.
            if lost := [kept for kept in was if kept.name not in there]:
                self._bring_back(env, lost)
                return
            was = []
        now = time.monotonic()
        sessions = [
            replace(kept, created=None) for kept in found if (env_id, kept.name) not in self._ended
        ]
        for kept in was:
            if kept.name in there:
                self._missed.pop((env_id, kept.name), None)
            elif (env_id, kept.name) not in self._ended:
                # It may only be that its environment is stopping, so it's kept for now.
                self._missed.setdefault((env_id, kept.name), now)
                sessions.append(kept)
        # One you ended is still listed until it's gone, and is then nothing to remember.
        self._ended = {(e, name) for e, name in self._ended if e != env_id or name in there}
        self._leave(env, sessions)

    def _leave(self, env: Env, sessions: list[tmux.Kept]) -> None:
        """Keep `sessions` as what `env` has had running since Ona last started it."""
        sessions = sorted(sessions, key=lambda kept: (tmux.number(kept.name), kept.name))
        left = store.Left(env.started, sessions) if sessions else None
        if left != self.left.get(env.id):
            if left:
                self.left[env.id] = left
            else:
                del self.left[env.id]
            store.save_left(self.left)

    def _settle_sessions(self) -> None:
        """Ona has answered: forget the sessions that ended by themselves, and see to each
        environment that has sessions to start again."""
        running = {env.id for env in self.envs if env.running}
        # One missed in an environment that isn't running went with it, and is to come back.
        self._missed = {key: at for key, at in self._missed.items() if key[0] in running}
        now = time.monotonic()
        for key, at in list(self._missed.items()):
            if now - at >= GONE_AFTER and key[0] in self._watches:
                # Its environment has gone on running without it, and is still being heard.
                del self._missed[key]
                self._ended.add(key)
        for env_id in list(self.oo.found):
            self._remember(env_id)

    def _bring_back(self, env: Env, lost: list[tmux.Kept]) -> None:
        """Start again, in the background, the sessions `env` lost when it was stopped."""
        if env.id in self._unrevived:
            return  # it couldn't be done, and r asks again
        self._reviving.add(env.id)
        self._missed = {key: at for key, at in self._missed.items() if key[0] != env.id}
        self.spawn(partial(self._revive, env, lost))
        self.draw()

    def _revive(self, env: Env, lost: list[tmux.Kept]) -> None:
        """Start them again, each where it left off. Runs off to one side.

        One that was in the middle of a turn is told that it was interrupted, and carries
        on. One with no conversation on record can't be started again.
        """
        again = [(kept, tmux.STOPPED if kept.cut else "") for kept in lost if kept.session]
        found: list[tmux.Kept] | None = None
        try:
            if again:
                with self.ssh_setup:
                    ops.ensure_ssh(env.id)
            for attempt in range(REVIVE_TRIES if again else 0):
                try:
                    found = tmux.revive(env.id, env.checkout, again)
                    break
                except ssh.SshError:
                    # One that's only just started can take a moment to reach.
                    if attempt == REVIVE_TRIES - 1:
                        raise
                    time.sleep(REVIVE_IN)
        except ops.ERRORS as e:
            self.on_ui(self._not_revived, env, " ".join(part for part in ops.problem(e) if part))
            return
        self.on_ui(self._revived, env, lost, found)

    def _not_revived(self, env: Env, why: str) -> None:
        """They're still kept, to be tried again: by r, or the next time oo is opened."""
        self._reviving.discard(env.id)
        self._unrevived.add(env.id)
        said = f"Couldn't bring back the sessions in {render.names([env])}."
        self.log_line(render.warning_line(said), why)
        self.toast(f"{said} r tries again.", "warning")
        self.draw()

    def _revived(self, env: Env, lost: list[tmux.Kept], found: list[tmux.Kept] | None) -> None:
        """What could be started again of `env`'s sessions has been, and oo says what was.

        What it has running now is what's kept of it, so one that didn't come back isn't
        tried again.
        """
        self._reviving.discard(env.id)
        if self.asleep is not None:
            return  # oo has shut down since, which ended them again and kept them itself
        running = {
            kept.name for kept in (self.oo.found.get(env.id, []) if found is None else found)
        }
        back = [kept for kept in lost if kept.name in running]
        told = [kept.label for kept in back if kept.cut]
        missing = [kept.label for kept in lost if kept.name not in running]
        where = render.names([env])
        if back:
            count = f"{len(back)} session{'' if len(back) == 1 else 's'}"
            note = (
                f"{' and '.join(told)} {'was' if len(told) == 1 else 'were'} in the middle of "
                "a turn, and told to carry on"
            ) * bool(told)
            self.log_line(render.success_line(f"Brought back {count} in {where}", note))
            self.toast(
                f"Brought back {count} in {where}."
                + (f" {note[0].upper()}{note[1:]}." * bool(note))
            )
        if missing:
            said = f"{', '.join(missing)} didn't come back in {where}."
            self.log_line(render.warning_line(said))
            self.toast(said, "warning")
        if found is None:
            self._leave(
                env, [replace(kept, created=None) for kept in self.oo.found.get(env.id, [])]
            )
            self.draw()
        else:
            self._leave(env, [replace(kept, created=None) for kept in found])
            self.sessions_heard(env, found)
            self.draw()

    def _load(self) -> None:
        try:
            self.on_ui(self.asking, ONA)
            try:
                envs = by_branch(ona.list_envs(timeout=30))
            except OnaError as e:
                self.on_ui(self._load_failed, *ops.problem(e))
                return
            # The groups an earlier oo kept on this machine go into their names on Ona.
            envs, moved, problems = move_groups(envs)
            if moved or problems:
                self.on_ui(self._groups_moved, moved, problems)
            self.on_ui(self._loaded, envs)
        finally:
            # Said before the next round can start, so that it can't unsay that one's.
            self.on_ui(self.asking, ONA, False)
            self._loading = False
            self.on_ui(self._catch_up)

    def asking(self, who: str, on: bool = True) -> None:
        """Say at the end of the strip that `who` is being synced, or with `on` false that
        it isn't any more."""
        if on:
            self._asking[who] = None
        else:
            self._asking.pop(who, None)
        self._busy()

    def show_working(self, message: str, seconds: float | None = None) -> None:
        """Say at the end of the strip what's under way, or with "" that nothing is.

        It shows in place of who's being asked, which happens every few seconds regardless.
        """
        self._working = render.working(message, seconds) if message else None
        self._busy()

    def _busy(self) -> None:
        if self._spinner:
            (self._spinner.resume if self._working or self._asking else self._spinner.pause)()
        self._show_busy()

    def _spin(self) -> None:
        self._frame += 1
        self._show_busy()

    def _show_busy(self) -> None:
        said = Text()
        if self._working or self._asking:
            said = Text(f"{SPINNER[self._frame % len(SPINNER)]} ", style=render.ACCENT)
            syncing = Text(f"syncing {', '.join(self._asking)}", style=render.FAINT)
            said.append_text(self._working or syncing)
        self.query_one("#asking", Static).update(said)

    def _refresh(self) -> None:
        """Ask Ona for the list again, as it's time to. If it's been asked since its last
        turn and not answered yet, this one is skipped, and Ona is behind till it answers.
        Asked since it was last oo's turn, after you did something, it stands for this one."""
        waited = time.monotonic() - self._load_began
        if self._loading and self.asleep is None and waited >= REFRESH:
            self.syncs.missed(ONA)
            self.show_corner()
        self.reload()

    def _tick(self) -> None:
        self._sync_github()
        if self.syncs.behind:
            self.show_corner()  # counting up how long it's been

    def _sync_github(self, at_once: bool = False) -> None:
        """Ask GitHub about the branches, if it's time: once Ona has listed them, and a
        minute after it was last asked. If it's still being asked from last time, this time
        is skipped, and GitHub is behind till that answers.

        `at_once` asks it now, whenever it was last asked, with its next turn a minute from
        now. If it's being asked already, that answer will do.
        """
        if self._no_gh or self.asleep is not None or not self._answered:
            return
        now = time.monotonic()
        if now < self._github_due and not at_once:
            return
        if self._github_going:
            if not at_once:
                self._github_due = now + GITHUB_EVERY
                self.syncs.missed(GITHUB)
                self.show_corner()
            return
        self._github_due = now + GITHUB_EVERY
        self._github_going = True
        envs = list(self.envs)
        asked = partial(
            github.lookup,
            envs,
            more=True,
            ignored=dict(self.oo.ignored),
            blocking=self.settings.blocking,
            judged=self.oo.verdicts(),
            stacked=dict(self.stacked),
        )
        self.spawn(partial(self._ask_github, envs, asked, now))

    def _ask_github(
        self, envs: list[Env], asked: Callable[[], dict[str, BranchStatus]], sent: float
    ) -> None:
        """Ask GitHub about `envs`, and then Zippy if there's a queue of its to ask about.
        Runs off to one side."""
        try:
            self.on_ui(self.asking, GITHUB)
            try:
                found = asked()
            except NoGh:
                self._no_gh = True
                return
            except GitHubError as e:
                self.on_ui(self._github_failed, str(e))
                return
            finally:
                self.on_ui(self.asking, GITHUB, False)
            answered = None
            if zippy.wanted(envs, found, self.settings.zippy):
                # A merge queue that isn't GitHub's says where each pull request is in its
                # line, and how long that is, only on its own site: asked next, said apart.
                self.on_ui(self.asking, ZIPPY)
                try:
                    found, answered = zippy.place(envs, found, self.settings.zippy)
                finally:
                    self.on_ui(self.asking, ZIPPY, False)
            self.on_ui(self._github_answered, found, sent, answered)
        finally:
            self.on_ui(self._github_done)

    def _github_done(self) -> None:
        self._github_going = False

    def _groups_moved(self, moved: int, problems: list[str]) -> None:
        if moved:
            these = "its name" if moved == 1 else "their names"
            line = f"Moved the group of {moved} environment{'' if moved == 1 else 's'} into {these}"
            self.log_line(render.success_line(line, "on Ona, where every oo of yours reads it"))
        for problem in problems:
            self.log_line(
                render.warning_line("Couldn't move an environment's group to Ona"), problem
            )

    def _loaded(self, envs: list[Env]) -> None:
        if self.asleep is not None:
            return  # asked before it shut down, and answered after
        self.envs = envs
        self.groups.take(envs)
        self._answered = True
        self.syncs.ok(ONA)
        self._renamed()
        if self._problem:
            self._problem = ""
            self.log_line(render.success_line("Ona is answering again"))
        self.draw()
        self.show_corner()
        self._sync_github()
        self._tidy()
        self._watch_sessions()
        self._settle_sessions()
        if self._no_gh or self._github_problem:
            self._sweep_if_due()  # with no word from GitHub, there's still some tidying to do
        # Something may have started running, so the keeper looks now rather than in a while.
        self._listed = time.monotonic()
        self._nudge.set()

    def _tidy(self) -> None:
        """Put away the close-ups of environments that no longer exist, and their sessions."""
        here = {e.id for e in self.envs}
        if gone := self._deleting - here:
            self._deleting -= gone
            for env_id in gone:
                self.groups.forget(env_id)
            if gone & self.left.keys():
                self.left = {k: v for k, v in self.left.items() if k not in gone}
                store.save_left(self.left)
        for env_id, details in list(self.oo.details.items()):
            if env_id not in here and details not in self.app.screen_stack:
                details.stop()
                del self.oo.details[env_id]
                self.app.uninstall_screen(details)

    def _load_failed(self, message: str, detail: str | None) -> None:
        self.syncs.missed(ONA)
        self.show_corner()
        if message != self._problem:
            self._problem = message
            self.log_line(render.error_line(message), detail)
        self._title()

    def _github_answered(
        self, found: dict[str, BranchStatus], sent: float = 0.0, zipped: bool | None = None
    ) -> None:
        """GitHub has said how the branches stand, and Zippy where they are in its line if
        it was `zipped`: True if it said, False if it couldn't, None if it wasn't asked."""
        self.syncs.ok(GITHUB)
        if zipped:
            self.syncs.ok(ZIPPY)
        elif zipped is False:
            self.syncs.missed(ZIPPY)
        else:
            self.syncs.behind.pop(ZIPPY, None)  # nothing to ask it about any more
        self.show_corner()
        if self.asleep is not None:
            return  # asked before it shut down, and answered after
        found = self._with_ours(found, sent or time.monotonic())
        before, self.github, self._github_problem = self.github, found, ""
        if (seen := github.links(found.values())).items() - self.stacked.items():
            self.stacked.update(seen)
            store.save_stacked(self.stacked)
        back = self._put_back()
        if before is not None:
            self._news(before, found, back)  # the first answer is how things stand, not news
        self._keep_up()
        self._unstack()
        self.draw()
        self.judge(pair for _, pull in self._every(found) for pair in pull.unjudged)
        self._sweep_if_due()

    # What programs say on pull requests, which Claude sorts into what wants you and what
    # doesn't. Nothing of theirs is counted until it has.

    def judge(self, comments: Iterable[tuple[str, str]]) -> None:
        """Have Claude judge what programs have said, off to one side, and GitHub asked again
        once it has. Each comment comes as its ID, and when it was written."""
        due = {id: written for id, written in comments if id not in self._judging}
        if due:
            self._judging |= due.keys()
            self.spawn(partial(self._judge, due))

    def _judge(self, due: dict[str, str]) -> None:
        """Get what was said from GitHub and ask Claude about it. Runs off to one side.

        Where GitHub won't say what was said, it waits for the next time it's asked. Where
        Claude can't be asked, each is taken to want something of you, for this sitting.
        """
        kept: dict[str, tuple[str, bool]] = {}
        taken: dict[str, tuple[str, bool]] = {}
        try:
            comments = github.said(due.keys())
        except GitHubError:
            comments = []
        if comments:
            try:
                found = judge.judge(comments)
            except judge.JudgeError as e:
                taken = {comment.id: (due[comment.id], True) for comment in comments}
                self.on_ui(self._judge_failed, str(e))
            else:
                kept = {id: (due[id], wants) for id, wants in found.items()}
        self.on_ui(self._judged, set(due), kept, taken)

    def _judge_failed(self, why: str) -> None:
        said = "Couldn't have Claude sort what bots said on your pull requests, so it all counts."
        if not self._judge_warned:  # once a sitting is enough
            self._judge_warned = True
            self.log_line(render.warning_line(said), why)

    def _judged(
        self,
        asked: set[str],
        kept: dict[str, tuple[str, bool]],
        taken: dict[str, tuple[str, bool]],
    ) -> None:
        self._judging -= asked
        self.oo.assumed.update(taken)
        if kept:
            self.oo.judged.update(kept)
            store.save_judged(self.oo.judged, judge.ASKED)
        if kept or taken:
            # What's counted has changed, in the list and in any close-up that lists threads.
            # GitHub counts it next time it's asked: this happens too often to ask it now.
            self._list_again()
            for details in self.oo.details.values():
                if details.is_mounted:
                    details.look_at_pull()

    # Forgetting what oo keeps once nothing wants it: at the start, and now and then after.

    def _sweep_if_due(self) -> None:
        """Start on that, if it's been a while or hasn't been done yet."""
        now = time.monotonic()
        if self._swept is not None and now - self._swept < SWEEP_EVERY:
            return
        self._swept = now
        self._bk_warned &= {env.id for env in self.envs}
        if self.pet is None and not Settings.load().pet:
            # A pet you no longer keep, here or in another oo, isn't kept either.
            store.save_pet(None)
        # A message is only shown for so long, and its gist with it.
        old = (datetime.now(UTC) - GISTS_FOR).isoformat()
        gists = self.oo.gists
        if stale := [k for k, (sent, _) in gists.items() if sent < old]:
            for k in stale:
                del gists[k]
            store.save_gists(gists, gist.ASKED)
        if len(self.ran) > store.REMEMBERED:
            # As many as are kept between sittings, and whatever is still going.
            older = [ran for ran in self.ran[: -store.REMEMBERED] if ran.state == store.WORKING]
            self.ran[:] = [*older, *self.ran[-store.REMEMBERED :]]
        # Ona listing nothing at all is likelier you signed in somewhere else than every
        # environment gone, so nothing is forgotten on the strength of that.
        here = {env.id for env in self.envs}
        if here:  # what an environment that's gone went by
            self._went_by = {k: v for k, v in self._went_by.items() if v in here}
        # The sessions kept for an environment that's gone have nothing to come back in.
        orphans = (self.left.keys() - here) if here else set()
        sessions = sum(len(self.left.pop(env_id).sessions) for env_id in orphans)
        if orphans:
            store.save_left(self.left)
        strays: set[str] = set()
        if self.github is not None:
            watched = {self._address(env, pull) for env, pull in self._every() if pull.open}
            self._updated = {k: v for k, v in self._updated.items() if k in watched}
            self._caught_up = {k: v for k, v in self._caught_up.items() if k in watched}
            self._tries = {k: v for k, v in self._tries.items() if k in watched}
            strays = self.manual - watched
            # What's remembered of a stack that's no longer showing is forgotten once it's done.
            stacks = {pull.url for status in self.github.values() for pull in status.stack}
            strays |= self.stacked.keys() - stacks
        ids = self.oo.ignored.keys() | self.oo.judged.keys() | self.oo.assumed.keys()
        self.spawn(partial(self._sweep, set(ids), strays, here, sessions))

    def _sweep(self, ids: set[str], strays: set[str], here: set[str], sessions: int) -> None:
        """Ask GitHub which review threads, comments and pull requests oo remembers are done
        with, take the environments Ona no longer lists out of the Claude desktop app, and
        clear away what writes that were cut short left behind. Runs off to one side.

        Only what GitHub says outright is done with is forgotten. If it won't say, that
        waits for next time. `here` is every environment Ona lists, and `sessions` how many
        sessions were being kept to start again in ones it doesn't.
        """
        connections: list[str] = []
        if here:
            with contextlib.suppress(claude.ClaudeError):
                connections = claude.forget(lambda env_id: env_id not in here)
        done: set[str] = set()
        shut: set[str] = set()
        with contextlib.suppress(GitHubError):
            done = github.over(ids) if ids else done
            shut = github.closed(strays) if strays else shut
        cleared = store.tidy()
        self.on_ui(self._forget, done, shut, cleared, len(connections), sessions)

    def _forget(
        self,
        done: set[str],
        shut: set[str],
        cleared: int,
        connections: int,
        sessions: int = 0,
    ) -> None:
        """Drop what the sweep found is done with, and say so if there was any."""

        def count(n: int, what: str) -> str:
            return f"{n} {what}{'' if n == 1 else 's'}" if n else ""

        threads = done & self.oo.ignored.keys()
        comments = done & self.oo.judged.keys()
        pulls = shut & self.manual
        stacked = shut & self.stacked.keys()
        for upper in stacked:
            del self.stacked[upper]
        if stacked:
            store.save_stacked(self.stacked)
        for thread in threads:
            del self.oo.ignored[thread]
        for comment in comments:
            del self.oo.judged[comment]
        self.oo.assumed = {k: v for k, v in self.oo.assumed.items() if k not in done}
        self.manual -= pulls
        if threads:
            store.save_ignored(self.oo.ignored)
        if comments:
            store.save_judged(self.oo.judged, judge.ASKED)
        if pulls:
            store.save_manual(self.manual)
        forgot = [
            count(len(threads), "ignored thread"),
            count(len(comments), "judged comment"),
            count(len(pulls), "pull request left out of updates"),
            count(sessions, "session") + " of deleted environments" * bool(sessions),
            count(connections, "Claude app connection"),
            count(cleared, "leftover file"),
        ]
        if said := ", ".join(part for part in forgot if part):
            self.log_line(render.success_line("Forgot what's done with", said))

    def _news(
        self,
        before: dict[str, BranchStatus],
        now: dict[str, BranchStatus],
        back: Collection[str] = (),
    ) -> None:
        """Say what's happened on your pull requests since GitHub was last asked.

        `back` is the pull requests, by address, that oo is putting back in the merge queue
        after its own update took them out, which isn't news: it says so once it has.
        """
        olds = {self._address(env, pull): pull for env, pull in self._every(before)}
        meals: list[str] = []  # the pull requests that have merged, for your pet
        approved = 0
        for env, new in self._every(now):
            key = self._address(env, new)
            if (old := olds.get(key)) is None:
                continue
            if new.state != old.state and new.state == "merged":
                meals.append(self._where(env, new))
            elif new.state != old.state and new.state == "approved":
                approved += 1
            said = []
            was = old.checks.state if old.checks else ""
            waiting = new.in_queue
            moved = new.checks and new.checks.state != was and new.checks.state != "running"
            if new.checks and moved and not waiting:
                said.append(f"its checks are {new.checks.state}")
            if new.state != old.state and new.state in ("approved", "changes requested", "merged"):
                said.append("it's " + new.state.replace("requested", "asked for"))
            if new.state != old.state and new.state == github.STALE:
                said.append("its approval has gone stale")
            # A box that's come unticked is the queue letting go of it, or never taking it,
            # and it may say why.
            unasked = old.asked and not new.asked and new.open and not waiting
            left = new.open and not waiting and (old.in_queue or bool(unasked and new.box))
            ours = key in back or key in self._let_go
            if left or not new.open:
                self._let_go.pop(key, None)
            trouble = False
            # One whose box isn't ticked is on its way out of the queue, not into it.
            if waiting and not old.in_queue and (new.ticked or new.queued is not None):
                said.append("it's in the merge queue")
            elif waiting and new.troubled and new.stage != old.stage:
                # Still in the queue, which says it isn't getting on as it should.
                why = f": {new.note}" if new.note else ""
                said.append(f"the merge queue has it as {new.stage}{why}")
                trouble = True
            elif left and not ours:
                why = f": {new.dropped}" if new.dropped else ""
                said.append(f"it's out of the merge queue{why}")
            if unasked and not new.box:
                said.append("GitHub won't be merging it itself any more")
            if new.reviews and old.reviews and new.reviews.threads > old.reviews.threads:
                more = new.reviews.threads - old.reviews.threads
                said.append(f"{more} new review thread{'' if more == 1 else 's'}")
            if new.reviews and old.reviews and new.reviews.under > old.reviews.under:
                # Only what's new to you under it: not your own, nor what a program reported.
                more = new.reviews.under - old.reviews.under
                said.append(f"{more} new comment{'' if more == 1 else 's'}")
            if said:
                worse = ("failing", "changes", "stale", "out", "won't")
                bad = trouble or any(word in " ".join(said) for word in worse)
                line = f"{self._where(env, new)}: {', '.join(said)}"
                self.log_line(render.warning_line(line) if bad else render.success_line(line))
                self.toast(line, "warning" if bad else "information", title="Pull request")
        self._feed_pet(meals, approved)

    def _github_failed(self, why: str) -> None:
        """Said only in L: GitHub fails often enough, and there's nothing to do about it but
        wait, which the corner says how long it's been."""
        self.syncs.missed(GITHUB)
        self.show_corner()
        if why != self._github_problem:
            self._github_problem = why
            said = "Couldn't get pull requests from GitHub."
            self.log_line(render.warning_line(said), why)

    # Keeping pull requests' branches up to date, so that failed checks run again.

    def _pull(self, env: Env) -> PullRequest | None:
        status = self._status(env)
        return status.pr if status else None

    def _every(
        self, found: Mapping[str, BranchStatus] | None = None
    ) -> list[tuple[Env, PullRequest]]:
        """Every pull request in what GitHub has `found`, or last said, each once, with an
        environment it's for: each environment's own, then the rest of their stacks, with
        the first environment on each."""
        found = (self.github or {}) if found is None else found
        every: dict[str, tuple[Env, PullRequest]] = {}
        for env in self.envs:
            if (status := found.get(env.id)) and status.pr:
                every.setdefault(self._address(env, status.pr), (env, status.pr))
        for env in self.envs:
            status = found.get(env.id)
            for pull in status.stack if status else ():
                every.setdefault(self._address(env, pull), (env, pull))
        return list(every.values())

    def _where(self, env: Env, pull: PullRequest) -> str:
        """`pull` as messages name it: `#7 on sam/busy` for `env`'s own, and `#9 in the
        stack on sam/busy` for another of its stack."""
        own = self._pull(env)
        mine = own is not None and self._address(env, own) == self._address(env, pull)
        return f"#{pull.number} {'on' if mine else 'in the stack on'} {render.names([env])}"

    @staticmethod
    def _address(env: Env, pull: PullRequest) -> str:
        """What a pull request is remembered by: where it is on GitHub."""
        return pull.url or f"{env.repo_url}#{pull.number}"

    def _keep_up(self) -> None:
        """Update the branch of each pull request of yours whose checks have failed, if the
        settings say to.

        Only yours: an environment can be on someone else's branch. Not a draft, which is
        one because it isn't finished, nor one with conflicts, which GitHub can't update,
        nor one you've said to leave out. Each is updated once from any one commit, and
        left to you once it's been updated as many times running as the settings allow,
        and still fails. One that already had all of its base when that was tried is
        updated from the same commit once its base has moved on.
        """
        for env, pull in self._every():
            key = self._address(env, pull)
            if not pull.open and key in self.manual:
                self.manual.discard(key)  # merged or closed, so there's nothing to leave out
                store.save_manual(self.manual)
            if pull.checks and pull.checks.state == "passing":
                self._tries.pop(key, None)
                self._caught_up.pop(key, None)
            wanted = self.settings.auto_update and pull.mine and pull.failing
            fit = pull.state != "draft" and not pull.conflicts and key not in self.manual
            had = self._caught_up.get(key)
            moved = bool(had and pull.base and pull.base != had)
            if not (wanted and fit) or (self._updated.get(key) == pull.head and not moved):
                continue
            self._caught_up.pop(key, None)
            most = self.settings.max_updates
            if most and self._tries.get(key, 0) >= most:
                self._updated[key] = pull.head  # so that it's only said once
                where = self._where(env, pull)
                made = "1 update" if most == 1 else f"{most} updates running"
                gave_up = f"{where} still fails after {made}, so it's yours."
                self.log_line(render.warning_line(gave_up))
                self.toast(gave_up, "warning", title="Pull request")
                continue
            self.update_branch(env, auto=True, pull=pull)

    def update_branch(self, env: Env, auto: bool = False, pull: PullRequest | None = None) -> None:
        """Bring `env`'s pull request up to date with its base, as GitHub's Update branch
        button does, which has its checks run again. Only once some have failed.

        `auto` is oo doing it of its own accord, which it says less about when it can't.
        `pull` is another in its stack, to update instead.
        """
        pull = pull or self._pull(env)
        if pull is None or not pull.open:
            self.toast(f"{render.names([env])} has no open pull request.", "warning")
        elif pull.in_queue:
            self.toast(f"#{pull.number} is in the merge queue, which sees to that.", "warning")
        elif not pull.failing:
            self.toast(f"#{pull.number}'s checks haven't failed.", "warning")
        else:
            key = self._address(env, pull)
            self._updated[key] = pull.head
            self._caught_up.pop(key, None)
            # Asking for it yourself starts the count again.
            self._tries[key] = self._tries.get(key, 0) + 1 if auto else 0
            if pull.box and pull.ticked:
                self._reticks[key] = (pull.head, "", time.monotonic())
            self.spawn(partial(self._update, env, pull, auto))

    def _update(self, env: Env, pull: PullRequest, auto: bool) -> None:
        """Have GitHub update the branch, and say how it went. Runs off to one side."""
        where = self._where(env, pull)
        self.say.doing(f"Updating the branch of {where}…")
        try:
            github.update_branch(pull.id, pull.head, self.settings.update_method)
        except github.UpToDate:
            self.on_ui(self._nothing_new, env, pull, auto)
        except GitHubError as e:
            self.on_ui(self._reticks.pop, self._address(env, pull), None)
            self.on_ui(self._not_updated, f"Couldn't update the branch of {where}.", auto, str(e))
        else:
            self.on_ui(self._branch_updated, where, auto)
        finally:
            self.say.doing("")

    def _nothing_new(self, env: Env, pull: PullRequest, auto: bool) -> None:
        """GitHub had nothing to update `pull`'s branch with. Say so, and remember which
        commit of its base that was true of, so that it's updated once that's moved on."""
        key = self._address(env, pull)
        self._reticks.pop(key, None)  # nothing was pushed, so the queue has no cause to let go
        waits = False
        if self._updated.get(key) == pull.head:  # nothing has been asked of it since
            if auto and self._tries.get(key):
                self._tries[key] -= 1  # nothing was updated, so it doesn't count as one
            if pull.base:
                self._caught_up[key] = pull.base
                waits = self.settings.auto_update and pull.mine and key not in self.manual
        where = self._where(env, pull)
        nothing = f"{where} already has all of its base, so there's nothing to update it with."
        then = "oo will update it once its base moves on." if waits else None
        self._not_updated(nothing, auto, then)

    def _not_updated(self, said: str, auto: bool, why: str | None = None) -> None:
        self.log_line(render.warning_line(said), why)
        if not auto:
            self.toast(f"{said} {why or ''}".strip(), "warning", title="Pull request")

    def _branch_updated(self, where: str, auto: bool) -> None:
        if self.settings.update_method == github.REBASE:
            line = f"Rebased the branch of {where} onto its base"
        else:
            line = f"Merged its base into the branch of {where}"
        note = "since its checks failed" if auto else ""
        self.log_line(render.success_line(line, note))
        self.toast(f"{line}{', ' + note if note else ''}.", title="Pull request")

    # Taking what has merged out of your stacks on GitHub, if the settings say to: see
    # `stacks`. It's looked at each time GitHub answers.

    def _unstack(self) -> None:
        """Look for stacks to do that to, off to one side, and see to any taken apart
        earlier that never got put back together, which is finished whatever the settings
        say now."""
        parted = store.load_parted()
        if self._unstacking or not (self.settings.unstack or parted):
            return
        pulls: dict[stacks.Repo, dict[int, str]] = {}
        busy: set[str] = set()
        for env, pull in self._every() if self.settings.unstack else ():
            if pull.open and pull.mine and (repo := github.repo_of(env.repo_url)):
                pulls.setdefault(repo, {})[pull.number] = render.names([env])
            if pull.in_queue and pull.url:
                busy.add(pull.url)
        ties = self._ties() if self.settings.unstack else {}
        self._unstacking = True
        self.spawn(partial(self._unstack_all, parted, pulls, busy, ties))

    def _ties(self) -> dict[stacks.Repo, list[Tie]]:
        """What only oo's memory still has stacked: an open pull request and a merged one,
        where the upper isn't to be merged into the lower's branch any more."""
        known = {
            pull.url: (repo, pull)
            for env, pull in self._every()
            if pull.url and (repo := github.repo_of(env.repo_url))
        }
        ties: dict[stacks.Repo, list[Tie]] = {}
        for up, down in self.stacked.items():
            if up not in known or down not in known:
                continue
            (repo, upper), (_, lower) = known[up], known[down]
            still, merged = (upper, lower) if upper.open else (lower, upper)
            if upper.onto == lower.branch or not still.open or merged.state != "merged":
                continue
            ties.setdefault(repo, []).append((up, still.number, merged.number))
        return ties

    def _unstack_all(
        self,
        parted: list[stacks.Parted],
        pulls: dict[stacks.Repo, dict[int, str]],
        busy: set[str],
        ties: dict[stacks.Repo, list[Tie]],
    ) -> None:
        """Do that for what's `parted`, and then the stacks `pulls` are in, and forget those
        of `ties` that GitHub doesn't have stacked. Runs off to one side. `pulls` has the
        environment each one is for, by its number."""
        try:
            for each in parted:
                self._put_together(each)
            apart = {(each.repo, each.stack) for each in store.load_parted()}
            seen: dict[tuple[stacks.Repo, int], StackSeen] = {}
            now = time.monotonic()
            loose: dict[str, tuple[int, int]] = {}
            for repo in pulls.keys() | ties.keys():
                numbers = pulls.get(repo, {})
                tied = ties.get(repo, [])
                try:
                    found = stacks.look(repo, {*numbers, *(still for _, still, _ in tied)})
                except GitHubError:
                    # It says nothing of stacks, or not just now. It's asked again next time.
                    seen |= {k: v for k, v in self._stacks_seen.items() if k[0] == repo}
                    continue
                for up, still, merged in tied:
                    home = found[still][1]
                    if home is None or (home.whole and merged not in home.numbers):
                        loose[up] = (still, merged)
                for stack in {s.number: s for _, s in found.values() if s}.values():
                    key = (repo, stack.number)
                    if key in apart or not stack.due(busy):
                        continue
                    # GitHub is a while rebasing the rest once one merges, so nothing is
                    # done till it looks to have finished.
                    was = self._stacks_seen.get(key)
                    same = was is not None and was[0] == stack.layers
                    seen[key] = was if was and same else (stack.layers, now)
                    settled = same and now - seen[key][1] >= SETTLE_FOR
                    if settled and self._stacks_failed.get(key, 0) < UNSTACK_TRIES:
                        where = next(numbers[p.number] for p in stack.rest if p.number in numbers)
                        self._part(stack, where)
            self._stacks_seen = seen
            self._stacks_failed = {k: v for k, v in self._stacks_failed.items() if k in seen}
            if loose:
                self.on_ui(self._untie, loose)
        except OSError:
            pass  # what's to be put back couldn't be kept or read, which waits for next time
        finally:
            self._unstacking = False
            self.say.doing("")

    def _untie(self, loose: dict[str, tuple[int, int]]) -> None:
        """Forget what oo has seen stacked and GitHub no longer has so, since one of the two
        merged: it was unstacked somewhere else, or was only ever stacked by its branch.
        `loose` has the open one and the merged one, by the address of the upper."""
        gone = {up: pair for up, pair in loose.items() if self.stacked.pop(up, None)}
        if not gone:
            return
        store.save_stacked(self.stacked)
        still = listed(sorted({still for still, _ in gone.values()}))
        merged = listed(sorted({merged for _, merged in gone.values()}))
        said = f"No longer showing {still} stacked with {merged}"
        self.log_line(render.success_line(said, "merged, and not stacked on GitHub"))
        self._sync_github(at_once=True)

    def _part(self, stack: stacks.Stack, where: str) -> None:
        """Take what has merged out of `stack`, and say how it went. Runs off to one side."""
        key = (stack.repo, stack.number)
        noted: list[stacks.Parted] = []

        def note(parted: stacks.Parted | None) -> None:
            if parted is not None:
                store.save_parted(parted)
                noted.append(parted)
            elif noted:
                store.save_parted(noted.pop(), over=True)

        merged, rest = listed(stack.merged), listed(stack.rest)
        self.say.doing(f"Taking {merged} out of the stack on {where}…")
        try:
            stacks.part(stack, note)
        except (GitHubError, OSError) as e:
            tries = self._stacks_failed[key] = self._stacks_failed.get(key, 0) + 1
            if noted:
                said = f"Took the stack of {merged} and {rest} apart, but {rest} aren't stacked yet"
                then = "oo will keep trying to stack them again."
                self.on_ui(self._not_updated, f"{said}.", False, f"{e} {then}")
            elif tries in (1, UNSTACK_TRIES):
                last = " oo has stopped trying." if tries == UNSTACK_TRIES else ""
                said = f"Couldn't take {merged} out of the stack on {where}."
                self.on_ui(self._not_updated, said, True, f"{e}{last}")
        else:
            self.on_ui(self._unstacked, stack, where)

    def _unstacked(self, stack: stacks.Stack, where: str) -> None:
        """What has merged is out of `stack` on GitHub, so it's out of it here as well."""
        merged = {layer.url for layer in stack.merged}
        rest = {layer.url for layer in stack.rest}
        tied = {up for up, down in self.stacked.items() if up in rest and down in merged}
        for upper in tied:
            del self.stacked[upper]
        if tied:
            store.save_stacked(self.stacked)
        for url in rest:
            # An update GitHub turned down for its being stacked on them is worth another go.
            self._updated.pop(url, None)
            self._tries.pop(url, None)
        verb = "it's merged" if len(merged) == 1 else "they've merged"
        said = f"Took {listed(stack.merged)} out of the stack on {where}, now {verb}"
        if len(rest) > 1:
            then = f"{listed(stack.rest)} are still stacked"
        else:
            then = f"{listed(stack.rest)} is on its own"
        self.log_line(render.success_line(said, then))
        self.toast(f"{said}: {then}.", title="Pull request")
        self._sync_github(at_once=True)

    def _put_together(self, parted: stacks.Parted) -> None:
        """Stack again what was taken out of a stack and wasn't then, when something went
        wrong. Runs off to one side."""
        if (datetime.now(UTC) - parted.at).total_seconds() < stacks.GRACE:
            return  # it's only just been tried, or another oo is on it
        rest = listed(parted.pulls)
        self.say.doing(f"Stacking {rest} again…")
        try:
            ended = stacks.put_back(parted)
        except GitHubError as e:
            refused = parted.refused + isinstance(e, stacks.Refused)
            if refused < stacks.ROUNDS:
                store.save_parted(replace(parted, at=datetime.now(UTC), refused=refused))
                return
            store.save_parted(parted, over=True)
            command = f"gh stack link {' '.join(str(n) for n in parted.pulls)}"
            said = f"Couldn't stack {rest} again, so that's yours: run {command}."
            self.on_ui(self._not_updated, said, False, str(e))
            return
        store.save_parted(parted, over=True)
        if ended == stacks.TOGETHER:
            line = render.success_line(f"Stacked {rest} again on GitHub", "after it failed before")
            self.on_ui(self.log_line, line)
            self.on_ui(partial(self._sync_github, at_once=True))

    def _put_back(self) -> set[str]:
        """Tick the merge queue's box again on each pull request that had it ticked when oo
        updated its branch, and has had it unticked since. Gives the ones it's doing that
        for, by address.

        A merge queue that isn't GitHub's lets go of a pull request that's pushed to, which
        an update is. Only for a few minutes after, and only while the branch is as the
        update left it: a box unticked after anything else was pushed is left alone.
        """
        now = time.monotonic()
        self._reticks = {k: v for k, v in self._reticks.items() if now - v[2] <= RETICK_FOR}
        self._let_go = {k: v for k, v in self._let_go.items() if now - v <= RETICK_FOR}
        back: set[str] = set()
        for env, pull in self._every():
            key = self._address(env, pull)
            if key not in self._reticks or key in back:
                continue
            was, since, when = self._reticks[key]
            if pull.head == was and pull.open:
                continue  # GitHub hasn't caught up with the update yet
            if not since:
                self._reticks[key] = (was, since := pull.head, when)
            if not pull.open or not pull.box or pull.head != since or pull.in_queue:
                del self._reticks[key]  # in the queue, an unticked box is the queue's doing
            elif not pull.ticked:
                del self._reticks[key]
                back.add(key)
                self.spawn(partial(self._retick, env, pull))
        return back

    def _retick(self, env: Env, pull: PullRequest) -> None:
        """Tick the merge queue's box on `pull` again, and say how it went. Runs off to one side."""
        where = self._where(env, pull)
        self.say.doing(f"Asking the merge queue to take {where} again…")
        try:
            box = github.tick(pull.id)
        except GitHubError as e:
            couldnt = f"Couldn't ask the merge queue to take {where} again."
            why = f"Updating its branch took it out. {e}"
            self.on_ui(self._not_updated, couldnt, False, why)
        else:
            self.on_ui(self._reticked, env, pull, box)
        finally:
            self.say.doing("")

    def _reticked(self, env: Env, pull: PullRequest, box: str) -> None:
        where = self._where(env, pull)
        said = f"Asked the merge queue to take {where} again"
        note = "since updating its branch took it out"
        self.log_line(render.success_line(said, note))
        self.toast(f"{said}, {note}.", title="Pull request")
        self._changed_here(env, pull, {"box": box, "ticked": True})

    def github_key(self, env: Env) -> footer.Key:
        """The key that asks what to do about `env`'s pull request, once it has one."""
        return ("g", "GitHub") if self._pull(env) else None

    def _left_out(self, env: Env, pull: PullRequest | None = None) -> bool:
        """Whether `env`'s pull request, or `pull` in its stack, is one oo would update
        itself, had you not said to leave it out. That only means anything while those
        updates are on."""
        pull = self._pull(env) if pull is None else pull
        reached = self.settings.auto_update and pull is not None and pull.open and pull.mine
        return bool(reached and pull and self._address(env, pull) in self.manual)

    def auto_update(self, env: Env, pull: PullRequest | None = None) -> None:
        """Leave `env`'s pull request, or `pull` in its stack, out of the updates oo makes of
        its own accord, or put it back. It's remembered until the pull request is merged or
        closed."""
        pull = pull or self._pull(env)
        if not self.settings.auto_update:
            self.toast("oo isn't updating branches of its own accord: see the settings.", "warning")
        elif pull is None or not pull.open:
            self.toast(f"{render.names([env])} has no open pull request.", "warning")
        elif not pull.mine:
            self.toast(f"#{pull.number} isn't yours, so oo leaves its branch alone as it is.")
        else:
            key = self._address(env, pull)
            self.manual ^= {key}
            store.save_manual(self.manual)
            where = self._where(env, pull)
            if key in self.manual:
                said = f"No longer updating the branch of {where} when its checks fail"
            else:
                said = f"Updating the branch of {where} again when its checks fail"
                self._tries.pop(key, None)
            self.log_line(render.success_line(said))
            self.toast(f"{said}.", title="Pull request")
            self._keep_up()
            self.draw()

    # What's done about a pull request on GitHub, all from the one menu.

    def github_menu(self, env: Env) -> None:
        """Ask what to do about `env`'s pull request on GitHub, or another in its stack, or
        the whole stack, and do it."""
        pull = self._pull(env)
        if pull is None:
            self.toast(f"{render.names([env])} has no pull request.", "warning")
            return
        menu = GitHubScreen
        stack = self._stack(env)
        ours = self._address(env, pull)
        at = next((i for i, p in enumerate(stack) if self._address(env, p) == ours), 0)
        aims = [Aim(f"#{p.number}", *self._aimed(env, p)) for p in stack]
        whole = Aim("the stack", *self._whole(env, stack)) if len(stack) > 1 else None
        things = {
            menu.MERGE: self.auto_merge,
            menu.UPDATE: self.update_branch,
            menu.LEAVE: self.auto_update,
            menu.OPEN: self.pull_request,
        }
        wholes = {
            menu.MERGE: self.merge_stack,
            menu.UPDATE: self.update_stack,
            menu.LEAVE: self.leave_stack,
            menu.OPEN: self.open_stack,
        }

        def chosen(answer: tuple[str, int | None] | None) -> None:
            if answer is None:
                return
            thing, aimed = answer
            if aimed is None:
                wholes[thing](env)
            else:
                things[thing](env, pull=stack[aimed])

        name = render.names([env])
        what = f"GitHub: #{pull.number} on {name}"
        if len(stack) > 1:
            what = f"GitHub: the stack of {len(stack)} on {name}"
        self.app.push_screen(GitHubScreen(what, aims=aims, at=at, whole=whole), chosen)

    def _stack(self, env: Env) -> list[PullRequest]:
        """`env`'s pull request and the rest of its stack, bottom first, or just its own:
        what the list shows of it, since it's for what you do to what you see there."""
        status = self._shown_status(env)
        if status is not None and status.stack:
            return list(status.stack)
        return [status.pr] if status is not None and status.pr is not None else []

    def _holding(self, env: Env, pull: PullRequest) -> tuple[PullRequest, ...]:
        """What below `pull`, in `env`'s stack, keeps it from being ready to merge."""
        status = self._status(env)
        return status.holding(pull) if status is not None else ()

    def _unapproved(self, env: Env) -> str:
        """Why nothing in `env`'s stack is to merge yet, if it isn't: which of it that's open
        hasn't been approved. Nothing in a stack merges until all of it is."""
        stack = self._stack(env)
        waiting = [f"#{p.number}" for p in stack if p.open and p.state != "approved"]
        if len(stack) < 2 or not waiting:
            return ""
        listed = waiting[0] if len(waiting) == 1 else f"{', '.join(waiting[:-1])} and {waiting[-1]}"
        return f"{listed} {'isn' if len(waiting) == 1 else 'aren'}'t approved yet"

    def _aimed(self, env: Env, pull: PullRequest) -> tuple[dict[str, str], dict[str, str]]:
        """What each thing in the GitHub menu would do to `pull`, in `env`'s stack, where it
        goes either way, and why any can't be done."""
        menu = GitHubScreen
        doing: dict[str, str] = {}
        missing: dict[str, str] = {}
        ended = f"it's {pull.state}"
        if not pull.open:
            missing[menu.MERGE] = missing[menu.UPDATE] = ended
        elif pull.in_queue:
            doing[menu.MERGE] = "Take it out of the merge queue"
            missing[menu.UPDATE] = "the merge queue sees to that"
            if pull.box and not pull.ticked:
                missing[menu.MERGE] = "the merge queue is finishing with it"
        else:
            if pull.box:
                stop, start = "Take it back from the merge queue", "Have the merge queue take it"
                doing[menu.MERGE] = stop if pull.ticked else f"{start} once it can"
            elif pull.automerge:
                doing[menu.MERGE] = "Stop GitHub merging it once it can"
            if not pull.asked and (held := self._unapproved(env)):
                missing[menu.MERGE] = held
            if not pull.failing:
                missing[menu.UPDATE] = "its checks haven't failed"
        if not self.settings.auto_update:
            missing[menu.LEAVE] = "that's off in the settings"
        elif not pull.open:
            missing[menu.LEAVE] = ended
        elif not pull.mine:
            missing[menu.LEAVE] = "it isn't yours"
        elif self._left_out(env, pull):
            doing[menu.LEAVE] = "Have oo update its branch again when its checks fail"
        if not pull.url:
            missing[menu.OPEN] = "it has no address yet"
        return doing, missing

    def _whole(self, env: Env, stack: list[PullRequest]) -> tuple[dict[str, str], dict[str, str]]:
        """What each thing in the GitHub menu would do to the whole of `env`'s stack, where it
        goes either way, and why any can't be done."""
        menu = GitHubScreen
        doing: dict[str, str] = {}
        missing: dict[str, str] = {}
        open_ = [p for p in stack if p.open]
        if not open_:
            missing[menu.MERGE] = missing[menu.UPDATE] = missing[menu.LEAVE] = "it's all merged"
        elif any(p.merging for p in open_):
            doing[menu.MERGE] = "Stop merging any of them"
        else:
            doing[menu.MERGE] = f"Have GitHub merge {everyone(len(open_))} once they can"
            if held := self._unapproved(env):
                missing[menu.MERGE] = held
        if open_ and not any(p.failing for p in open_):
            missing[menu.UPDATE] = "none have failed"
        mine = [p for p in open_ if p.mine]
        if not self.settings.auto_update:
            missing[menu.LEAVE] = "that's off in the settings"
        elif open_ and not mine:
            missing[menu.LEAVE] = "none of them are yours"
        elif mine and all(self._left_out(env, p) for p in mine):
            doing[menu.LEAVE] = "Have oo update their branches again"
        if not any(p.url for p in stack):
            missing[menu.OPEN] = "they have no addresses yet"
        return doing, missing

    def merge_stack(self, env: Env) -> None:
        """Have GitHub merge every open pull request in `env`'s stack once it can, or stop it
        merging any of them, taking them out of the merge queue too. It's turned on for none
        of them until all of them are approved, and asks first either way."""
        open_ = [p for p in self._stack(env) if p.open]
        name = render.names([env])
        if any(p.merging for p in open_):
            # A box the queue has unticked itself is one it's finishing with.
            finishing = lambda p: p.box and p.in_queue and not p.ticked  # noqa: E731
            stopping = [p for p in open_ if p.merging and not finishing(p)]
            queued = sum(p.in_queue for p in stopping)
            caution = ""
            if queued == 1:
                caution = "One of them is in the merge queue, and loses its place there."
            elif queued:
                caution = f"{queued} of them are in the merge queue, and lose their places there."
            asked = ConfirmScreen(f"Stop merging the stack on {name}?", caution, yes="Stop it")

            def stop(yes: bool | None) -> None:
                for pull in stopping if yes else ():
                    change = OUT if pull.queued is not None else OFF
                    self.spawn(partial(self._merge, env, pull, change))

            self.app.push_screen(asked, stop)
            return
        if held := self._unapproved(env):
            self.toast(f"Nothing in the stack merges until it's all approved: {held}.", "warning")
            return
        if not open_:
            self.toast(f"The stack on {name} is all merged.", "warning")
            return
        asked = ConfirmScreen(
            f"Have GitHub merge {everyone(len(open_))} in the stack on {name}?",
            note="They're all approved, so any that are passing may go in the merge queue now.",
            yes="Merge them",
        )

        def start(yes: bool | None) -> None:
            for pull in open_ if yes else ():
                if not pull.asked:
                    self.spawn(partial(self._merge, env, pull, ON))

        self.app.push_screen(asked, start)

    def update_stack(self, env: Env) -> None:
        """Update the branch of each pull request in `env`'s stack whose checks have failed."""
        failing = [p for p in self._stack(env) if p.failing]
        if not failing:
            self.toast("None of the stack's checks have failed.", "warning")
        for pull in failing:
            self.update_branch(env, pull=pull)

    def leave_stack(self, env: Env) -> None:
        """Leave every pull request of yours in `env`'s stack out of the updates oo makes of
        its own accord, or put them all back if they're all left out already."""
        mine = [p for p in self._stack(env) if p.open and p.mine]
        if not self.settings.auto_update:
            self.toast("oo isn't updating branches of its own accord: see the settings.", "warning")
            return
        if not mine:
            self.toast("None of the stack is yours, so oo leaves its branches alone as they are.")
            return
        keys = {self._address(env, p) for p in mine}
        back = keys <= self.manual
        self.manual = self.manual - keys if back else self.manual | keys
        store.save_manual(self.manual)
        where = f"{len(mine)} in the stack on {render.names([env])}"
        if back:
            said = f"Updating the branches of {where} again when their checks fail"
            for key in keys:
                self._tries.pop(key, None)
        else:
            said = f"No longer updating the branches of {where} when their checks fail"
        self.log_line(render.success_line(said))
        self.toast(f"{said}.", title="Pull request")
        self._keep_up()
        self.draw()

    def open_stack(self, env: Env) -> None:
        """Open every pull request in `env`'s stack on GitHub, bottom first."""
        stack = [p for p in self._stack(env) if p.url]
        for pull in stack:
            self.app.open_url(pull.url)
        if stack:
            numbers = ", ".join(f"#{p.number}" for p in stack)
            self.log_line(render.success_line(f"Opened pull requests {numbers}"))

    def auto_merge(self, env: Env, pull: PullRequest | None = None) -> None:
        """Have GitHub merge `env`'s pull request itself once it can, as its Enable auto-merge
        button does, or stop it doing that. One in the merge queue is taken out of it.

        Where the merge queue isn't GitHub's own, and the pull request has that queue's box
        on it, the box is ticked or unticked instead, which comes to the same.

        It asks first where saying yes does something at once: taking one out of the queue,
        or turning it on for one that's ready where there's a queue, which puts it in. A
        queue that isn't GitHub's says what's in it only in its comment, so where that
        can't be read, one that's ready with its box ticked is taken to be.
        """
        pull, status = pull or self._pull(env), self._status(env)
        if pull is None or not pull.open:
            self.toast(f"{render.names([env])} has no open pull request.", "warning")
            return
        where = self._where(env, pull)
        # Ready all the way down its stack: until what it's stacked on is, it waits.
        ready = status.ready(pull) if status is not None else pull.ready
        held = self._unapproved(env)
        if held and not pull.asked and not pull.in_queue:
            self.toast(f"Nothing in the stack merges until it's all approved: {held}.", "warning")
            return
        if pull.queued is not None:
            place = pr.queued(pull.queued, pull.queue).removeprefix("queued ")
            change = OUT
            asked = ConfirmScreen(
                f"Take {where} out of the merge queue?",
                f"It loses its place there, {place}.",
                yes="Take it out",
            )
        elif pull.in_queue and not pull.ticked:
            # The queue unticks the box itself as it comes to merge one, and one you've
            # unticked is in the queue until it's let go. Either way there's no box to untick.
            done = f"The merge queue is finishing with #{pull.number}: its box is already unticked."
            self.toast(done, "warning")
            return
        elif pull.in_queue:
            change = OFF
            place = pr.queued(pull.place, pull.queue, "").strip() if pull.place else ""
            asked = ConfirmScreen(
                f"Take {where} out of the merge queue?",
                f"It loses its place there, {place}." if place else "It loses its place there.",
                yes="Take it out",
            )
        elif pull.box and pull.ticked and ready and not pull.stage:
            change = OFF
            asked = ConfirmScreen(
                f"Take {where} back from the merge queue?",
                "It's approved and passing, so it's likely in there, and loses its place.",
                yes="Take it back",
            )
        elif ready and not pull.asked and (pull.box or (status and status.queue is not None)):
            change = ON
            asked = ConfirmScreen(
                f"Put {where} in the merge queue?",
                yes="Queue it",
                note="It's approved and passing, so it goes in now.",
            )
        else:
            self.spawn(partial(self._merge, env, pull, OFF if pull.asked else ON))
            return

        def answered(yes: bool | None, pull: PullRequest = pull) -> None:
            if yes:
                self.spawn(partial(self._merge, env, pull, change))

        self.app.push_screen(asked, answered)

    def _merge(self, env: Env, pull: PullRequest, change: str) -> None:
        """Have GitHub make the `change`, and say how it went. Runs off to one side.

        A pull request with the merge queue's box on it has that ticked or unticked. So has
        one GitHub won't merge itself, if it turns out to have the box after all: GitHub
        only sends some of what's under a pull request, so the box can go unseen.
        """
        where = self._where(env, pull)
        box = pull.box
        doing, couldnt = {
            ON: (f"Turning auto-merge on for {where}…", "Couldn't turn auto-merge on for"),
            OFF: (f"Turning auto-merge off for {where}…", "Couldn't turn auto-merge off for"),
            OUT: (f"Taking {where} out of the merge queue…", "Couldn't dequeue"),
        }[change]
        if box and change != OUT:
            back = "out of" if pull.in_queue else "back from"
            doing, couldnt = {
                ON: (f"Asking the merge queue to take {where}…", "Couldn't queue"),
                OFF: (f"Taking {where} {back} the merge queue…", "Couldn't dequeue"),
            }[change]
        self.say.doing(doing)
        try:
            if change == OUT:
                github.dequeue(pull.id)
            elif box:
                github.tick(pull.id, on=change == ON)
            else:
                try:
                    github.auto_merge(pull.id, on=change == ON)
                except (github.Clean, github.NoGh):
                    raise
                except GitHubError as e:
                    if change != ON:
                        raise
                    try:
                        box = github.tick(pull.id)
                    except github.NoBox:
                        raise e from None
        except github.Clean:
            ready = f"{where} can be merged as it stands, so GitHub has nothing to wait for."
            self.on_ui(self._not_updated, ready, False)
        except GitHubError as e:
            self.on_ui(self._not_updated, f"{couldnt} {where}.", False, str(e))
        else:
            self.on_ui(self._merge_changed, env, pull, change, box)
        finally:
            self.say.doing("")

    def _merge_changed(self, env: Env, pull: PullRequest, change: str, box: str = "") -> None:
        """Say that `change` was made. `box` is the comment the merge queue's box is in, if
        ticking or unticking that is how it was."""
        where = self._where(env, pull)
        said = {
            ON: f"GitHub will merge {where} itself once it can",
            OFF: f"GitHub won't merge {where} itself any more",
            OUT: f"Took {where} out of the merge queue",
        }[change]
        if box and change != OUT:
            back = "out of" if pull.in_queue else "back from"
            said = {
                ON: f"The merge queue will take {where} once it can",
                OFF: f"Took {where} {back} the merge queue",
            }[change]
        self.log_line(render.success_line(said))
        self.toast(f"{said}.", title="Pull request")
        now: dict[str, Any] = {"automerge": change == ON}
        if box and change != OUT:
            now = {"box": box, "ticked": change == ON}
            if change == OFF:
                now["stage"] = ""  # the queue takes a while to say it's let go of it
        if change == OUT:
            now["queued"] = None
        # What you've since decided stands, whatever oo was going to do about its box.
        key = self._address(env, pull)
        self._reticks.pop(key, None)
        self._let_go.pop(key, None)
        if box and change == OFF:
            self._let_go[key] = time.monotonic()
        self._changed_here(env, pull, now)

    def _changed_here(self, env: Env, pull: PullRequest, now: dict[str, Any]) -> None:
        """Have what's on the screen say what's `now` so of `pull`'s merging right away,
        till GitHub says so itself. An answer it was already putting together is from
        before this, so it's put right."""
        self._ours[self._address(env, pull)] = (time.monotonic(), now)
        if self.github is not None:
            self.github = self._with_ours(self.github, 0.0)
        self.draw()

    def _with_ours(self, found: dict[str, BranchStatus], sent: float) -> dict[str, BranchStatus]:
        """`found`, an answer GitHub was asked for at `sent`, with what you've changed about
        a pull request's merging since then, which it's too old to know of."""
        envs = {env.id: env for env in self.envs}
        self._ours = {key: ours for key, ours in self._ours.items() if ours[0] > sent}
        fixed = dict(found)
        for env_id, status in found.items():
            env = envs.get(env_id)
            if env is None:
                continue

            def mended(pull: PullRequest, env: Env = env) -> PullRequest:
                ours = self._ours.get(self._address(env, pull))
                return replace(pull, **ours[1]) if ours else pull

            stack = tuple(mended(pull) for pull in status.stack)
            # Its own is the one in the stack, so the two stay the same.
            own = next(
                (p for p, q in zip(stack, status.stack, strict=True) if q is status.pr), None
            )
            pr = own or (mended(status.pr) if status.pr else None)
            if pr is not status.pr or stack != status.stack:
                fixed[env_id] = replace(status, pr=pr, stack=stack)
        return fixed

    # Keeping bk signed in.

    def _keep(self) -> None:
        """Keep bk signed in on whatever's running, until oo closes. Runs in a thread of its own.

        It looks whenever the list is refreshed, and every KEEP_EVERY seconds regardless. It
        never waits on the screen, so it carries on while oo has stepped aside for an SSH
        session, when nothing on the screen is being refreshed. What it does reaches the
        screen as a message, to be shown once the screen is back.
        """
        while True:
            self._nudge.wait(KEEP_EVERY)
            self._nudge.clear()
            if self._leaving.is_set():
                return
            if self.keeper.off or self.asleep is not None:
                continue  # until it's turned on in the settings, or oo has started up again
            try:
                running = self._running_ids()
                kept = self.keeper.tend(running, prepare=ops.ensure_ssh) if running else None
            except Exception as e:
                # A bug in here shouldn't pass for bk being looked after.
                self.post_message(Tended(Kept(problem=f"Something went wrong in oo: {e!r}")))
                return
            if kept and not self._leaving.is_set():
                self.post_message(Tended(kept))

    def _running_ids(self) -> list[str]:
        """The IDs of what's running: going by the list on screen, or by Ona once that's stale."""
        envs = self.envs
        if time.monotonic() - self._listed > STALE_AFTER:
            try:
                envs = ona.list_envs(timeout=30)
            except OnaError:
                return []
        return [e.id for e in envs if e.running]

    @on(Tended)
    def _kept(self, message: Tended) -> None:
        """Say what the keeper did: in the log, and in a notification."""
        kept = message.kept
        if kept.problem:
            said = f"Not keeping bk signed in. {kept.problem}"
            self.log_line(render.warning_line(said))
            self.toast(said, "warning", title="Buildkite")
            return
        by_id = {e.id: e for e in self.envs}
        if kept.signed_in and kept.login:
            there = [by_id[i] for i in kept.signed_in if i in by_id]
            where = render.names(there) if there else f"{len(kept.signed_in)} environments"
            done = "Renewed your Buildkite token in" if kept.renewed else "Signed bk in on"
            # The keeper renews it the moment it runs out, so that's the time worth knowing.
            runs_out = kept.login.expires
            note = f"will auto-refresh at {runs_out.astimezone(UTC):%H:%M} UTC" if runs_out else ""
            self.log_line(render.success_line(f"{done} {where}", note))
            self.toast(f"{done} {where}", title="Buildkite")
        for env_id, why in kept.failed:
            # Once per environment is enough: one without bk will fail the same way every hour.
            if env_id not in self._bk_warned:
                self._bk_warned.add(env_id)
                name = render.names([by_id[env_id]]) if env_id in by_id else env_id
                said = f"Couldn't sign bk in on {name}."
                self.log_line(render.warning_line(said), why)
                self.toast(f"{said} {why or ''}".strip(), "warning", title="Buildkite")

    # What's on the screen.

    def _under_cursor(self) -> str:
        """What the row the cursor is on stands for: an environment's ID, or a group's heading."""
        row = self.query_one(EnvTable).cursor_row
        return self._stands[row] if 0 <= row < len(self._stands) else ""

    @property
    def selected(self) -> Env | None:
        """The environment the cursor is on."""
        chosen = self._under_cursor()
        return next((e for e in self.envs if e.id == chosen), None)

    @property
    def selected_group(self) -> str | None:
        """The group whose heading the cursor is on, if it's on one that has a name."""
        chosen = self._under_cursor()
        return chosen.removeprefix(GROUP) if chosen.startswith(GROUP) and chosen != GROUP else None

    def _status(self, env: Env) -> BranchStatus | None:
        return (self.github or {}).get(env.id)

    def _shown_status(self, env: Env) -> BranchStatus | None:
        """How `env`'s branch stands as the list shows it, which may be with no sign of the
        merged ones in its stack. What oo does of its own accord goes by `_status`."""
        return self._shows.get(env.id)

    def draw(self) -> None:
        """Bring the table in line with what we know, keeping the cursor on what it was on."""
        self._shows = self.github or {}
        if not self.settings.merged:
            self._shows = github.without_merged(self._shows, self.stacked)
        table = self.query_one(EnvTable)
        now = datetime.now(UTC)
        sections = self.groups.sections(self.envs)
        envs = [env for _, members in sections for env in members]
        headings, cells = render.env_cells(envs, branch_prefix(), github=self.github)
        at = headings.index("Branch")
        for env, row in zip(envs, cells, strict=True):
            if env.branch == "main" and env.created and now - env.created < NEW_FOR:
                row[at] = Text.assemble(row[at], (NEW, render.FAINT))
        # What's about a pull request goes to the right of what's about the environment.
        pulled = "PR" in headings
        if pulled:
            gone = headings.index("PR")
            headings = [h for h in headings if h != "PR"]
            cells = [[cell for i, cell in enumerate(row) if i != gone] for row in cells]
        if "Changes" in headings:
            at = headings.index("Changes")
            cells = [[*row[:at], Text(row[at].plain), *row[at + 1 :]] for row in cells]
        # What Claude Code is up to gets a column of its own, once it's up to anything anywhere.
        agents = {env.id: self._agents(env) for env in envs}
        going = any(cell.plain for cell in agents.values())
        own = {env.id: attention.instance(env, self._status(env), now) for env in envs}
        lefts = {
            env.id: [*row, *([agents[env.id]] if going else []), self._attention(env, own[env.id])]
            for env, row in zip(envs, cells, strict=True)
        }
        left = ["flag", *headings, *(["Agents"] if going else []), "Attention"]
        laid = [(name, members, self._blocks(members)) for name, members in sections]
        pulls = [
            (block[0][0], pull) for _, _, blocks in laid for block in blocks for pull in block[1]
        ]
        needs = {
            self._address(env, pull): attention.review(
                pull, self.settings.threads, self._holding(env, pull)
            )
            for env, pull in pulls
            if pull
        }
        reviewed = any(pull and (pull.checks or pull.reviews) for _, pull in pulls)
        right = [
            "PR",
            *(["CI", "Review"] if reviewed else []),
            *(["PR attention"] if any(needs.values()) else []),
        ]
        headings = [*left, *(["divider", *right] if pulled else [])]
        # With groups, each gets a heading of its own, and so does what's in none.
        keys: list[str] = []
        stands: list[str] = []
        rows: list[list[Text]] = []
        owns: dict[int, int] = {}
        spans: dict[int, range] = {}
        lands: dict[int, int] = {}
        flagged = 0
        for name, members, blocks in laid:
            if self.groups.names:
                keys.append(key := f"{GROUP}{name or ''}")
                stands.append(key)
                heading = Text.assemble(
                    (name or "No group", f"bold {render.ACCENT}" if name else render.FAINT),
                    (f"  {len(members)}", render.FAINT),
                )
                rows.append([Text(""), heading, *(Text("") for _ in headings[2:])])
            left_to_go = len(members)
            for block_envs, block_pulls, indents in blocks:
                seats, theirs = self._seats(block_envs, block_pulls)
                height = max(len(block_pulls), max(seats) + 1)
                first = len(rows)
                worked = set(theirs.values())
                # The flag goes on an environment's own row: for a pull request in its stack
                # that wants you, the one it's on, or else the nearest.
                flags: set[int] = set()
                for r in range(height):
                    env = seats.get(r)
                    if env and self._wants_you(env, own[env.id]):
                        flags.add(r)
                    pull = block_pulls[r] if r < len(block_pulls) else None
                    address = self._address(block_envs[0], pull) if pull else ""
                    if pull and any(not flag.good for flag in needs.get(address, [])):
                        flags.add(self._nearest(seats, r))
                for r in range(height):
                    env = seats.get(r)
                    pull = block_pulls[r] if r < len(block_pulls) else None
                    row = lefts[env.id] if env else [Text("") for _ in left[1:]]
                    if self.groups.names:
                        # A line from each environment back up to its group's heading.
                        # Only the line is dim: the name keeps the look it has anywhere else.
                        left_to_go -= env is not None
                        on_it = LAST if not left_to_go else BRANCH
                        line = on_it if env else ("│  " if left_to_go else "   ")
                        row = [Text.assemble((line, render.FAINT), row[0]), *row[1:]]
                    if pulled:
                        cells_right = [Text("") for _ in right]
                        if r < len(block_pulls):
                            indent = indents[r] if r < len(indents) else 0
                            fork = indent and (r == 0 or indents[r - 1] < indent)
                            set_in = ("  " * (indent - 1) + ("└ " if fork else "  ")) * bool(indent)
                            mark = OWN if height > 1 and r in worked else ""
                            env_for = env or block_envs[0]
                            cells_right = self._pull_cells(env_for, pull, right, set_in, mark)
                        row = [
                            *row,
                            Text(
                                self._bracket(r, height, r < len(block_pulls)), style=render.FAINT
                            ),
                            *cells_right,
                        ]
                    wants = r in flags
                    flagged += wants
                    rows.append([Text(FLAG if wants else "", style=render.AMBER), *row])
                    if env:
                        keys.append(env.id)
                        stands.append(env.id)
                    else:
                        # It stands for the nearest environment in its stack.
                        near = self._nearest(seats, r)
                        keys.append(f"{block_envs[0].id}:{r}")
                        stands.append(seats[near].id)
                        lands[first + r] = first + near
                    if height > 1:
                        spans[first + r] = range(first, first + height)
                if height > 1:
                    owns.update({first + seat: first + row for seat, row in theirs.items()})
        # Each column is as wide as its widest cell, with a space either side. In a pane too
        # narrow for them all, the ones that say least go first: the flag still shows, and
        # what's under the list explains it.
        for extra in SPARE:
            needs_width = [
                max(len(LABELS.get(heading, heading)), *(row[i].cell_len for row in rows), 1) + 2
                for i, heading in enumerate(headings)
            ]
            if sum(needs_width) <= self.size.width:
                break
            if extra in headings:
                gone = headings.index(extra)
                headings = [h for i, h in enumerate(headings) if i != gone]
                rows = [[cell for i, cell in enumerate(row) if i != gone] for row in rows]
        chosen, was_at = self._under_cursor(), table.cursor_row
        for env in self.envs:
            if details := self.oo.details.get(env.id):
                details.follow(env, self._status(env))
        if headings != self._headings:
            table.clear(columns=True)
            for heading in headings:
                table.add_column(LABELS.get(heading, heading), key=heading)
            self._headings, self._shown = headings, []
        split = headings.index("divider") if "divider" in headings else None
        self._stands = stands
        if keys == self._shown:
            for key, row in zip(keys, rows, strict=True):
                for heading, cell in zip(headings, row, strict=True):
                    table.update_cell(key, heading, cell, update_width=True)
        else:
            table.clear()
            for key, row in zip(keys, rows, strict=True):
                table.add_row(*row, key=key)
            self._shown = keys
            if chosen in keys:
                table.move_cursor(row=keys.index(chosen))
            elif not chosen and keys and keys[0].startswith(GROUP) and len(keys) > 1:
                table.move_cursor(row=1)  # start on an environment, not a heading
            elif chosen and keys:
                # What the cursor was on has gone. It stays where it was, not back at the top.
                table.move_cursor(row=min(was_at, len(keys) - 1))
        table.lay_out(split, owns, spans, lands)
        if table.cursor_row in lands:
            table.move_cursor(row=lands[table.cursor_row])  # onto an environment, always
        self._flagged = flagged
        self._title(flagged)
        self.describe()
        self.show_pet()

    def _blocks(
        self, members: list[Env]
    ) -> list[tuple[list[Env], list[PullRequest | None], tuple[int, ...]]]:
        """`members` as they go in the list: each on its own beside its pull request, or
        those on one stack together, beside the whole of it, each in the order of where
        its branch is in the stack. Each comes with how far each pull request is set in."""
        blocks: list[tuple[list[Env], list[PullRequest | None], tuple[int, ...]]] = []
        at: dict[tuple[str, ...], int] = {}
        for env in members:
            status = self._shown_status(env)
            if status is None or not status.stack:
                blocks.append(([env], [status.pr if status else None], ()))
                continue
            key = tuple(self._address(env, pull) for pull in status.stack)
            if key in at:
                blocks[at[key]][0].append(env)
            else:
                at[key] = len(blocks)
                blocks.append(([env], list(status.stack), status.indents))
        for block_envs, block_pulls, _ in blocks:
            if len(block_pulls) > 1:
                where = {self._address(block_envs[0], p): i for i, p in enumerate(block_pulls) if p}

                def place(env: Env, where: dict[str, int] = where) -> int:
                    pull = self._pull(env)
                    return where.get(self._address(env, pull), 0) if pull else 0

                block_envs.sort(key=place)
        return blocks

    @staticmethod
    def _nearest(seats: Mapping[int, Env], r: int) -> int:
        """The row of a stack's nearest environment to its row `r`, the higher of two as near."""
        return min(seats, key=lambda seat: (abs(seat - r), seat))

    @staticmethod
    def _bracket(r: int, height: int, pulled: bool) -> str:
        """The divider on row `r` of a stack `height` rows tall, which binds its rows on
        both sides together, or just an arm for an environment on its own. `pulled` is
        whether the row has one of the stack's pull requests."""
        if height == 1:
            return ALONE
        if r == 0:
            return OPENS
        if r == height - 1:
            return CLOSES if pulled else ARMLESS_CLOSES
        return AMID if pulled else ARMLESS

    def _seats(
        self, block_envs: list[Env], block_pulls: list[PullRequest | None]
    ) -> tuple[dict[int, Env], dict[int, int]]:
        """Which of a stack's rows each of `block_envs` goes on: its own pull request's,
        where that's free, or else the next one that is. Then the row of each one's own
        pull request, by the row it's on."""
        where = {self._address(block_envs[0], p): i for i, p in enumerate(block_pulls) if p}
        seats: dict[int, Env] = {}
        theirs: dict[int, int] = {}
        for env in block_envs:
            pull = self._pull(env)
            mine = where.get(self._address(env, pull)) if pull else None
            seat = mine if mine is not None else 0
            while seat in seats:
                seat += 1
            seats[seat] = env
            theirs[seat] = mine if mine is not None else seat
        return seats, theirs

    def _pull_cells(
        self, env: Env, pull: PullRequest | None, right: list[str], set_in: str, mark: str
    ) -> list[Text]:
        """What the list says of `pull`, one of `env`'s stack, under the headings in `right`.
        `set_in` goes before it, for one past a fork, and `mark` after, for one an
        environment's branch is on. No pull request at all gets a dash under PR, so that
        the column never reads as something still on its way."""
        if pull is None:
            return [Text(NO_PR, style=render.FAINT), *(Text("") for _ in right[1:])]
        reviewed = "CI" in right
        number = pr.number(pull) if reviewed else render.pull_request(BranchStatus(pr=pull))
        cells = [Text.assemble((set_in, render.FAINT), number, (mark, render.FAINT))]
        if reviewed:
            blocking = self.settings.threads_block
            cells += [pr.checks(pull, manual=self._left_out(env, pull)), pr.reviews(pull, blocking)]
        if "PR attention" in right:
            flags = attention.review(pull, self.settings.threads, self._holding(env, pull))
            cells.append(
                Text(", ").join(
                    Text(flag.short, style=render.GREEN if flag.good else render.AMBER)
                    for flag in flags
                )
            )
        return cells

    def wants(
        self, env: Env, status: BranchStatus | None, now: datetime | None = None
    ) -> list[attention.Flag]:
        """What's worth a look about `env`, going by your settings."""
        return attention.flags(env, status, now, self.settings.threads)

    def _wants_you(self, env: Env, flags: list[attention.Flag]) -> bool:
        """Whether `env` gets the flag: there's something for you to do about it."""
        return any(not flag.good for flag in flags) or bool(self._waiting(env))

    def _attention(self, env: Env, flags: list[attention.Flag]) -> Text:
        """Why `env` wants a look. Of what Claude is up to there, only that it's waiting on you."""
        parts = [
            Text(flag.short, style=render.GREEN if flag.good else render.AMBER) for flag in flags
        ]
        if self._waiting(env):
            parts.append(Text("Claude needs you", style=render.AMBER))
        return Text(", ").join(parts)

    def _states(self, env: Env) -> list[str]:
        """What each Claude Code session in `env` last said it was doing, through its hooks.

        One with no hooks says nothing, and oo doesn't guess.
        """
        return [kept.state for kept in self.oo.found.get(env.id, [])] if env.running else []

    def _waiting(self, env: Env) -> int:
        """How many agents and Claude Code sessions in `env` are waiting on an answer from you."""
        details = self.oo.details.get(env.id)
        return (details.waiting if details else 0) + self._states(env).count(tmux.WAITING)

    def _agents(self, env: Env) -> Text:
        """What Claude Code is up to in `env`: its own sessions there, and oo's agents."""
        details = self.oo.details.get(env.id)
        if env.id in self._reviving:
            return Text("resuming sessions", style=render.ACCENT)
        if waiting := self._waiting(env):
            return Text(f"{waiting} waiting", style=render.AMBER)
        agents = details.working if details else 0
        if working := agents + self._states(env).count(tmux.WORKING):
            return Text(f"{working} working", style=render.ACCENT)
        sessions = self.sessions_in(env)
        if sessions and env.running:
            return Text(f"{sessions} session{'' if sessions == 1 else 's'}", style=render.FAINT)
        if not env.running and (left := self.left.get(env.id)):
            # The ones its stopping ended, which come back when it's next running.
            return Text(f"{len(left.sessions)} to resume", style=render.FAINT)
        if details and any(pane.turns for pane in details.panes):
            return Text("done", style=render.GREEN)
        return Text("")

    def on_resize(self) -> None:
        self._place_mail()
        if self._answered:
            self.draw()
        self._keys()
        self.show_pet()

    def _title(self, flagged: int = 0) -> None:
        running = sum(1 for e in self.envs if e.running)
        parts = [
            f"{len(self.envs)} environment{'' if len(self.envs) == 1 else 's'}",
            f"{running} running",
            f"{flagged} to look at" if flagged else "",
            "Ona isn't answering" if self._problem else "",
        ]
        self.app.sub_title = " · ".join(part for part in parts if part)
        strip = Text.assemble((" oo", f"bold {render.ACCENT}"))
        for part in (part for part in parts if part):
            wants = "to look at" in part or "answering" in part
            strip.append("  ·  " if strip.plain != " oo" else "   ", style=render.FAINT)
            strip.append(f"{FLAG} {part}" if wants else part, style=render.AMBER if wants else "")
        self.query_one("#strip", Static).update(strip)

    @on(DataTable.RowHighlighted)
    def describe(self) -> None:
        """Say more about the environment the cursor is on, under the list, and show only
        the messages to do with it."""
        self._keys()
        self.query_one(Messages).show(self._about())
        self._aim()
        detail = self.query_one("#detail", Static)
        self.show_corner()
        env = self.selected
        if group := self.selected_group:
            count = sum(1 for e in self.envs if self.groups.of.get(e.id) == group)
            holds = f"{count} environment{'' if count == 1 else 's'}" if count else "nothing yet"
            detail.update(Text(f"{group} is a group of yours, with {holds} in it.", render.FAINT))
            return
        if env is None:
            empty = self._answered and not self.envs
            detail.update("You don't have any environments yet." * empty)
            return
        lines = [
            Text.assemble(
                (env.branch or env.name or env.id, "bold"),
                (
                    f"  {env.repo} · {env.phase} · created {render.created(env.created)}"
                    f" · {env.short_id}",
                    render.FAINT,
                ),
            )
        ]
        status = self._status(env)
        for flag in self.wants(env, status):
            mark, look = ("✓ ", render.GREEN) if flag.good else (f"{FLAG} ", render.AMBER)
            lines.append(Text.assemble((mark, look), flag.detail))
        if env.changes:
            more = env.changed_count - len(env.changes[:4])
            listed = ", ".join(env.changes[:4]) + (f" and {more} more" if more > 0 else "")
            lines.append(Text(f"Uncommitted: {listed}", style=render.FAINT))
        pull = status.pr if status else None
        status = self._shown_status(env)
        if status is not None and status.stack:
            # Each in the stack gets a line, bottom first, with the one its branch is on in bold.
            ours = self._address(env, pull) if pull else ""
            for each, indent in zip(status.stack, status.indents, strict=True):
                mine = self._address(env, each) == ours
                stands = self._stands_of(env, each) if each.open else []
                title = Text(each.title, style="bold" if mine else "")
                said = Text.assemble("  " * indent, self._numbered(each, mine), " ", title)
                lines.append(Text("  ").join([said, *self._state(each), *stands]))
        elif pull is not None and pull.title:
            said = Text.assemble(self._numbered(pull), " ", pull.title)
            lines.append(Text("  ").join([said, *self._state(pull)]))
            if stands := self._stands_of(env, pull):
                lines.append(Text("  ").join(stands))
        if env.ticket:
            url = self.ticket_url(env)
            ticket = links.to(url, render.FAINT) if url else render.FAINT
            lines.append(Text.assemble(("Ticket ", render.FAINT), (env.ticket, ticket)))
        detail.update(Text("\n").join(lines))

    @staticmethod
    def _numbered(pull: PullRequest, bold: bool = False) -> Text:
        """A pull request's number as it starts its line under the list, linked."""
        look = render.BLUE if pull.merging else render.PURPLE if pull.state == "merged" else ""
        look = f"{look or render.FAINT}{' bold' if bold else ''}"
        return Text(f"#{pull.number}", style=links.to(pull.url, look) if pull.url else look)

    @staticmethod
    def _state(pull: PullRequest) -> list[Text]:
        """Whether it's a draft, merged or closed, after its title under the list, as the
        list says beside its number. Nothing while it's open."""
        if pull.state not in ("draft", "merged", "closed"):
            return []
        return [Text(pull.state, style=render.PR_LOOKS[pull.state])]

    def _stands_of(self, env: Env, pull: PullRequest) -> list[Text]:
        """How `pull`'s checks and reviews stand, for under the list. In the merge queue its
        place there is all there is to say of it."""
        reviews = pr.reviews(pull, self.settings.threads_block)
        reviews = Text("") if pull.open and pull.in_queue else reviews
        stands = [cell for cell in (pr.checks(pull), reviews) if cell.plain]
        if self._left_out(env, pull):
            stands.append(Text("oo won't update its branch when checks fail", style=render.FAINT))
        return stands

    def show_corner(self) -> None:
        """Say in the corner under the list how long since each sync that's behind last
        worked, and how long the merge queue is."""
        if not self.is_mounted:
            return
        said = [*self.syncs.said(), Text(self._queues())]
        corner = Text(" · ").join(part for part in said if part.plain)
        self.query_one("#detail", Static).border_title = corner

    def _queues(self) -> str:
        """How long the merge queue is, like `mq length 37`, whatever the cursor is on.

        With environments in more than one repository that has a queue, each is named.
        """
        long: dict[str, int] = {}
        for env in self.envs:
            status = self._status(env)
            if status is not None and status.queue is not None:
                long[env.repo] = status.queue
        if len(long) > 1:
            return "mq length: " + " · ".join(f"{repo} {n}" for repo, n in sorted(long.items()))
        return "".join(f"mq length {n}" for n in long.values())

    # Your pet, while you keep one: see `oo.pet`.

    def show_pet(self) -> None:
        """Draw your pet as it is now, in the lower right corner of the list, if there's
        room for it there. Say so when it's grown into something new."""
        if not self.is_mounted:
            return
        box = self.query_one(PetBox)
        pet = self.pet
        room = self.query_one("#listing").size
        box.display = pet is not None and room.width >= PET_ROOM and room.height > PET_TALL
        if pet is None:
            return
        if box.display:
            # Over the list, clear of its scroll bars, and not taking any of its room.
            table = self.query_one(EnvTable)
            right = table.scrollbar_size_vertical if table.show_vertical_scrollbar else 0
            below = table.scrollbar_size_horizontal if table.show_horizontal_scrollbar else 0
            corner = (room.width - PET_WIDE - right, room.height - PET_TALL - below)
            if (box.styles.offset.x.value, box.styles.offset.y.value) != corner:
                box.styles.offset = corner
        now = datetime.now(UTC)
        stage = pet.stage(now)
        if self._pet_stage is not None and stage != self._pet_stage and stage in NEWS:
            said = f"{pet.name} {NEWS[stage]}"
            self.log_line(render.success_line(said))
            self.toast(said, title="Your pet")
        self._pet_stage = stage
        if box.display:
            box.show(pet, self.pet_mood(now), now, self.pet_frame())

    def pet_mood(self, now: datetime) -> str:
        """How your pet is just now: asleep with nothing of yours running, unwell while
        enough pull requests of yours have failing checks, and eager while something wants
        a look."""
        if self.pet is None:
            return HAPPY
        treat, until = self._treat
        failing = sum(
            1
            for _, pull in self._every()
            if pull.open and pull.checks is not None and pull.checks.state == "failing"
        )
        return self.pet.mood(
            now,
            awake=any(env.running for env in self.envs),
            failing=failing,
            eager=self._flagged > 0,
            treat=treat if time.monotonic() < until else "",
        )

    @staticmethod
    def pet_frame() -> int:
        """Which frame of itself your pet is showing: the next, each second."""
        return int(time.monotonic() / FRAME)

    def tend(self, pet: Pet, treat: str = "") -> None:
        """Keep your pet as it now is, in the middle of a `treat` if it's had one, and show it."""
        self.pet = pet
        store.save_pet(pet)
        if treat:
            self._treat = (treat, time.monotonic() + TREAT_FOR)
        self.show_pet()

    def _feed_pet(self, meals: list[str], approved: int) -> None:
        """Give your pet the pull requests of yours that have merged, and cheer it with the
        ones that have been approved. An egg has nothing yet."""
        pet, now = self.pet, datetime.now(UTC)
        if pet is None or not pet.hatched(now) or not (meals or approved):
            return
        for meal in meals:
            pet = pet.feed(now, MEAL, meal)
            self.log_line(render.success_line(f"{pet.name} ate {meal}"))
        if approved:
            pet = pet.cheer(now, approved)
        self.tend(pet, EATING if meals else LOVED)

    def action_pet(self) -> None:
        """Look in on your pet, if you keep one. Without one, p does nothing."""
        if self.pet is not None:
            self.app.push_screen(PetScreen(self))

    def action_copy_text(self) -> None:
        """Copy the text you've selected with the mouse, as Textual would, but through the
        system's own tool too, since macOS's Terminal ignores the way Textual copies."""
        selected = self.get_selected_text()
        if not selected:
            raise SkipAction()
        clipboard.copy(self.app, selected)
        self.toast("Copied.")

    def watch_selections(self) -> None:
        """Say ctrl+c copies what's selected while there's some: Esc or a click clears it."""
        if self.is_mounted:
            self._keys()

    def _keys(self) -> None:
        """Name, along the bottom, the keys that do something where the cursor is."""
        if self.get_selected_text():
            shown = [("ctrl+c", "copy"), ("esc", "unselect")]
            self.query_one("#hints", Static).update(footer.line(shown, self.size.width - 2))
            return
        if self.query_one(Messages).writing:
            shown = [("enter", "send"), ("tab", "who it's to"), ("esc", "back to the list")]
            self.query_one("#hints", Static).update(footer.line(shown, self.size.width - 2))
            return
        env = self.selected
        results = ("b", "background") if self.ran else None
        down = ("S", "shut down") if any(e.phase in ACTIVE for e in self.envs) else None
        mail = ("m", "message")
        rest = [("n", "new"), ("r", "refresh"), down, mail, ("L", "log"), (",", "settings")]
        rest.append(("?", "keys"))
        if self.selected_group:
            shown = [
                ("G", "rename group"),
                ("d", "delete group"),
                results,
                ("n", "new in it"),
                *rest[1:],
            ]
        elif env is None:
            shown = [results, *rest]
        else:
            stopped = env.phase == "stopped"
            shown = [
                ("enter", "details"),
                ("o", "open"),
                self.github_key(env),
                ("s", "start" if stopped else "stop"),
                ("l", "library"),
                results,
                ("d", "delete"),
                ("G", "group"),
                *rest,
            ]
        self.query_one("#hints", Static).update(footer.line(shown, self.size.width - 2))

    def log_line(self, line: Text, detail: str | None = None) -> None:
        """Add to what oo has done, which L shows. What's worth knowing right away is a toast."""
        self.history.append(Done(line, detail or ""))
        del self.history[:-HISTORY]  # oo can be left open for weeks

    def action_log(self) -> None:
        where = lambda env: render.names([env])  # noqa: E731
        whose = abouts(self.envs, self.groups.of, where, branch_prefix(), self._old_names())
        self.app.push_screen(LogScreen(self.history, whose, self.settings.gists))

    def action_clear(self) -> None:
        """Empty the log and the messages under the list, and delete the messages in every
        environment, as far as they've been sent: now in the running ones, and in the rest
        when they're next watched. A message sent before now that's only heard of later
        stays out of both. Messages say when they were sent to the second, and one sent in
        this one is kept, rather than one sent just after being lost."""
        self.cleared = datetime.now(UTC).replace(microsecond=0)
        store.save_cleared(self.cleared)
        self.history.clear()
        self.heard.clear(self.cleared)
        self._ungisted.clear()
        if self.oo.gists:  # the messages they're of are gone
            self.oo.gists.clear()
            store.save_gists(self.oo.gists, gist.ASKED)
        self.query_one(Messages).clear()
        for env in self.envs:
            if env.running:
                self.spawn(partial(self._forget_mail, env.id, self.cleared))
        self.toast("Cleared the log and deleted the messages.")

    def _forget_mail(self, env_id: str, before: datetime) -> None:
        """Delete the messages in an environment from before `before`. Runs off to one side.
        If it can't be reached, they go when its watch next starts."""
        with contextlib.suppress(*ops.ERRORS):
            tmux.forget(env_id, before)

    def toast(self, message: str, severity: SeverityLevel = "information", title: str = "") -> None:
        self.app.notify(message, title=title, severity=severity, markup=False)

    # The keys.

    def _chosen(self) -> Env | None:
        env = self.selected
        if env is None:
            self.app.bell()
        return env

    @property
    def oo(self) -> OoApp:
        assert isinstance(self.app, OoApp)
        return self.app

    @on(DataTable.RowSelected)
    def action_details(self) -> None:
        if env := self._chosen():
            self.open_details(env)

    def open_details(self, env: Env) -> DetailsScreen:
        """Show `env` up close: the screen made for it the first time, with all it has going."""
        screen = self.oo.details.get(env.id)
        if screen is None:
            screen = self.oo.details[env.id] = DetailsScreen(env, self._status(env), self)
            self.app.install_screen(screen, f"details-{env.id}")
        else:
            screen.follow(env, self._status(env))
        if screen not in self.app.screen_stack:
            if isinstance(self.app.screen, DetailsScreen):
                self.app.screen.dismiss(None)  # one environment's details at a time
            self.app.push_screen(screen)
        return screen

    def action_open(self) -> None:
        if env := self._chosen():
            self.open_in(env)

    def open_in(self, env: Env) -> None:
        """Ask where to open `env`, and open it there."""
        pull = self._pull(env)
        number = f"#{pull.number}" if pull and pull.url else ""
        missing = {} if number else {OpenScreen.PULL: "it has none"}
        stack = self._stack(env)
        if not any(p.url for p in stack):
            missing[OpenScreen.STACK] = "they have no addresses yet"
        if not env.ticket:
            missing[OpenScreen.TICKET] = "its branch isn't named for one"
        elif not self.ticket_url(env):
            missing[OpenScreen.TICKET] = "the settings don't say where tickets live"
        places = {
            OpenScreen.SESSION: self.new_session,
            OpenScreen.DESKTOP: self.claude_app,
            OpenScreen.TERMINAL: self.connect,
            OpenScreen.EDITOR: self.editor,
            OpenScreen.PULL: self.pull_request,
            OpenScreen.STACK: self.open_stack,
            OpenScreen.TICKET: self.ticket,
        }

        def chosen(place: str | None) -> None:
            if place:
                places[place](env)

        asked = OpenScreen(render.names([env]), number, env.ticket, missing, len(stack))
        self.app.push_screen(asked, chosen)

    def new_session(self, env: Env) -> None:
        """Open Claude Code in a new session in `env`, in a tab of its details."""
        details = self.open_details(env)
        details.call_after_refresh(details.add_kept)

    def connect(self, env: Env) -> None:
        """Open an SSH session in `env` over what's showing, or come back to one left running."""
        terminals = self.oo.terminals
        screen = terminals.get(env.id)
        if screen is None:
            screen = TerminalScreen(ssh_command(env), f"SSH in {render.names([env])}")
            terminals[env.id] = screen
            self.app.install_screen(screen, f"terminal-{env.id}")
        self.app.push_screen(screen)

    # What the keys do to an environment: the one under the cursor here, or the one whose
    # details are showing, which has the same keys.

    def claude_app(self, env: Env) -> None:
        self.job(partial(ops.open_in_claude, env, list(self.envs), self.say))

    def editor(self, env: Env) -> None:
        editor = os.environ.get("OO_EDITOR") or None
        self.job(partial(ops.open_editor, env, editor, self.say))

    def pull_request(self, env: Env, pull: PullRequest | None = None) -> None:
        """Open `env`'s pull request on GitHub, or `pull` in its stack."""
        pull = pull or self._pull(env)
        if pull and pull.url:
            self.app.open_url(pull.url)
            self.log_line(render.success_line(f"Opened pull request #{pull.number}"))
        else:
            self.toast(f"{render.names([env])} has no pull request.", "warning")

    def action_github(self) -> None:
        if env := self._chosen():
            self.github_menu(env)

    def sessions_in(self, env: Env) -> int:
        """How many Claude Code sessions are going in `env`, as far as oo knows."""
        details = self.oo.details.get(env.id)
        return len(details.kept) if details else len(self.oo.found.get(env.id, []))

    def _at_stake(self, env: Env) -> str:
        """What's going on in `env` that stopping it would end, in words, or nothing."""
        details = self.oo.details.get(env.id)
        sessions, agents = self.sessions_in(env), details.working if details else 0
        parts = [
            f"{sessions} Claude Code session{'' if sessions == 1 else 's'}" if sessions else "",
            f"{agents} agent{'' if agents == 1 else 's'} at work" if agents else "",
        ]
        return " and ".join(part for part in parts if part)

    def action_start_stop(self) -> None:
        if env := self._chosen():
            self.start_stop(env)

    def start_stop(self, env: Env) -> None:
        """Start `env` if it's stopped, or stop it if it's running once you've said yes."""
        label = render.names([env])
        if env.phase == "stopped":
            self.job(partial(ops.start, env, self.say))  # nothing is lost by starting it
            return
        if env.phase not in ACTIVE:
            self.toast(f"{label} is {env.phase}. Give it a moment.", "warning")
            return
        # Stopping it ends what's running in it, which the question says.
        going = self._at_stake(env)
        caution = f"That ends its {going}." if going else ""
        if self.sessions_in(env):
            caution += " Its sessions are resumed when it's next running."

        def answered(yes: bool | None) -> None:
            if yes:
                self.job(partial(ops.stop, env, self.say))

        self.app.push_screen(ConfirmScreen(f"Stop {label}?", caution, yes="Stop it"), answered)

    def action_delete(self) -> None:
        if group := self.selected_group:
            self._delete_group(group)
        elif env := self._chosen():
            self.delete(env)

    def delete(self, env: Env, then: Callable[[], Any] | None = None) -> None:
        """Delete `env` once you've said yes, knowing what goes with it. `then` follows a yes."""
        lost = [attention.unpushed(env, self._status(env)), self._at_stake(env)]
        lost = [part for part in lost if part]
        caution = f"{' and '.join(lost).capitalize()} would go with it." if lost else ""

        def answered(yes: bool | None) -> None:
            if yes:
                # It keeps its place in its group until Ona has finished deleting it.
                self._deleting.add(env.id)
                self.job(partial(ops.delete, env, self.say))
                if then:
                    then()

        self.app.push_screen(
            ConfirmScreen(f"Delete {render.names([env])}?", caution, yes="Delete"), answered
        )

    # Groups: each environment's is the front of its name on Ona, so that every oo of yours
    # has the same ones, a Claude Code session's in an environment included.

    def _retitle(self, envs: list[Env], group: str) -> None:
        """Have Ona put each of `envs` in `group`, or in none, by renaming it. The list
        shows it at once, and goes back to what Ona has if Ona won't."""

        def work() -> None:
            for env in envs:
                try:
                    ona.rename(env.id, fitted(group, env.name))
                except OnaError as e:
                    self.on_ui(self._not_retitled, env, *ops.problem(e))
            self.on_ui(self.reload)

        if envs:
            self.spawn(work)

    def _not_retitled(self, env: Env, message: str, detail: str | None) -> None:
        self.groups.settled(env.id)
        said = f"Couldn't change the group of {render.names([env])}. {message}"
        self.log_line(render.error_line(said), detail)
        self.groups.take(self.envs)
        self.draw()

    def _delete_group(self, group: str) -> None:
        def answered(yes: bool | None) -> None:
            if yes:
                members = [e for e in self.envs if self.groups.of.get(e.id) == group]
                self.groups.remove(group)
                self._retitle(members, "")
                self.draw()

        self.app.push_screen(
            ConfirmScreen(
                f"Delete the group {group}?",
                yes="Delete",
                note="Its environments stay as they are, in no group.",
            ),
            answered,
        )

    def action_group(self) -> None:
        """Put the environment the cursor is on in a group, or rename the group it's on."""
        if group := self.selected_group:

            def renamed(name: str | None) -> None:
                if not name:
                    return
                members = [e for e in self.envs if self.groups.of.get(e.id) == group]
                if not self.groups.rename(group, name):
                    self.toast(f"There's already a group called {name.strip()}.", "warning")
                    return
                name = clean_group(name)
                self._retitle(members, name)
                self.draw()
                # The heading has a new name, and the cursor stays on it.
                heading = f"{GROUP}{name}"
                if heading in self._shown:
                    self.query_one(EnvTable).move_cursor(row=self._shown.index(heading))

            self.app.push_screen(NameScreen("Rename the group", group), renamed)
        elif env := self._chosen():
            self.group(env)

    def ticket_url(self, env: Env) -> str:
        """Where the ticket `env`'s branch is named for is, if oo knows where tickets live."""
        return env.ticket_at(self.settings.ticket_url)

    def ticket(self, env: Env) -> None:
        """Open the ticket `env`'s branch is named for."""
        if url := self.ticket_url(env):
            self.app.open_url(url)
            self.log_line(render.success_line(f"Opened {env.ticket}"))

    def group(self, env: Env) -> None:
        """Choose which group `env` goes in."""

        def chosen(name: str | None) -> None:
            if name is not None and clean_group(name) != self.groups.of.get(env.id, ""):
                self.groups.assign(env.id, name)
                self._retitle([env], clean_group(name))
                self.draw()

        current = self.groups.of.get(env.id)
        names = sorted(self.groups.names, key=str.lower)
        self.app.push_screen(GroupScreen(render.names([env]), names, current), chosen)

    def action_help(self) -> None:
        """Show the keys that work on what the cursor is on."""
        env = self.selected
        where = help.GROUP if self.selected_group else help.ENV if env else help.NOTHING
        stopped = env is not None and env.phase == "stopped"
        self.app.push_screen(HelpScreen(help.fleet(where, stopped, self.pet is not None)))

    def action_settings(self) -> None:
        def chosen(settings: Settings | None) -> None:
            if settings is None or settings == self.settings:
                return
            was, self.settings = self.settings, settings
            settings.save()
            if self._answered:
                self.draw()  # what counts as wanting you may have changed
            if settings.blocking != was.blocking:
                self.action_reload()  # which checks count has changed, so GitHub is asked now
            if settings.pet and not was.pet:
                self.tend(hatch(datetime.now(UTC)))
                self.log_line(render.success_line("Keeping a pet: it hatches in 5 minutes"))
            elif was.pet and not settings.pet:
                self.pet, self._pet_stage = None, None
                store.save_pet(None)
                self.show_pet()
                self.log_line(render.success_line("No longer keeping a pet"))
            if settings.auto_update and not was.auto_update:
                self.log_line(
                    render.success_line("Updating your pull requests' branches when checks fail")
                )
                self._keep_up()
            elif was.auto_update and not settings.auto_update:
                self.log_line(render.success_line("No longer updating branches of its own accord"))
            if settings.unstack and not was.unstack:
                said = "Taking pull requests out of your stacks once they merge"
                self.log_line(render.success_line(said))
                self._unstack()
            elif was.unstack and not settings.unstack:
                self.log_line(render.success_line("No longer changing your stacks as they merge"))
            if settings.keep_bk == was.keep_bk:
                return
            if settings.keep_bk:
                # Starting afresh, so that every running environment gets the token now.
                self.keeper = Keeper()
                self._nudge.set()
                self.log_line(render.success_line("Keeping bk signed in on what's running"))
            else:
                self.keeper.off = True
                self.log_line(render.success_line("No longer keeping bk signed in"))

        self.app.push_screen(SettingsScreen(self.settings), chosen)

    def action_new(self) -> None:
        # The form starts on the group the cursor is on, or the one the environment it's on is in.
        group = self.selected_group
        if not group and (env := self.selected):
            group = self.groups.of.get(env.id)
        names = sorted(self.groups.names, key=str.lower)
        self.app.push_screen(NewScreen(names, group), self._create)

    def _create(self, request: ops.NewRequest | None) -> None:
        if request is None:
            return
        group = request.group
        line = Text.assemble(
            ("→ Creating an environment from ", render.ACCENT),
            (request.project.name or request.project.id, "bold"),
        )
        if request.env_class:
            line.append(f" · {request.env_class}", style=render.FAINT)
        self.log_line(line)
        if group and group not in self.groups.names:
            self.groups.names.append(group)  # its heading is there for it to arrive under
        # Its group is in the name Ona is given for it, so it's listed in it from the first.
        self.job(partial(ops.create, request, self.say))

    def action_library(self) -> None:
        self.open_library(self.selected)

    def open_library(self, env: Env | None) -> None:
        """Pick something from the library, to use on `env` if there is one."""
        # Its details know its pull request's threads and checks, once they've been open.
        details = self.oo.details.get(env.id) if env else None
        pull = details.pull if details else None
        tickets = self.settings.ticket_url
        about = prompts.about(env, self._status(env), pull, tickets) if env else {}
        where = render.names([env]) if env else ""
        self.app.push_screen(
            LibraryScreen(prompts.library(), prompts.folder(), about, where),
            partial(self.use, env),
        )

    def use(self, env: Env | None, chosen: Chosen | None) -> None:
        """Send a filled-in prompt or swarm where the library said to."""
        if chosen is None:
            return
        where = chosen.where
        # One session is given a swarm as instructions to run its agents itself.
        prompt = chosen.run.orchestration
        if where == COPY or env is None:
            clipboard.copy(self.app, chosen.run.text)
            self.toast("Copied it to your clipboard.")
        elif where == DESKTOP:

            def opened(typed: bool) -> None:
                if not typed:
                    clipboard.copy(self.app, prompt)
                    self.toast("It's on your clipboard to paste instead.")

            self.job(partial(ops.open_in_claude, env, list(self.envs), self.say, prompt), opened)
        elif where in (RUN, BACKGROUND):
            self._start(env, chosen, background=where == BACKGROUND)

    def _start(self, env: Env, chosen: Chosen, background: bool) -> None:
        """Start what was chosen in `env`.

        A session is somewhere you're taken, unless the setting says to stay put. What's
        sent to the background leaves you where you are, which is the point of it.
        """
        here = self.app.screen is self.oo.details.get(env.id)
        details = self.open_details(env)
        show = not background and (self.settings.follow or here)
        details.start(chosen.run, background=background, show=show)
        if show or here:
            return
        # Its details had to open for it to have somewhere to run. They close again.
        details.call_after_refresh(details.dismiss, None)
        how = "in the background " if background else ""
        started = f"Started {chosen.run.title} {how}in {render.names([env])}"
        self.log_line(render.success_line(started))
        if background:
            self.toast(f"{chosen.run.title} is running in the background.")

    # What's run in the background.

    def began(self, title: str, env: Env, agents: int = 1, evidence: str = "") -> Ran:
        """Remember something that's starting in the background on `env`."""
        ran = store.began(title, env, agents, evidence)
        self.ran.append(ran)
        store.save_ran(self.ran)
        return ran

    def ended(self, ran: Ran, ok: bool, result: str) -> None:
        """Keep what something in the background came to, and show it if that's on screen."""
        if ran.state != store.WORKING:
            return  # it was cut short when oo shut down, and this is it finding out
        ran.end(ok, result)
        store.save_ran(self.ran)
        if isinstance(self.app.screen, ResultsScreen):
            self.app.screen.relist()
        if ran.evidence:
            self.collect(ran)

    def collect(self, ran: Ran) -> None:
        """Copy what `ran` left in its evidence folder to this machine, to keep with it."""
        dest = store.evidence_for(ran)

        def work() -> bool:
            ops.ensure_ssh(ran.env_id)
            return ssh.fetch(ran.env_id, ran.evidence, dest)

        def copied(found: bool) -> None:
            if not found:
                return
            ran.kept = str(dest)
            store.save_ran(self.ran)
            if isinstance(self.app.screen, ResultsScreen):
                self.app.screen.relist()
            self.toast(f"Copied the evidence from {ran.title} to {tilde(dest)}.")

        self.job(work, copied)

    def _reachable(self, ran: Ran) -> bool:
        """Whether what was run still has a tab, in the details of an environment that's there."""
        there = any(env.id == ran.env_id for env in self.envs)
        return bool(ran.tab) and there and ran.env_id in self.oo.details

    def action_results(self) -> None:
        def go(ran: Ran | None) -> None:
            env = next((e for e in self.envs if ran and e.id == ran.env_id), None)
            if ran is None or env is None:
                return
            details = self.open_details(env)
            details.call_after_refresh(details.show_tab, ran.tab)

        self.app.push_screen(ResultsScreen(self.ran, self._reachable), go)

    # Shutting down for the day, and starting up again.

    def at_stake(self) -> Stake:
        """What shutting down now would stop and end, as far as oo knows."""
        going = [env for env in self.envs if env.phase in ACTIVE]
        sessions = [
            (f"{kept.label} in {render.names([env])}", kept)
            for env in going
            if env.running
            for kept in self.oo.found.get(env.id, [])
        ]
        return Stake(
            envs=len(going),
            sessions=len(sessions),
            working=tuple(said for said, kept in sessions if kept.state == tmux.WORKING),
            waiting=tuple(said for said, kept in sessions if kept.state == tmux.WAITING),
            lost=tuple(said for said, kept in sessions if not kept.session),
            agents=sum(details.working for details in self.oo.details.values()),
        )

    def action_shut_down(self) -> None:
        """Shut down for the day, once you've said to: end every session, and stop every
        environment that's running, to start them all again when you start up."""
        if not self.at_stake().envs:
            self.toast("Nothing is running, so there's nothing to shut down.", "warning")
            return
        self.app.push_screen(ShutDownScreen(self.at_stake), self._shut_down)

    def _shut_down(self, yes: bool | None) -> None:
        """Stop looking at everything, and hand over to the screen that shuts it all down."""
        going = [env for env in self.envs if env.phase in ACTIVE]
        if not yes or not going:
            return
        # What each environment's watch last heard of its sessions, in case one can't be
        # reached to be asked as its sessions are ended.
        record = store.asleep(
            [
                store.Slept(
                    env.id,
                    render.names([env]),
                    list(self.oo.found.get(env.id, [])) if env.running else [],
                )
                for env in going
            ]
        )
        self.asleep = record
        store.save_asleep(record)
        cut = [ran for ran in self.ran if ran.state == store.WORKING]
        for ran in cut:
            ran.state = store.CUT
            ran.ended = datetime.now(UTC).isoformat(timespec="seconds")
        if cut:
            store.save_ran(self.ran)
        for watch in self._watches.values():
            watch.stop()
        self._watches.clear()
        self.oo.found.clear()
        # Starting up brings these back from its own record of them.
        self.left = {k: v for k, v in self.left.items() if k not in {env.id for env in going}}
        store.save_left(self.left)
        self._missed.clear()
        self._ended.clear()
        self.run_worker(self._to_sleep(record, going))

    async def _to_sleep(self, record: store.Asleep, going: list[Env]) -> None:
        """Put away everything that's open on an environment, which cuts short oo's own
        agents, and show nothing but that oo is shutting down."""
        while self.app.screen is not self:
            await self.app.pop_screen()
        for details in self.oo.details.values():
            details.stop()
            self.app.uninstall_screen(details)
        self.oo.details.clear()
        for screen in self.oo.terminals.values():
            screen.terminal.stop()
            self.app.uninstall_screen(screen)
        self.oo.terminals.clear()
        await self.app.push_screen(AsleepScreen(self, record, going))

    def resuming(self, env_id: str, still: bool) -> None:
        """Starting up is bringing back `env_id`'s sessions, or with `still` False, is done
        with it. While it is, the list says so, and leaves them to it."""
        if still:
            self._reviving.add(env_id)
        else:
            self._reviving.discard(env_id)
        if self.asleep is None:
            self.draw()

    def resume_later(self, env_id: str, sessions: list[tmux.Kept], started: str) -> None:
        """Keep the sessions starting up couldn't bring back in `env_id`, as if Ona had last
        started it at `started`, to come back as any stopped one's do: once it's running."""
        if self.asleep is not None:
            return  # oo has shut down again since, and has kept them itself
        if sessions := [kept for kept in sessions if kept.session]:
            ordered = sorted(sessions, key=lambda kept: (tmux.number(kept.name), kept.name))
            self.left[env_id] = store.Left(started, ordered)
            store.save_left(self.left)
            self.draw()

    def wake(self, said: str) -> None:
        """oo has started up again: back to the list, kept up to date as it was before."""
        self.asleep = None
        store.save_asleep(None)
        if isinstance(self.app.screen, AsleepScreen):
            self.app.pop_screen()
        self.log_line(render.success_line("Started up", said))
        self.toast(f"Started up: {said}.")
        self.reload()

    def action_leave(self) -> None:
        """Quit, once you've agreed to cut short any of oo's agents that are still working.

        Sessions of Claude Code itself need no asking: they carry on in their environments.
        """
        working = sum(details.working for details in self.oo.details.values())
        if not working:
            self.app.exit()
            return

        def answered(yes: bool | None) -> None:
            if yes:
                self.app.exit()

        what = "1 agent is" if working == 1 else f"{working} agents are"
        self.app.push_screen(
            ConfirmScreen(
                f"Quit while {what} still working?", "Quitting cuts them short.", yes="Quit"
            ),
            answered,
        )


class OoApp(App[None]):
    TITLE = "oo"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    #top { height: 1; background: $panel; }
    #strip { width: 1fr; }
    #asking { width: auto; padding: 0 1; }
    /* While the messages are showing, the list's height is set to fit them (_place_mail).
       Your pet, when you keep one, is over its lower right corner. */
    #listing { height: 1fr; layers: list pet; }
    /* The same shade as the list under it, which is lighter while it has the keys. */
    #listing:focus-within PetBox { background-tint: $foreground 5%; }
    #envs { height: 1fr; }
    #mail { height: 1fr; }
    #detail {
        height: auto; max-height: 12; padding: 0 1; border-top: solid $panel;
        border-title-align: right; border-title-color: $text-muted;
    }
    #hints { height: 1; padding: 0 1; }

    /* One family of lines: light rules and round corners, and nothing drawn in blocks. */
    Button { border: none; height: 1; min-width: 0; padding: 0 2; background: $panel; }
    Button.-primary { background: $primary; color: $background; }
    Button:focus { text-style: bold reverse; }
    OptionList, OptionList:focus { border: none; background: transparent; }
    Checkbox > .toggle--button { color: $panel; background: $panel; }
    Checkbox.-on > .toggle--button { color: $success; background: $panel; }
    SettingsScreen Checkbox, SettingsScreen Label { margin-top: 1; }
    /* A field is a well, as a tick's box is, so what's in it can't be taken for its heading. */
    SettingsScreen Input, SettingsScreen Select > SelectCurrent {
        background: $panel; padding: 0 1;
    }
    SettingsScreen #all { height: auto; }
    SettingsScreen #keep-bk { margin-top: 0; }

    ModalScreen { align: center middle; }
    .box {
        width: 64; max-width: 95%; height: auto; max-height: 95%;
        padding: 1 2; border: round $primary; background: $surface;
    }
    .box.fit { width: auto; min-width: 40; max-width: 76; }
    .box.form { width: 78; }
    .box.wide { width: 110; height: 90%; }
    /* The log's heading, search and keys stay put, and what's between them scrolls. */
    .box.log #entries {
        height: 1fr; scrollbar-size-vertical: 1; scrollbar-background: $surface;
    }
    .box.log .keys { height: 1; }
    .box.help { width: 84; }
    .box.settings { width: 96; }
    .box.help .section { margin-top: 1; }
    .box.terminal { width: 96%; height: 96%; padding: 0 1; }
    .box.terminal #bar, .box.terminal #under { height: 1; color: $text-muted; }
    .title { text-style: bold; margin-bottom: 1; }
    .caution { color: $warning; margin-bottom: 1; }
    .note { color: $text-muted; }
    .hint { color: $text-muted; margin-top: 1; }
    .keys { color: $text-muted; margin-top: 1; }
    .row { height: auto; margin-bottom: 1; }
    .row .name { width: 10; color: $text-muted; }
    .row Input, .row Select { width: 1fr; }
    .buttons { height: auto; margin-top: 1; }
    .buttons Button { margin-right: 2; }
    #problem { color: $error; height: auto; }
    #shelves { height: 1fr; margin-top: 1; }
    #names { width: 2fr; height: 100%; }
    #preview { width: 3fr; height: 1fr; padding: 0 1; border-left: solid $panel; }
    /* Alone in its column, three parts of the width would be three times the box's. */
    FillScreen #preview {
        width: 1fr; border-left: none; border-top: solid $panel; margin-top: 1;
    }
    FillScreen #given { height: auto; margin-top: 1; }
    FillScreen #given .row { margin-bottom: 0; }
    #none { height: 1fr; align: center middle; }
    #none Static { width: 72; max-width: 100%; text-align: center; }
    #none .headline { text-style: bold; margin-bottom: 1; }
    #none .buttons { width: auto; margin-top: 2; }
    LibraryScreen #facts, ResultsScreen #facts { height: auto; margin-bottom: 1; }
    .write .row { margin-bottom: 0; }
    .write .also { width: 11; padding-left: 2; }
    .write #model, .write #effort, .write #agent-model, .write #agent-effort { width: 16; }
    .write #agent-own { width: 1fr; padding-left: 2; color: $text-muted; }
    .write #agent-copies { width: 6; }
    .write TextArea, .write #crew {
        height: 1fr; min-height: 3; margin-top: 1; padding: 0; background: transparent;
        border-top: solid $panel; border-title-color: $text-muted;
    }
    .write #crew { height: 2fr; min-height: 5; }
    .write #agents { width: 36; height: 100%; }
    .write #agent { width: 1fr; height: 100%; padding-left: 1; border-left: solid $panel; }
    .write #agent TextArea { margin-top: 0; border-top: none; }
    .write #then { height: 4; }
    .write #reads { height: auto; max-height: 5; margin-top: 1; }
    FillScreen #model, FillScreen #effort { width: 16; }
    /* What's typed for a blank is in a well, so it can't be taken for more of its name. */
    FillScreen .row Input, FillScreen Select > SelectCurrent { background: $panel; padding: 0 1; }
    FillScreen .row .name { padding-right: 2; }

    DetailsScreen KeptTab Terminal { height: 1fr; }
    DetailsScreen TabbedContent, DetailsScreen ContentSwitcher { height: 1fr; }
    DetailsScreen TabPane { height: 1fr; padding: 0; }
    DetailsScreen #page, DetailsScreen .report { padding: 0 1; }
    DetailsScreen Threads, DetailsScreen ThreadRow, DetailsScreen #pull-problem { height: auto; }
    DetailsScreen ThreadRow.-cursor { background: $primary 15%; }
    DetailsScreen .section { text-style: bold; color: $primary; margin-top: 1; }
    DetailsScreen #facts, DetailsScreen #changes, DetailsScreen #summary { height: auto; }
    DetailsScreen #flags { height: auto; margin-top: 1; }
    DetailsScreen #hints { height: 1; padding: 0 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        # oo's own colours, for the frames and buttons as well as what's in them.
        self.register_theme(
            Theme(
                name="oo",
                primary=render.ACCENT,
                secondary=render.PURPLE,
                accent=render.ACCENT,
                warning=render.AMBER,
                error=render.ERROR,
                success=render.GREEN,
                dark=True,
            )
        )
        self.theme = "oo"
        # The SSH session open on each environment, by its ID, hidden or not.
        self.terminals: dict[str, TerminalScreen] = {}
        # The close-up of each environment you've opened, with the sessions running in it.
        self.details: dict[str, DetailsScreen] = {}
        # The Claude Code sessions found running in each environment, when oo last looked.
        self.found: dict[str, list[tmux.Kept]] = {}
        self.leaving = False  # set once oo has been told to quit
        # The review threads you've said to ignore, and how many comments each had then.
        self.ignored: dict[str, int] = store.load_ignored()
        # What Claude has made of the comments programs left, which is kept between runs,
        # and what's been taken to want you because it couldn't be asked, which isn't.
        self.judged: dict[str, tuple[str, bool]] = store.load_judged(judge.ASKED)
        # The gist of each message your agents sent each other, by its key: when it was
        # sent, and what it comes down to.
        self.gists: dict[str, tuple[str, str]] = store.load_gists(gist.ASKED)
        self.assumed: dict[str, tuple[str, bool]] = {}

    def verdicts(self) -> dict[str, tuple[str, bool]]:
        """What's been made of each comment a program left, by its ID, as GitHub is told."""
        return {**self.assumed, **self.judged}

    def action_visit(self, url: str) -> None:
        """Open an address that was clicked on."""
        self.open_url(url)

    def exit(self, *args: Any, **kwargs: Any) -> None:
        # Sessions cut short on the way out still report in. There's nothing to update by then.
        self.leaving = True
        super().exit(*args, **kwargs)

    def get_default_screen(self) -> Screen:
        return FleetScreen()

    @on(TerminalScreen.Ended)
    async def _close_terminal(self, event: TerminalScreen.Ended) -> None:
        """Put away a terminal whose command has ended, wherever it is."""
        if self.screen is event.screen:
            await self.pop_screen()
        if event.screen not in self.screen_stack:
            self.terminals = {k: s for k, s in self.terminals.items() if s is not event.screen}
            self.uninstall_screen(event.screen)

    def on_unmount(self) -> None:
        for screen in self.terminals.values():
            screen.terminal.stop()
        for details in self.details.values():
            details.stop()
