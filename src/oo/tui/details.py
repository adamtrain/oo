"""One environment's details: what it has changed, Claude Code sessions in it, and a task's agents.

A screen like this is made the first time you open an environment, and kept for as long as oo
is open. What Claude wrote about its changes is still there when you come back. Its sessions
are Claude Code itself, running in the environment whether or not oo is looking. Its agents
are run by oo, and carry on while you're looking at something else.
"""

from __future__ import annotations

import contextlib
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, ClassVar

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Static, TabbedContent, TabPane, Tabs

from .. import attention, changes, github, render, ssh, store, summary, tmux
from ..changes import Changes
from ..envs import Env
from ..github import BranchStatus
from ..prompts import Run
from . import clipboard, footer, links, ops, pr
from .asking import Permission, Question
from .help import HelpScreen
from .kept import KeptTab
from .modals import ConfirmScreen, ThreadsScreen
from .session import ClaudePane
from .terminal import Terminal

if TYPE_CHECKING:
    from .app import FleetScreen

OVERVIEW, PULL = "overview", "pull"
# How many of its commits, and of its uncommitted files, to list before saying how many more.
LISTED = 12
# The most of what a task's agents said to hand on to the session that takes it from there.
# It goes to Claude Code as its first prompt, on a command line, which only holds so much.
HANDED_ON = 60_000
# Seconds between looking again, of its own accord, at the environment that's showing: its
# changes, its pull request and its sessions. Sooner while it's in the merge queue.
EVERY, QUEUED_EVERY = 60.0, 30.0
# What marks a tab whose session or agent is at work, has something to put to you, or failed.
WORKING, WANTS_YOU, FAILED = "» ", "▲ ", "✕ "


@dataclass(eq=False)
class _Group:
    """The agents a task started together, and what each has said so far."""

    run: Run
    panes: list[ClaudePane] = field(default_factory=list)
    said: dict[ClaudePane, str] = field(default_factory=dict)
    finished: bool = False


