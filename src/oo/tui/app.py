"""The full-screen list: your environments, kept up to date, with a key for each thing you'd do."""

from __future__ import annotations

import contextlib
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from functools import partial
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding, BindingType
from textual.message import Message
from textual.notifications import SeverityLevel
from textual.screen import Screen
from textual.theme import Theme
from textual.widgets import DataTable, Static

from .. import attention, github, ona, prompts, render, store, tmux
from ..buildkite import Keeper, Kept
from ..cli import ACTIVE
from ..envs import Env, branch_prefix, by_branch
from ..github import BranchStatus, GitHubError, NoGh
from ..ona import OnaError
from ..store import Groups, Settings
from . import clipboard, footer, links, ops, pr
from .details import DetailsScreen
from .help import HelpScreen
from .library import AGENTS, COPY, DESKTOP, RUN, Chosen, LibraryScreen
from .modals import ConfirmScreen, GroupScreen, LogScreen, NameScreen, SettingsScreen
from .new import NewScreen
from .terminal import TerminalScreen

# Seconds between asking Ona for the list, and between asking GitHub about its branches.
REFRESH = 10.0
GITHUB_EVERY = 60.0
# And how often it's asked while a pull request is in the merge queue, where things move.
QUEUED_EVERY = 30.0
# Seconds between the keeper's own looks at whether bk needs signing in anywhere, and how old
# the list on screen can get before it asks Ona what's running for itself.
KEEP_EVERY = REFRESH
STALE_AFTER = 2 * REFRESH

FLAG = "▲"
# What the PR column says for a branch that has no pull request.
NO_PR = "-"
# What the key of a group's heading in the list starts with, ahead of the group's name.
GROUP = "group:"
# The columns a narrow pane does without, in the order they go.
SPARE = ("Attention", "Review", "Active", "CI", "Changes")
# What joins an environment to the heading of the group it's under: all but the last, and the last.
BRANCH, LAST = "├─ ", "└─ "


def ssh_command(env: Env) -> list[str]:
    """The command that connects to `env`. ona starts it first if it's stopped, and says so."""
    return ["ona", "environment", "ssh", env.id]


