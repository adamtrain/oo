"""One environment's details: what it has changed, Claude Code sessions in it, and oo's agents.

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
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Input, Static, TabbedContent, TabPane, Tabs

from .. import attention, changes, github, judge, prompts, render, ssh, store, summary, tmux
from ..changes import Changes
from ..envs import Env
from ..github import BranchStatus
from ..prompts import CHECKS, THREADS, TICKET, Prompt, Run, Unusable
from . import clipboard, footer, help, links, ops, pr
from .asking import Permission, Question
from .help import HelpScreen
from .kept import KeptTab
from .library import Chosen, FillScreen, PickScreen
from .modals import ConfirmScreen, ThreadsScreen
from .session import ClaudePane
from .terminal import Terminal
from .threads import Threads

if TYPE_CHECKING:
    from .app import FleetScreen

OVERVIEW = "overview"
# How many of its commits, and of its uncommitted files, to list before saying how many more.
LISTED = 12
# The most of what a swarm's agents said to hand on to the one that makes something of it.
HANDED_ON = 60_000
# Seconds between looking again, of its own accord, at the environment that's showing: its
# changes and its pull request. Sooner while it's in the merge queue.
EVERY, QUEUED_EVERY = 60.0, 30.0
# What marks a tab whose session or agent is at work, has something to put to you, or failed.
WORKING, WANTS_YOU, FAILED = "» ", "▲ ", "✕ "


@dataclass(eq=False)
class _Group:
    """The agents a swarm started together, and what each has said so far."""

    run: Run
    panes: list[ClaudePane] = field(default_factory=list)
    said: dict[ClaudePane, str] = field(default_factory=dict)
    finished: bool = False
    ran: store.Ran | None = None  # the list's record of it, for when it's done


class DetailsScreen(Screen[None]):
    # The line along the bottom names the ones that apply to the tab that's showing, and ?
    # lists all that work in it. The environment's own keys are the same ones the list has,
    # and do the same things, to this environment. So are the ones that are about no
    # environment in particular.
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "back", show=False),
        Binding("question_mark", "help", show=False),
        Binding("enter", "into", show=False),
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("i", "ignore", show=False),
        Binding("x", "close_tab", show=False),
        Binding("right_square_bracket", "step(1)", show=False),
        Binding("left_square_bracket", "step(-1)", show=False),
        # Tab is ] too, and Shift+Tab is [. In a session they're Claude Code's, like the rest.
        Binding("tab", "tab(1)", show=False),
        Binding("shift+tab", "tab(-1)", show=False),
        Binding("r", "refresh", show=False),
        Binding("u", "copy", show=False),
        Binding("o", "open", show=False),
        Binding("l", "library", show=False),
        Binding("s", "start_stop", show=False),
        Binding("d", "delete", show=False),
        Binding("g", "github", show=False),
        Binding("G", "group", show=False),
        # These do nothing until something in your library is on them.
        Binding("a", f"hand_on('{THREADS}')", show=False),
        Binding("f", f"hand_on('{CHECKS}')", show=False),
        Binding("v", f"hand_on('{TICKET}')", show=False),
        Binding("b", "results", show=False),
        Binding("L", "log", show=False),
        Binding("C", "clear", show=False),
        Binding("comma", "settings", show=False),
        Binding("S", "shut_down", show=False),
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
        self._again = False  # whether r has asked for the summary again, and is yet to get it
        self._cleared = False  # whether the last one is off the screen until that comes
        self._writing = False  # whether Claude is writing one now
        self._asking = threading.Lock()  # held to decide whether there's more looking to do
        self._count = 0
        self._reports: dict[str, str] = {}  # what each report tab says, by the tab's ID
        self._groups: list[_Group] = []
        # The agents whose answer is what something run in the background comes to: the
        # one a prompt was given to, or the one making something of a swarm's answers. Each
        # has the list's record of it, and what its swarm's agents said, to keep with it.
        self._last: dict[ClaudePane, tuple[store.Ran, str]] = {}
        self._queued: list[tuple[Run, bool, bool]] = []
        self._home = threading.get_ident()
        self._tabbed: set[str] = set()  # the sessions that have a tab, or one on its way
        self.pull: github.Detail | None = None  # its checks and threads, once GitHub has said
        self._asking_github = False
        self._looked = 0.0  # when it all was last looked at, on the monotonic clock
        self._library: list[Prompt] = []  # your library, as it was when that was
        self.over = False  # set once it's been put away for good, with all that was in it

    def compose(self) -> ComposeResult:
        # The page takes no cursor of its own: the arrows are for the threads on it.
        page = VerticalScroll(id="page", can_focus=False)
        with TabbedContent(id="tabs"), TabPane("Overview", id=OVERVIEW), page:
            yield Static("", id="flags")
            yield Static("", id="threads-title", classes="section")
            yield Static("", id="pull-problem")
            yield Threads(id="threads")
            yield Static("Changes since main", classes="section")
            yield Static("", id="changes")
            yield Static("Summary of changes", classes="section")
            yield Static("", id="summary")
            yield Static("Environment", classes="section")
            yield Static("", id="facts")
        yield Static("", id="hints")

    def on_mount(self) -> None:
        self._home = threading.get_ident()
        self.query_one("#pull-problem", Static).display = False
        self._show_threads()
        self._look_at_it_all()
        # The list keeps a watch on its sessions, and passes on what it hears from now on.
        self.run_worker(self._found(self.fleet.oo.found.get(self.env.id, [])))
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
        """Ask again about its changes and its pull request, and read your library again."""
        self._looked = time.monotonic()
        self._library = prompts.library()
        self._keys()
        self.look(again)
        self.look_at_pull()

    @property
    def _in_queue(self) -> bool:
        """Whether its pull request is in the merge queue, going by whoever said so last."""
        listed = self.status.pr if self.status else None
        return (listed is not None and listed.open and listed.in_queue) or (
            self.pull is not None and self.pull.in_queue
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
        focused = self.focused
        lead: str | Text = ""
        tabs = self.query_one(TabbedContent)
        shown: list[footer.Key]
        around: list[footer.Key] = [("[ ]", "tabs"), ("o", "open"), ("esc", "list")]
        env = self.env
        if self.in_session:
            lead = footer.typing_to_claude()
            shown = [("ctrl+\\", "back to oo's keys")]
        elif isinstance(focused, Permission):
            always = f"always allow {focused.standing[1]}" if focused.standing else ""
            shown = [("y", "allow"), ("a", always) if always else None, ("n", "deny")]
            shown += [("[ ]", "tabs"), ("esc", "list"), ("?", "keys")]
        elif focused is not None and any(isinstance(a, Question) for a in focused.ancestors):
            shown = [("enter", "choose"), ("↑↓", "move"), ("esc", "back"), ("?", "keys")]
        elif tab := self._active_kept():
            links = bool(tab.terminal and tab.terminal.links())
            shown = [("enter", "type to Claude"), ("x", "end session")]
            shown += [("u", "copy last link") if links else None, *around, ("?", "keys")]
        elif pane := self._active_pane():
            shown = [
                ("enter", "answer") if pane.waiting else None,
                ("x", "stop agent" if pane.busy else "close"),
                ("u", "copy answer") if pane.result else None,
                *around,
                ("?", "keys"),
            ]
        elif tabs.active in self._reports:
            shown = [("u", "copy report"), ("x", "close"), *around, ("?", "keys")]
        else:
            found, threads = self._open_pull, self.query_one(Threads)
            listed, failed = bool(threads.threads), bool(found and found.failed)
            shown = [
                ("↑↓", "threads") if listed else None,
                ("enter", "collapse" if threads.opened else "expand") if listed else None,
                ("a", "have Claude address threads") if listed and self._on(THREADS) else None,
                ("f", "have Claude fix checks") if failed and self._on(CHECKS) else None,
                ("v", "check against the ticket") if env.ticket and self._on(TICKET) else None,
                self.fleet.github_key(env),
                ("i", "ignore threads") if found and self._ignorable(found) else None,
                *around,
                ("r", "refresh, rewrite summary" if self._summarizable else "refresh"),
                ("u", "copy summary") if self.summary else None,
                ("s", "start" if env.phase == "stopped" else "stop"),
                ("l", "library"),
                ("d", "delete"),
                ("G", "group"),
                ("b", "background") if self.fleet.ran else None,
                ("S", "shut down"),
                ("L", "log"),
                ("?", "keys"),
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
            # Something has happened on its pull request since its threads were last read.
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
        """Name the first tab for the environment, which makes the tabs the top line.

        It's flagged if the environment wants something of you.
        """
        env, status = self.env, self.status
        tabs = self.query_one(TabbedContent)
        acting = any(not flag.good for flag in self.fleet.wants(env, status))
        name = env.branch or env.name or env.id
        tabs.get_tab(OVERVIEW).label = f"{WANTS_YOU if acting else ''}{name} · {env.phase}"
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
        # Each is its name, what it is, where a click on it goes, and anything more to say.
        facts = [
            ("Repository", env.repo, "", ""),
            ("Branch", env.branch, "", ""),
            ("Folder", env.checkout, "", ""),
            ("Name", env.name, "", ""),
            ("Ticket", env.ticket, self.fleet.ticket_url(env), ""),
            ("Pull request", pull.url, pull.url, pr.standing(pull)) if pull else ("", "", "", ""),
            ("Created", render.created(env.created) if env.created else "", "", ""),
            ("Last active", active, "", ""),
            ("ID", env.id, "", ""),
        ]
        facts = [fact for fact in facts if fact[1]]
        across = max(len(fact[0]) for fact in facts) + 2
        self.query_one("#facts", Static).update(
            Text("\n").join(
                Text.assemble(
                    (f"{name:<{across}}", render.FAINT),
                    (value, links.to(link, "underline") if link else ""),
                    (f"  {more}" if more else "", render.FAINT),
                )
                for name, value, link, more in facts
            )
        )

    @property
    def _summarizable(self) -> bool:
        """Whether there's anything for Claude to write a summary of, as far as git has said."""
        return self.env.running and self.changes is not None and not self.changes.empty

    def look(self, again: bool = False) -> None:
        """Ask git what's changed, and Claude what for if that's new or it's asked `again`.

        Asked `again` while it's already looking, it still gets its summary: from this look
        if Claude hasn't been asked yet, and from another straight after if it's been decided
        there's nothing new to say. While Claude is writing one, that's the one it gets.
        Either way the last summary goes from the screen at once, to show it's been heard.
        """
        self._facts()
        if not self.env.running:
            self._stopped()
            return
        with self._asking:
            if again and not self._writing:
                self._again = True
            if again and self._summarizable:
                self._cleared = True
            looking, self._looking = self._looking, True
        if self._cleared:
            self._show_summary()
        if looking:
            return
        if self.changes is None:
            self.query_one("#changes", Static).update(render.working("Asking git…"))
        threading.Thread(target=self._look, daemon=True).start()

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

    def _look(self) -> None:
        """The asking, which takes a while. Runs off to one side, until there's no more to ask."""
        try:
            while True:
                self._look_once()
                with self._asking:
                    if not self._again:
                        self._looking = False
                        return
        except BaseException:
            self._looking = False
            raise

    def _look_once(self) -> None:
        env = self.env
        try:
            ops.ensure_ssh(env.id)
            found = changes.fetch(env.id, env.checkout)
        except ops.ERRORS as e:
            with self._asking:
                asked, self._again, self._cleared = self._cleared, False, False
            said = " ".join(part for part in ops.problem(e) if part)
            self._on_ui(self._changes_failed, said)
            # Git never said, so what Claude last wrote, if anything, is still all there is.
            if asked and self.summary:
                self._on_ui(self._show_summary)
            elif asked:
                self._on_ui(self.query_one("#summary", Static).update, "")
            return
        self._on_ui(self._show_changes, found)
        if found.empty:
            self.summary = self.summary_of = ""
        with self._asking:
            again, self._again = self._again, False
            self._writing = not found.empty and (again or self.summary_of != found.fingerprint)
            if not self._writing:
                self._cleared = False
        if not self._writing:
            self._on_ui(self._show_summary)
            return
        self._on_ui(self._show_summary, True)
        problem = ""
        try:
            wrote = summary.generate(summary.prompt(env, found, self.status))
        except summary.SummaryError as e:
            problem = " ".join(part for part in (str(e), e.hint) if part)
        finally:
            with self._asking:
                self._writing = self._cleared = False
        if problem:
            self._on_ui(self.query_one("#summary", Static).update, render.error_line(problem))
            return
        self.summary, self.summary_of = wrote, found.fingerprint
        self._on_ui(self._show_summary)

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
        """Show what Claude wrote. While it's `rewriting`, the last one stays up to read.

        Unless r asked for it: then the last one goes, so it's plain that it's being done.
        """
        box = self.query_one("#summary", Static)
        if self._cleared or (rewriting and not self.summary):
            box.update(render.working("Asking Claude…"))
        elif rewriting:
            note = "*The changes have moved on since this was written. Claude is writing it again…*"
            box.update(Markdown(f"{self.summary}\n\n{note}"))
        elif not self.summary:
            box.update(Text("Nothing has changed, so there's nothing to say.", style=render.FAINT))
        else:
            box.update(Markdown(self.summary))
        self._keys()

    # Its pull request's unresolved threads.

    def look_at_pull(self) -> None:
        """Ask GitHub about the pull request, if there is one, and list its threads."""
        pull = self.status.pr if self.status else None
        if pull is None:
            self.pull = None
            self._show_threads()
            return
        if not self._asking_github:
            self._asking_github = True
            judged = self.fleet.oo.verdicts()
            asked = (self.env.repo_url, pull.number, dict(self._ignored), judged)
            threading.Thread(target=self._ask_github, args=asked, daemon=True).start()

    @property
    def _ignored(self) -> dict[str, int]:
        """The review threads you've said to ignore, which oo keeps between runs."""
        return getattr(self.app, "ignored", {})

    @property
    def _open_pull(self) -> github.Detail | None:
        """What GitHub said of its pull request, unless that's merged or closed."""
        found = self.pull
        return found if found and found.state == "open" else None

    @staticmethod
    def _ignorable(found: github.Detail) -> list[github.Remark]:
        """Its review threads that could be ignored, or are: the ones that aren't resolved.

        One that's all a program's isn't among them until it's been judged.
        """
        open_ = (thread for thread in found.threads if not thread.resolved and thread.id)
        return [thread for thread in open_ if not thread.pending]

    def _ask_github(
        self, repo_url: str, number: int, ignored: dict[str, int], judged: github.Judged
    ) -> None:
        try:
            blocking = self.fleet.settings.blocking
            found = github.detail(repo_url, number, ignored, blocking, judged)
        except github.GitHubError as e:
            self._on_ui(self._pull_failed, str(e))
            return
        finally:
            self._asking_github = False
        self._on_ui(self._show_pull, found)

    def _pull_failed(self, why: str) -> None:
        """Say that GitHub wouldn't answer. The threads it last listed stay up."""
        problem = self.query_one("#pull-problem", Static)
        problem.update(render.error_line(why))
        problem.display = True

    def _show_threads(self) -> None:
        """List the pull request's unresolved threads under their heading, if it has any.

        The ones you've ignored are left out, and so is the heading when there are none.
        """
        found = self._open_pull
        threads = found.unresolved if found else ()
        look = render.AMBER if self.fleet.settings.threads_block else ""
        title, listed = self.query_one("#threads-title", Static), self.query_one(Threads)
        heading = Text(f"Unresolved threads  {len(threads)}", style=look)
        if new := sum(thread.new for thread in threads):
            # How many comments in them you've neither answered nor reacted to.
            heading.append(f"  {new} new", style=render.AMBER)
        title.update(heading)
        title.display = listed.display = bool(threads)
        listed.show(threads, datetime.now(UTC))
        self._keys()

    def _show_pull(self, found: github.Detail) -> None:
        self.pull = found
        self.query_one("#pull-problem", Static).display = False
        self._show_threads()
        # What programs said that the list hasn't had judged, as it reads fewer of them.
        self.fleet.judge(found.unjudged)
        # A thread that's been resolved, or had more said in it, is no longer one to ignore.
        current = {thread.id for thread in self._ignorable(found) if thread.ignored}
        gone = {thread.id for thread in found.threads if thread.id} - current
        if gone & self._ignored.keys():
            for thread in gone:
                self._ignored.pop(thread, None)
            store.save_ignored(self._ignored)

    # Sessions: Claude Code itself, a tab each, kept running in the environment.

    @property
    def kept(self) -> list[KeptTab]:
        return list(self.query(KeptTab)) if self.is_mounted else []

    def _active_kept(self) -> KeptTab | None:
        active = self.query_one(TabbedContent).active_pane
        return next(iter(active.query(KeptTab)), None) if active else None

    def take(self, found: list[tmux.Kept]) -> None:
        """What the environment has just said of its sessions: who's there, and in what state."""
        if self.is_mounted:
            # Giving them tabs is the screen's own work to do, in its own time.
            self.run_worker(self._found(found))

    async def _found(self, found: list[tmux.Kept]) -> None:
        for session in found:
            # Two looks can come back at once, and a tab takes a moment to arrive.
            if session.name not in self._tabbed:
                await self.add_kept(session.label, name=session.name, show=False, later=True)
        self._mark_kept(found)

    def _mark_kept(self, found: list[tmux.Kept]) -> None:
        """Mark the tabs of sessions whose hooks say they're at work, or waiting on you.

        One that says nothing, for want of hooks, or because it's too new to have been
        asked, gets no mark.
        """
        marks = {tmux.WORKING: WORKING, tmux.WAITING: WANTS_YOU}
        states = {session.name: session.state for session in found}
        tabs = self.query_one(TabbedContent)
        for tab in self.kept:
            mark = marks.get(states.get(tab.kept, ""), "")
            # One that's just been ended can still be here for a moment after its tab has gone.
            with contextlib.suppress(NoMatches):
                tabs.get_tab(f"kept-{tab.kept}").label = f"{mark}{tab.heading}"
        self._keys()

    def lose_kept(self) -> None:
        """Its environment has stopped, which ended its sessions. The tabs of the ones you
        weren't connected to go, as the tabs of the others do by themselves: going into
        one would start a new session under its name, in place of the one to come back."""
        if self.is_mounted:
            self.run_worker(self._lose_kept())

    async def _lose_kept(self) -> None:
        tabs = self.query_one(TabbedContent)
        for tab in self.kept:
            if tab.unconnected:
                if tabs.active == f"kept-{tab.kept}":
                    self.set_focus(self.query_one(Tabs))
                await tabs.remove_pane(f"kept-{tab.kept}")
                self._tabbed.discard(tab.kept)
        self._tell_list()

    def in_kept(self, name: str) -> bool:
        """Whether the cursor is in the session called `name`, where you can see for yourself."""
        return self.in_session and any(tab.kept == name and tab.showing for tab in self.kept)

    async def add_kept(
        self,
        heading: str = "",
        prompt: str = "",
        *,
        name: str = "",
        show: bool = True,
        later: bool = False,
        args: tuple[str, ...] = (),
    ) -> KeptTab:
        """Open Claude Code in a new tab: a new session, or one found running called `name`.

        With `show`, the tab comes to the front and the cursor goes into it. A new session's
        Claude Code is given the arguments in your settings, and then `args`.
        """
        # A new one takes a name that no session waiting to be started again here has.
        left = self.fleet.left.get(self.env.id)
        waiting = {kept.name for kept in left.sessions} if left else set()
        name = name or tmux.next_name(self._tabbed | waiting)
        self._tabbed.add(name)
        heading = heading or f"Claude {tmux.number(name)}"
        tab = KeptTab(self.env, name, heading, prompt, later, self._args(args))
        await self.query_one(TabbedContent).add_pane(TabPane(tab.heading, tab, id=f"kept-{name}"))
        if show:
            self._show(f"kept-{name}")
            tab.attend()
        self._tell_list()
        return tab

    def _pulse(self) -> None:
        """While it's what you're looking at, it keeps itself up to date."""
        if getattr(self.app, "leaving", False):
            return
        every = QUEUED_EVERY if self._in_queue else EVERY
        if self.is_current and time.monotonic() - self._looked >= every:
            self._look_at_it_all()

    @on(KeptTab.Ended)
    async def _ended(self, event: KeptTab.Ended) -> None:
        """Claude Code exited in a session, so its tab goes."""
        self.set_focus(self.query_one(Tabs))
        await self.query_one(TabbedContent).remove_pane(f"kept-{event.tab.kept}")
        self._tabbed.discard(event.tab.kept)
        self.fleet.session_gone(self.env, event.tab.kept, for_good=event.clean)

    @on(Terminal.Copied)
    def _copied(self, event: Terminal.Copied) -> None:
        clipboard.copy(self.app, event.text)
        self.app.notify("Copied from the session to your clipboard.", markup=False)

    # Agents: Claude Code run by oo in the background, a tab each, there to read.

    @property
    def panes(self) -> list[ClaudePane]:
        return list(self.query(ClaudePane)) if self.is_mounted else []

    @property
    def working(self) -> int:
        """How many agents here are in the middle of their work."""
        return sum(1 for pane in self.panes if pane.busy)

    @property
    def waiting(self) -> int:
        """How many agents here have something to put to you."""
        return sum(1 for pane in self.panes if pane.waiting)

    def _active_pane(self) -> ClaudePane | None:
        """The agent in the tab that's showing, if that tab is one."""
        active = self.query_one(TabbedContent).active_pane
        return next(iter(active.query(ClaudePane)), None) if active else None

    def _args(self, more: tuple[str, ...] = ()) -> tuple[str, ...]:
        """What Claude Code is given here: the arguments in your settings, and then `more`."""
        return (*self.fleet.settings.args, *more)

    async def add_agent(self, heading: str, prompt: str, *, show: bool = True) -> ClaudePane:
        """Set an agent going on `prompt`, in a new tab."""
        pane = ClaudePane(self.env, heading, prompt, self._args())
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

    def start(self, run: Run, background: bool = False, show: bool = True) -> None:
        """Start what the library asks for.

        It goes to Claude Code itself, in a session: a prompt as it is, and a swarm as
        instructions to run its agents as subagents. Or, in the `background`, it's run by
        oo: a prompt by one agent, and each of a swarm's agents in a tab of its own, with oo
        gathering what they say. The list keeps what comes of it. With `show`, you're taken
        to what was started.
        """
        if self.is_mounted:
            self.run_worker(self._start(run, background, show))
        else:
            # It's on its way to the screen, and starts once it's there.
            self._queued.append((run, background, show))

    async def _start(self, run: Run, background: bool, show: bool) -> None:
        if not background:
            await self.add_kept(run.title, run.orchestration, show=show, args=run.args)
            return
        ran = self.fleet.began(run.title, self.env, len(run.agents), run.evidence)
        ran.tab = f"agent-{self._count + 1}"
        if run.alone:
            pane = ClaudePane(self.env, run.title, run.agents[0][1], self._args(run.args))
            self._last[pane] = (ran, "")
            await self._open(pane, show=show)
            return
        group = _Group(run, ran=ran)
        # Before any of them starts: a quick one can answer while the rest are still opening.
        self._groups.append(group)
        for i, (name, asked) in enumerate(run.agents):
            pane = ClaudePane(self.env, name, asked, self._args(run.given(i)))
            group.panes.append(pane)
            await self._open(pane, show=show and i == 0)

    def show_tab(self, tab: str) -> bool:
        """Bring the tab called `tab` to the front, if it's still there. Says whether it was."""
        try:
            self.query_one(TabbedContent).get_tab(tab)
        except (NoMatches, ValueError):
            return False
        self._show(tab)
        return True

    @on(ClaudePane.Changed)
    def _relabel(self, event: ClaudePane.Changed) -> None:
        """Show on the agent's tab whether it's working or wants you, and tell the list."""
        if self.over or getattr(self.app, "leaving", False):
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
        if self.over:
            return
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

    @on(ClaudePane.Turned)
    async def _turned(self, event: ClaudePane.Turned) -> None:
        if self.over:
            return  # it was cut short as this was put away, and there's nobody to tell
        pane = event.pane
        group = next((g for g in self._groups if pane in g.panes and not g.finished), None)
        if group:
            said = event.text if event.ok else f"It couldn't finish: {event.text}"
            group.said.setdefault(pane, said)
            if len(group.said) == len(group.run.agents):
                group.finished = True
                await self._finish(group)
        if pane in self._last:
            # What it was run for is answered. Anything asked of it after is yours and its.
            ran, report = self._last.pop(pane)
            said = event.text if event.ok else f"It couldn't finish: {event.text}"
            self.fleet.ended(ran, event.ok, f"{said}\n\n{report}".strip())
        self.look()  # it has probably changed something
        if group is None and not self._watching(pane):
            how = "has finished" if event.ok else "couldn't finish"
            self.app.notify(
                f"{pane.heading} {how} in {render.names([self.env])}.",
                severity="information" if event.ok else "warning",
                markup=False,
            )

    async def _finish(self, group: _Group) -> None:
        """Every agent in a swarm has answered: report what they said, or have it made into
        what was asked for.

        What follows `## then` goes to one more agent, with what each of them said. Its
        answer is what the swarm comes to, and the list keeps it.
        """
        run, ran = group.run, group.ran
        report = "\n\n".join(f"## {pane.heading}\n\n{group.said[pane]}" for pane in group.panes)
        # Only take you there if you were watching one of them: you may be busy elsewhere.
        watching = self.is_current and self._active_pane() in group.panes
        if run.then:
            handed = report
            if len(handed) > HANDED_ON:
                handed = handed[:HANDED_ON] + "\n\n(The rest was too long to pass on.)"
            asked = f"{run.then}\n\nThis is what each agent said.\n\n{handed}"
            pane = ClaudePane(self.env, run.title, asked, self._args(run.args))
            if ran:
                self._last[pane] = (ran, f"# What each agent said\n\n{report}")
                ran.tab = f"agent-{self._count + 1}"
            await self._open(pane, show=watching)
            ending = f"{run.title} is making of their answers what you asked."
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
            if ran:
                ran.tab = tab
                self.fleet.ended(ran, not any(pane.failed for pane in group.panes), report)
        count = len(group.panes)
        self.app.notify(
            f"{run.title}: all {count} agents have finished in {render.names([self.env])}. "
            f"{ending}",
            markup=False,
        )

    # The keys.

    def action_help(self) -> None:
        """Show the keys that work in the tab that's showing."""
        focused, tabs = self.focused, self.query_one(TabbedContent)
        if isinstance(focused, Permission):
            tab = help.PERMISSION
        elif focused is not None and any(isinstance(a, Question) for a in focused.ancestors):
            tab = help.QUESTION
        elif self._active_kept():
            tab = help.SESSION
        elif self._active_pane():
            tab = help.AGENT
        elif tabs.active in self._reports:
            tab = help.REPORT
        else:
            tab = help.OVERVIEW
        stopped = self.env.phase == "stopped"
        keys = [key for key in prompts.KEYS if self._on(key)]
        self.app.push_screen(HelpScreen(help.details(tab, stopped, keys)))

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
        self.fleet.session_gone(self.env, tab.kept, for_good=True)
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

    def action_tab(self, by: int) -> None:
        """Step to the next tab or the last one, as ] and [ do, unless you're typing an answer."""
        if isinstance(self.focused, Input):
            raise SkipAction()
        self.action_step(by)

    def action_into(self) -> None:
        """Put the cursor in the tab: in Claude Code, or on what an agent has put to you.

        In the overview, it opens the thread the cursor is on, or closes it.
        """
        if tab := self._active_kept():
            tab.attend()
        elif pane := self._active_pane():
            pane.attend()
        elif self.query_one(TabbedContent).active == OVERVIEW:
            self.query_one(Threads).toggle()
            self._keys()

    def action_move(self, by: int) -> None:
        """Move over the overview's threads. Past the last of them, the page moves instead."""
        if self.query_one(TabbedContent).active != OVERVIEW:
            return
        if self.query_one(Threads).move(by):
            self._keys()
        else:
            self.query_one("#page", VerticalScroll).scroll_relative(y=by, animate=False)

    def action_tabs(self) -> None:
        """Leave the session for the tabs, where oo's own keys work."""
        self.set_focus(self.query_one(Tabs))

    def action_refresh(self) -> None:
        """Ask git and Claude again about the changes, and GitHub about the pull request."""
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

    def action_open(self) -> None:
        self.fleet.open_in(self.env)

    def action_library(self) -> None:
        self.fleet.open_library(self.env)

    def action_github(self) -> None:
        self.fleet.github_menu(self.env)

    def action_start_stop(self) -> None:
        self.fleet.start_stop(self.env)

    def action_delete(self) -> None:
        # Once it's on its way out there's nothing left here to look at.
        self.fleet.delete(self.env, then=partial(self.dismiss, None))

    def action_group(self) -> None:
        self.fleet.group(self.env)

    def _on(self, key: str) -> list[Prompt]:
        """What in your library is on `key`, one of the ones that are nothing without."""
        return prompts.on_key(key, self._library)

    def action_hand_on(self, key: str) -> None:
        """Use what's on `key` on the pull request's unresolved threads, its failed checks, or
        the ticket the branch is named for.

        The key does nothing until something in your library is on it. With several on it,
        you choose which.
        """
        theirs = self._on(key)
        if self.query_one(TabbedContent).active != OVERVIEW or not theirs:
            self.app.bell()
            return
        if key == TICKET:
            if not self.env.ticket:
                self.app.notify(
                    f"{self.env.branch or 'Its branch'} isn't named for a ticket.",
                    severity="warning",
                    markup=False,
                )
                return
            what = f"Check {self.env.ticket}"
        else:
            found = self._open_pull
            if found is None:
                self.app.bell()
                return
            if not (found.unresolved if key == THREADS else found.failed):
                nothing = "no unresolved threads" if key == THREADS else "no failed checks"
                self.app.notify(f"#{found.number} has {nothing}.", severity="warning")
                return
            action = "Address the threads" if key == THREADS else "Fix the checks"
            what = f"{action} on #{found.number}"
        if len(theirs) == 1:
            self._hand_on(theirs[0])
            return
        self.app.push_screen(PickScreen(f"{what} with", theirs), self._hand_on)

    def _hand_on(self, prompt: Prompt | None) -> None:
        """Send a prompt or swarm where it says it goes, filled in from this environment.

        One with a blank that oo has nothing for is yours to fill in first.
        """
        if prompt is None:
            return
        about = prompts.about(self.env, self.status, self.pull, self.fleet.settings.ticket_url)
        use = partial(self.fleet.use, self.env)
        values = {blank.name: blank.default or about.get(blank.name, "") for blank in prompt.blanks}
        if not all(values.values()):
            self.app.push_screen(FillScreen(prompt, about, render.names([self.env])), use)
            return
        try:
            use(Chosen(prompt.run(values), prompt.goes()))
        except Unusable as e:
            self.app.notify(f"{prompt.title}: {e}", severity="error", markup=False)

    def action_ignore(self) -> None:
        """Choose which of the pull request's unresolved threads to ignore."""
        found = self._open_pull
        threads = self._ignorable(found) if found else []
        if self.query_one(TabbedContent).active != OVERVIEW or found is None:
            self.app.bell()
        elif not threads:
            self.app.notify(f"#{found.number} has no unresolved threads.", severity="warning")
        else:
            self.app.push_screen(ThreadsScreen(threads), partial(self._ignore, threads))

    def _ignore(self, threads: list[github.Remark], chosen: set[str] | None) -> None:
        """Ignore the threads `chosen`, as they stand, and stop ignoring the rest.

        One oo had set aside, as a program's that wants nothing of you, stays set aside if
        it's chosen. If it isn't, it's brought back, by taking what the program said in it
        to want something after all.
        """
        was = {thread.id for thread in threads if thread.ignored or thread.aside}
        if chosen is None or chosen == was:
            return
        judged = self.fleet.oo.judged
        back = [thread for thread in threads if thread.aside and thread.id not in chosen]
        for thread in threads:
            if thread.aside:
                continue
            if thread.id in chosen:
                self._ignored[thread.id] = thread.replies + 1  # how much has been said in it
            else:
                self._ignored.pop(thread.id, None)
        store.save_ignored(self._ignored)
        if back:
            judged.update({id: (at, True) for thread in back for id, at in thread.bots})
            store.save_judged(judged, judge.ASKED)
        # Its overview lists threads and the list counts them, and both want doing again.
        self.look_at_pull()
        self.fleet.action_reload()

    def action_results(self) -> None:
        self.fleet.action_results()

    def action_log(self) -> None:
        self.fleet.action_log()

    def action_clear(self) -> None:
        self.fleet.action_clear()

    def action_settings(self) -> None:
        self.fleet.action_settings()

    def action_shut_down(self) -> None:
        self.fleet.action_shut_down()

    def action_leave(self) -> None:
        self.fleet.action_leave()

    def stop(self) -> None:
        """Cut short every agent here, and stop looking at the sessions. It's done with."""
        self.over = True
        for pane in self.panes:
            pane.stop()
        for tab in self.kept:
            tab.stop()
