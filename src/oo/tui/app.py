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
from textual.widgets import DataTable, Footer, Header, RichLog, Static

from .. import attention, github, ona, prompts, render, tmux
from ..buildkite import Keeper, Kept
from ..cli import ACTIVE, BK_TOKEN_VAR
from ..envs import Env, branch_prefix, by_branch
from ..github import BranchStatus, GitHubError, NoGh
from ..ona import OnaError
from . import clipboard, ops
from .details import DetailsScreen
from .library import COPY, DESKTOP, RUN, Chosen, LibraryScreen
from .modals import ConfirmScreen
from .new import NewScreen
from .terminal import TerminalScreen

# Seconds between asking Ona for the list, and between asking GitHub about its branches.
REFRESH = 10.0
GITHUB_EVERY = 60.0
# Seconds between the keeper's own looks at whether bk needs signing in anywhere, and how old
# the list on screen can get before it asks Ona what's running for itself.
KEEP_EVERY = REFRESH
STALE_AFTER = 2 * REFRESH

FLAG = "▲"


def ssh_command(env: Env) -> list[str]:
    """The command that connects to `env`. ona starts it first if it's stopped, and says so."""
    return ["ona", "environment", "ssh", env.id]


class EnvTable(DataTable):
    """The list itself. Enter is its own key, so this is where the footer learns what it does."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("enter", "select_cursor", "Details")]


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
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("t", "connect", "SSH"),
        Binding("l", "library", "Library"),
        Binding("c", "claude", "Claude app"),
        Binding("o", "open", "Editor"),
        Binding("p", "pull_request", "PR"),
        Binding("s", "start_stop", "Start/stop"),
        Binding("d", "delete", "Delete"),
        Binding("n", "new", "New"),
        Binding("r", "reload", "Refresh", show=False),
        Binding("q", "leave", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.envs: list[Env] = []
        self.github: dict[str, BranchStatus] | None = None  # None until GitHub has answered
        self.say = _Say(self)
        self.keeper = Keeper()
        self.keeper.off = ops.flag_cleared(BK_TOKEN_VAR)
        self.threads: list[threading.Thread] = []
        self._home = threading.get_ident()
        self.keeping: threading.Thread | None = None  # what keeps bk signed in, if anything is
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

    def compose(self) -> ComposeResult:
        yield Header(icon="")
        yield EnvTable(id="envs", cursor_type="row")
        yield Static("", id="detail")
        yield Static("", id="working")
        yield RichLog(id="log", wrap=True, markup=False, max_lines=500)
        yield Footer(compact=True)

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self.query_one(EnvTable).focus()
        self.show_working("Asking Ona…")
        self.reload()
        self.set_interval(REFRESH, self.reload)
        if not self.keeper.off:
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
        if self._no_gh or (about == self._github_about and waited < GITHUB_EVERY):
            return
        self._github_asked, self._github_about = time.monotonic(), about
        try:
            found = github.lookup(envs)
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
        self.github, self._github_problem = found, ""
        self.draw()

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

    @property
    def selected(self) -> Env | None:
        """The environment the cursor is on."""
        row = self.query_one(EnvTable).cursor_row
        chosen = self._shown[row] if 0 <= row < len(self._shown) else None
        return next((e for e in self.envs if e.id == chosen), None)

    def _status(self, env: Env) -> BranchStatus | None:
        return (self.github or {}).get(env.id)

    def draw(self) -> None:
        """Bring the table in line with what we know, keeping the cursor on its environment."""
        table = self.query_one(EnvTable)
        now = datetime.now(UTC)
        flagged = [attention.flags(e, self._status(e), now) for e in self.envs]
        headings, rows = render.env_cells(self.envs, branch_prefix(), github=self.github)
        headings = ["flag", *headings, "Attention"]
        rows = [
            [
                Text(FLAG if flags or self._waiting(env) else "", style=render.AMBER),
                *row,
                self._attention(env, flags),
            ]
            for env, flags, row in zip(self.envs, flagged, rows, strict=True)
        ]
        # Each column is as wide as its widest cell, with a space either side. In a pane too
        # narrow for them all, the reasons go: the flag still shows, and the detail explains it.
        needs = [
            max(len(heading) * (heading != "flag"), *(row[i].cell_len for row in rows), 1) + 2
            for i, heading in enumerate(headings)
        ]
        if sum(needs) > self.size.width:
            headings, rows = headings[:-1], [row[:-1] for row in rows]
        ids = [e.id for e in self.envs]
        chosen = self.selected
        for env in self.envs:
            if details := self.oo.details.get(env.id):
                details.follow(env, self._status(env))
        if headings != self._headings:
            table.clear(columns=True)
            for heading in headings:
                table.add_column("" if heading == "flag" else heading, key=heading)
            self._headings, self._shown = headings, []
        if ids == self._shown:
            for env_id, row in zip(ids, rows, strict=True):
                for heading, cell in zip(headings, row, strict=True):
                    table.update_cell(env_id, heading, cell, update_width=True)
        else:
            table.clear()
            for env_id, row in zip(ids, rows, strict=True):
                table.add_row(*row, key=env_id)
            self._shown = ids
            if chosen and chosen.id in ids:
                table.move_cursor(row=ids.index(chosen.id))
        wanted = zip(self.envs, flagged, strict=True)
        self._title(sum(1 for env, flags in wanted if flags or self._waiting(env)))
        self.describe()

    def _attention(self, env: Env, flags: list[attention.Flag]) -> Text:
        """Why `env` wants a look, and what Claude is up to in it."""
        parts = [Text(flag.short, style=render.AMBER) for flag in flags]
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
            return Text(f"{working} Claude working", style=render.ACCENT)
        # Going by the close-up if there is one, and otherwise by what was found on looking.
        kept = len(details.kept) if details else len(self.oo.found.get(env.id, []))
        if kept and env.running:
            return Text(f"{kept} Claude", style=render.ACCENT)
        if details and any(pane.turns for pane in details.panes):
            return Text("Claude answered", style=render.GREEN)
        return None

    def on_resize(self) -> None:
        if self._answered:
            self.draw()

    def _title(self, flagged: int = 0) -> None:
        running = sum(1 for e in self.envs if e.running)
        parts = [
            f"{len(self.envs)} environment{'' if len(self.envs) == 1 else 's'}",
            f"{running} running",
            f"{flagged} to look at" if flagged else "",
            "Ona isn't answering" if self._problem else "",
        ]
        self.app.sub_title = " · ".join(part for part in parts if part)

    @on(DataTable.RowHighlighted)
    def describe(self) -> None:
        """Say more about the environment the cursor is on, under the list."""
        detail = self.query_one("#detail", Static)
        env = self.selected
        if env is None:
            empty = self._answered and not self.envs
            detail.update("You don't have any environments yet. Press n to create one." * empty)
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
        for flag in attention.flags(env, self._status(env)):
            lines.append(Text.assemble((f"{FLAG} ", render.AMBER), flag.detail))
        if env.changes:
            more = env.changed_count - len(env.changes[:4])
            listed = ", ".join(env.changes[:4]) + (f" and {more} more" if more > 0 else "")
            lines.append(Text(f"Uncommitted: {listed}", style=render.FAINT))
        detail.update(Text("\n").join(lines))

    def show_working(self, message: str, seconds: float | None = None) -> None:
        self.query_one("#working", Static).update(
            render.working(message, seconds) if message else ""
        )

    def log_line(self, line: Text, detail: str | None = None) -> None:
        log = self.query_one("#log", RichLog)
        log.write(line)
        if detail:
            log.write(Text(f"  {detail}", style=render.FAINT))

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

    def action_claude(self) -> None:
        if env := self._chosen():
            self.job(partial(ops.open_in_claude, env, list(self.envs), self.say))

    def action_open(self) -> None:
        if env := self._chosen():
            editor = os.environ.get("OO_EDITOR") or None
            self.job(partial(ops.open_editor, env, editor, self.say))

    def action_pull_request(self) -> None:
        if env := self._chosen():
            status = self._status(env)
            if status and status.pr and status.pr.url:
                self.app.open_url(status.pr.url)
                self.log_line(render.success_line(f"Opened pull request #{status.pr.number}"))
            else:
                self.toast(f"{render.names([env])} has no pull request.", "warning")

    def action_start_stop(self) -> None:
        if env := self._chosen():
            if env.phase in ACTIVE:
                self.job(partial(ops.stop, env, self.say))
            elif env.phase == "stopped":
                self.job(partial(ops.start, env, self.say))
            else:
                self.toast(f"{render.names([env])} is {env.phase}. Give it a moment.", "warning")

    def action_delete(self) -> None:
        if env := self._chosen():
            work = attention.unsaved(env, self._status(env))
            caution = f"It has {work}, which GitHub doesn't have." if work else ""

            def answered(yes: bool | None) -> None:
                if yes:
                    self.job(partial(ops.delete, env, self.say))

            self.app.push_screen(
                ConfirmScreen(f"Delete {render.names([env])}?", caution, yes="Delete"), answered
            )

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
        self.job(partial(ops.create, request, self.say), partial(self._created, request))

    def _created(self, request: ops.NewRequest, env: Env) -> None:
        """Do what the form asked for once the new environment was ready."""
        if request.then == "ssh":
            self.connect(env)
        elif request.then == "open":
            editor = os.environ.get("OO_EDITOR") or None
            self.job(partial(ops.open_editor, env, editor, self.say))
        elif request.then == "claude":
            others = [e for e in self.envs if e.id != env.id]
            self.job(partial(ops.open_in_claude, env, [*others, env], self.say))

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
        prompt, where = chosen.run.text, chosen.where
        if where == COPY or env is None:
            clipboard.copy(self.app, prompt)
            self.toast("Copied it to your clipboard.")
        elif where == DESKTOP:

            def opened(typed: bool) -> None:
                if not typed:
                    clipboard.copy(self.app, prompt)
                    self.toast("It's on your clipboard to paste instead.")

            self.job(partial(ops.open_in_claude, env, list(self.envs), self.say, prompt), opened)
        elif where == RUN:
            self.open_details(env).start(chosen.run)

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
            ConfirmScreen(f"{what} still working.", "Quitting cuts them short.", yes="Quit"),
            answered,
        )


class OoApp(App[None]):
    TITLE = "oo"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    #envs { height: 1fr; }
    #detail { height: auto; max-height: 7; padding: 0 1; border-top: solid $panel; }
    #working { height: 1; padding: 0 1; }
    #log { height: 7; padding: 0 1; border-top: solid $panel; }

    ModalScreen { align: center middle; }
    .box {
        width: 72; max-width: 95%; height: auto; max-height: 95%;
        padding: 1 2; border: round $primary; background: $surface;
    }
    .box.wide { width: 110; height: 90%; }
    .title { text-style: bold; margin-bottom: 1; }
    .caution { color: $warning; margin-bottom: 1; }
    .hint { color: $text-muted; margin-top: 1; }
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

    .box.terminal { width: 96%; height: 96%; padding: 0 1; }
    .box.terminal #bar { height: 1; color: $text-muted; }

    DetailsScreen #head { height: 1; padding: 0 1; background: $panel; }
    DetailsScreen KeptTab Terminal { height: 1fr; }
    DetailsScreen TabbedContent, DetailsScreen ContentSwitcher { height: 1fr; }
    DetailsScreen TabPane { height: 1fr; padding: 0; }
    DetailsScreen #page, DetailsScreen .report { padding: 0 1; }
    DetailsScreen .section { text-style: bold; color: $primary; margin-top: 1; }
    DetailsScreen #facts, DetailsScreen #changes, DetailsScreen #summary { height: auto; }
    """

    def __init__(self) -> None:
        super().__init__()
        # The SSH session open on each environment, by its ID, hidden or not.
        self.terminals: dict[str, TerminalScreen] = {}
        # The close-up of each environment you've opened, with the sessions running in it.
        self.details: dict[str, DetailsScreen] = {}
        # The Claude Code sessions found running in each environment, when oo last looked.
        self.found: dict[str, list[tmux.Kept]] = {}
        self.leaving = False  # set once oo has been told to quit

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