class EnvTable(DataTable):
    """The list itself. Enter is its own key, so this is where the footer learns what it does."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("enter", "select_cursor", show=False)]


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

    def fail(self, message: str, detail: str | None = None) -> None:
        self.screen.on_ui(self.screen.log_line, render.error_line(message), detail)
        self.screen.on_ui(self.screen.toast, message, "error")

    def doing(self, message: str, seconds: float | None = None) -> None:
        self.screen.on_ui(self.screen.show_working, message, seconds)


class FleetScreen(Screen[None]):
    # The line along the bottom names the ones that apply where the cursor is, and ? lists
    # them all.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("t", "connect", show=False),
        Binding("l", "library", show=False),
        Binding("c", "claude", show=False),
        Binding("o", "open", show=False),
        Binding("p", "pull_request", show=False),
        Binding("s", "start_stop", show=False),
        Binding("d", "delete", show=False),
        Binding("n", "new", show=False),
        Binding("g", "group", show=False),
        Binding("j", "ticket", show=False),
        Binding("comma", "settings", show=False),
        Binding("question_mark", "help", show=False),
        Binding("L", "log", show=False),
        Binding("r", "reload", show=False),
        Binding("q", "leave", show=False),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.envs: list[Env] = []
        self.github: dict[str, BranchStatus] | None = None  # None until GitHub has answered
        self.say = _Say(self)
        self.settings = Settings.load()
        self.groups = Groups.load()
        self.keeper = Keeper()
        self.keeper.off = not self.settings.keep_bk
        self.threads: list[threading.Thread] = []
        self._home = threading.get_ident()
        self.keeping: threading.Thread | None = None  # what keeps bk signed in, when it's on
        self._nudge = threading.Event()  # set to have the keeper look now
        self._leaving = threading.Event()
        self._listed = 0.0  # when Ona last gave us the list, on the monotonic clock
        self._loading = False
        self._answered = False  # whether Ona has ever given us the list
        self._problem = ""  # why the list couldn't be refreshed, while it can't
        self._no_gh = False
        self._github_asked = 0.0
        self._github_about: set[tuple[str, str, str]] | None = None
        self._github_problem = ""
        self._headings: list[str] = []
        self._shown: list[str] = []  # the IDs in the table, top to bottom
        self._bk_warned: set[str] = set()
        # Everything oo has said it did, a line each, oldest first. The last shows under the
        # list, and L shows the lot.
        self.history: list[str] = []
        self._latest: Text | None = None
        self._working: Text | None = None
        self._deleting: set[str] = set()  # the environments you've had oo delete, till they go

    def compose(self) -> ComposeResult:
        yield Static("", id="strip")
        yield EnvTable(id="envs", cursor_type="row")
        yield Static("", id="detail")
        yield Static("", id="latest")
        yield Static("", id="hints")

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self.query_one(EnvTable).focus()
        self.show_working("Asking Ona…")
        self.reload()
        self.set_interval(REFRESH, self.reload)
        self.keeping = threading.Thread(target=self._keep, daemon=True)
        self.keeping.start()

    def on_unmount(self) -> None:
        self._leaving.set()
        self._nudge.set()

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
        if not self._loading:
            self._loading = True
            self.spawn(self._load)

    def action_reload(self) -> None:
        self._github_asked = 0.0
        self.reload()
        self.spawn(self._find_kept)

    def _find_kept(self) -> None:
        """Ask each running environment which Claude Code sessions it has going.

        That's how sessions an earlier oo left running show up in this one. Runs off to one
        side, since it's an ssh connection apiece.
        """
        running = [env for env in self.envs if env.running]
        if not running:
            return
        try:
            ops.ensure_ssh(running[0].id)
        except ops.ERRORS:
            return

        def look(env: Env) -> tuple[str, list[tmux.Kept] | None]:
            try:
                return env.id, tmux.listing(env.id)
            except ops.ERRORS:
                return env.id, None  # what was known about it stands

        with ThreadPoolExecutor(max_workers=8) as pool:
            for env_id, found in pool.map(look, running):
                if found is not None:
                    self.oo.found[env_id] = found
        self.on_ui(self.draw)

    def _load(self) -> None:
        try:
            try:
                envs = by_branch(ona.list_envs(timeout=30))
            except OnaError as e:
                self.on_ui(self._load_failed, *ops.problem(e))
                return
            self.on_ui(self._loaded, envs)
            self._ask_github(envs)
        finally:
            self._loading = False

    def _ask_github(self, envs: list[Env]) -> None:
        """Ask GitHub about the branches, if it's been a while or they've changed."""
        about = {(e.id, e.branch, e.commit) for e in envs}
        waited = time.monotonic() - self._github_asked
        queued = any(s.pr and s.pr.open and s.pr.queued for s in (self.github or {}).values())
        every = QUEUED_EVERY if queued else GITHUB_EVERY
        if self._no_gh or (about == self._github_about and waited < every):
            return
        self._github_asked, self._github_about = time.monotonic(), about
        try:
            found = github.lookup(
                envs, more=True, ignored=dict(self.oo.ignored), blocking=self.settings.blocking
            )
        except NoGh:
            self._no_gh = True
            return
        except GitHubError as e:
            self.on_ui(self._github_failed, str(e))
            return
        self.on_ui(self._github_answered, found)

    def _loaded(self, envs: list[Env]) -> None:
        self.envs = envs
        if not self._answered:
            self._answered = True
            self.show_working("")
            self.spawn(self._find_kept)
        if self._problem:
            self._problem = ""
            self.log_line(render.success_line("Ona is answering again"))
        self.draw()
        self._tidy()
        # Something may have started running, so the keeper looks now rather than in a while.
        self._listed = time.monotonic()
        self._nudge.set()

    def _tidy(self) -> None:
        """Put away the close-ups of environments that no longer exist, and their sessions."""
        here = {e.id for e in self.envs}
        # Only ones deleted from here leave their groups. Ona not listing one could just mean
        # you're signed in somewhere else for now.
        if gone := self._deleting - here:
            self._deleting -= gone
            for env_id in gone:
                self.groups.forget(env_id)
            self.groups.save()
        for env_id, details in list(self.oo.details.items()):
            if env_id not in here and details not in self.app.screen_stack:
                details.stop()
                del self.oo.details[env_id]
                self.app.uninstall_screen(details)

    def _load_failed(self, message: str, detail: str | None) -> None:
        if not self._answered:
            self.show_working("")
        if message != self._problem:
            self._problem = message
            self.log_line(render.error_line(message), detail)
        self._title()

    def _github_answered(self, found: dict[str, BranchStatus]) -> None:
        before, self.github, self._github_problem = self.github, found, ""
        if before is not None:
            self._news(before, found)  # the first answer is how things stand, not news
        self.draw()

    def _news(self, before: dict[str, BranchStatus], now: dict[str, BranchStatus]) -> None:
        """Say what's happened on your pull requests since GitHub was last asked."""
        names = {env.id: render.names([env]) for env in self.envs}
        for env_id, status in now.items():
            new, old = status.pr, before[env_id].pr if env_id in before else None
            if new is None or old is None or new.number != old.number or env_id not in names:
                continue
            said = []
            was = old.checks.state if old.checks else ""
            waiting = new.queued is not None
            moved = new.checks and new.checks.state != was and new.checks.state != "running"
            if new.checks and moved and not waiting:
                said.append(f"its checks are {new.checks.state}")
            if new.state != old.state and new.state in ("approved", "changes requested", "merged"):
                said.append("it's " + new.state.replace("requested", "asked for"))
            if new.state != old.state and new.state == github.STALE:
                said.append("its approval has gone stale")
            if waiting and old.queued is None:
                said.append("it's in the merge queue")
            elif new.open and old.queued is not None and not waiting:
                said.append("it's out of the merge queue")
            if new.reviews and old.reviews and new.reviews.threads > old.reviews.threads:
                more = new.reviews.threads - old.reviews.threads
                said.append(f"{more} new review thread{'' if more == 1 else 's'}")
            if new.comments > old.comments:
                more = new.comments - old.comments
                said.append(f"{more} new comment{'' if more == 1 else 's'}")
            if said:
                bad = any(word in " ".join(said) for word in ("failing", "changes", "stale", "out"))
                line = f"#{new.number} on {names[env_id]}: {', '.join(said)}"
                self.log_line(render.warning_line(line) if bad else render.success_line(line))
                self.toast(line, "warning" if bad else "information", title="Pull request")

    def _github_failed(self, why: str) -> None:
        if why != self._github_problem:
            self._github_problem = why
            self.log_line(render.warning_line("Couldn't get pull requests from GitHub."), why)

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
            if self.keeper.off:
                continue  # until it's turned on in the settings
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
        """Say what the keeper did: in the log, and in a notification when it's news."""
        kept = message.kept
        if kept.problem:
            self.log_line(render.warning_line(f"Not keeping bk signed in. {kept.problem}"))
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
                self.log_line(render.warning_line(f"Couldn't sign bk in on {name}."), why)

    # What's on the screen.

    def _under_cursor(self) -> str:
        """What the row the cursor is on stands for: an environment's ID, or a group's heading."""
        row = self.query_one(EnvTable).cursor_row
        return self._shown[row] if 0 <= row < len(self._shown) else ""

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

    def draw(self) -> None:
        """Bring the table in line with what we know, keeping the cursor on what it was on."""
        table = self.query_one(EnvTable)
        now = datetime.now(UTC)
        sections = self.groups.sections(self.envs)
        envs = [env for _, members in sections for env in members]
        flagged = {e.id: self.wants(e, self._status(e), now) for e in envs}
        headings, cells = render.env_cells(envs, branch_prefix(), github=self.github)
        headings, cells = self._with_reviews(envs, headings, cells)
        if "Changes" in headings:
            at = headings.index("Changes")
            cells = [[*row[:at], Text(row[at].plain), *row[at + 1 :]] for row in cells]
        headings = ["flag", *headings, "Attention"]
        by_id = {
            env.id: [
                Text(FLAG if self._wants_you(env, flagged[env.id]) else "", style=render.AMBER),
                *row,
                self._attention(env, flagged[env.id]),
            ]
            for env, row in zip(envs, cells, strict=True)
        }
        # With groups, each gets a heading of its own, and so does what's in none.
        keys: list[str] = []
        rows: list[list[Text]] = []
        for name, members in sections:
            if self.groups.names:
                keys.append(f"{GROUP}{name or ''}")
                heading = Text.assemble(
                    (name or "No group", f"bold {render.ACCENT}" if name else render.FAINT),
                    (f"  {len(members)}", render.FAINT),
                )
                rows.append([Text(""), heading, *(Text("") for _ in headings[2:])])
            for i, env in enumerate(members):
                keys.append(env.id)
                row = by_id[env.id]
                if self.groups.names:
                    # A line from each environment back up to its group's heading.
                    # Only the line is dim: the name keeps the look it has anywhere else.
                    line = LAST if i == len(members) - 1 else BRANCH
                    row = [row[0], Text.assemble((line, render.FAINT), row[1]), *row[2:]]
                rows.append(row)
        # Each column is as wide as its widest cell, with a space either side. In a pane too
        # narrow for them all, the ones that say least go first: the flag still shows, and
        # what's under the list explains it.
        for extra in SPARE:
            needs = [
                max(len(heading) * (heading != "flag"), *(row[i].cell_len for row in rows), 1) + 2
                for i, heading in enumerate(headings)
            ]
            if sum(needs) <= self.size.width:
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
                table.add_column("" if heading == "flag" else heading, key=heading)
            self._headings, self._shown = headings, []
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
        self._title(sum(1 for env in envs if self._wants_you(env, flagged[env.id])))
        self.describe()

    def _with_reviews(
        self, envs: list[Env], headings: list[str], cells: list[list[Text]]
    ) -> tuple[list[str], list[list[Text]]]:
        """Give the list a CI and a Review column beside PR, once GitHub has said how they stand.

        A branch with no pull request gets a dash under PR, so that the column never reads
        as something still on its way.
        """
        if "PR" not in headings:
            return headings, cells
        at = headings.index("PR")
        pulls = [status.pr if (status := self._status(env)) else None for env in envs]
        cells = [
            row if pull else [*row[:at], Text(NO_PR, style=render.FAINT), *row[at + 1 :]]
            for pull, row in zip(pulls, cells, strict=True)
        ]
        if not any(p and (p.checks or p.reviews) for p in pulls):
            return headings, cells
        headings = [*headings[: at + 1], "CI", "Review", *headings[at + 1 :]]
        rows = []
        for pull, row in zip(pulls, cells, strict=True):
            if pull is None:
                rows.append([*row[: at + 1], Text(""), Text(""), *row[at + 1 :]])
                continue
            blocking = self.settings.threads_block
            shown = [pr.number(pull), pr.checks(pull), pr.reviews(pull, blocking)]
            rows.append([*row[:at], *shown, *row[at + 1 :]])
        return headings, rows

    def wants(
        self, env: Env, status: BranchStatus | None, now: datetime | None = None
    ) -> list[attention.Flag]:
        """What's worth a look about `env`, going by your settings."""
        return attention.flags(env, status, now, self.settings.threads_block)

    def _wants_you(self, env: Env, flags: list[attention.Flag]) -> bool:
        """Whether `env` gets the flag: there's something for you to do about it."""
        return any(not flag.good for flag in flags) or bool(self._waiting(env))

    def _attention(self, env: Env, flags: list[attention.Flag]) -> Text:
        """Why `env` wants a look, and what Claude is up to in it."""
        parts = [
            Text(flag.short, style=render.GREEN if flag.good else render.AMBER) for flag in flags
        ]
        if sessions := self._sessions(env):
            parts.append(sessions)
        return Text(", ").join(parts)

    def _waiting(self, env: Env) -> int:
        """How many Claude Code sessions in `env` are waiting on an answer from you."""
        details = self.oo.details.get(env.id)
        return details.waiting if details else 0

    def _sessions(self, env: Env) -> Text | None:
        """What Claude Code is up to in `env`: its own sessions there, and a task's agents."""
        details = self.oo.details.get(env.id)
        if details and details.waiting:
            return Text("Claude needs you", style=render.AMBER)
        if working := (details.working + details.lively if details else 0):
            return Text(f"{working} working", style=render.ACCENT)
        sessions = self.sessions_in(env)
        if sessions and env.running:
            return Text(f"{sessions} session{'' if sessions == 1 else 's'}", style=render.FAINT)
        if details and any(pane.turns for pane in details.panes):
            return Text("agents done", style=render.GREEN)
        return None

    def on_resize(self) -> None:
        if self._answered:
            self.draw()
        self._keys()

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
        """Say more about the environment the cursor is on, under the list."""
        self._keys()
        detail = self.query_one("#detail", Static)
        detail.border_title = self._queues()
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
        if pull is not None and pull.title:
            number = (f"#{pull.number}", links.to(pull.url, render.FAINT) if pull.url else "")
            lines.append(Text.assemble(number, " ", pull.title))
            # In the merge queue its place there is all there is to say of it.
            reviews = pr.reviews(pull, self.settings.threads_block)
            reviews = Text("") if pull.open and pull.queued is not None else reviews
            stands = [cell for cell in (pr.checks(pull), reviews) if cell.plain]
            if stands:
                lines.append(Text("  ").join(stands))
        if env.ticket:
            ticket = links.to(env.ticket_url, render.FAINT) if env.ticket_url else render.FAINT
            lines.append(Text.assemble(("Ticket ", render.FAINT), (env.ticket, ticket)))
        detail.update(Text("\n").join(lines))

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

    def _keys(self) -> None:
        """Name, along the bottom, the keys that do something where the cursor is."""
        env = self.selected
        rest = [("n", "new"), ("r", "refresh"), ("L", "log"), (",", "settings"), ("?", "all keys")]
        if self.selected_group:
            shown = [("g", "rename group"), ("d", "delete group"), *rest]
        elif env is None:
            shown = rest
        else:
            status = self._status(env)
            stopped = env.phase == "stopped"
            shown = [
                ("enter", "details"),
                ("t", "terminal"),
                ("s", "start" if stopped else "stop"),
                ("p", "pull request") if status and status.pr else None,
                ("l", "library"),
                ("c", "Claude app"),
                ("o", "editor"),
                ("d", "delete"),
                ("g", "group"),
                ("j", "ticket") if env.ticket_url else None,
                *rest,
            ]
        self.query_one("#hints", Static).update(footer.line(shown, self.size.width - 2))

    def show_working(self, message: str, seconds: float | None = None) -> None:
        """Say what's under way, in place of the last thing done, for as long as it is."""
        self._working = render.working(message, seconds) if message else None
        self._show_latest()

    def log_line(self, line: Text, detail: str | None = None) -> None:
        """Add to what oo has done. The newest line is what shows under the list."""
        self.history.append(line.plain)
        if detail:
            self.history.append(f"  {detail}")
        self._latest = line
        self._show_latest()

    def _show_latest(self) -> None:
        self.query_one("#latest", Static).update(self._working or self._latest or "")

    def action_log(self) -> None:
        self.app.push_screen(LogScreen(self.history))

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
            self.app.push_screen(screen)
        return screen

    def action_connect(self) -> None:
        if env := self._chosen():
            self.connect(env)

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

    def action_claude(self) -> None:
        if env := self._chosen():
            self.claude_app(env)

    def claude_app(self, env: Env) -> None:
        self.job(partial(ops.open_in_claude, env, list(self.envs), self.say))

    def action_open(self) -> None:
        if env := self._chosen():
            self.editor(env)

    def editor(self, env: Env) -> None:
        editor = os.environ.get("OO_EDITOR") or None
        self.job(partial(ops.open_editor, env, editor, self.say))

    def action_pull_request(self) -> None:
        if env := self._chosen():
            self.pull_request(env)

    def pull_request(self, env: Env) -> None:
        status = self._status(env)
        if status and status.pr and status.pr.url:
            self.app.open_url(status.pr.url)
            self.log_line(render.success_line(f"Opened pull request #{status.pr.number}"))
        else:
            self.toast(f"{render.names([env])} has no pull request.", "warning")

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
        label = render.names([env])
        if env.phase == "stopped":
            self.job(partial(ops.start, env, self.say))
        elif env.phase not in ACTIVE:
            self.toast(f"{label} is {env.phase}. Give it a moment.", "warning")
        elif going := self._at_stake(env):
            # Stopping it ends what's running in it, which is worth a question.

            def answered(yes: bool | None) -> None:
                if yes:
                    self.job(partial(ops.stop, env, self.say))

            self.app.push_screen(
                ConfirmScreen(f"Stop {label}?", f"That ends its {going}.", yes="Stop it"), answered
            )
        else:
            self.job(partial(ops.stop, env, self.say))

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

    # Groups: your own, kept on this machine. Ona knows nothing about them.

    def _delete_group(self, group: str) -> None:
        def answered(yes: bool | None) -> None:
            if yes:
                self.groups.remove(group)
                self.groups.save()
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
                if not self.groups.rename(group, name):
                    self.toast(f"There's already a group called {name.strip()}.", "warning")
                    return
                self.groups.save()
                self.draw()
                # The heading has a new name, and the cursor stays on it.
                heading = f"{GROUP}{name.strip()}"
                if heading in self._shown:
                    self.query_one(EnvTable).move_cursor(row=self._shown.index(heading))

            self.app.push_screen(NameScreen("Rename the group", group), renamed)
        elif env := self._chosen():
            self.group(env)

    def action_ticket(self) -> None:
        if env := self._chosen():
            self.ticket(env)

    def ticket(self, env: Env) -> None:
        """Open the ticket `env`'s branch is named for, if oo knows where tickets live."""
        if not env.ticket:
            self.toast(f"{render.names([env])} isn't named for a ticket.", "warning")
        elif not env.ticket_url:
            self.toast(f"It's for {env.ticket}. Set $OO_TICKET_URL to open tickets from oo.")
        else:
            self.app.open_url(env.ticket_url)
            self.log_line(render.success_line(f"Opened {env.ticket}"))

    def group(self, env: Env) -> None:
        """Choose which group `env` goes in."""

        def chosen(name: str | None) -> None:
            if name is not None:
                self.groups.assign(env.id, name)
                self.groups.save()
                self.draw()

        current = self.groups.of.get(env.id)
        names = sorted(self.groups.names, key=str.lower)
        self.app.push_screen(GroupScreen(render.names([env]), names, current), chosen)

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen("list"))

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
        self.app.push_screen(NewScreen(), self._create)

    def _create(self, request: ops.NewRequest | None) -> None:
        if request is None:
            return
        line = Text.assemble(
            ("→ Creating an environment from ", render.ACCENT),
            (request.project.name or request.project.id, "bold"),
        )
        if request.env_class:
            line.append(f" · {request.env_class}", style=render.FAINT)
        self.log_line(line)
        self.job(partial(ops.create, request, self.say))

    def action_library(self) -> None:
        self.open_library(self.selected)

    def open_library(self, env: Env | None) -> None:
        """Pick something from the library, to use on `env` if there is one."""
        about = prompts.about(env, self._status(env)) if env else {}
        where = render.names([env]) if env else ""
        self.app.push_screen(
            LibraryScreen(prompts.library(), prompts.folder(), about, where),
            partial(self._use, env),
        )

    def _use(self, env: Env | None, chosen: Chosen | None) -> None:
        """Send a filled-in prompt or task where the library said to."""
        if chosen is None:
            return
        where = chosen.where
        # One session is given a task as instructions to run its agents itself.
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
        elif where in (RUN, AGENTS):
            self._start(env, chosen, agents=where == AGENTS)

    def _start(self, env: Env, chosen: Chosen, agents: bool) -> None:
        """Start what was chosen in `env`, and go to it, or stay put if that's the setting."""
        was_at = self.app.screen
        details = self.open_details(env)
        follow = self.settings.follow or was_at is details
        details.start(chosen.run, agents=agents, show=follow)
        if not follow:
            # Its details had to open for it to have somewhere to run. They close again.
            details.call_after_refresh(details.dismiss, None)
            self.log_line(
                render.success_line(f"Started {chosen.run.title} in {render.names([env])}")
            )

    def action_leave(self) -> None:
        """Quit, once you've agreed to cut short any task's agents that are still working.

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
    #strip { height: 1; background: $panel; }
    #envs { height: 1fr; }
    #detail {
        height: auto; max-height: 8; padding: 0 1; border-top: solid $panel;
        border-title-align: right; border-title-color: $text-muted;
    }
    #latest { height: 1; padding: 0 1; }
    #hints { height: 1; padding: 0 1; }

    /* One family of lines: light rules and round corners, and nothing drawn in blocks. */
    Button { border: none; height: 1; min-width: 0; padding: 0 2; background: $panel; }
    Button.-primary { background: $primary; color: $background; }
    Button:focus { text-style: bold reverse; }
    OptionList, OptionList:focus { border: none; background: transparent; }
    Checkbox > .toggle--button { color: $panel; background: $panel; }
    Checkbox.-on > .toggle--button { color: $success; background: $panel; }
    SettingsScreen Checkbox, SettingsScreen Label { margin-top: 1; }

    ModalScreen { align: center middle; }
    .box {
        width: 64; max-width: 95%; height: auto; max-height: 95%;
        padding: 1 2; border: round $primary; background: $surface;
    }
    .box.fit { width: auto; min-width: 40; max-width: 76; }
    .box.form { width: 78; }
    .box.wide { width: 110; height: 90%; }
    .box.help { width: 84; }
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
    FillScreen #preview { border-left: none; border-top: solid $panel; margin-top: 1; }

    DetailsScreen KeptTab Terminal { height: 1fr; }
    DetailsScreen TabbedContent, DetailsScreen ContentSwitcher { height: 1fr; }
    DetailsScreen TabPane { height: 1fr; padding: 0; }
    DetailsScreen #page, DetailsScreen .report, DetailsScreen #pull-scroll { padding: 0 1; }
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
