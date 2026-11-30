"""One environment, up close: what it is, what it has changed, and Claude Code sessions in it.

A screen like this is made the first time you open an environment, and kept for as long as oo
is open. Its sessions carry on while you're looking at something else, and what Claude wrote
about its changes is still there when you come back.
"""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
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
from textual.widgets import Footer, Input, Static, TabbedContent, TabPane, Tabs

from .. import attention, changes, render, ssh, summary, tmux
from ..changes import Changes
from ..envs import Env
from ..github import BranchStatus
from ..prompts import Run
from . import clipboard, ops
from .kept import KeptTab
from .modals import ConfirmScreen
from .session import ClaudePane
from .terminal import Terminal

if TYPE_CHECKING:
    from .app import FleetScreen

OVERVIEW = "overview"
# How many of its commits, and of its uncommitted files, to list before saying how many more.
LISTED = 12


@dataclass(eq=False)
class _Group:
    """The agents a task started together, and what each has said so far."""

    run: Run
    panes: list[ClaudePane] = field(default_factory=list)
    said: dict[ClaudePane, str] = field(default_factory=dict)
    finished: bool = False


class DetailsScreen(Screen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "back", "Back"),
        Binding("n", "new_session", "New Claude"),
        Binding("l", "library", "Library"),
        Binding("t", "terminal", "SSH"),
        Binding("g", "regenerate", "Redo summary"),
        Binding("c", "copy_summary", "Copy summary"),
        Binding("i,enter", "reply", "Into the tab", key_display="i"),
        Binding("u", "copy_link", "Copy link"),
        Binding("x", "close_tab", "Close tab"),
        # Inside a session every key is Claude Code's, bar this one, which is the way out.
        Binding("ctrl+backslash", "tabs", "To the tabs", priority=True),
        Binding("right_square_bracket", "step(1)", "Next tab", key_display="]"),
        Binding("left_square_bracket", "step(-1)", "Previous tab", show=False),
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
        self._reports = 0
        self._groups: list[_Group] = []
        self._queued: list[tuple[Run, bool]] = []
        self._home = threading.get_ident()
        self._finding = False
        self._tabbed: set[str] = set()  # the sessions that have a tab, or one on its way

    def compose(self) -> ComposeResult:
        yield Static("", id="head")
        with (
            TabbedContent(id="tabs"),
            TabPane("Overview", id=OVERVIEW),
            VerticalScroll(id="page"),
        ):
            yield Static("", id="facts")
            yield Static("Changes since main", classes="section")
            yield Static("", id="changes")
            yield Static("What they're for", classes="section")
            yield Static("", id="summary")
        yield Footer(compact=True)

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self.look()
        self.find_kept()
        self.set_interval(1, self._pulse)
        queued, self._queued = self._queued, []
        for run, agents in queued:
            self.run_worker(self._start(run, agents))

    def on_screen_resume(self) -> None:
        if self.is_mounted:
            self.look()
            self.find_kept()
            if pane := self._active_pane():
                pane.attend()

    # What the environment is, and what it has changed.

    def follow(self, env: Env, status: BranchStatus | None) -> None:
        """Take in what the list has since learned about the environment."""
        before = (self.env.phase, self.env.commit, self.env.changes, self.env.changed_count)
        self.env, self.status = env, status
        if self.is_mounted:
            self._facts()
            # Ona has seen its work change, or seen it start: what git and Claude said is old.
            if before != (env.phase, env.commit, env.changes, env.changed_count):
                self.look()

    def local(self) -> str:
        """What this environment has that the remote doesn't, in words, or nothing.

        Going by git in the environment when it's been asked, and otherwise by what Ona and
        GitHub last said.
        """
        if self.env.running and self.changes is not None:
            return self.changes.local
        return attention.unsaved(self.env, self.status)

    def _facts(self) -> None:
        env, status = self.env, self.status
        pr = status.pr if status else None
        head = Text.assemble(
            (env.branch or env.name or env.id, "bold"), "  ", render.phase(env), "  "
        ).append_text(render.pull_request(status))
        if self.local():
            # Up top, where it shows whichever tab you're on.
            head.append("   ▲ not all on the remote", style=render.AMBER)
        self.query_one("#head", Static).update(head)
        rows = [
            ("Repo", f"{env.repo} in {env.checkout}" if env.checkout else env.repo),
            ("Name", env.name),
            ("Active", render.ago(env.last_active)),
            ("Created", render.created(env.created)),
            ("ID", env.id),
            ("Pull request", f"#{pr.number} {pr.state}  {pr.url}" if pr else ""),
        ]
        lines = [
            Text.assemble((f"{name:<14}", render.FAINT), value) for name, value in rows if value
        ]
        for flag in attention.flags(env, status):
            lines.append(Text.assemble(("▲ ", render.AMBER), flag.detail))
        self.query_one("#facts", Static).update(Text("\n").join(lines))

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
        said = f"It's {env.phase}, so there's no asking git. Start it from the list with s."
        if env.changes:
            said += f"\nOna last saw uncommitted: {', '.join(env.changes[:LISTED])}"
        self.query_one("#changes", Static).update(Text(said, style=render.FAINT))
        if not self.summary:
            self.query_one("#summary", Static).update(
                Text("Nothing written yet. That needs it running too.", style=render.FAINT)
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
            said = Text("Nothing: it's where main was when it branched.", style=render.FAINT)
            self.query_one("#changes", Static).update(said)
            return
        lines: list[Text] = []
        if found.local:
            lines.append(
                Text.assemble(
                    ("▲ ", render.AMBER), f"The remote doesn't have all of this: {found.local}."
                )
            )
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
            lines.append(Text(f"{count} uncommitted", style=f"bold {render.AMBER}"))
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
            box.update(Text("Nothing to say about nothing.", style=render.FAINT))
        else:
            box.update(Markdown(self.summary))

    def action_copy_summary(self) -> None:
        """Put what Claude wrote about the changes on your clipboard, as it wrote it."""
        if self.summary:
            clipboard.copy(self.app, self.summary)
            self.app.notify("Copied the summary to your clipboard.", markup=False)
        else:
            self.app.notify("There's no summary to copy yet.", severity="warning", markup=False)

    def action_regenerate(self) -> None:
        self._show(OVERVIEW)
        self.look(again=True)

    # Claude Code itself, a tab each: sessions kept running in the environment.

    @property
    def kept(self) -> list[KeptTab]:
        return list(self.query(KeptTab)) if self.is_mounted else []

    @property
    def lively(self) -> int:
        """How many of those sessions have something going on in them right now."""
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
        """Open Claude Code in a new tab: a new session, or one found running called `name`."""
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
        """Mark the tabs whose sessions have something going on, a second at a time."""
        if getattr(self.app, "leaving", False):
            return
        tabs = self.query_one(TabbedContent)
        changed = False
        for tab in self.kept:
            label = f"◐ {tab.heading}" if tab.busy else tab.heading
            shown = tabs.get_tab(f"kept-{tab.kept}")
            if str(shown.label) != label:
                shown.label = label
                changed = True
        if changed:
            self._tell_list()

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
        if tab and not tab.showing:
            self.app.notify(
                f"{tab.heading} wants you in {render.names([self.env])}.",
                severity="warning",
                markup=False,
            )

    @on(Terminal.Copied)
    def _copied(self, event: Terminal.Copied) -> None:
        clipboard.copy(self.app, event.text)
        self.app.notify("Copied from the session to your clipboard.", markup=False)

    def action_tabs(self) -> None:
        """Leave the session for the tabs, where oo's own keys work."""
        self.set_focus(self.query_one(Tabs))

    def action_copy_link(self) -> None:
        """Copy the last web address on the session's screen, such as the one to log in at."""
        tab = self._active_kept()
        links = tab.terminal.links() if tab and tab.terminal else []
        if links:
            clipboard.copy(self.app, links[-1])
            self.app.notify(f"Copied {links[-1]}", markup=False)
        else:
            self.app.notify("There's no link on that screen to copy.", severity="warning")

    # Agents set going by a task from the library: Claude Code run headless, a tab each.

    @property
    def panes(self) -> list[ClaudePane]:
        return list(self.query(ClaudePane)) if self.is_mounted else []

    @property
    def working(self) -> int:
        """How many sessions here are in the middle of a turn."""
        return sum(1 for pane in self.panes if pane.busy)

    @property
    def waiting(self) -> int:
        """How many sessions here have put something to you and are waiting on the answer."""
        return sum(1 for pane in self.panes if pane.waiting)

    def _active_pane(self) -> ClaudePane | None:
        """The session in the tab that's showing, if that tab is one."""
        active = self.query_one(TabbedContent).active_pane
        return next(iter(active.query(ClaudePane)), None) if active else None

    async def add_session(
        self, heading: str = "", prompt: str = "", *, show: bool = True
    ) -> ClaudePane:
        """Open a session in a new tab, working on `prompt` if it's given one."""
        pane = ClaudePane(self.env, heading or f"Claude {self._count + 1}", prompt)
        await self._open(pane, show=show)
        return pane

    async def _open(self, pane: ClaudePane, *, show: bool) -> None:
        """Give `pane` a tab, which is when it starts on any prompt it has."""
        self._count += 1
        tabs = self.query_one(TabbedContent)
        await tabs.add_pane(TabPane(pane.heading, pane, id=f"claude-{self._count}"))
        if show:
            self._show(f"claude-{self._count}")
            if not pane.first:
                pane.focus_reply()

    def _show(self, tab: str) -> None:
        """Bring a tab to the front.

        The cursor moves to the tabs first. Left on a line in the tab being left, it would
        bring that tab straight back.
        """
        self.set_focus(self.query_one(Tabs))
        self.query_one(TabbedContent).active = tab

    def start(self, run: Run, agents: bool = False) -> None:
        """Start what the library asks for.

        It goes to Claude Code itself, in a session that's kept: a prompt as it is, and a
        task as instructions to run its agents as subagents. Or, with `agents`, each of a
        task's agents is run by oo, in a tab of its own, and oo gathers what they say.
        """
        if self.is_mounted:
            self.run_worker(self._start(run, agents))
        else:
            # It's on its way to the screen, and starts once it's there.
            self._queued.append((run, agents))

    async def _start(self, run: Run, agents: bool) -> None:
        if run.alone or not agents:
            await self.add_kept(run.title, run.orchestration)
            return
        group = _Group(run)
        # Before any of them starts: a quick one can answer while the rest are still opening.
        self._groups.append(group)
        for i, (name, asked) in enumerate(run.agents):
            pane = ClaudePane(self.env, name, asked)
            group.panes.append(pane)
            await self._open(pane, show=i == 0)

    @on(ClaudePane.Changed)
    def _relabel(self, event: ClaudePane.Changed) -> None:
        """Show on the session's tab whether it's working, and tell the list."""
        if getattr(self.app, "leaving", False):
            return
        pane = event.pane
        mark = "? " if pane.waiting else "◐ " if pane.busy else "✗ " if pane.failed else ""
        tab_pane = next(p for p in self.query(TabPane) if pane in p.query(ClaudePane))
        self.query_one(TabbedContent).get_tab(tab_pane).label = f"{mark}{pane.heading}"
        self._tell_list()

    def _tell_list(self) -> None:
        """Have the list show how many sessions are working here now."""
        # There's no list left to tell once oo is closing.
        with contextlib.suppress(NoMatches):
            self.fleet.draw()

    def _watching(self, pane: ClaudePane) -> bool:
        """Whether `pane` is what you're looking at."""
        return self.is_current and self._active_pane() is pane

    @on(ClaudePane.Asked)
    def _asked(self, event: ClaudePane.Asked) -> None:
        """A session wants an answer: put the cursor there, or say so if you're elsewhere."""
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
        """You've come to a tab: if its session is waiting on you, that's where the cursor goes.

        A session of Claude Code itself is connected to, if it wasn't yet, but the cursor
        stays on the tabs: once it's in there, every key is Claude Code's.
        """
        if not self.is_current:
            return
        if pane := self._active_pane():
            pane.attend()
        elif tab := self._active_kept():
            tab.connect()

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
        watching = self.is_current and self._active_pane() is pane
        if watching:
            # Last, and only if its tab is still the one showing: putting the cursor on a line
            # brings its tab to the front, which would undo a move to the report.
            pane.focus_reply()
        elif group is None:
            how = "has answered" if event.ok else "couldn't finish"
            self.app.notify(
                f"{pane.heading} {how} in {render.names([self.env])}.",
                severity="information" if event.ok else "warning",
                markup=False,
            )

    async def _finish(self, group: _Group) -> None:
        """Every agent in a task has answered: report what they said, or hand it on."""
        run = group.run
        report = "\n\n".join(f"## {pane.heading}\n\n{group.said[pane]}" for pane in group.panes)
        # Only take you there if you were watching one of them: you may be typing elsewhere.
        watching = self.is_current and self._active_pane() in group.panes
        if run.then:
            asked = f"{run.then}\n\nThis is what each agent said.\n\n{report}"
            await self.add_session(run.title, asked, show=watching)
            ending = "Their answers have gone to a session of their own."
        else:
            self._reports += 1
            page = VerticalScroll(Static(Markdown(report)), classes="report")
            tabs = self.query_one(TabbedContent)
            await tabs.add_pane(TabPane(f"{run.title} report", page, id=f"report-{self._reports}"))
            if watching:
                self._show(f"report-{self._reports}")
            ending = "Their answers are in a report."
        count = len(group.panes)
        self.app.notify(
            f"{run.title}: all {count} agents have finished in {render.names([self.env])}. "
            f"{ending}",
            markup=False,
        )

    async def action_new_session(self) -> None:
        await self.add_kept()

    async def action_close_tab(self) -> None:
        tabs = self.query_one(TabbedContent)
        if tabs.active == OVERVIEW or not tabs.active:
            self.app.bell()
            return
        if tab := self._active_kept():
            # Closing its tab ends the session for good, so that's worth a question.
            self.app.push_screen(
                ConfirmScreen(
                    f"End {tab.heading}?",
                    "Claude Code stops, whatever it's doing. To leave it running, just go "
                    "back to the list.",
                    yes="End it",
                ),
                partial(self._end, tab),
            )
            return
        for pane in tabs.get_pane(tabs.active).query(ClaudePane):
            pane.stop()
        await tabs.remove_pane(tabs.active)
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

    def action_reply(self) -> None:
        """Put the cursor in the tab: in Claude Code, on a question, or on the line you type on."""
        if tab := self._active_kept():
            tab.attend()
        elif (pane := self._active_pane()) and not pane.attend():
            pane.focus_reply()

    def action_terminal(self) -> None:
        self.fleet.connect(self.env)

    def action_library(self) -> None:
        self.fleet.open_library(self.env)

    def action_back(self) -> None:
        """Leave what you're typing for the tabs, where the keys work; from there, for the list."""
        if isinstance(self.focused, Input):
            self.query_one(Tabs).focus()
        else:
            self.dismiss(None)

    def stop(self) -> None:
        """Cut short every agent here, and stop looking at the sessions that are kept."""
        for pane in self.panes:
            pane.stop()
        for tab in self.kept:
            tab.stop()