class DetailsScreen(Screen[None]):
    # The line along the bottom names the ones that apply to the tab that's showing, and ?
    # lists them all. The environment's own keys are the same ones the list has, and do the
    # same things, to this environment.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "back", show=False),
        Binding("question_mark", "help", show=False),
        Binding("n", "new_session", show=False),
        Binding("enter", "into", show=False),
        Binding("i", "ignore", show=False),
        Binding("x", "close_tab", show=False),
        Binding("right_square_bracket", "step(1)", show=False),
        Binding("left_square_bracket", "step(-1)", show=False),
        Binding("r", "refresh", show=False),
        Binding("u", "copy", show=False),
        Binding("t", "terminal", show=False),
        Binding("l", "library", show=False),
        Binding("c", "claude_app", show=False),
        Binding("o", "editor", show=False),
        Binding("p", "pull_request", show=False),
        Binding("s", "start_stop", show=False),
        Binding("d", "delete", show=False),
        Binding("g", "group", show=False),
        Binding("j", "ticket", show=False),
        Binding("a", "hand_on('address')", show=False),
        Binding("f", "hand_on('fix')", show=False),
        Binding("comma", "settings", show=False),
        Binding("q", "leave", show=False),
        # Inside a session every key is Claude Code's, bar this one, which is the way out.
        Binding("ctrl+backslash", "tabs", show=False, priority=True),
    ]

    def __init__(self, env: Env, status: BranchStatus | None, fleet: FleetScreen):
        super().__init__()
        self.env = env
        self.status = status
        self.fleet = fleet
        self.changes: Changes | None = None  # what git last said, once it has
        self.summary = ""  # what Claude last wrote about them
        self.summary_of = ""  # the fingerprint of the changes it wrote that about
        self._looking = False
        self._count = 0
        self._reports: dict[str, str] = {}  # what each report tab says, by the tab's ID
        self._groups: list[_Group] = []
        self._queued: list[tuple[Run, bool, bool]] = []
        self._home = threading.get_ident()
        self._finding = False
        self._tabbed: set[str] = set()  # the sessions that have a tab, or one on its way
        self.pull: github.Detail | None = None  # its pull request in full, once GitHub has said
        self._asking_github = False
        self._looked = 0.0  # when it all was last looked at, on the monotonic clock

    def compose(self) -> ComposeResult:
        with TabbedContent(id="tabs"):
            with TabPane("Overview", id=OVERVIEW), VerticalScroll(id="page"):
                yield Static("", id="flags")
                yield Static("Changes since main", classes="section")
                yield Static("", id="changes")
                yield Static("Summary of changes", classes="section")
                yield Static("", id="summary")
                yield Static("Environment", classes="section")
                yield Static("", id="facts")
            with TabPane("Pull request", id=PULL), VerticalScroll(id="pull-scroll"):
                yield Static("", id="pull-page")
        yield Static("", id="hints")

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self._look_at_it_all()
        self.set_interval(1, self._pulse)
        self.watch(self, "focused", self._moved, init=True)
        queued, self._queued = self._queued, []
        for run, agents, show in queued:
            self.run_worker(self._start(run, agents, show))

    def on_screen_resume(self) -> None:
        if self.is_mounted:
            self._look_at_it_all()
            if pane := self._active_pane():
                pane.attend()

    def on_resize(self) -> None:
        self._keys()

    def _look_at_it_all(self, again: bool = False) -> None:
        """Ask again about its changes, its pull request and its sessions."""
        self._looked = time.monotonic()
        self.look(again)
        self.look_at_pull()
        self.find_kept()

    @property
    def _in_queue(self) -> bool:
        """Whether its pull request is in the merge queue, going by whoever said so last."""
        listed = self.status.pr if self.status else None
        return (listed is not None and listed.open and listed.queued is not None) or (
            self.pull is not None and self.pull.queued is not None
        )

    # Who has the keyboard.

    @property
    def in_session(self) -> bool:
        """Whether the cursor is in a session, where every key goes to Claude Code."""
        return isinstance(self.focused, Terminal)

    def _moved(self, *_: object) -> None:
        """The cursor has moved: say at the bottom whose keys these are now."""
        if self.is_mounted:
            self._head()

    def _keys(self) -> None:
        """Name, along the bottom, the keys that do something in the tab that's showing.

        What applies comes first: what's said on the screen above never names a key.
        """
        if not self.is_mounted:
            return
        focused, lead = self.focused, ""
        tabs = self.query_one(TabbedContent)
        shown: list[footer.Key]
        around: list[footer.Key] = [("[ ]", "tabs"), ("n", "new session"), ("esc", "list")]
        env, status = self.env, self.status
        pull = status.pr if status else None
        its: list[footer.Key] = [
            ("s", "start" if env.phase == "stopped" else "stop"),
            ("t", "terminal"),
            ("l", "library"),
            ("c", "Claude app"),
            ("o", "editor"),
            ("d", "delete"),
        ]
        if self.in_session:
            lead = "Typing to Claude Code"
            shown = [("ctrl+\\", "back to oo's keys")]
        elif isinstance(focused, Permission):
            always = f"always allow {focused.standing[1]}" if focused.standing else ""
            shown = [("y", "allow"), ("a", always) if always else None, ("n", "deny")]
            shown += [("[ ]", "tabs"), ("esc", "list"), ("?", "all keys")]
        elif focused is not None and any(isinstance(a, Question) for a in focused.ancestors):
            shown = [("enter", "choose"), ("↑↓", "move"), ("esc", "back"), ("?", "all keys")]
        elif tab := self._active_kept():
            links = bool(tab.terminal and tab.terminal.links())
            shown = [("enter", "type to Claude"), ("x", "end session")]
            shown += [("u", "copy last link") if links else None, *around, ("?", "all keys")]
        elif pane := self._active_pane():
            shown = [
                ("enter", "answer") if pane.waiting else None,
                ("x", "stop agent" if pane.busy else "close"),
                ("u", "copy answer") if pane.result else None,
                *around,
                ("?", "all keys"),
            ]
        elif tabs.active in self._reports:
            shown = [("u", "copy report"), ("x", "close"), *around, ("?", "all keys")]
        elif tabs.active == PULL:
            found = self.pull
            shown = [
                ("p", "open on GitHub"),
                ("a", "have Claude address threads") if found and pr.address(found) else None,
                ("f", "have Claude fix checks") if found and pr.fix(found) else None,
                ("i", "ignore threads") if found and self._ignorable(found) else None,
                ("u", "copy link"),
                ("r", "refresh"),
                *around,
                *its,
                ("?", "all keys"),
            ]
        else:
            shown = [
                *around,
                ("r", "refresh"),
                ("u", "copy summary") if self.summary else None,
                *its[:3],
                ("p", "pull request") if pull else None,
                ("j", "ticket") if env.ticket_url else None,
                *its[3:],
                ("g", "group"),
                ("?", "all keys"),
            ]
        self.query_one("#hints", Static).update(footer.line(shown, self.size.width - 2, lead))

    # What the environment is, and what it has changed.

    def follow(self, env: Env, status: BranchStatus | None) -> None:
        """Take in what the list has since learned about the environment."""
        before = (self.env.phase, self.env.commit, self.env.changes, self.env.changed_count)
        was = self.status.pr if self.status else None
        self.env, self.status = env, status
        if self.is_mounted:
            self._facts()
            # Something has happened on its pull request since it was last read in full.
            if (status.pr if status else None) != was:
                self.look_at_pull()
            # Ona has seen its work change, or seen it start: what git and Claude said is old.
            if before != (env.phase, env.commit, env.changes, env.changed_count):
                self.look()

    def local(self) -> str:
        """What this environment has that isn't pushed, in words, or nothing.

        Going by git in the environment when it's been asked, and otherwise by what Ona and
        GitHub last said.
        """
        if self.env.running and self.changes is not None:
            return self.changes.local
        return attention.unpushed(self.env, self.status)

    def _head(self) -> None:
        """Name the first two tabs for what they hold, which makes the tabs the top line.

        The first is the environment itself, flagged if it wants something of you. The
        second is its pull request, with how its checks stand.
        """
        env, status = self.env, self.status
        tabs = self.query_one(TabbedContent)
        acting = any(not flag.good for flag in self.fleet.wants(env, status))
        name = env.branch or env.name or env.id
        tabs.get_tab(OVERVIEW).label = f"{WANTS_YOU if acting else ''}{name} · {env.phase}"
        pull = status.pr if status else None
        if pull is not None and pull.open and pull.queued is not None:
            # In the merge queue, where it is in that is what there is to know.
            tabs.get_tab(PULL).label = f"#{pull.number} {pr.queued(pull.queued, pull.queue)}"
        elif pull is not None:
            marks = {"failing": " ✕", "running": " »", "passing": " ✓"}
            mark = marks.get(pull.checks.state, "") if pull.checks and pull.open else ""
            tabs.get_tab(PULL).label = f"#{pull.number} {pull.state}{mark}"
        self._keys()

    def _facts(self) -> None:
        """Say what wants a look, and what the environment is: a line each, lined up."""
        env, status = self.env, self.status
        self._head()
        flags = [
            Text.assemble(("✓ ", render.GREEN) if flag.good else ("▲ ", render.AMBER), flag.detail)
            for flag in self.fleet.wants(env, status)
        ]
        box = self.query_one("#flags", Static)
        box.display = bool(flags)
        box.update(Text("\n").join(flags))
        pull = status.pr if status else None
        active = render.ago(env.last_active) if env.last_active else ""
        facts = [
            ("Repository", env.repo, ""),
            ("Branch", env.branch, ""),
            ("Folder", env.checkout, ""),
            ("Name", env.name, ""),
            ("Ticket", env.ticket, env.ticket_url),
            ("Pull request", pull.url if pull else "", pull.url if pull else ""),
            ("Created", render.created(env.created) if env.created else "", ""),
            ("Last active", active, ""),
            ("ID", env.id, ""),
        ]
        facts = [fact for fact in facts if fact[1]]
        across = max(len(name) for name, _, _ in facts) + 2
        self.query_one("#facts", Static).update(
            Text("\n").join(
                Text.assemble(
                    (f"{name:<{across}}", render.FAINT),
                    (value, links.to(link, "underline") if link else ""),
                )
                for name, value, link in facts
            )
        )

    def look(self, again: bool = False) -> None:
        """Ask git what's changed, and Claude what for if that's new or it's asked `again`."""
        self._facts()
        if not self.env.running:
            self._stopped()
            return
        if self._looking:
            return
        self._looking = True
        if self.changes is None:
            self.query_one("#changes", Static).update(render.working("Asking git…"))
        threading.Thread(target=self._look, args=(again,), daemon=True).start()

    def _stopped(self) -> None:
        env = self.env
        said = f"It's {env.phase}, so oo can't read its changes."
        if env.changes:
            said += f"\nOna last saw uncommitted: {', '.join(env.changes[:LISTED])}"
        self.query_one("#changes", Static).update(Text(said, style=render.FAINT))
        if not self.summary:
            self.query_one("#summary", Static).update(
                Text("None yet. It's written once the environment is running.", style=render.FAINT)
            )

    def _look(self, again: bool) -> None:
        """The asking, which takes a while. Runs off to one side."""
        env = self.env
        try:
            try:
                ops.ensure_ssh(env.id)
                found = changes.fetch(env.id, env.checkout)
            except ops.ERRORS as e:
                said = " ".join(part for part in ops.problem(e) if part)
                self._on_ui(self._changes_failed, said)
                return
            self._on_ui(self._show_changes, found)
            if found.empty:
                self.summary = self.summary_of = ""
            if found.empty or (self.summary_of == found.fingerprint and not again):
                self._on_ui(self._show_summary)
                return
            self._on_ui(self._show_summary, True)
            try:
                wrote = summary.generate(summary.prompt(env, found, self.status))
            except summary.SummaryError as e:
                said = " ".join(part for part in (str(e), e.hint) if part)
                self._on_ui(self.query_one("#summary", Static).update, render.error_line(said))
                return
            self.summary, self.summary_of = wrote, found.fingerprint
            self._on_ui(self._show_summary)
        finally:
            self._looking = False

    def _on_ui(self, callback, *args) -> None:
        # It fails once this screen, or oo, has gone.
        with contextlib.suppress(Exception):
            self.app.call_from_thread(callback, *args)

    def _changes_failed(self, why: str) -> None:
        self.query_one("#changes", Static).update(render.error_line(why))

    def _show_changes(self, found: Changes) -> None:
        self.changes = found
        self._facts()
        if found.empty:
            said = Text("None: it's where main was when it branched.", style=render.FAINT)
            self.query_one("#changes", Static).update(said)
            return
        lines: list[Text] = []
        if found.local:
            lines.append(Text(f"Not pushed: {found.local}."))
        if found.commits:
            count = len(found.commits)
            lines.append(Text(f"{count} commit{'' if count == 1 else 's'}", style="bold"))
            for commit in found.commits[:LISTED]:
                sha, _, subject = commit.partition(" ")
                lines.append(Text.assemble((f"  {sha} ", render.FAINT), subject))
            if count > LISTED:
                lines.append(Text(f"  and {count - LISTED} more", style=render.FAINT))
        if found.files:
            count = len(found.files)
            lines.append(Text(f"{count} uncommitted", style="bold"))
            lines += [Text(f"  {file}") for file in found.files[:LISTED]]
            if count > LISTED:
                lines.append(Text(f"  and {count - LISTED} more", style=render.FAINT))
        if found.stat:
            lines.append(Text(found.stat, style=render.FAINT))
        self.query_one("#changes", Static).update(Text("\n").join(lines))

    def _show_summary(self, rewriting: bool = False) -> None:
        """Show what Claude wrote. While it's `rewriting`, the last one stays up to read."""
        box = self.query_one("#summary", Static)
        if rewriting and self.summary:
            note = "*The changes have moved on since this was written. Claude is writing it again…*"
            box.update(Markdown(f"{self.summary}\n\n{note}"))
        elif rewriting:
            box.update(render.working("Asking Claude…"))
        elif not self.summary:
            box.update(Text("Nothing has changed, so there's nothing to say.", style=render.FAINT))
        else:
            box.update(Markdown(self.summary))
        self._keys()

    # Its pull request, in full.

    def look_at_pull(self) -> None:
        """Ask GitHub for the pull request in full, if there is one, and show it in its tab."""
        pull = self.status.pr if self.status else None
        tabs = self.query_one(TabbedContent)
        if pull is None:
            tabs.hide_tab(PULL)
            return
        tabs.show_tab(PULL)
        if self.pull is None:
            self.query_one("#pull-page", Static).update(render.working("Asking GitHub…"))
        if not self._asking_github:
            self._asking_github = True
            asked = (self.env.repo_url, pull.number, dict(self._ignored))
            threading.Thread(target=self._ask_github, args=asked, daemon=True).start()

    @property
    def _ignored(self) -> dict[str, int]:
        """The review threads you've said to ignore, which oo keeps between runs."""
        return getattr(self.app, "ignored", {})

    @staticmethod
    def _ignorable(found: github.Detail) -> list[github.Remark]:
        """Its review threads that could be ignored, or are: the ones that aren't resolved."""
        return [r for r in found.remarks if r.kind == "thread" and not r.resolved and r.id]

    def _ask_github(self, repo_url: str, number: int, ignored: dict[str, int]) -> None:
        try:
            found = github.detail(repo_url, number, ignored, self.fleet.settings.blocking)
        except github.GitHubError as e:
            self._on_ui(self.query_one("#pull-page", Static).update, render.error_line(str(e)))
            return
        finally:
            self._asking_github = False
        self._on_ui(self._show_pull, found)

    def _show_pull(self, found: github.Detail) -> None:
        self.pull = found
        blocking = self.fleet.settings.threads_block
        self.query_one("#pull-page", Static).update(pr.page(found, datetime.now(UTC), blocking))
        self._keys()
        # A thread that's been resolved, or had more said in it, is no longer one to ignore.
        current = {thread.id for thread in self._ignorable(found) if thread.ignored}
        gone = {r.id for r in found.remarks if r.kind == "thread" and r.id} - current
        if gone & self._ignored.keys():
            for thread in gone:
                self._ignored.pop(thread, None)
            store.save_ignored(self._ignored)

    # Sessions: Claude Code itself, a tab each, kept running in the environment.

    @property
    def kept(self) -> list[KeptTab]:
        return list(self.query(KeptTab)) if self.is_mounted else []

    @property
    def lively(self) -> int:
        """How many sessions have something going on in them right now."""
        return sum(1 for tab in self.kept if tab.busy)

    def _active_kept(self) -> KeptTab | None:
        active = self.query_one(TabbedContent).active_pane
        return next(iter(active.query(KeptTab)), None) if active else None

    def find_kept(self) -> None:
        """Look for sessions already running in the environment, and give each a tab."""
        if self.env.running and not self._finding:
            self._finding = True
            threading.Thread(target=self._find, daemon=True).start()

    def _find(self) -> None:
        try:
            ops.ensure_ssh(self.env.id)
            found = tmux.listing(self.env.id)
        except ops.ERRORS:
            return  # the tabs it has stand, and the next look tries again
        finally:
            self._finding = False
        # Giving them tabs is the screen's own work to do, in its own time.
        self._on_ui(lambda: self.run_worker(self._found(found)))

    async def _found(self, found: list[tmux.Kept]) -> None:
        for session in found:
            # Two looks can come back at once, and a tab takes a moment to arrive.
            if session.name not in self._tabbed:
                await self.add_kept(session.label, name=session.name, show=False, later=True)
        self._tell_list()

    async def add_kept(
        self,
        heading: str = "",
        prompt: str = "",
        *,
        name: str = "",
        show: bool = True,
        later: bool = False,
    ) -> KeptTab:
        """Open Claude Code in a new tab: a new session, or one found running called `name`.

        With `show`, the tab comes to the front and the cursor goes into it.
        """
        name = name or tmux.next_name(self._tabbed)
        self._tabbed.add(name)
        tab = KeptTab(self.env, name, heading or f"Claude {tmux.number(name)}", prompt, later)
        await self.query_one(TabbedContent).add_pane(TabPane(tab.heading, tab, id=f"kept-{name}"))
        if show:
            self._show(f"kept-{name}")
            tab.attend()
        self._tell_list()
        return tab

    def _pulse(self) -> None:
        """Mark the tabs of sessions that are at work, or want you, a second at a time."""
        if getattr(self.app, "leaving", False):
            return
        # While it's what you're looking at, it keeps itself up to date.
        every = QUEUED_EVERY if self._in_queue else EVERY
        if self.is_current and time.monotonic() - self._looked >= every:
            self._look_at_it_all()
        tabs = self.query_one(TabbedContent)
        changed = False
        for tab in self.kept:
            mark = WANTS_YOU if tab.rang else WORKING if tab.busy else ""
            shown = tabs.get_tab(f"kept-{tab.kept}")
            if str(shown.label) != f"{mark}{tab.heading}":
                shown.label = f"{mark}{tab.heading}"
                changed = True
        if changed:
            self._tell_list()
            self._keys()

    @on(KeptTab.Ended)
    async def _ended(self, event: KeptTab.Ended) -> None:
        """Claude Code exited in a session, so its tab goes."""
        self.set_focus(self.query_one(Tabs))
        await self.query_one(TabbedContent).remove_pane(f"kept-{event.tab.kept}")
        self._tabbed.discard(event.tab.kept)
        self._tell_list()

    @on(Terminal.Rang)
    def _rang(self, event: Terminal.Rang) -> None:
        """Claude Code rang the bell, which is how it says it wants you."""
        tab = next((tab for tab in self.kept if tab.terminal is event.terminal), None)
        if tab and not (tab.showing and self.in_session):
            tab.rang = True
            self._pulse()
            self.app.notify(
                f"{tab.heading} wants you in {render.names([self.env])}.",
                severity="warning",
                markup=False,
            )

    @on(Terminal.Copied)
    def _copied(self, event: Terminal.Copied) -> None:
        clipboard.copy(self.app, event.text)
        self.app.notify("Copied from the session to your clipboard.", markup=False)

    # Agents: Claude Code run by oo for a task, a tab each, there to read.

    @property
    def panes(self) -> list[ClaudePane]:
        return list(self.query(ClaudePane)) if self.is_mounted else []

    @property
    def working(self) -> int:
        """How many agents here are in the middle of their work."""
        return sum(1 for pane in self.panes if pane.busy)

    @property
    def waiting(self) -> int:
        """How many agents and sessions here have something to put to you."""
        asking = sum(1 for pane in self.panes if pane.waiting)
        return asking + sum(1 for tab in self.kept if tab.rang)

    def _active_pane(self) -> ClaudePane | None:
        """The agent in the tab that's showing, if that tab is one."""
        active = self.query_one(TabbedContent).active_pane
        return next(iter(active.query(ClaudePane)), None) if active else None

    async def add_agent(self, heading: str, prompt: str, *, show: bool = True) -> ClaudePane:
        """Set an agent going on `prompt`, in a new tab."""
        pane = ClaudePane(self.env, heading, prompt)
        await self._open(pane, show=show)
        return pane

    async def _open(self, pane: ClaudePane, *, show: bool) -> None:
        """Give `pane` a tab, which is when it starts on its prompt."""
        self._count += 1
        tabs = self.query_one(TabbedContent)
        await tabs.add_pane(TabPane(pane.heading, pane, id=f"agent-{self._count}"))
        if show:
            self._show(f"agent-{self._count}")

    def _show(self, tab: str) -> None:
        """Bring a tab to the front.

        The cursor moves to the tabs first. Left in the tab being left, it would bring that
        tab straight back.
        """
        self.set_focus(self.query_one(Tabs))
        self.query_one(TabbedContent).active = tab

    def start(self, run: Run, agents: bool = False, show: bool = True) -> None:
        """Start what the library asks for.

        It goes to Claude Code itself, in a session: a prompt as it is, and a task as
        instructions to run its agents as subagents. Or, with `agents`, each of a task's
        agents is run by oo, in a tab of its own, and oo gathers what they say. With `show`,
        you're taken to what was started.
        """
        if self.is_mounted:
            self.run_worker(self._start(run, agents, show))
        else:
            # It's on its way to the screen, and starts once it's there.
            self._queued.append((run, agents, show))

    async def _start(self, run: Run, agents: bool, show: bool) -> None:
        if run.alone or not agents:
            await self.add_kept(run.title, run.orchestration, show=show)
            return
        group = _Group(run)
        # Before any of them starts: a quick one can answer while the rest are still opening.
        self._groups.append(group)
        for i, (name, asked) in enumerate(run.agents):
            pane = ClaudePane(self.env, name, asked)
            group.panes.append(pane)
            await self._open(pane, show=show and i == 0)

    @on(ClaudePane.Changed)
    def _relabel(self, event: ClaudePane.Changed) -> None:
        """Show on the agent's tab whether it's working or wants you, and tell the list."""
        if getattr(self.app, "leaving", False):
            return
        pane = event.pane
        mark = WANTS_YOU if pane.waiting else WORKING if pane.busy else FAILED * pane.failed
        tab_pane = next(p for p in self.query(TabPane) if pane in p.query(ClaudePane))
        self.query_one(TabbedContent).get_tab(tab_pane).label = f"{mark}{pane.heading}"
        self._tell_list()
        self._keys()

    def _tell_list(self) -> None:
        """Have the list show what's going on here now."""
        # There's no list left to tell once oo is closing.
        with contextlib.suppress(NoMatches):
            self.fleet.draw()

    def _watching(self, pane: ClaudePane) -> bool:
        """Whether `pane` is what you're looking at."""
        return self.is_current and self._active_pane() is pane

    @on(ClaudePane.Asked)
    def _asked(self, event: ClaudePane.Asked) -> None:
        """An agent wants an answer: put the cursor there, or say so if you're elsewhere."""
        pane = event.pane
        if self._watching(pane):
            pane.attend()
        else:
            self.app.notify(
                f"{pane.heading} is waiting on you in {render.names([self.env])}.",
                severity="warning",
                markup=False,
            )

    @on(TabbedContent.TabActivated)
    def _arrived(self) -> None:
        """You've come to a tab: if its agent is waiting on you, that's where the cursor goes.

        A session is connected to, if it wasn't yet, but the cursor stays on the tabs: once
        it's in there, every key is Claude Code's.
        """
        self._keys()
        if not self.is_current:
            return
        if pane := self._active_pane():
            pane.attend()
        elif tab := self._active_kept():
            tab.connect()
            tab.rang = False

    @on(ClaudePane.Turned)
    async def _turned(self, event: ClaudePane.Turned) -> None:
        pane = event.pane
        group = next((g for g in self._groups if pane in g.panes and not g.finished), None)
        if group:
            said = event.text if event.ok else f"It couldn't finish: {event.text}"
            group.said.setdefault(pane, said)
            if len(group.said) == len(group.run.agents):
                group.finished = True
                await self._finish(group)
        self.look()  # it has probably changed something
        if group is None and not self._watching(pane):
            how = "has finished" if event.ok else "couldn't finish"
            self.app.notify(
                f"{pane.heading} {how} in {render.names([self.env])}.",
                severity="information" if event.ok else "warning",
                markup=False,
            )

    async def _finish(self, group: _Group) -> None:
        """Every agent in a task has answered: report what they said, or hand it on.

        What follows `## then` goes to Claude Code itself, in a session, with what each
        agent said. That's where you take it from there, and it outlives oo.
        """
        run = group.run
        report = "\n\n".join(f"## {pane.heading}\n\n{group.said[pane]}" for pane in group.panes)
        # Only take you there if you were watching one of them: you may be busy elsewhere.
        watching = self.is_current and self._active_pane() in group.panes
        if run.then:
            if len(report) > HANDED_ON:
                report = report[:HANDED_ON] + "\n\n(The rest was too long to pass on.)"
            asked = f"{run.then}\n\nThis is what each agent said.\n\n{report}"
            await self.add_kept(run.title, asked, show=watching)
            ending = f"Their answers have gone to the {run.title} session."
        else:
            tab = f"report-{len(self._reports) + 1}"
            self._reports[tab] = report
            page = VerticalScroll(Static(Markdown(report)), classes="report")
            await self.query_one(TabbedContent).add_pane(
                TabPane(f"{run.title} report", page, id=tab)
            )
            if watching:
                self._show(tab)
            ending = f"Their answers are in the {run.title} report."
        count = len(group.panes)
        self.app.notify(
            f"{run.title}: all {count} agents have finished in {render.names([self.env])}. "
            f"{ending}",
            markup=False,
        )

    # The keys.

    def action_help(self) -> None:
        self.app.push_screen(HelpScreen("details"))

    async def action_new_session(self) -> None:
        await self.add_kept()

    async def action_close_tab(self) -> None:
        tabs = self.query_one(TabbedContent)
        if tabs.active == OVERVIEW or not tabs.active:
            self.app.bell()
        elif tab := self._active_kept():
            # Closing its tab ends the session for good.
            self.app.push_screen(
                ConfirmScreen(
                    f"End {tab.heading}?",
                    "Claude Code stops, whatever it's doing. To leave it running, just go "
                    "back to the list.",
                    yes="End it",
                ),
                partial(self._end, tab),
            )
        elif (pane := self._active_pane()) and pane.busy:
            self.app.push_screen(
                ConfirmScreen(
                    f"Stop {pane.heading}?", "It's in the middle of its work.", yes="Stop it"
                ),
                partial(self._close_agent, tabs.active),
            )
        else:
            await self._close_agent(tabs.active, True)

    async def _close_agent(self, tab: str, yes: bool | None) -> None:
        """Close the tab of an agent, stopping it, or of a report."""
        if not yes:
            return
        tabs = self.query_one(TabbedContent)
        for pane in tabs.get_pane(tab).query(ClaudePane):
            pane.stop()
        self.set_focus(self.query_one(Tabs))
        await tabs.remove_pane(tab)
        self._tell_list()

    async def _end(self, tab: KeptTab, yes: bool | None) -> None:
        if not yes:
            return
        tab.stop()
        self.set_focus(self.query_one(Tabs))
        await self.query_one(TabbedContent).remove_pane(f"kept-{tab.kept}")
        self._tabbed.discard(tab.kept)
        self._tell_list()
        threading.Thread(target=self._end_there, args=(tab.kept,), daemon=True).start()

    def _end_there(self, name: str) -> None:
        """End the session in the environment. Runs off to one side."""
        try:
            tmux.end(self.env.id, name)
        except ssh.SshError as e:
            said = " ".join(part for part in (str(e), e.hint) if part)
            self._on_ui(partial(self.app.notify, said, severity="error", markup=False))

    def action_step(self, by: int) -> None:
        tabs = self.query_one(Tabs)
        self.set_focus(tabs)  # or the cursor, left behind, would bring its tab straight back
        tabs.action_next_tab() if by > 0 else tabs.action_previous_tab()

    def action_into(self) -> None:
        """Put the cursor in the tab: in Claude Code, or on what an agent has put to you."""
        if tab := self._active_kept():
            tab.rang = False
            tab.attend()
        elif pane := self._active_pane():
            pane.attend()

    def action_tabs(self) -> None:
        """Leave the session for the tabs, where oo's own keys work."""
        self.set_focus(self.query_one(Tabs))

    def action_refresh(self) -> None:
        """Ask git and Claude again about the changes, and look again for sessions."""
        self._look_at_it_all(again=True)

    def action_copy(self) -> None:
        """Copy what the tab is for: the summary, a session's last link, or what was said."""
        tabs = self.query_one(TabbedContent)
        if tab := self._active_kept():
            links = tab.terminal.links() if tab.terminal else []
            what, text = "the link", links[-1] if links else ""
        elif pane := self._active_pane():
            what, text = f"what {pane.heading} said", pane.result
        elif tabs.active in self._reports:
            what, text = "the report", self._reports[tabs.active]
        elif tabs.active == PULL:
            what, text = "the pull request's link", self.pull.url if self.pull else ""
        else:
            what, text = "the summary", self.summary
        if text:
            clipboard.copy(self.app, text)
            self.app.notify(f"Copied {what} to your clipboard.", markup=False)
        else:
            self.app.notify(f"There's nothing to copy for {what} yet.", severity="warning")

    def action_back(self) -> None:
        self.dismiss(None)

    # The environment's own keys: the list's, for this environment.

    def action_terminal(self) -> None:
        self.fleet.connect(self.env)

    def action_library(self) -> None:
        self.fleet.open_library(self.env)

    def action_claude_app(self) -> None:
        self.fleet.claude_app(self.env)

    def action_editor(self) -> None:
        self.fleet.editor(self.env)

    def action_pull_request(self) -> None:
        self.fleet.pull_request(self.env)

    def action_start_stop(self) -> None:
        self.fleet.start_stop(self.env)

    def action_delete(self) -> None:
        # Once it's on its way out there's nothing left here to look at.
        self.fleet.delete(self.env, then=partial(self.dismiss, None))

    def action_group(self) -> None:
        self.fleet.group(self.env)

    def action_ticket(self) -> None:
        self.fleet.ticket(self.env)

    def action_hand_on(self, what: str) -> None:
        """Start Claude Code on the pull request's unresolved threads, or its failed checks."""
        if self.query_one(TabbedContent).active != PULL or self.pull is None:
            self.app.bell()
            return
        asked = pr.address(self.pull) if what == "address" else pr.fix(self.pull)
        if not asked:
            nothing = "no unresolved threads" if what == "address" else "no failed checks"
            self.app.notify(f"#{self.pull.number} has {nothing}.", severity="warning")
            return
        title = f"{'Threads' if what == 'address' else 'Checks'} on #{self.pull.number}"
        self.start(Run(title, ((title, asked),)))

    def action_ignore(self) -> None:
        """Choose which of the pull request's unresolved threads to ignore."""
        threads = self._ignorable(self.pull) if self.pull else []
        if self.query_one(TabbedContent).active != PULL or self.pull is None:
            self.app.bell()
        elif not threads:
            self.app.notify(f"#{self.pull.number} has no unresolved threads.", severity="warning")
        else:
            self.app.push_screen(ThreadsScreen(threads), partial(self._ignore, threads))

    def _ignore(self, threads: list[github.Remark], chosen: set[str] | None) -> None:
        """Ignore the threads `chosen`, as they stand, and stop ignoring the rest."""
        if chosen is None or chosen == {thread.id for thread in threads if thread.ignored}:
            return
        for thread in threads:
            if thread.id in chosen:
                self._ignored[thread.id] = thread.replies + 1  # how much has been said in it
            else:
                self._ignored.pop(thread.id, None)
        store.save_ignored(self._ignored)
        # Its page and the list both count threads, and both want counting again.
        self.look_at_pull()
        self.fleet.action_reload()

    def action_settings(self) -> None:
        self.fleet.action_settings()

    def action_leave(self) -> None:
        self.fleet.action_leave()

    def stop(self) -> None:
        """Cut short every agent here, and stop looking at the sessions."""
        for pane in self.panes:
            pane.stop()
        for tab in self.kept:
            tab.stop()
