from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
import textual._wait
import textual.app
import textual.pilot
from conftest import raw_env
from rich.console import Console
from textual.color import Color
from textual.pilot import Pilot
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    Label,
    OptionList,
    RichLog,
    Select,
    Static,
    Tab,
    TabbedContent,
    Tabs,
    TextArea,
)
from typer.testing import CliRunner

from oo import (
    agents,
    attention,
    buildkite,
    changes,
    claude,
    cli,
    github,
    headless,
    judge,
    ona,
    render,
    ssh,
    store,
    summary,
    tmux,
    zippy,
)
from oo.buildkite import Login
from oo.changes import Changes
from oo.envs import Env, split_title
from oo.github import BranchStatus, PullRequest
from oo.ona import OnaError
from oo.projects import EnvClass, Project
from oo.tui import app as tui
from oo.tui import asking, asleep, clipboard, footer, ops
from oo.tui import details as details_module
from oo.tui import help as key_help
from oo.tui import results as results_module
from oo.tui.app import EnvTable, FleetScreen, OoApp
from oo.tui.asking import describe
from oo.tui.asleep import AsleepScreen, ShutDownScreen
from oo.tui.details import DetailsScreen
from oo.tui.help import HelpScreen
from oo.tui.kept import KeptTab
from oo.tui.library import FillScreen, LibraryScreen, PickScreen
from oo.tui.modals import (
    ConfirmScreen,
    GitHubScreen,
    GroupScreen,
    LogScreen,
    NameScreen,
    OpenScreen,
    SettingsScreen,
    ThreadsScreen,
)
from oo.tui.new import NewScreen
from oo.tui.oocp import MessageLine, Messages, ToScreen, Write
from oo.tui.results import ResultsScreen
from oo.tui.session import ClaudePane
from oo.tui.terminal import Terminal, TerminalScreen, moused, typed
from oo.tui.threads import ThreadRow, Threads
from oo.tui.writing import PromptScreen, SwarmScreen

NOW = datetime.now(UTC)


def ago(**kwargs) -> str:
    return (NOW - timedelta(**kwargs)).strftime("%Y-%m-%dT%H:%M:%SZ")


FRANKFURT = EnvClass(id="c-fr", name="m7i.xlarge", runner="Frankfurt")
TOKYO = EnvClass(id="c-tk", name="m7i.xlarge", runner="Tokyo")
WIDGETS = Project(id="p-1", name="Widgets", class_ids=("c-tk", "c-fr"))
GADGETS = Project(id="p-2", name="Gadgets", class_ids=("c-tk",))
PR_URL = "https://github.com/acme/widgets/pull/7"


# Stands in for an SSH session: says where it is, repeats a line back, and ends when told to.
SHELL = 'echo "in $0"; while read line; do [ "$line" = exit ] && exit 0; echo "got:$line"; done'


# Stands in for Claude Code itself in a tab: says which session it is and what it was started
# on, repeats each line back, and exits when told to.
CLAUDE = (
    'echo "claude $0: $1"; '
    'while read line; do [ "$line" = /exit ] && exit 0; echo "got:$line"; done'
)


# What printf turns into the escape character, and into the bell.
ESCAPE, BELL = chr(92) + "033", chr(92) + "007"


class FakeSession:
    """Stands in for Claude Code in an environment: answers each prompt, when it's let.

    A turn that puts something to you waits for the answer before it carries on, as the real
    thing does: an event of kind `wait` in what it's given to say stands for that.
    """

    def __init__(self, env_id: str, checkout: str = "", hold: bool = False):
        self.env_id = env_id
        self.checkout = checkout
        self.sent: list[str] = []
        self.stopped = False
        self.go = threading.Event()  # set to let a turn that's waiting carry on
        if not hold:
            self.go.set()
        # What the next turns say, instead of the usual answer.
        self.turns: list[list[headless.Event]] = []
        self.answered: list[tuple] = []  # each answer oo gave, in order
        self.extra: list[str] | None = None  # the arguments its Claude Code was given

    def send(self, prompt: str):
        self.sent.append(prompt)
        yield headless.Event("started", text="claude-fable-5-2", session="s-1")
        self.go.wait(5)
        if self.turns:
            asked = 0
            for event in self.turns.pop(0):
                if event.kind == "wait":
                    deadline = time.monotonic() + 5
                    while len(self.answered) < asked and time.monotonic() < deadline:
                        time.sleep(0.005)
                    continue
                asked += event.kind in ("ask", "question")
                yield event
            return
        first = prompt.splitlines()[0]
        yield headless.Event("said", text=f"Looked into: {first}")
        yield headless.Event("done", text=f"Answer to: {first}", cost=0.01, seconds=2.0)

    def allow(self, event) -> None:
        self.answered.append(("allow", event.request))

    def deny(self, event, why: str = "The user said no.") -> None:
        self.answered.append(("deny", event.request, why))

    def reply(self, event, answers) -> None:
        self.answered.append(("reply", event.request, answers))

    def stop(self) -> None:
        self.stopped = True
        self.go.set()


class FakeWatch:
    """A watch on an environment's sessions: what the world has there, each time it changes."""

    def __init__(self, world: World, env_id: str):
        self.world = world
        self.env_id = env_id
        self.stopped = threading.Event()
        world.watches.append(self)

    def listings(self, mail=None):
        last, told = None, 0
        while not self.stopped.is_set():
            sent = self.world.mail.get(self.env_id, [])
            for mailed in sent[told:]:
                if mail is not None:
                    mail(mailed)
            told = len(sent)
            now = list(self.world.kept.get(self.env_id, []))
            if now != last:
                last = now
                yield now
            self.stopped.wait(0.02)

    def stop(self) -> None:
        self.stopped.set()


class World:
    """Fake ona, GitHub, bk and friends: canned answers, and a record of what oo asked for."""

    def __init__(self) -> None:
        self.envs = [
            Env.from_json(raw_env("1111-busy", "sam/busy", "running", active=ago(minutes=4))),
            Env.from_json(raw_env("2222-idle", "sam/idle", "running", active=ago(hours=3))),
            Env.from_json(raw_env("3333-work", "sam/work", active=ago(days=2), changed=["a.py"])),
            Env.from_json(raw_env("4444-done", "sam/wrapped", active=ago(days=9))),
        ]
        self.github = {
            "1111-busy": BranchStatus(pr=PullRequest(7, "open", PR_URL), pushed=True),
            "4444-done": BranchStatus(pr=PullRequest(3, "merged", ""), pushed=True),
        }
        self.calls: list[tuple[str, ...]] = []
        self.signed_in: list[tuple[str, str]] = []
        self.opened: list[str] = []
        self.ona_down = False
        self.fail: dict[str, str] = {}  # ona subcommands that fail, and what ona says
        self.changes = Changes(
            base="b" * 40,
            commits=("1a2b3c4 add the export", "5d6e7f8 start billing"),
            files=(" M a.py",),
            stat=" a.py | 4 ++--",
            diff="+export",
        )
        self.asked_git: list[str] = []
        self.summaries: list[str] = []  # each prompt Claude was given to summarize from
        self.sessions: list[FakeSession] = []  # every Claude Code session started, in order
        self.hold = False  # whether new sessions wait to be told before they answer
        self.script: list[list[headless.Event]] = []  # what the next agent started says
        # The Claude Code sessions running in each environment, and the ones oo has ended.
        self.kept: dict[str, list[tmux.Kept]] = {}
        # What each environment's sessions have been sent, as its watch tells of it.
        self.mail: dict[str, list[tmux.Mailed]] = {}
        self.posted: list[tuple[str, str, str]] = []  # the environment, the message, to whom
        # What GitHub says of a pull request's checks and threads, and the numbers asked about.
        self.pull = github.Detail(7, PR_URL, "open")
        self.asked_github: list[int] = []
        self.ended: list[tuple[str, str]] = []
        # Each branch GitHub was asked to update, and why it won't, when it won't.
        self.updated: list[tuple[str, str, str]] = []
        self.wont_update: github.GitHubError | None = None
        # Each pull request GitHub was asked to merge itself, or not to, and each it was
        # asked to take out of the merge queue. And why it won't, when it won't.
        self.merging: list[tuple[str, bool]] = []
        self.dequeued: list[str] = []
        self.wont_merge: github.GitHubError | None = None
        # Each pull request whose box for the merge queue was ticked or unticked, and the
        # comment the box is in, where it has one.
        self.ticked: list[tuple[str, bool]] = []
        self.box = ""
        self.watches: list[FakeWatch] = []  # every watch oo has set on an environment's sessions
        # What GitHub was given as judged each time it was asked, and what it has programs
        # saying, by comment ID. Then what Claude makes of each, or why it can't be asked.
        self.judged: list[dict[str, tuple[str, bool]]] = []
        self.said: dict[str, github.Said] = {}
        self.wants: dict[str, bool] = {}
        self.cant_judge = ""
        # The threads, comments and pull requests GitHub says are done with, and each lot
        # of them it was asked about.
        self.over: set[str] = set()
        self.swept: list[set[str]] = []
        self.listed = 0  # how many times Ona has been asked for the list
        # The environments whose sessions were all ended at once, and what was started
        # again in each: every session's name, conversation, arguments and what it was told.
        self.ended_all: list[str] = []
        self.revived: dict[str, list[tuple[str, str, tuple[str, ...], str]]] = {}
        self.unreachable: set[str] = set()  # the environments ssh can't get to
        self.forgotten: set[str] = set()  # the conversations Claude Code can no longer find

    def lookup(self, envs, more=False, ignored=None, blocking=(), judged=None):
        """What GitHub says of each branch. What's been judged since is no longer unjudged."""
        self.judged.append(dict(judged or {}))
        found = dict(self.github)
        for env_id, status in found.items():
            if status.pr and status.pr.unjudged:
                left = tuple(pair for pair in status.pr.unjudged if pair[0] not in (judged or {}))
                found[env_id] = replace(status, pr=replace(status.pr, unjudged=left))
        return found

    def detail(self, repo_url, number, ignored=None, blocking=(), judged=None):
        self.asked_github.append(number)
        return self.pull

    def judge(self, comments, timeout=90):
        if self.cant_judge:
            raise judge.JudgeError(self.cant_judge)
        return {comment.id: self.wants.get(comment.id, True) for comment in comments}

    def done_with(self, asked):
        self.swept.append(set(asked))
        return self.over & set(asked)

    def update_branch(self, id, head="", method="merge"):
        """Stands in for GitHub being asked to update a branch, which it may not want to."""
        self.updated.append((id, head, method))
        if self.wont_update:
            raise self.wont_update

    def auto_merge(self, id, on=True):
        self.merging.append((id, on))
        if self.wont_merge:
            raise self.wont_merge

    def tick(self, id, on=True):
        if not self.box:
            raise github.NoBox("Nothing under it has a box to tick for the merge queue.")
        self.ticked.append((id, on))
        return self.box

    def dequeue(self, id):
        self.dequeued.append(id)
        if self.wont_merge:
            raise self.wont_merge

    def watch(self, env_id):
        return FakeWatch(self, env_id)

    def end(self, env_id, name, timeout=30):
        self.ended.append((env_id, name))

    def post(self, env_id, said, *, only="", skip="", timeout=120):
        """Each session there is given the message, if it's somewhere it can be given one,
        and the environment's watch then tells of it."""
        self.posted.append((env_id, said, only))
        answers = []
        for kept in self.kept.get(env_id, []):
            if only and kept.name != only:
                continue
            how = {"idle": tmux.TYPED_IN, "": tmux.UNKNOWN}.get(kept.state, tmux.QUEUED)
            answers.append(tmux.Posted(kept.name, how, kept.label))
            if how != tmux.UNKNOWN:
                name = f"{datetime.now(UTC):%Y%m%dT%H%M%S}-2-{len(self.posted)}"
                self.mail.setdefault(env_id, []).append(tmux.Mailed(kept.name, name, said))
        return answers

    def end_all(self, env_id, timeout=60):
        """Every session there ends, and what each was at the last is what's said of it."""
        if env_id in self.unreachable:
            raise ssh.SshError("Couldn't end the sessions in the environment.")
        self.ended_all.append(env_id)
        return self.kept.pop(env_id, [])

    def revive(self, env_id, checkout, sessions, timeout=120):
        """Each session starts again, and gets on with what it's told, if it's told anything.
        One whose conversation is forgotten doesn't. What was already running carries on."""
        if env_id in self.unreachable:
            raise ssh.SshError("Couldn't start the sessions again in the environment.")
        asked = [(kept.name, kept.session, kept.args, told) for kept, told in sessions]
        self.revived.setdefault(env_id, []).extend(asked)
        there = list(self.kept.get(env_id, []))
        self.kept[env_id] = there + [
            replace(kept, state="working" if told else "idle")
            for kept, told in sessions
            if kept.session not in self.forgotten and kept.name not in {k.name for k in there}
        ]
        return list(self.kept[env_id])

    def fetch(self, env_id, checkout, timeout=60):
        self.asked_git.append(env_id)
        return self.changes

    def generate(self, text, timeout=180):
        self.summaries.append(text)
        return f"It adds a **billing export**. (take {len(self.summaries)})"

    def session(self, env_id, checkout="", extra=None):
        made = FakeSession(env_id, checkout, hold=self.hold)
        made.extra = extra
        made.turns, self.script = self.script, []
        self.sessions.append(made)
        return made

    def list_envs(self, timeout=None):
        self.listed += 1
        if self.ona_down:
            raise OnaError("ona couldn't list your environments.", detail="connection refused")
        return list(self.envs)

    def quietly(self, *args, failed, on_tick=None):
        self.calls.append(args)
        if why := next((w for word, w in self.fail.items() if word in " ".join(args)), ""):
            raise OnaError(failed, detail=why)
        if args[:2] == ("environment", "create"):
            name = args[args.index("--name") + 1] if "--name" in args else None
            made = raw_env("9999-new", "main", "running", active=ago(), name=name)
            self.envs.append(Env.from_json(made))
            return 3.0, "9999-new\n"
        if args[:2] == ("environment", "update") and "--name" in args:
            group, name = split_title(args[args.index("--name") + 1])
            self.envs = [
                replace(e, group=group, name=name) if e.id == args[2] else e for e in self.envs
            ]
        # Waited for, a stop or a start has happened by the time ona comes back.
        if args[:2] in (("environment", "stop"), ("environment", "start")) and len(args) == 3:
            phase = "stopped" if args[1] == "stop" else "running"
            self.envs = [replace(e, phase=phase) if e.id == args[2] else e for e in self.envs]
        return 2.0, ""


def grouped(world: World, group: str, *env_ids: str) -> None:
    """Have Ona list environments as in a group: with it at the front of their names."""
    world.envs = [replace(e, group=group) if e.id in env_ids else e for e in world.envs]


@pytest.fixture
def world(monkeypatch, tmp_path):
    world = World()
    monkeypatch.setattr(ona, "list_envs", world.list_envs)
    monkeypatch.setattr(ona, "list_projects", lambda: [WIDGETS, GADGETS])
    monkeypatch.setattr(ona, "list_classes", lambda: [TOKYO, FRANKFURT])
    monkeypatch.setattr(ona, "quietly", world.quietly)
    monkeypatch.setattr(github, "lookup", world.lookup)
    monkeypatch.setattr(github, "said", lambda ids: [world.said[i] for i in ids if i in world.said])
    monkeypatch.setattr(github, "over", world.done_with)
    monkeypatch.setattr(github, "closed", world.done_with)
    monkeypatch.setattr(judge, "judge", world.judge)
    monkeypatch.setattr(github, "detail", world.detail)
    monkeypatch.setattr(github, "update_branch", world.update_branch)
    monkeypatch.setattr(github, "auto_merge", world.auto_merge)
    monkeypatch.setattr(github, "tick", world.tick)
    monkeypatch.setattr(github, "dequeue", world.dequeue)
    monkeypatch.setattr(ssh, "configured", lambda env_id: True)
    monkeypatch.setattr(
        buildkite, "login", lambda: Login("tok-1", "acme", NOW + timedelta(minutes=50))
    )
    monkeypatch.setattr(
        buildkite, "sign_in", lambda env_id, login: world.signed_in.append((env_id, login.token))
    )
    monkeypatch.setattr(changes, "fetch", world.fetch)
    monkeypatch.setattr(summary, "generate", world.generate)
    monkeypatch.setattr(headless, "Session", world.session)
    monkeypatch.setattr(asking, "BEAT", 0)  # nobody here types before they've read
    monkeypatch.setattr(tmux, "Watch", world.watch)
    monkeypatch.setattr(tmux, "end", world.end)
    monkeypatch.setattr(tmux, "post", world.post)
    monkeypatch.setattr(tmux, "end_all", world.end_all)
    monkeypatch.setattr(tmux, "revive", world.revive)
    # Nobody here waits to see oo open its eyes, or for an environment to be reachable.
    monkeypatch.setattr(asleep, "LINGER", 0.01)
    monkeypatch.setattr(asleep, "RETRY_IN", 0)
    monkeypatch.setattr(asleep, "POLL", 0.01)
    # Claude Code itself is a real command on a real pseudo-terminal too.
    monkeypatch.setattr(
        tmux,
        "command",
        lambda env_id, checkout, name, label, prompt="", args=(): [
            "sh",
            "-c",
            CLAUDE,
            name,
            " ".join([*args, prompt]),
        ],
    )
    monkeypatch.setattr(claude, "check_installed", lambda: None)
    monkeypatch.setattr(claude, "set_up_host", lambda env_id, live: claude.own_host(env_id))
    monkeypatch.setattr(claude, "open_link", world.opened.append)
    monkeypatch.setattr(OoApp, "open_url", lambda self, url, new_tab=True: world.opened.append(url))
    # SSH is a real command on a real pseudo-terminal, so it gets a harmless one to run.
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", SHELL, env.id])
    monkeypatch.setenv("OO_BRANCH_PREFIX", "sam")
    monkeypatch.setenv("OO_PROMPTS", str(tmp_path / "prompts"))
    return world


def oo(pilot: Pilot) -> OoApp:
    assert isinstance(pilot.app, OoApp)
    return pilot.app


@pytest.fixture
def bk_on(world, tmp_path):
    """The setting that has oo keep bk signed in, turned on before oo starts."""
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "settings.json").write_text('{"keep_bk": true}')


def fleet(pilot: Pilot) -> FleetScreen:
    return next(s for s in pilot.app.screen_stack if isinstance(s, FleetScreen))


async def until(pilot: Pilot, done: Callable[[], object], what: str = "it") -> None:
    """Keep the app turning over until `done` says so."""
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        await pilot.pause()
        if done():
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"Gave up waiting for {what}.")


async def settle(pilot: Pilot) -> None:
    """Wait for everything the list set going in the background to come back."""
    await until(pilot, lambda: not any(t.is_alive() for t in fleet(pilot).threads), "threads")
    await pilot.pause()


async def open_in(pilot: Pilot, key: str) -> None:
    """Press o for where to open what the cursor is on, and then the key for one of them."""
    await pilot.press("o")
    await until(pilot, lambda: isinstance(pilot.app.screen, OpenScreen), "where to open it")
    await pilot.press(key)
    await pilot.pause()


def drive(scenario: Callable[[Pilot], Awaitable[None]], size: tuple[int, int] = (120, 40)) -> None:
    """Run the app without a terminal, and put `scenario` at the keyboard."""

    keeping: list[threading.Thread] = []

    async def go() -> None:
        async with OoApp().run_test(size=size) as pilot:
            if keeper := fleet(pilot).keeping:
                keeping.append(keeper)
            await settle(pilot)
            await scenario(pilot)

    asyncio.run(go())
    # The keeper stops when the app does. Nothing of it may outlive the test's fakes.
    for keeper in keeping:
        keeper.join(5)
        assert not keeper.is_alive()


def rows(pilot: Pilot) -> list[list[str]]:
    table = fleet(pilot).query_one(EnvTable)
    return [[str(cell) for cell in table.get_row_at(i)] for i in range(table.row_count)]


def chosen(pilot: Pilot) -> str:
    """The ID of the environment under the cursor."""
    env = fleet(pilot).selected
    assert env is not None
    return env.id


def logged(pilot: Pilot) -> str:
    """Everything oo has said it did, a line each."""
    return "\n".join(str(entry) for entry in fleet(pilot).history)


def said(screen, log: str) -> str:
    lines = screen.query_one(log, RichLog).lines
    return "\n".join("".join(segment.text for segment in line).rstrip() for line in lines)


def shown(widget: Static) -> str:
    return str(widget.render())


def test_lists_environments_with_what_wants_a_look(world):
    async def scenario(pilot: Pilot) -> None:
        table = pilot.app.screen.query_one(EnvTable)
        assert [str(c.label) for c in table.columns.values()] == [
            "", "Branch", "Status", "Active", "PR", "Changes", "Attention",
        ]  # fmt: skip
        assert rows(pilot) == [
            ["", "sam/busy", "● running", "4m ago", "#7 open", "", ""],
            ["▲", "sam/idle", "● running", "3h ago", "-", "", "idle 3h"],
            ["▲", "sam/work", "○ stopped", "2d ago", "-", "1 uncommitted", "not pushed"],
            ["▲", "sam/wrapped", "○ stopped", "9d ago", "#3 merged", "", "merged"],
        ]
        assert pilot.app.sub_title == "4 environments · 2 running · 3 to look at"

    drive(scenario)


def test_one_on_main_thats_only_just_been_made_says_its_new(world):
    world.envs = [
        Env.from_json(raw_env("e-1", "main", "running", created=ago(minutes=2))),
        Env.from_json(raw_env("e-2", "main", "running", created=ago(minutes=6))),
        Env.from_json(raw_env("e-3", "sam/fde-9", "running", created=ago(minutes=2))),
    ]
    world.github = {}

    async def scenario(pilot: Pilot) -> None:
        assert branches(pilot) == ["main", "main (new)", "sam/fde-9"]  # oldest first on a branch
        cell = fleet(pilot).query_one(EnvTable).get_row_at(1)[1]
        looks = {cell.plain[span.start : span.end]: span.style for span in cell.spans}
        assert looks == {"main": "bold", " (new)": render.FAINT}

    drive(scenario)


def test_the_list_is_in_order_of_branch_whatever_each_is_doing(world):
    world.envs = [
        Env.from_json(raw_env("e-1", "sam/fde-10", "running", active=ago(minutes=1))),
        Env.from_json(raw_env("e-2", "sam/Zebra", active=ago(days=30))),
        Env.from_json(raw_env("e-3", "sam/fde-9", active=ago(days=2))),
        Env.from_json(raw_env("e-4", "main", "running", active=ago(hours=5))),
        Env.from_json(raw_env("e-5", "sam/apple", "running", active=ago(hours=1))),
    ]

    async def scenario(pilot: Pilot) -> None:
        assert [row[1] for row in rows(pilot)] == [
            "main", "sam/apple", "sam/fde-9", "sam/fde-10", "sam/Zebra",
        ]  # fmt: skip
        # One that stops stays where it was.
        world.envs[0] = Env.from_json(raw_env("e-1", "sam/fde-10", active=ago(minutes=1)))
        fleet(pilot).reload()
        await settle(pilot)
        assert [row[1] for row in rows(pilot)][3] == "sam/fde-10"

    drive(scenario)


def branches(pilot: Pilot) -> list[str]:
    """The Branch column, top to bottom, which is where a group's heading goes too."""
    return [row[1] for row in rows(pilot)]


async def group(pilot: Pilot, *typed: str) -> None:
    """Press G on what the cursor is on, and type a new group's name."""
    await pilot.press("G")
    await pilot.pause()
    assert isinstance(pilot.app.screen, GroupScreen)
    if not pilot.app.screen.names:
        await pilot.press(*typed, "enter")
    else:
        pilot.app.screen.query_one("#new", Input).focus()
        await pilot.press(*typed, "enter")
    await pilot.pause()


def test_shift_g_puts_an_environment_in_a_group_kept_in_its_name_on_ona(world):
    async def scenario(pilot: Pilot) -> None:
        assert branches(pilot) == ["sam/busy", "sam/idle", "sam/work", "sam/wrapped"]
        await pilot.press("down", "down")
        await group(pilot, *"Inventory")
        assert branches(pilot) == [
            "Inventory  1", "└─ sam/work",
            "No group  3", "├─ sam/busy", "├─ sam/idle", "└─ sam/wrapped",
        ]  # fmt: skip
        assert chosen(pilot) == "3333-work"  # the cursor went with it
        # Another joins it from the list of groups there are, and a second group is made.
        await pilot.press("down", "down")
        assert chosen(pilot) == "1111-busy"
        await pilot.press("G")
        await pilot.pause()
        await pilot.press("enter")  # the first in the list: Inventory
        await pilot.pause()
        await pilot.press("down", "down", "down", "down")
        assert chosen(pilot) == "4444-done"
        await group(pilot, *"billing")
        grouped = [
            "billing  1", "└─ sam/wrapped",
            "Inventory  2", "├─ sam/busy", "└─ sam/work",
            "No group  1", "└─ sam/idle",
        ]  # fmt: skip
        assert branches(pilot) == grouped
        # Each one's group is the front of its name on Ona, where every oo of yours reads it.
        await settle(pilot)
        assert sorted(world.calls) == [
            ("environment", "update", "1111-busy", "--name", "Inventory /"),
            ("environment", "update", "3333-work", "--name", "Inventory /"),
            ("environment", "update", "4444-done", "--name", "billing /"),
        ]
        assert [e.group for e in world.envs] == ["Inventory", "", "Inventory", "billing"]
        assert branches(pilot) == grouped  # and it's what Ona lists from then on

    drive(scenario)


def test_a_group_keeps_an_environments_own_name_behind_it(world):
    world.envs[1] = replace(world.envs[1], name="Stock take")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down")
        assert chosen(pilot) == "2222-idle"
        await group(pilot, *"Inventory")
        await settle(pilot)
        renamed = ("environment", "update", "2222-idle", "--name", "Inventory / Stock take")
        assert world.calls == [renamed]
        assert (world.envs[1].group, world.envs[1].name) == ("Inventory", "Stock take")

    drive(scenario)


def test_a_group_ona_wont_keep_is_put_back_and_said(world):
    world.fail["update"] = "name is too long"

    async def scenario(pilot: Pilot) -> None:
        await group(pilot, *"Inventory")
        await settle(pilot)
        assert branches(pilot) == ["Inventory  0", "No group  4", "├─ sam/busy", "├─ sam/idle",
                                   "├─ sam/work", "└─ sam/wrapped"]  # fmt: skip
        assert "✗ Couldn't change the group of sam/busy." in logged(pilot)
        assert "name is too long" in logged(pilot)

    drive(scenario)


def test_groups_are_whatever_ona_lists_and_an_environment_can_leave_one(world):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        # Each environment is joined by a line to the heading of the group it's under.
        assert branches(pilot)[:2] == ["Inventory  1", "└─ sam/idle"]
        assert chosen(pilot) == "2222-idle"  # it starts on an environment, not a heading
        await pilot.press("G")
        await pilot.pause()
        picker = pilot.app.screen
        assert isinstance(picker, GroupScreen) and picker.current == "Inventory"
        await pilot.press("down", "enter")  # No group
        await settle(pilot)
        # The group stays, empty, until it's deleted.
        assert branches(pilot) == [
            "Inventory  0",
            "No group  4", "├─ sam/busy", "├─ sam/idle", "├─ sam/work", "└─ sam/wrapped",
        ]  # fmt: skip
        assert world.calls == [("environment", "update", "2222-idle", "--name", "")]
        # Something else regrouping one, like a session in an environment, shows here too.
        grouped(world, "Exports", "1111-busy", "3333-work")
        fleet(pilot).reload()
        await settle(pilot)
        assert branches(pilot)[:3] == ["Exports  2", "├─ sam/busy", "└─ sam/work"]

    drive(scenario)


def test_a_groups_heading_can_be_renamed_and_deleted_but_not_acted_on(world):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("up")
        assert fleet(pilot).selected_group == "Inventory" and fleet(pilot).selected is None
        assert "is a group of yours" in shown(pilot.app.screen.query_one("#detail", Static))
        await pilot.press("s", "o", "enter")  # there's no environment here to act on
        await settle(pilot)
        assert world.calls == [] and isinstance(pilot.app.screen, FleetScreen)
        await pilot.press("G")
        await pilot.pause()
        assert isinstance(pilot.app.screen, NameScreen)
        # The name it has is there to add to, or to type over.
        await pilot.press("end", *" Two", "enter")
        await settle(pilot)
        assert branches(pilot)[0] == "Inventory Two  1"
        assert fleet(pilot).selected_group == "Inventory Two"  # the cursor stayed on it
        # What's in it is renamed on Ona, to be in the group by its new name.
        assert world.calls == [("environment", "update", "2222-idle", "--name", "Inventory Two /")]
        await pilot.press("d")
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen)
        assert confirm.question == "Delete the group Inventory Two?"
        await pilot.press("y")
        await settle(pilot)
        assert branches(pilot) == ["sam/busy", "sam/idle", "sam/work", "sam/wrapped"]
        # The environments are as they were, but for the group at the front of their names.
        assert world.calls[1:] == [("environment", "update", "2222-idle", "--name", "")]

    drive(scenario)


def test_an_environment_stays_in_its_group_until_it_has_been_deleted(world):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("d")
        await pilot.pause()
        await pilot.press("y")
        await settle(pilot)
        assert world.calls == [("environment", "delete", "2222-idle", "--dont-wait")]
        # Ona takes a while over it, and meanwhile it's still listed, under its group.
        deleting = raw_env(
            "2222-idle", "sam/idle", "running", active=ago(hours=3), desired="deleted"
        )
        world.envs[1] = replace(Env.from_json(deleting), group="Inventory")
        fleet(pilot).reload()
        await settle(pilot)
        assert branches(pilot)[:2] == ["Inventory  1", "└─ sam/idle"]
        assert rows(pilot)[1][2] == "✕ deleting"
        # Once it's gone, it's gone from the group too.
        del world.envs[1]
        fleet(pilot).reload()
        await settle(pilot)
        assert branches(pilot)[0] == "Inventory  0"

    drive(scenario)


def test_groups_an_earlier_oo_kept_here_are_moved_into_names_on_ona(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    old = tmp_path / "prompts" / "groups.json"
    kept = [
        {"name": "Inventory", "environments": ["2222-idle", "long-gone"]},
        {"name": "Stock/wip", "environments": ["4444-done"]},
    ]
    old.write_text(json.dumps({"groups": kept}))

    async def scenario(pilot: Pilot) -> None:
        assert branches(pilot) == [
            "Inventory  1", "└─ sam/idle",
            "Stock-wip  1", "└─ sam/wrapped",
            "No group  2", "├─ sam/busy", "└─ sam/work",
        ]  # fmt: skip
        assert sorted(world.calls) == [
            ("environment", "update", "2222-idle", "--name", "Inventory /"),
            ("environment", "update", "4444-done", "--name", "Stock-wip /"),
        ]
        assert "✓ Moved the group of 2 environments into their names" in logged(pilot)
        # The file is put aside, so it's only ever done the once.
        assert not old.exists() and (tmp_path / "prompts" / "groups.moved.json").exists()
        fleet(pilot).reload()
        await settle(pilot)
        assert len(world.calls) == 2

    drive(scenario)


def reviewed(world: World) -> None:
    """Have GitHub say how each pull request's checks and reviews stand."""
    failing = github.Checks("failing", passed=26, failed=1)
    waiting = github.Reviews(waiting=4, commented=("alex",), threads=2)
    world.github["1111-busy"] = BranchStatus(
        pr=PullRequest(7, "open", PR_URL, checks=failing, reviews=waiting, updated=NOW),
        pushed=True,
    )
    passing = github.Checks("passing", passed=27)
    world.github["2222-idle"] = BranchStatus(
        pr=PullRequest(8, "approved", "", checks=passing, reviews=github.Reviews(approved=("s",))),
        pushed=True,
    )


def test_the_list_says_how_each_pull_requests_checks_and_reviews_stand(world):
    reviewed(world)

    async def scenario(pilot: Pilot) -> None:
        table = fleet(pilot).query_one(EnvTable)
        assert [str(c.label) for c in table.columns.values()] == [
            "", "Branch", "Status", "Active", "PR", "CI", "Review", "Changes", "Attention",
        ]  # fmt: skip
        busy, idle, work, wrapped = rows(pilot)
        assert busy[4:7] == ["#7", "✕ 1", "in review · 2 open"]
        assert busy[0] == "▲" and busy[-1] == "CI failing"
        # Good news isn't something to act on, so it gets no flag of its own.
        assert idle[4:7] == ["#8", "✓", "approved"]
        assert idle[-1] == "idle 3h, ready to merge"
        assert work[4:7] == ["-", "", ""] and wrapped[4:7] == ["#3 merged", "", ""]

    drive(scenario, size=(140, 40))


def test_a_narrow_pane_drops_the_columns_that_say_least_first(world):
    reviewed(world)

    async def scenario(pilot: Pilot) -> None:
        table = fleet(pilot).query_one(EnvTable)
        assert [str(c.label) for c in table.columns.values()] == [
            "", "Branch", "Status", "Active", "PR", "CI", "Changes",
        ]  # fmt: skip
        assert rows(pilot)[0][0] == "▲"  # the flag still shows, and the detail says why
        assert "1 of 27 checks on #7 failed" in shown(fleet(pilot).query_one("#detail", Static))

    drive(scenario, size=(80, 24))


def test_what_happens_on_a_pull_request_is_news(world):
    reviewed(world)

    async def scenario(pilot: Pilot) -> None:
        assert "Pull request" not in logged(pilot)  # how things stood at the start isn't news
        was = world.github["1111-busy"].pr
        assert was is not None
        world.github["1111-busy"] = BranchStatus(
            pr=PullRequest(
                7,
                "approved",
                PR_URL,
                checks=github.Checks("passing", passed=27),
                reviews=github.Reviews(approved=("sam",), threads=3, under=2),
                comments=5,  # however many more are under it, only what's new to you is news
                updated=NOW + timedelta(minutes=5),
            ),
            pushed=True,
        )
        fleet(pilot).action_reload()
        await settle(pilot)
        line = "✓ #7 on sam/busy: its checks are passing, it's approved, 1 new review thread, "
        assert line + "2 new comments" in " ".join(logged(pilot).split())

    drive(scenario, size=(140, 40))


def test_bad_news_on_a_pull_request_is_a_warning(world):
    reviewed(world)
    world.github["1111-busy"] = BranchStatus(pr=PullRequest(7, "open", PR_URL), pushed=True)

    async def scenario(pilot: Pilot) -> None:
        world.github["1111-busy"] = BranchStatus(
            pr=PullRequest(
                7, "changes requested", PR_URL, checks=github.Checks("failing", failed=1)
            ),
            pushed=True,
        )
        fleet(pilot).action_reload()
        await settle(pilot)
        assert "! #7 on sam/busy: its checks are failing, it's changes asked for" in logged(pilot)

    drive(scenario)


def test_an_environments_overview_lists_its_pull_requests_unresolved_threads(world):
    world.github["1111-busy"] = BranchStatus(
        pr=PullRequest(7, "open", PR_URL, checks=github.Checks("failing", failed=1)), pushed=True
    )
    long = "\n".join(f"line {i}" for i in range(10))
    reply = github.Remark("comment", "sam", "It can't be: see b.py.")
    world.pull = github.Detail(
        7,
        PR_URL,
        "open",
        threads=(
            github.Remark(
                "thread", "alex", "Why not reuse?", where="src/a.py:12", replies=1, follows=(reply,)
            ),
            github.Remark("thread", "kim", long, where="b.py:2"),
            github.Remark("thread", "lee", "Done.", where="c.py:3", resolved=True),
        ),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: 7 in world.asked_github, "GitHub to be asked")
        await until(pilot, lambda: screen.pull is not None, "its answer")
        await pilot.pause()
        # It has no tab of its own: what's unresolved is listed in the overview, cut short.
        assert tab_names(screen) == ["Overview"]
        assert f"Pull request  {PR_URL}  open ✕" in text_of(screen, "#facts")
        assert text_of(screen, "#threads-title").strip() == "Unresolved threads  2"
        assert thread_rows(screen) == [
            "▸ alex · src/a.py:12 · 1 reply\n    Why not reuse?",
            "▸ kim · b.py:2\n"
            + "".join(f"    line {i}\n" for i in range(6))
            + "    and 4 more lines",
        ]
        said = " ".join(thread_rows(screen))
        assert "Done." not in said and "see b.py" not in said
        assert "↑↓ threads  ·  enter expand  ·  " in keys(screen)
        # Enter opens the one the cursor is on, to all that was said in it, and closes it again.
        listed = screen.query_one(Threads)
        await pilot.press("enter")
        assert thread_rows(screen)[0] == (
            "▾ alex · src/a.py:12 · 1 reply\n    Why not reuse?\n\n"
            "  sam\n    It can't be: see b.py."
        )
        assert "enter collapse" in keys(screen)
        await pilot.press("down")
        assert listed.cursor == 1 and "enter expand" in keys(screen)
        await pilot.press("enter")
        assert (
            thread_rows(screen)[1].endswith("    line 9")
            and "more lines" not in thread_rows(screen)[1]
        )
        await pilot.press("down", "up")  # there's nothing past the last of them
        assert listed.cursor == 0
        await pilot.press("enter")
        assert thread_rows(screen)[0] == "▸ alex · src/a.py:12 · 1 reply\n    Why not reuse?"
        # r asks GitHub again, and what was open stays open, with the cursor where it was.
        asked = len(world.asked_github)
        await pilot.press("down", "r")
        await until(pilot, lambda: len(world.asked_github) > asked, "GitHub to be asked again")
        await pilot.pause()
        assert listed.cursor == 1 and thread_rows(screen)[1].endswith("    line 9")
        # A click on one puts the cursor there, and opens it.
        await pilot.click(ThreadRow)
        assert listed.cursor == 0 and thread_rows(screen)[0].startswith("▾ alex")

    drive(scenario)


def test_unresolved_threads_only_flag_a_pull_request_once_you_say_they_block(world):
    reviewed(world)

    async def scenario(pilot: Pilot) -> None:
        assert rows(pilot)[0][-1] == "CI failing"
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        choice = settings.query_one("#review-threads", Select)
        assert choice.value == attention.NEW
        choice.value = attention.BLOCK
        settings.query_one("#save", Button).press()
        await pilot.pause()
        assert rows(pilot)[0][-1] == "CI failing, 2 threads"

    drive(scenario, size=(140, 40))


def test_comments_new_to_you_are_flagged_unless_threads_are_only_counted(world):
    reviewed(world)
    said = github.Reviews(waiting=4, threads=2, new=3)
    passing = github.Checks("passing", passed=27)
    world.github["1111-busy"] = BranchStatus(
        pr=PullRequest(7, "open", PR_URL, checks=passing, reviews=said, updated=NOW), pushed=True
    )

    async def scenario(pilot: Pilot) -> None:
        busy = rows(pilot)[0]
        assert busy[0] == "▲" and busy[-1] == "3 new comments"
        assert busy[6] == "in review · 2 open"
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        settings.query_one("#review-threads", Select).value = attention.COUNT
        settings.query_one("#save", Button).press()
        await pilot.pause()
        busy = rows(pilot)[0]
        assert busy[0] == "" and busy[-1] == ""
        assert busy[6] == "in review · 2 open"

    drive(scenario, size=(140, 40))


def test_a_drop_down_in_the_settings_says_what_the_choice_made_in_it_does(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        about = settings.query_one("#review-threads-about", Static)
        # Only what's chosen is described, not everything that could be.
        assert "new to you" in shown(about) and "ready to merge" not in shown(about)
        settings.query_one("#review-threads", Select).value = attention.BLOCK
        await pilot.pause()
        assert "ready to merge" in shown(about) and "new to you" not in shown(about)
        settings.query_one("#review-threads", Select).value = attention.COUNT
        await pilot.pause()
        assert "that's all" in shown(about) and "ready to merge" not in shown(about)

    drive(scenario)


def bots_said(world: World, **wants: bool) -> None:
    """Have bots leave a comment each on #7, which Claude makes of what `wants` says."""
    was = world.github["1111-busy"].pr
    assert was is not None
    world.wants = wants
    world.said = {id: github.Said(id, "greptile", f"what {id} says") for id in wants}
    unjudged = tuple((id, "2026-09-30T09:00:00Z") for id in wants)
    world.github["1111-busy"] = BranchStatus(pr=replace(was, unjudged=unjudged), pushed=True)


def test_what_bots_say_is_judged_before_any_of_it_counts(world, tmp_path):
    reviewed(world)
    bots_said(world, C1=True, C2=False)
    kept = tmp_path / "prompts" / "judged.json"

    async def scenario(pilot: Pilot) -> None:
        # GitHub was first asked with nothing judged, and again once Claude had been asked.
        at = "2026-09-30T09:00:00Z"
        assert world.judged[0] == {}
        assert world.judged[-1] == {"C1": (at, True), "C2": (at, False)}
        assert json.loads(kept.read_text()) == {
            "asked": judge.ASKED,
            "comments": {
                "C1": {"written": at, "wants": True},
                "C2": {"written": at, "wants": False},
            },
        }
        # Nothing is asked twice, and the next sitting starts with what this one learned.
        asked = len(world.judged)
        await asked_again(pilot)
        assert len(world.judged) == asked + 1 and not fleet(pilot)._judging
        assert oo(pilot).judged == store.load_judged(judge.ASKED)

    drive(scenario, size=(140, 40))


def test_what_claude_cant_judge_counts_for_now_and_is_asked_about_next_time(world, tmp_path):
    reviewed(world)
    bots_said(world, C1=False)
    world.cant_judge = "Claude Code isn't installed on this machine."

    async def scenario(pilot: Pilot) -> None:
        assert world.judged[-1] == {"C1": ("2026-09-30T09:00:00Z", True)}
        assert not (tmp_path / "prompts" / "judged.json").exists()
        assert logged(pilot).count("Couldn't have Claude sort what bots said") == 1
        assert "isn't installed" in logged(pilot)

    drive(scenario, size=(140, 40))


def test_whats_done_with_is_forgotten_at_the_start_and_now_and_then(world, tmp_path, monkeypatch):
    reviewed(world)
    folder = tmp_path / "prompts"
    folder.mkdir()
    gone = "https://github.com/acme/widgets/pull/99"
    (folder / "ignored.json").write_text('{"T1": 1, "T2": 2}')
    judged = {"C1": {"written": "t", "wants": False}, "C2": {"written": "t", "wants": True}}
    (folder / "judged.json").write_text(json.dumps({"asked": judge.ASKED, "comments": judged}))
    # An environment Ona no longer lists is in the Claude desktop app.
    app = claude.ssh_configs_path()
    app.parent.mkdir(parents=True, exist_ok=True)
    hosts = [ssh.host("1111-busy"), ssh.host("9999-gone"), "devbox.example.com"]
    connections = [{"id": str(i), "name": host, "sshHost": host} for i, host in enumerate(hosts)]
    app.write_text(json.dumps({"configs": connections, "trustedHosts": hosts}))
    (folder / "manual.json").write_text(json.dumps({"pulls": [PR_URL, gone]}))
    # What a write that was cut short left behind, an hour and more ago, and one just now.
    old, fresh = folder / ".settings.json.abcd1234", folder / ".ran.json.wxyz5678"
    old.write_text("{")
    fresh.write_text("{")
    long_ago = time.time() - 2 * 60 * 60
    os.utime(old, (long_ago, long_ago))
    world.over = {"T1", "C2", gone}

    async def scenario(pilot: Pilot) -> None:
        # GitHub is asked about every thread and comment remembered, and about the pull
        # requests no environment is on any more. Only what it says is done with goes.
        assert world.swept == [{"T1", "T2", "C1", "C2"}, {gone}]
        assert json.loads((folder / "ignored.json").read_text()) == {"T2": 2}
        assert json.loads((folder / "judged.json").read_text())["comments"] == {"C1": judged["C1"]}
        # The one that's gone has left the app. What isn't oo's stays.
        assert json.loads(app.read_text())["trustedHosts"] == [hosts[0], hosts[2]]
        assert json.loads((folder / "manual.json").read_text()) == {"pulls": [PR_URL]}
        assert not old.exists() and fresh.exists()
        said = "✓ Forgot what's done with 1 ignored thread, 1 judged comment, "
        said += "1 pull request left out of updates, "
        assert said + "1 Claude app connection, 1 leftover file" in logged(pilot)
        # It's not done again for a while, however often GitHub answers.
        await asked_again(pilot)
        assert len(world.swept) == 2
        # Then it is, without oo being started again. With nothing more to forget, it says nothing.
        monkeypatch.setattr(tui, "SWEEP_EVERY", 0.0)
        await asked_again(pilot)
        assert world.swept[2:] == [{"T2", "C1"}]
        assert logged(pilot).count("Forgot what's done with") == 1

    drive(scenario, size=(140, 40))


def test_a_bots_thread_oo_set_aside_can_be_brought_back(world, tmp_path):
    at = "2026-09-30T09:00:00Z"
    report = github.Remark(
        "thread", "greptile", "Reviewed 3 files.", where="a.py:1", id="T1", bot=True,
        aside=True, bots=(("C1", at),),
    )  # fmt: skip
    asks = github.Remark("thread", "kim", "Why?", where="b.py:2", id="T2")
    world.pull = github.Detail(7, PR_URL, "open", threads=(report, asks))
    kept = tmp_path / "prompts" / "judged.json"

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.pause()
        # Only the one that wants something is listed, but both are there to choose from.
        assert thread_rows(screen) == ["▸ kim · b.py:2\n    Why?"]
        await pilot.press("i")
        await pilot.pause()
        choosing = pilot.app.screen
        assert isinstance(choosing, ThreadsScreen)
        listed = choosing.query_one(OptionList)
        marks = [str(listed.get_option_at_index(i).prompt)[:9] for i in range(2)]
        assert marks == ["set aside", "         "]
        await pilot.press("enter", "escape")
        await pilot.pause()
        # What the bot said there is taken to want something after all.
        assert json.loads(kept.read_text())["comments"] == {"C1": {"written": at, "wants": True}}
        assert (
            not (tmp_path / "prompts" / "ignored.json").exists()
            or json.loads((tmp_path / "prompts" / "ignored.json").read_text()) == {}
        )

    drive(scenario)


def test_a_thread_can_be_ignored_until_more_is_said_in_it(world, tmp_path):
    def pull(*, ignored: bool = False, replies: int = 0) -> github.Detail:
        thread = github.Remark(
            "thread", "kim", "FYI only.", where="b.py:2", id="T1", ignored=ignored, replies=replies
        )
        return github.Detail(7, PR_URL, "open", threads=(thread,))

    world.pull = pull()
    kept = tmp_path / "prompts" / "ignored.json"

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.pause()
        assert thread_rows(screen) == ["▸ kim · b.py:2\n    FYI only."]
        assert "i ignore threads" in keys(screen)
        await pilot.press("i")
        await pilot.pause()
        assert isinstance(pilot.app.screen, ThreadsScreen)
        world.pull = pull(ignored=True)  # what GitHub's answer comes to, once it's ignored
        asked = len(world.asked_github)
        await pilot.press("enter", "escape")
        await until(pilot, lambda: len(world.asked_github) > asked, "GitHub to be asked again")
        await until(pilot, lambda: screen.pull is world.pull, "its answer")
        assert json.loads(kept.read_text()) == {"T1": 1}
        # It's no longer listed, but it's still there to stop ignoring.
        assert thread_rows(screen) == [] and not screen.query_one("#threads-title").display
        assert "i ignore threads" in keys(screen) and "address threads" not in keys(screen)
        # Someone replies, so it's a thread to answer again, and no longer one to ignore.
        world.pull = pull(replies=1)
        await pilot.press("r")
        await until(pilot, lambda: screen.pull is world.pull, "GitHub's next answer")
        assert json.loads(kept.read_text()) == {}
        assert thread_rows(screen) == ["▸ kim · b.py:2 · 1 reply\n    FYI only."]

    drive(scenario)


def test_in_the_merge_queue_a_pull_request_shows_its_place_not_its_checks(world):
    failing = github.Checks("failing", passed=26, failed=1)
    queued = PullRequest(7, "approved", PR_URL, checks=failing, queued=3, queue=22)
    world.github["1111-busy"] = BranchStatus(pr=queued, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        busy = rows(pilot)[0]
        assert busy[5:7] == ["queued 3", "queued"] and busy[0] == "" and busy[-1] == ""
        # How long the queue is stays in the corner under the list, whatever the cursor is on.
        assert fleet(pilot).query_one("#detail", Static).border_title == ""
        waiting = BranchStatus(pr=queued, pushed=True, queue=22)
        world.github["1111-busy"] = waiting
        await pilot.press("r")
        corner = lambda: str(fleet(pilot).query_one("#detail", Static).border_title)  # noqa: E731
        await until(pilot, lambda: corner() == "mq length 22", "GitHub's answer")
        screen = await open_details(pilot)
        assert top(screen) == "sam/busy · running"
        assert f"Pull request  {PR_URL}  queued 3 of 22" in text_of(screen, "#facts")

    drive(scenario, size=(140, 40))


def test_an_environments_details_keep_themselves_up_to_date(world, monkeypatch):
    world.pull = github.Detail(7, PR_URL, "open")

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        asked, looked = len(world.asked_github), len(world.asked_git)
        screen._pulse()  # what it does every second: nothing, until its time comes round
        await pilot.pause()
        assert (len(world.asked_github), len(world.asked_git)) == (asked, looked)
        # Its time comes round: it asks again without being told to.
        monkeypatch.setattr(details_module, "EVERY", 0.0)
        await until(pilot, lambda: len(world.asked_github) > asked, "GitHub to be asked again")
        await until(pilot, lambda: len(world.asked_git) > looked, "git to be asked again")

    drive(scenario)


# A pull request with something to do about it: a failed check, and a thread left open.
LOOSE_ENDS = github.Detail(
    7,
    PR_URL,
    "open",
    checks=(github.Check("buildkite/web", "failed", "https://buildkite.com/b/1"),),
    threads=(
        github.Remark("thread", "alex", "Why not reuse?\nSee b.py.", where="src/a.py:12"),
        github.Remark("thread", "kim", "Done.", where="b.py:2", resolved=True),
    ),
)
THREADS_AS_ASKED = "- src/a.py:12 (alex):\n  Why not reuse?\n  See b.py."
CHECKS_AS_ASKED = "- buildkite/web: https://buildkite.com/b/1"


def kept_in_library(tmp_path: Path, **files: str) -> None:
    """Put prompts in your library: each one's file by its name, and what the file says."""
    folder = tmp_path / "prompts"
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / f"{name}.md").write_text(text)


def on_key(key: str, title: str, asks: str, send: str = "run") -> str:
    """A prompt's file that's on a key in an environment's overview."""
    return f"---\ntitle: {title}\nsend: {send}\nkeys: {key}\n---\n{asks}"


async def key_help_for(pilot: Pilot) -> set[str]:
    """Every key that ? lists where you are."""
    await pilot.press("question_mark")
    await pilot.pause()
    listing = pilot.app.screen
    assert isinstance(listing, HelpScreen)
    listed = {key for _, keys in listing.sections for key, _ in keys}
    await pilot.press("escape")
    await pilot.pause()
    return listed


def test_a_pull_requests_loose_ends_can_be_handed_to_the_prompts_on_their_keys(world, tmp_path):
    world.pull = LOOSE_ENDS
    kept_in_library(
        tmp_path,
        address=on_key("threads", "Address threads", "See to these on {{pr}}:\n\n{{threads}}"),
        fix=on_key("checks", "Fix checks", "These failed on {{branch}}:\n\n{{checks}}"),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.pause()
        # The keys for it are along the bottom, and nowhere in the page itself.
        assert "a have Claude address threads  ·  f have Claude fix checks" in keys(screen)
        assert "Claude" not in " ".join(thread_rows(screen))
        assert {"a", "f"} <= await key_help_for(pilot)
        # With one prompt on a key, the key uses it: filled in, and sent where it says.
        await pilot.press("a")
        threads = await kept_tab(pilot, screen, "oo-1")
        assert threads.heading == "Address threads"
        assert threads.prompt == f"See to these on #7:\n\n{THREADS_AS_ASKED}"
        assert "Done." not in threads.prompt
        await pilot.press("ctrl+backslash", "left_square_bracket", "f")
        checks = await kept_tab(pilot, screen, "oo-2")
        assert checks.heading == "Fix checks"
        assert checks.prompt == f"These failed on sam/busy:\n\n{CHECKS_AS_ASKED}"

    drive(scenario)


def test_the_keys_for_loose_ends_are_nothing_until_a_prompt_is_on_them(world, tmp_path):
    world.pull = LOOSE_ENDS

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.pause()
        # Nothing in your library is on either key, so neither is named, listed or of any use.
        assert "have Claude" not in keys(screen)
        assert not {"a", "f"} & await key_help_for(pilot)
        await pilot.press("a", "f")
        await pilot.pause()
        assert not screen.kept and pilot.app.screen is screen
        # Writing a prompt, you say whether it's on one, and what that means is spelled out.
        library = await open_library(pilot)
        write = await writing(pilot, "ctrl+n")
        await pilot.press(*"address")
        area(write, "text").text = "See to these."
        write.query_one("#send", Select).value = "run"
        hotkey = write.query_one("#keys", Select)
        assert hotkey.value == "none"
        await pilot.pause()
        assert "overview" not in shown(write.query_one("#reads", Static))
        # Each choice names the blank that's for it, and nothing warns of one until it's chosen.
        offered = [str(said) for said, _ in hotkey._options]
        assert (
            offered[1] == "a in an environment's overview: its unresolved threads go in {{threads}}"
        )
        assert offered[2] == "f in an environment's overview: its failed checks go in {{checks}}"
        warning, write_keys = write.query_one("#missing", Static), write.query_one(".keys", Static)
        assert not warning.display and "ctrl+t" not in shown(write_keys)
        await pilot.press("ctrl+t")
        assert area(write, "text").text == "See to these."
        # On a key without its blank, it's warned of on a line of its own, and a key adds it.
        hotkey.value = "threads"
        await pilot.pause()
        assert warning.display and shown(warning) == (
            "On a in an environment's overview, but not told its pull request's unresolved "
            "review threads until it has a {{threads}} blank."
        )
        assert "overview" not in shown(write.query_one("#reads", Static))
        assert shown(write_keys).startswith("ctrl+s save  ·  ctrl+t add {{threads}}  ·  ")
        area(write, "text").text = "See to these:\n\n"
        area(write, "text").focus()
        area(write, "text").move_cursor(area(write, "text").document.end)
        await pilot.press("ctrl+t")
        await pilot.pause()
        assert area(write, "text").text == "See to these:\n\n{{threads}}"
        # With it, the warning and its key go, and what the key is given is said instead.
        assert not warning.display and "ctrl+t" not in shown(write_keys)
        reads = shown(write.query_one("#reads", Static))
        assert "oo fills in threads from the environment." in reads
        assert "with its pull request's unresolved review threads in {{threads}}." in reads
        # On both keys, each blank is added in turn.
        hotkey.value = "threads, checks"
        await pilot.pause()
        assert "failed checks until it has a {{checks}} blank." in shown(warning)
        assert "ctrl+t add {{checks}}" in shown(write_keys)
        hotkey.value = "threads"
        await pilot.pause()
        assert not warning.display
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert pilot.app.screen is library
        assert (tmp_path / "prompts" / "address.md").read_text() == (
            "---\nsend: run\nmodel: opus\neffort: high\nkeys: threads\n---\n"
            "See to these:\n\n{{threads}}\n"
        )
        assert "On a in an environment's overview" in shown(library.query_one("#facts", Static))
        # Changing it shows the key it's on, which is there to take it off again.
        write = await writing(pilot, "ctrl+e")
        assert write.query_one("#keys", Select).value == "threads"
        await pilot.press("escape", "escape")
        await until(pilot, lambda: pilot.app.screen is screen, "its details")
        await pilot.pause()
        # Now that key is there, and the other still isn't.
        assert "a have Claude address threads" in keys(screen) and "fix checks" not in keys(screen)
        listed = await key_help_for(pilot)
        assert "a" in listed and "f" not in listed
        await pilot.press("f")
        await pilot.pause()
        assert not screen.kept
        await pilot.press("a")
        threads = await kept_tab(pilot, screen, "oo-1")
        assert threads.prompt == f"See to these:\n\n{THREADS_AS_ASKED}"

    drive(scenario)


def test_a_prompt_on_v_checks_the_ticket_its_branch_is_named_for(world, tmp_path, monkeypatch):
    monkeypatch.setenv("OO_TICKET_URL", "https://acme.atlassian.net/browse/{}")
    busy = raw_env("1111-busy", "sam/fde-924-busy", "running", active=ago(minutes=4))
    world.envs[0] = Env.from_json(busy)
    kept_in_library(
        tmp_path, check=on_key("ticket", "Check it", "Check {{ticket}} ({{ticket_url}}).")
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.pause()
        assert "v check against the ticket" in keys(screen)
        assert "v" in await key_help_for(pilot)
        await pilot.press("v")
        checking = await kept_tab(pilot, screen, "oo-1")
        assert (checking.heading, checking.prompt) == (
            "Check it",
            "Check FDE-924 (https://acme.atlassian.net/browse/FDE-924).",
        )

    drive(scenario)


def test_v_does_nothing_on_a_branch_that_isnt_named_for_a_ticket(world, tmp_path):
    kept_in_library(tmp_path, check=on_key("ticket", "Check it", "Check {{ticket}}."))

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot, "down")
        await pilot.pause()
        assert "check against the ticket" not in keys(screen)
        await pilot.press("v")
        await pilot.pause()
        assert pilot.app.screen is screen and not screen.kept

    drive(scenario)


def test_several_prompts_on_one_key_are_yours_to_choose_between(world, tmp_path, monkeypatch):
    world.pull = LOOSE_ENDS
    kept_in_library(
        tmp_path,
        address=on_key("threads", "Address threads", "See to:\n\n{{threads}}"),
        both=on_key("checks, threads", "Get it merged", "Sort out {{pr}}:\n\n{{threads}}"),
        explain=on_key("threads", "Explain threads", "Explain:\n\n{{threads}}", send="copy"),
        fix=on_key("checks", "Fix checks", "Fix:\n\n{{checks}}"),
    )

    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.pause()
        assert "a have Claude address threads  ·  f have Claude fix checks" in keys(screen)
        await pilot.press("a")
        await pilot.pause()
        pick = pilot.app.screen
        assert isinstance(pick, PickScreen)
        assert shown(pick.query_one(".title", Label)) == "Address the threads on #7 with"
        offered = pick.query_one(OptionList)
        said = [str(offered.get_option_at_index(i).prompt) for i in range(offered.option_count)]
        assert said == ["Address threads", "Get it merged", "Explain threads"]
        # Escape uses none of them.
        await pilot.press("escape")
        await pilot.pause()
        assert pilot.app.screen is screen and not screen.kept and not copied
        # The one you choose is sent where it says it goes, as it would be from the library.
        await pilot.press("a", "down", "down", "enter")
        await settle(pilot)
        assert copied == [f"Explain:\n\n{THREADS_AS_ASKED}"] and not screen.kept
        await pilot.press("f")
        await pilot.pause()
        pick = pilot.app.screen
        assert isinstance(pick, PickScreen)
        assert shown(pick.query_one(".title", Label)) == "Fix the checks on #7 with"
        await pilot.press("down", "enter")
        fixing = await kept_tab(pilot, screen, "oo-1")
        assert (fixing.heading, fixing.prompt) == ("Fix checks", f"Fix:\n\n{CHECKS_AS_ASKED}")

    drive(scenario)


def test_a_prompt_on_a_key_with_a_blank_oo_cant_fill_in_asks_you_for_it(world, tmp_path):
    world.pull = LOOSE_ENDS
    kept_in_library(
        tmp_path,
        fix=on_key("checks", "Fix checks", "Fix these, minding {{what}}:\n\n{{checks}}"),
        look=on_key("threads", "Look", "Read {{threads}} and {{checks}} for {{who=me}}."),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.press("f")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        # Its checks are filled in for you, and aren't a field: only what's yours to say is.
        names = [shown(name) for name in fill.query(".row .name").results(Label)]
        assert names[0] == "what" and "checks" not in names
        assert CHECKS_AS_ASKED in shown(fill.query_one("#body", Static))
        assert not fill.query("#empty")
        await pilot.press(*"speed")
        fill.query_one("#run", Button).press()
        fixing = await kept_tab(pilot, screen, "oo-1")
        assert fixing.prompt == f"Fix these, minding speed:\n\n{CHECKS_AS_ASKED}"
        # One whose blanks all start as something is used as it stands.
        await pilot.press("ctrl+backslash", "left_square_bracket", "a")
        looking = await kept_tab(pilot, screen, "oo-2")
        assert looking.prompt == f"Read {THREADS_AS_ASKED} and {CHECKS_AS_ASKED} for me."

    drive(scenario)


def test_threads_and_checks_are_left_empty_where_oo_knows_of_none(library, tmp_path):
    kept_in_library(tmp_path, address="See to {{threads}} on {{branch}}, and {{checks}}.")

    async def scenario(pilot: Pilot) -> None:
        # From the list, nobody has read the pull request's threads or its checks.
        await open_library(pilot)
        await pilot.press(*"address", "enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        assert [f.value for f in fill.query(".blank").results(Input)] == ["sam/busy"]
        assert shown(fill.query_one("#empty", Static)) == (
            "{{threads}} is left empty: oo knows of no unresolved review threads here. "
            "{{checks}} is left empty: oo knows of no failed checks here."
        )
        fill.query_one("#copy", Button).press()
        await settle(pilot)
        assert library == ["See to  on sam/busy, and ."]

    drive(scenario)


def test_theres_nothing_to_hand_on_from_a_tidy_pull_request(world, tmp_path):
    kept_in_library(
        tmp_path,
        address=on_key("threads", "Address threads", "See to {{threads}}"),
        fix=on_key("checks", "Fix checks", "Fix {{checks}}"),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.press("a", "f", "enter", "down")
        await pilot.pause()
        assert not screen.kept and thread_rows(screen) == []
        assert pilot.app.screen is screen
        assert not screen.query_one("#threads-title").display
        assert "have Claude" not in keys(screen) and "threads" not in keys(screen)

    drive(scenario)


def failing(world: World, head: str = "c" * 40, state: str = "open", **more) -> None:
    """Have checks fail on sam/busy's pull request, which is yours unless `more` says not."""
    failed = github.Checks("failing", passed=26, failed=1)
    about: dict[str, Any] = {"checks": failed, "id": "PR_7", "head": head, "mine": True, **more}
    world.github["1111-busy"] = BranchStatus(pr=PullRequest(7, state, PR_URL, **about), pushed=True)


async def on_github(pilot: Pilot, key: str) -> GitHubScreen:
    """Press g for what to do about the pull request of what's showing, and then the key
    for one of them."""
    await pilot.press("g")
    await until(pilot, lambda: isinstance(pilot.app.screen, GitHubScreen), "what to do")
    menu = pilot.app.screen
    assert isinstance(menu, GitHubScreen)
    await pilot.press(key)
    await pilot.pause()
    return menu


async def asked_again(pilot: Pilot) -> None:
    """Have GitHub asked again, and wait for all that follows from its answer."""
    fleet(pilot).action_reload()
    await settle(pilot)


@pytest.fixture
def updating(world, tmp_path):
    """The setting that has oo update branches when checks fail, on before oo starts."""
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "settings.json").write_text('{"auto_update": true}')


def test_g_then_m_updates_a_pull_requests_branch_once_its_checks_have_failed(world):
    async def scenario(pilot: Pilot) -> None:
        # With nothing failed there's nothing to run again, so it can't be chosen.
        assert "g GitHub" in keys(fleet(pilot))
        menu = await on_github(pilot, "m")
        assert pilot.app.screen is menu
        assert menu.missing[GitHubScreen.UPDATE] == "its checks haven't failed"
        assert menu.query_one(OptionList).get_option(GitHubScreen.UPDATE).disabled
        await pilot.press("escape")
        await settle(pilot)
        assert world.updated == []
        failing(world)
        await asked_again(pilot)
        # It's yours to ask for: nothing is updated until the settings say so.
        assert world.updated == []
        await on_github(pilot, "m")
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        # Only if its branch is still where oo last saw it, and by merging unless told not to.
        assert world.updated == [("PR_7", "c" * 40, "merge")]
        assert "✓ Merged its base into the branch of #7 on sam/busy" in logged(pilot)
        # The same key does the same in its details. What GitHub won't do, it says.
        screen = await open_details(pilot)
        assert "g GitHub" in keys(screen)
        world.wont_update = github.UpToDate("There are no new commits on the base branch.")
        await on_github(pilot, "m")
        await until(pilot, lambda: len(world.updated) == 2, "GitHub to be asked")
        await settle(pilot)
        assert "! #7 on sam/busy already has all of its base" in logged(pilot)
        world.wont_update = github.GitHubError("merge conflict between base and head")
        await on_github(pilot, "m")
        await until(pilot, lambda: len(world.updated) == 3, "GitHub to be asked")
        await settle(pilot)
        said = "! Couldn't update the branch of #7 on sam/busy.\n  merge conflict between"
        assert said in logged(pilot)

    drive(scenario)


def test_failed_checks_have_the_branch_updated_until_they_pass_or_its_given_up(world, tmp_path):
    failing(world)
    (tmp_path / "prompts").mkdir(exist_ok=True)
    settings = tmp_path / "prompts" / "settings.json"
    settings.write_text('{"auto_update": true, "max_updates": 3}')

    async def scenario(pilot: Pilot) -> None:
        assert world.updated == [("PR_7", "c" * 40, "merge")]
        line = "✓ Merged its base into the branch of #7 on sam/busy since its checks failed"
        assert line in logged(pilot)
        # Once from any one commit: GitHub takes a moment to catch up with what it's done.
        await asked_again(pilot)
        assert len(world.updated) == 1
        # Failing again on what came of that, it's updated again, and then once more.
        for count, head in enumerate("de", 2):
            failing(world, head=head * 40)
            await asked_again(pilot)
            assert world.updated[-1][1] == head * 40 and len(world.updated) == count
        # As many running as the settings allow is enough: it's said once, and left to you.
        failing(world, head="f" * 40)
        await asked_again(pilot)
        await asked_again(pilot)
        assert len(world.updated) == 3
        assert logged(pilot).count("! #7 on sam/busy still fails after 3 updates running") == 1
        # Once it's passed, the count starts again.
        passed = PullRequest(7, "open", PR_URL, checks=github.Checks("passing", passed=27))
        world.github["1111-busy"] = BranchStatus(pr=passed, pushed=True)
        await asked_again(pilot)
        failing(world, head="1" * 40)
        await asked_again(pilot)
        assert len(world.updated) == 4
        # How many is yours to say, in the settings. None at all is as many as it takes.
        await pilot.press("comma")
        await pilot.pause()
        most = pilot.app.screen.query_one("#max-updates", Input)
        assert most.value == "3"
        most.value = "a few"
        pilot.app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert isinstance(pilot.app.screen, SettingsScreen)
        assert "whole number" in shown(pilot.app.screen.query_one("#problem", Static))
        most.value = "0"
        pilot.app.screen.query_one("#save", Button).press()
        await pilot.pause()
        assert json.loads(settings.read_text())["max_updates"] == 0
        for count, head in enumerate("23456", 5):
            failing(world, head=head * 40)
            await asked_again(pilot)
            assert len(world.updated) == count

    drive(scenario)


def test_a_branch_with_all_of_its_base_is_updated_once_its_base_moves_on(world, tmp_path):
    failing(world, base="a" * 40)
    world.wont_update = github.UpToDate("There are no new commits on the base branch.")
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "settings.json").write_text('{"auto_update": true, "max_updates": 1}')

    async def scenario(pilot: Pilot) -> None:
        # GitHub has nothing to update it with, which oo says, and what it's waiting for.
        assert world.updated == [("PR_7", "c" * 40, "merge")]
        nothing = "! #7 on sam/busy already has all of its base, so there's nothing to update"
        assert nothing in logged(pilot)
        assert "  oo will update it once its base moves on." in logged(pilot)
        # Not again while its base is where it was.
        await asked_again(pilot)
        assert len(world.updated) == 1
        # Its base has moved on, so there's something to update it with now. Being told no
        # wasn't an update, so the one the settings allow is still to come.
        world.wont_update = None
        failing(world, base="b" * 40)
        await asked_again(pilot)
        assert len(world.updated) == 2
        assert "✓ Merged its base into the branch of #7 on sam/busy" in logged(pilot)
        assert "still fails" not in logged(pilot)
        # That one went through, so its base moving on again is no reason for another.
        failing(world, base="d" * 40)
        await asked_again(pilot)
        assert len(world.updated) == 2
        # Failing on what came of it, that's the one update running, and it's left to you.
        failing(world, head="e" * 40, base="d" * 40)
        await asked_again(pilot)
        assert len(world.updated) == 2
        assert logged(pilot).count("! #7 on sam/busy still fails after 1 update") == 1

    drive(scenario)


def test_a_branch_you_updated_yourself_waits_for_its_base_as_well(world, updating):
    passed = github.Checks("passing", passed=27)
    yours = PullRequest(7, "open", PR_URL, checks=passed, id="PR_7", mine=True)
    world.github["1111-busy"] = BranchStatus(pr=yours, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        # Left out of oo's own updates, it's told no when you ask, and oo won't be back.
        await on_github(pilot, "u")
        await settle(pilot)
        failing(world, base="a" * 40)
        await asked_again(pilot)
        world.wont_update = github.UpToDate("There are no new commits on the base branch.")
        await on_github(pilot, "m")
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        assert "! #7 on sam/busy already has all of its base" in logged(pilot)
        assert "once its base moves on" not in logged(pilot)
        # Put back, it has nothing new to be updated with until its base moves on.
        world.wont_update = None
        await on_github(pilot, "u")
        await settle(pilot)
        assert len(world.updated) == 1
        failing(world, base="b" * 40)
        await asked_again(pilot)
        assert len(world.updated) == 2

    drive(scenario)


def test_some_pull_requests_are_never_updated_without_being_asked(world, updating):
    spared: list[dict[str, Any]] = [
        {"mine": False},
        {"state": "draft"},
        {"conflicts": True},
        {"queued": 2},
        {"state": "merged"},
    ]
    failing(world, **spared[0])

    async def scenario(pilot: Pilot) -> None:
        # Each fails on a commit of its own, so none is passed over as already seen to.
        for head, about in zip("23456", spared, strict=True):
            failing(world, head=head * 40, **about)
            await asked_again(pilot)
            assert world.updated == [], about
        # Yours, open and failing, it would be.
        failing(world, head="7" * 40)
        await asked_again(pilot)
        assert [head for _, head, _ in world.updated] == ["7" * 40]

    drive(scenario)


def test_a_pull_request_can_be_left_out_of_the_updates_oo_makes_itself(world, updating, tmp_path):
    passed = github.Checks("passing", passed=27)
    yours = PullRequest(7, "open", PR_URL, title="Add it", checks=passed, id="PR_7", mine=True)
    world.github["1111-busy"] = BranchStatus(pr=yours, pushed=True)
    kept = tmp_path / "prompts" / "manual.json"

    async def scenario(pilot: Pilot) -> None:
        menu = await on_github(pilot, "u")
        assert "Stop oo updating its branch when its checks fail" in str(menu.things[2][2])
        assert json.loads(kept.read_text()) == {"pulls": [PR_URL]}
        said = "✓ No longer updating the branch of #7 on sam/busy when its checks fail"
        assert said in logged(pilot)
        menu = await on_github(pilot, "escape")
        assert menu.things[2][2] == "Have oo update its branch again when its checks fail"
        # The list says so beside its checks, since that's what it changes.
        assert rows(pilot)[0][5] == "✓ · no auto-update"
        failing(world, title="Add it")
        await asked_again(pilot)
        assert world.updated == []
        assert rows(pilot)[0][5] == "✕ 1 · no auto-update"
        assert "oo won't update its branch when checks fail" in shown(
            fleet(pilot).query_one("#detail", Static)
        )
        # Put back, it's updated there and then: its checks have failed already.
        await on_github(pilot, "u")
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        assert world.updated == [("PR_7", "c" * 40, "merge")]
        assert json.loads(kept.read_text()) == {"pulls": []}
        assert rows(pilot)[0][5] == "✕ 1"
        # One left out is forgotten once it's merged.
        await on_github(pilot, "u")
        world.github["1111-busy"] = BranchStatus(pr=PullRequest(7, "merged", PR_URL), pushed=True)
        await asked_again(pilot)
        assert json.loads(kept.read_text()) == {"pulls": []}

    drive(scenario, size=(220, 40))


def test_the_settings_turn_updating_on_and_say_whether_to_rebase(world, tmp_path):
    failing(world)

    async def scenario(pilot: Pilot) -> None:
        assert world.updated == []
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        assert settings.query_one("#auto-update", Checkbox).value is False
        settings.query_one("#auto-update", Checkbox).value = True
        settings.query_one("#rebase", Checkbox).value = True
        settings.query_one("#save", Button).press()
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        assert world.updated == [("PR_7", "c" * 40, "rebase")]
        assert "✓ Updating your pull requests' branches when checks fail" in logged(pilot)
        line = "✓ Rebased the branch of #7 on sam/busy onto its base since its checks failed"
        assert line in logged(pilot)
        kept = json.loads((tmp_path / "prompts" / "settings.json").read_text())
        assert (kept["auto_update"], kept["update_method"]) == (True, "rebase")

    drive(scenario)


def test_a_branchs_ticket_opens_once_oo_knows_where_tickets_live(world, monkeypatch, tmp_path):
    world.envs[0] = Env.from_json(raw_env("1111-busy", "sam/fde-390-1", "running", active=ago()))

    async def scenario(pilot: Pilot) -> None:
        assert "Ticket FDE-390" in shown(fleet(pilot).query_one("#detail", Static))
        await open_in(pilot, "j")  # oo doesn't know where tickets live yet, and says so
        asked = pilot.app.screen
        assert isinstance(asked, OpenScreen) and world.opened == []
        assert asked.missing[OpenScreen.TICKET] == "the settings don't say where tickets live"
        await pilot.press("escape")
        monkeypatch.setenv("OO_TICKET_URL", "https://tickets.example/browse/{}")
        await open_in(pilot, "j")
        assert world.opened == ["https://tickets.example/browse/FDE-390"]
        # The settings say where they live too, and are what's gone by when they do.
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        where = settings.query_one("#ticket-url", Input)
        where.value = "jira.example/browse"
        settings.query_one("#save", Button).press()
        await pilot.pause()
        assert pilot.app.screen is settings
        assert "starts with https://" in shown(settings.query_one("#problem", Static))
        where.value = "https://jira.example/browse"
        settings.query_one("#save", Button).press()
        await pilot.pause()
        kept = json.loads((tmp_path / "prompts" / "settings.json").read_text())
        assert kept["ticket_url"] == "https://jira.example/browse"
        await open_in(pilot, "j")
        assert world.opened[1:] == ["https://jira.example/browse/FDE-390"]
        # And from its details, where it's named too.
        screen = await open_details(pilot)
        assert "Ticket        FDE-390" in text_of(screen, "#facts")
        await open_in(pilot, "j")
        assert len(world.opened) == 3

    drive(scenario)


def test_an_environment_without_a_pull_request_asks_github_nothing(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot, "down")
        assert world.asked_github == []
        assert not screen.query_one("#threads-title").display
        assert "Pull request" not in text_of(screen, "#facts")

    drive(scenario)


def test_says_more_about_the_environment_under_the_cursor(world):
    async def scenario(pilot: Pilot) -> None:
        detail = pilot.app.screen.query_one("#detail", Static)
        assert shown(detail).startswith("sam/busy  widgets · running")
        await pilot.press("down", "down")
        assert "Stopped with 1 uncommitted file, not yet pushed." in shown(detail)
        assert "Uncommitted: a.py" in shown(detail)

    drive(scenario)


def test_the_cursor_follows_its_environment_when_the_list_changes(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down", "down")
        assert chosen(pilot) == "3333-work"
        world.envs.insert(0, Env.from_json(raw_env("0000-new", "sam/new", "running", active=ago())))
        fleet(pilot).reload()
        await settle(pilot)
        # The new one goes where its name puts it, running or not.
        assert [row[1] for row in rows(pilot)] == [
            "sam/busy", "sam/idle", "sam/new", "sam/work", "sam/wrapped",
        ]  # fmt: skip
        assert chosen(pilot) == "3333-work"

    drive(scenario)


def test_says_when_ona_stops_answering_and_when_its_back(world):
    async def scenario(pilot: Pilot) -> None:
        world.ona_down = True
        fleet(pilot).reload()
        await settle(pilot)
        fleet(pilot).reload()
        await settle(pilot)
        assert logged(pilot).count("ona couldn't list your environments.") == 1
        assert "connection refused" in logged(pilot)
        assert pilot.app.sub_title.endswith("Ona isn't answering")
        assert len(rows(pilot)) == 4  # what it last knew stays up
        world.ona_down = False
        fleet(pilot).reload()
        await settle(pilot)
        assert "Ona is answering again" in logged(pilot)
        assert "isn't answering" not in pilot.app.sub_title

    drive(scenario)


def test_the_strip_says_who_is_being_asked_for_as_long_as_they_are(world, monkeypatch):
    ona_answers, github_answers = threading.Event(), threading.Event()
    listed = world.list_envs

    def list_envs(timeout=None):
        ona_answers.wait(5)
        return listed(timeout)

    def lookup(envs, more=False, ignored=None, blocking=(), judged=None):
        github_answers.wait(5)
        return dict(world.github)

    monkeypatch.setattr(ona, "list_envs", list_envs)
    monkeypatch.setattr(github, "lookup", lookup)

    async def go() -> None:
        async with OoApp().run_test(size=(120, 40)) as pilot:

            def asking() -> str:
                return text_of(fleet(pilot), "#asking").strip()

            # From the start, before there's a list to show.
            await until(pilot, lambda: asking().endswith("syncing Ona"), "Ona to be asked")
            first = asking()
            await until(pilot, lambda: asking() != first, "the spinner to turn")
            assert asking().endswith("syncing Ona")
            ona_answers.set()
            await until(pilot, lambda: asking().endswith("syncing GitHub"), "GitHub to be asked")
            assert len(rows(pilot)) == 4  # the list is up while GitHub is still being asked
            github_answers.set()
            await settle(pilot)
            assert asking() == ""
            # And each time it's asked again.
            ona_answers.clear()
            await pilot.press("r")
            await until(pilot, lambda: asking().endswith("syncing Ona"), "Ona to be asked again")
            ona_answers.set()
            await settle(pilot)
            assert asking() == ""

    asyncio.run(go())


def test_whats_under_way_shows_by_the_spinner_and_nothing_stays_under_the_list(world):
    async def scenario(pilot: Pilot) -> None:
        screen = fleet(pilot)

        def told() -> list[str]:
            return [notification.message for notification in pilot.app._notifications]

        # Under the list there's what the cursor is on, then the keys, and no line of log.
        assert [static.id for static in screen.query(Static)][-2:] == ["detail", "hints"]
        screen.say.doing("Starting sam/work…", 12)
        await pilot.pause()
        first = text_of(screen, "#asking").strip()
        assert first.endswith("Starting sam/work… · 12s")
        await until(pilot, lambda: text_of(screen, "#asking").strip() != first, "it to turn")
        screen.say.doing("")
        await pilot.pause()
        assert text_of(screen, "#asking").strip() == ""
        # What's done goes in the log alone. What went wrong comes up as well, since nothing
        # else on the screen would say so.
        screen.say.ok("Started sam/work", "in 12s")
        screen.say.warn("Couldn't tidy up the Claude desktop app.", "it's open")
        await pilot.pause()
        assert "✓ Started sam/work in 12s" in logged(pilot)
        assert "Couldn't tidy up the Claude desktop app." in logged(pilot)
        assert told() == ["Couldn't tidy up the Claude desktop app."]

    drive(scenario)


def test_no_environments_points_at_making_one(world):
    world.envs.clear()

    async def scenario(pilot: Pilot) -> None:
        assert shown(fleet(pilot).query_one("#detail", Static)) == (
            "You don't have any environments yet."
        )
        assert keys(fleet(pilot)).startswith("n new  ·  r refresh")
        await pilot.press("s", "d", "o", "enter")  # nothing to act on, and nothing breaks
        await settle(pilot)
        assert world.calls == []

    drive(scenario)


def test_the_keys_are_the_ones_that_work_where_you_are(world):
    async def scenario(pilot: Pilot) -> None:
        async def listed() -> str:
            await pilot.press("question_mark")
            await until(pilot, lambda: isinstance(pilot.app.screen, HelpScreen), "the keys")
            said = "\n".join(shown(static) for static in pilot.app.screen.query(Static))
            await pilot.press("escape")
            await pilot.pause()
            return said

        # In the list it's the list's keys, and those for what the cursor is on.
        said = await listed()
        assert "The environment under the cursor" in said and "s       Stop it\n" in said
        assert "o       Open it somewhere. Again for a new Claude Code session here." in said
        for elsewhere in ("ctrl+n", "Previous and next tab", "Deny it", "Rename it"):
            assert elsewhere not in said
        await pilot.press("down", "down")
        assert "s       Start it\n" in await listed()
        # In an environment's details it's the keys for the tab that's showing.
        screen = await open_details(pilot, "up", "up")
        said = await listed()
        assert "The overview" in said and "Previous and next tab" in said
        assert "L       What oo has done since it opened, and the messages" in said
        assert "This session" not in said and "under the cursor" not in said
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press("ctrl+backslash")
        said = await listed()
        assert "This session" in said and "x       End it\n" in said
        assert "The overview" not in said and "review threads" not in said

    drive(scenario)


def test_the_keys_about_no_environment_work_in_its_details_as_in_the_list(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert keys(screen).endswith("? keys")
        # Whatever key puts the log or the keys away does nothing more than that.
        for shows, kind in (("L", LogScreen), ("question_mark", HelpScreen)):
            for key in ("escape", "d", "s"):
                await pilot.press(shows)
                await pilot.pause()
                assert isinstance(pilot.app.screen, kind)
                await pilot.press(key)
                await pilot.pause()
                assert pilot.app.screen is screen
        await pilot.press("b")
        await pilot.pause()
        assert isinstance(pilot.app.screen, ResultsScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert pilot.app.screen is screen
        # Another environment's details take the place of these, and Escape is the list.
        other = fleet(pilot).open_details(fleet(pilot).envs[1])
        await until(pilot, lambda: pilot.app.screen is other, "the other's details")
        assert screen not in pilot.app.screen_stack
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")

    drive(scenario)


def test_the_keys_say_what_each_does_and_not_whether_it_asks_first():
    cursor = (key_help.ENV, key_help.GROUP, key_help.NOTHING)
    places = [key_help.fleet(on, stopped) for on in cursor for stopped in (True, False)]
    places += [key_help.details(tab, stopped) for tab in key_help.TABS for stopped in (True, False)]
    for sections in places:
        for _, listed in sections:
            for key, does in listed:
                assert "said yes" not in does and "confirm" not in does.lower(), does
                assert len(key) < 8 and len(does) <= 70, does  # it fits a line of the box
    assert [heading for heading, _ in key_help.fleet(key_help.NOTHING)] == ["The list"]
    group = key_help.fleet(key_help.GROUP)
    assert [heading for heading, _ in group] == ["The group under the cursor", "The list"]
    assert dict(group[0][1]) == {"G": "Rename it", "d": "Delete it. Its environments stay."}
    assert dict(group[1][1])["n"] == "Create an environment, with this group chosen"
    asking = key_help.details(key_help.PERMISSION)
    assert [key for key, _ in asking[0][1]] == ["y", "a", "n"]
    # The overview's keys for a pull request's loose ends are only there with something on them.
    overview = key_help.details(key_help.OVERVIEW)
    assert [key for key, _ in overview[0][1]] == ["↑ ↓", "Enter", "i", "r", "u"]
    both = key_help.details(key_help.OVERVIEW, keys=("checks", "threads"))
    assert [key for key, _ in both[0][1]] == ["↑ ↓", "Enter", "a", "f", "i", "r", "u"]
    assert [key for key, _ in key_help.details(key_help.OVERVIEW, keys=["checks"])[0][1]][2] == "f"


async def asked(pilot: Pilot, key: str) -> ConfirmScreen:
    """Press `key`, and wait to be asked whether you meant it."""
    await pilot.press(key)
    await until(pilot, lambda: isinstance(pilot.app.screen, ConfirmScreen), "the question")
    confirm = pilot.app.screen
    assert isinstance(confirm, ConfirmScreen)
    return confirm


def test_s_stops_a_running_environment_once_youve_said_yes_and_starts_a_stopped_one_at_once(world):
    async def scenario(pilot: Pilot) -> None:
        confirm = await asked(pilot, "s")
        assert (confirm.question, confirm.caution, confirm.yes) == ("Stop sam/busy?", "", "Stop it")
        await pilot.press("n")
        await settle(pilot)
        assert world.calls == [] and isinstance(pilot.app.screen, FleetScreen)
        await asked(pilot, "s")
        await pilot.press("y")
        await settle(pilot)
        await pilot.press("down", "down")
        await pilot.press("s")  # starting loses nothing, so there's nothing to ask
        await settle(pilot)
        assert isinstance(pilot.app.screen, FleetScreen)
        assert world.calls == [
            ("environment", "stop", "1111-busy", "--dont-wait"),
            ("environment", "start", "3333-work", "--dont-wait"),
        ]
        assert "✓ Stopping sam/busy oo stop busy" in logged(pilot)
        assert "✓ Starting sam/work oo start work" in logged(pilot)

    drive(scenario)


def test_stopping_an_environment_with_a_session_going_takes_a_capital_y(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press("ctrl+backslash")
        confirm = await asked(pilot, "s")
        said = (
            "That ends its 1 Claude Code session. Its sessions are resumed when it's next running."
        )
        assert confirm.caution == said
        await pilot.press("y")
        await settle(pilot)
        assert world.calls == [] and pilot.app.screen is confirm
        await pilot.press("Y")
        await settle(pilot)
        assert world.calls == [("environment", "stop", "1111-busy", "--dont-wait")]

    drive(scenario)


def test_a_failure_goes_in_the_log_with_what_ona_said(world):
    world.fail["stop"] = "quota exceeded"

    async def scenario(pilot: Pilot) -> None:
        await asked(pilot, "s")
        await pilot.press("y")
        await settle(pilot)
        assert "✗ Ona couldn't stop sam/busy." in logged(pilot)
        assert "quota exceeded" in logged(pilot)

    drive(scenario)


def test_d_asks_before_deleting_and_mentions_work_left_behind(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down", "down", "d")
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen)
        assert confirm.question == "Delete sam/work?"
        assert confirm.caution == "1 uncommitted file would go with it."
        # With something to lose, it takes a capital Y: Enter and a plain y do nothing.
        await pilot.press("enter", "y")
        await settle(pilot)
        assert world.calls == [] and pilot.app.screen is confirm
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen)

        await pilot.press("d")
        await pilot.pause()
        await pilot.press("Y")
        await settle(pilot)
        assert world.calls == [("environment", "delete", "3333-work", "--dont-wait")]
        assert "✓ Deleting sam/work oo rm work" in logged(pilot)

    drive(scenario)


async def open_ssh(pilot: Pilot) -> TerminalScreen:
    await open_in(pilot, "t")
    await until(pilot, lambda: isinstance(pilot.app.screen, TerminalScreen), "the terminal")
    screen = pilot.app.screen
    assert isinstance(screen, TerminalScreen)
    return screen


def test_o_then_t_opens_ssh_in_a_terminal_over_the_list(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down")
        screen = await open_ssh(pilot)
        await until(pilot, lambda: "in 2222-idle" in screen.terminal.text, "the session")
        assert fleet(pilot) in pilot.app.screen_stack  # the list is still there underneath
        # Keys go to the session, not to the list's own bindings.
        await pilot.press(*"sdq", "enter")
        await until(pilot, lambda: "got:sdq" in screen.terminal.text, "the echo")
        assert world.calls == []
        # When the session ends, so does the terminal.
        await pilot.press(*"exit", "enter")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "it to close")
        assert oo(pilot).terminals == {}

    drive(scenario)


def test_a_hidden_ssh_session_keeps_running_to_come_back_to(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_ssh(pilot)
        await pilot.press(*"one", "enter")
        await until(pilot, lambda: "got:one" in screen.terminal.text, "the echo")
        await pilot.press("ctrl+backslash")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "it to hide")
        assert await open_ssh(pilot) is screen
        assert "got:one" in screen.terminal.text
        # Another environment gets a session of its own.
        await pilot.press("ctrl+backslash")
        await pilot.pause()
        await pilot.press("down")
        other = await open_ssh(pilot)
        assert other is not screen
        await until(pilot, lambda: "in 2222-idle" in other.terminal.text, "the other session")

    drive(scenario)


def test_an_ssh_session_that_ends_while_hidden_is_put_away(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_ssh(pilot)
        await until(pilot, lambda: "in 1111-busy" in screen.terminal.text, "the session")
        await pilot.press("ctrl+backslash")
        await pilot.pause()
        screen.terminal.send("exit\n")
        await until(pilot, lambda: oo(pilot).terminals == {}, "it to be put away")
        assert isinstance(pilot.app.screen, FleetScreen)

    drive(scenario)


def test_ssh_that_fails_straight_away_stays_up_to_be_read(world, monkeypatch):
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", "echo no such env; exit 3"])

    async def scenario(pilot: Pilot) -> None:
        screen = await open_ssh(pilot)
        await until(pilot, lambda: screen.terminal.code == 3, "it to fail")
        await pilot.pause()
        assert pilot.app.screen is screen
        assert "no such env" in screen.terminal.text
        assert "exit code 3" in shown(screen.query_one("#bar", Static))
        await pilot.press("x")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "it to close")

    drive(scenario)


def test_the_terminal_keeps_colour_and_knows_its_size(world, monkeypatch):
    script = "printf '\\033[31mred\\033[0m '; stty size; read x"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        screen = await open_ssh(pilot)
        terminal = screen.terminal
        await until(pilot, lambda: "red " in terminal.text, "the output")
        assert terminal.text == f"red {terminal.size.height} {terminal.size.width}"
        assert terminal.size.width > 80
        [red] = [segment for segment in terminal.render_line(0) if segment.text == "red"]
        assert red.style is not None and red.style.color is not None
        assert red.style.color.name == "red"

    drive(scenario)


def test_the_terminal_has_tab_stops_all_the_way_across(world, monkeypatch):
    script = "printf 'a\\t\\t\\t\\t\\t\\t\\t\\t\\t\\t\\tb'; read x"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        screen = await open_ssh(pilot)
        await until(pilot, lambda: "b" in screen.terminal.text, "the output")
        assert screen.terminal.text.index("b") == 88

    drive(scenario)


def test_a_full_screen_program_gets_a_page_of_its_own_and_gives_the_first_back(world, monkeypatch):
    script = (
        "echo before; printf '\\033[?1049h\\033[H'; echo FULL; read x; "
        "printf '\\033[?1049l'; echo after; read y"
    )
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: "FULL" in terminal.text, "the program")
        assert "before" not in terminal.text
        await pilot.press("enter")
        await until(pilot, lambda: "after" in terminal.text, "it to leave")
        assert terminal.text.split() == ["before", "after"]

    drive(scenario)


def test_the_terminal_carries_on_past_what_it_cant_make_sense_of(world, monkeypatch):
    # The first is what vim asks about the keyboard, which pyte takes for a colour and chokes on.
    script = "printf 'one \\033[?4mtwo \\033[?99999;1$ythree'; read x"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: "three" in terminal.text, "the rest")
        assert terminal.text.startswith("one two")

    drive(scenario)


def test_typed_keys_become_what_a_terminal_sends():
    assert typed("up", None) == "\x1b[A"
    assert typed("enter", "\r") == "\r"
    assert typed("a", "a") == "a"
    assert typed("ctrl+c", "\x03") == "\x03"
    assert typed("ctrl+c", None) == "\x03"
    assert typed("alt+b", None) == "\x1bb"
    assert typed("f20", None) == ""


def test_keys_typed_with_option_held_work_a_word_at_a_time():
    # Deleting a word, and moving by one, as a Mac's terminals send them.
    assert typed("alt+backspace", None) == "\x1b\x7f"
    assert typed("alt+left", None) == "\x1bb" and typed("alt+right", None) == "\x1bf"
    assert typed("alt+delete", None) == "\x1bd"
    # A terminal that has made option+arrow one of those already: Textual calls it ctrl+arrow.
    assert typed("ctrl+left", None) == "\x1bb" and typed("ctrl+right", None) == "\x1bf"
    # With alt held it's the letter after an escape, whether or not the letter came too.
    assert typed("alt+d", "d") == "\x1bd"
    assert typed("alt+full_stop", None) == "\x1b."
    assert typed("alt+enter", None) == "\x1b\r" and typed("shift+enter", None) == "\x1b\r"
    assert typed("alt+ctrl+c", None) == "\x1b\x03"
    # Other keys with something held are said as xterm says them.
    assert typed("alt+up", None) == "\x1b[1;3A" and typed("ctrl+up", None) == "\x1b[1;5A"
    assert typed("shift+left", None) == "\x1b[1;2D"
    assert typed("alt+shift+left", None) == "\x1b[1;4D"
    assert typed("ctrl+shift+end", None) == "\x1b[1;6F"
    assert typed("shift+delete", None) == "\x1b[3;2~" and typed("ctrl+f5", None) == "\x1b[15;5~"
    assert typed("shift+f1", None) == "\x1b[1;2P"
    # Nothing can be said for a key held that a terminal has no word for.
    assert typed("super+c", None) == ""


def test_o_asks_where_to_open_an_environment_and_takes_a_key_or_the_cursor(world, monkeypatch):
    monkeypatch.setenv("OO_EDITOR", "cursor")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("o")
        await until(pilot, lambda: isinstance(pilot.app.screen, OpenScreen), "where to open it")
        asked = pilot.app.screen
        assert isinstance(asked, OpenScreen)
        assert shown(asked.query_one(".title", Label)) == "Open sam/busy"
        places = asked.query_one(OptionList)
        listed = [str(places.get_option_at_index(i).prompt) for i in range(places.option_count)]
        assert listed == [
            "o    A new Claude Code session, here in oo ui",
            "c    The Claude desktop app",
            "t    A terminal, over SSH",
            "e    Your editor",
            "p g  Its pull request on GitHub, #7",
            "j    Its ticket  its branch isn't named for one",
        ]
        # Escape leaves it be, and so does q.
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen)
        await pilot.press("o", "q")
        await settle(pilot)
        assert isinstance(pilot.app.screen, FleetScreen) and world.calls == []
        # The cursor starts on the first, and Enter opens the one it's on.
        await pilot.press("o", "down", "down", "down", "enter")
        await settle(pilot)
        assert world.calls == [
            ("environment", "open", "1111-busy", "--start", "--editor", "cursor")
        ]
        # Its key does the same.
        await open_in(pilot, "e")
        await settle(pilot)
        assert len(world.calls) == 2

    drive(scenario)


def test_o_then_c_opens_the_environment_in_the_claude_app(world):
    async def scenario(pilot: Pilot) -> None:
        await open_in(pilot, "c")
        await settle(pilot)
        assert world.opened == [
            claude.link("1111-busy", "/workspaces/widgets", host="1111-busy.claude.oo")
        ]
        assert "✓ Opened sam/busy in the Claude app oo claude busy" in logged(pilot)

    drive(scenario)


def test_the_claude_app_starts_a_stopped_environment_first(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down", "down")
        await open_in(pilot, "c")
        await settle(pilot)
        assert world.calls == [("environment", "start", "3333-work")]
        assert len(world.opened) == 1

    drive(scenario)


def test_o_twice_opens_claude_code_in_a_new_session_from_the_list(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("o", "o")
        await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab_names(screen)[:2] == ["Overview", "Claude 1"]
        assert pilot.app.focused is tab.terminal

    drive(scenario)


def test_o_then_p_or_g_opens_the_pull_request_unless_there_isnt_one(world):
    async def scenario(pilot: Pilot) -> None:
        await open_in(pilot, "p")
        await open_in(pilot, "g")
        assert world.opened == [PR_URL, PR_URL]
        # One without a pull request says so where it would be, and can't be chosen.
        await pilot.press("down")
        await open_in(pilot, "p")
        asked = pilot.app.screen
        assert isinstance(asked, OpenScreen)
        assert asked.missing[OpenScreen.PULL] == "it has none"
        assert asked.query_one(OptionList).get_option(OpenScreen.PULL).disabled
        await pilot.press("g")
        await pilot.pause()
        assert pilot.app.screen is asked and len(world.opened) == 2

    drive(scenario)


async def signed_in(pilot: Pilot, world: World, count: int) -> None:
    """Wait for the keeper, which works to its own clock, to have signed bk in `count` times."""
    await until(pilot, lambda: len(world.signed_in) >= count, f"{count} sign-ins")
    await pilot.pause()


def test_keeps_bk_signed_in_on_what_runs_and_says_so(world, bk_on):
    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        assert world.signed_in == [("1111-busy", "tok-1"), ("2222-idle", "tok-1")]
        await until(pilot, lambda: "Signed bk in on" in logged(pilot), "the log")
        refresh = f"will auto-refresh at {NOW + timedelta(minutes=50):%H:%M} UTC"
        assert f"✓ Signed bk in on sam/busy and sam/idle {refresh}" in logged(pilot)
        # An environment that starts running gets the token on the next look.
        world.envs[2] = Env.from_json(raw_env("3333-work", "sam/work", "running", active=ago()))
        fleet(pilot).reload()
        await signed_in(pilot, world, 3)
        assert world.signed_in[2:] == [("3333-work", "tok-1")]

    drive(scenario)


def test_says_when_the_token_was_renewed(world, monkeypatch, bk_on):
    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        fresh = Login("tok-2", "acme", NOW + timedelta(hours=2))
        monkeypatch.setattr(buildkite, "login", lambda: fresh)
        fleet(pilot).keeper._login = Login("tok-1", "acme", NOW - timedelta(seconds=1))
        fleet(pilot).reload()
        await signed_in(pilot, world, 4)
        assert world.signed_in[2:] == [("1111-busy", "tok-2"), ("2222-idle", "tok-2")]
        await until(pilot, lambda: "Renewed" in logged(pilot), "the log")
        assert "✓ Renewed your Buildkite token in sam/busy and sam/idle" in logged(pilot)

    drive(scenario)


def test_the_keeper_never_waits_on_the_screen(world, monkeypatch, bk_on):
    """Whatever has the screen tied up, the token is still renewed when it runs out."""
    monkeypatch.setattr(tui, "KEEP_EVERY", 0.02)
    during: list[int] = []

    def stuck(self):
        # The app's own thread stays in here until the keeper has done its work, or 5 seconds.
        fresh = Login("tok-2", "acme", NOW + timedelta(hours=2))
        monkeypatch.setattr(buildkite, "login", lambda: fresh)
        self.keeper._login = Login("tok-1", "acme", NOW - timedelta(seconds=1))
        deadline = time.monotonic() + 5
        while len(world.signed_in) < 4 and time.monotonic() < deadline:
            time.sleep(0.01)
        during.append(len(world.signed_in))

    monkeypatch.setattr(FleetScreen, "action_log", stuck)

    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        await pilot.press("L")
        assert during == [4]
        assert world.signed_in[2:] == [("1111-busy", "tok-2"), ("2222-idle", "tok-2")]
        # What it did while the screen was away shows up once the screen is back.
        await until(pilot, lambda: "Renewed" in logged(pilot), "the log")

    drive(scenario)


def test_the_keeper_asks_ona_itself_once_the_list_on_screen_is_stale(world, monkeypatch, bk_on):
    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        # Something starts running, and the screen hasn't heard: its list is from long ago.
        world.envs[2] = Env.from_json(raw_env("3333-work", "sam/work", "running", active=ago()))
        fleet(pilot)._listed -= tui.STALE_AFTER + 1
        fleet(pilot)._nudge.set()
        await signed_in(pilot, world, 3)
        assert world.signed_in[2:] == [("3333-work", "tok-1")]
        assert [row[2] for row in rows(pilot)][2] == "○ stopped"

    drive(scenario)


def test_bk_is_left_alone_until_you_turn_that_on_in_the_settings(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        assert world.signed_in == []
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        box = settings.query_one("#keep-bk", Checkbox)
        assert box.value is False
        box.value = True
        settings.query_one("#save", Button).press()
        await signed_in(pilot, world, 2)
        assert world.signed_in == [("1111-busy", "tok-1"), ("2222-idle", "tok-1")]
        assert "Keeping bk signed in on what's running" in logged(pilot)
        assert json.loads((tmp_path / "prompts" / "settings.json").read_text()) == {
            "keep_bk": True,
            "follow": True,
            "threads": "new",
            "blocking": ["branch-freshness"],
            "claude_args": "",
            "ticket_url": "",
            "messages": True,
            "zippy": "",
            "auto_update": False,
            "update_method": "merge",
            "max_updates": 5,
        }
        # And off again: nothing more is copied anywhere.
        await pilot.press("comma")
        await pilot.pause()
        pilot.app.screen.query_one("#keep-bk", Checkbox).value = False
        pilot.app.screen.query_one("#save", Button).press()
        await pilot.pause()
        world.envs[2] = Env.from_json(raw_env("3333-work", "sam/work", "running", active=ago()))
        fleet(pilot).reload()
        await settle(pilot)
        assert len(world.signed_in) == 2 and "No longer keeping bk signed in" in logged(pilot)

    drive(scenario)


def test_the_setting_is_remembered_by_the_next_oo(world, bk_on):
    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        await pilot.press("comma")
        await pilot.pause()
        assert pilot.app.screen.query_one("#keep-bk", Checkbox).value is True
        await pilot.press("escape")

    drive(scenario)


def test_an_environment_without_bk_is_only_mentioned_once(world, monkeypatch, bk_on):
    tried: list[str] = []

    def sign_in(env_id, login):
        tried.append(env_id)
        raise ssh.SshError("bk wouldn't sign in there.", hint="bk isn't installed there.")

    monkeypatch.setattr(buildkite, "sign_in", sign_in)

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: len(tried) == 2, "the first try")
        await until(pilot, lambda: "sam/idle" in logged(pilot), "the log")
        # Another go at the same two, as a renewed token would bring.
        fleet(pilot).keeper._refused.clear()
        fleet(pilot)._nudge.set()
        await until(pilot, lambda: len(tried) == 4, "the second try")
        await pilot.pause()
        assert logged(pilot).count("Couldn't sign bk in on sam/busy.") == 1
        assert "bk isn't installed there." in logged(pilot)

    drive(scenario)


def test_a_bug_in_the_keeper_is_said_rather_than_swallowed(world, monkeypatch, bk_on):
    def sign_in(env_id, login):
        raise ZeroDivisionError("oops")

    monkeypatch.setattr(buildkite, "sign_in", sign_in)

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: "Not keeping bk signed in" in logged(pilot), "the log")
        assert "ZeroDivisionError" in logged(pilot)

    drive(scenario)


async def open_form(pilot: Pilot) -> NewScreen:
    await pilot.press("n")
    await until(pilot, lambda: isinstance(pilot.app.screen, NewScreen), "the form")
    form = pilot.app.screen
    assert isinstance(form, NewScreen)
    await until(pilot, lambda: not form.query_one("#class", Select).is_blank(), "the choices")
    return form


def test_the_form_starts_with_what_oo_new_would_pick(world, monkeypatch):
    monkeypatch.setenv("OO_PESTERCHUM", "1")

    async def scenario(pilot: Pilot) -> None:
        form = await open_form(pilot)
        assert form.query_one("#project", Select).value == "p-1"
        assert form.query_one("#class", Select).value == "c-fr"
        assert form.query_one("#pesterchum", Checkbox).value is True
        assert form.query_one("#gh-hosts", Checkbox).value is False
        assert form.query_one("#trust", Checkbox).value is False
        assert form.query_one("#oo", Checkbox).value is True
        assert pilot.app.focused is form.query_one("#name", Input)
        # Another project offers its own classes.
        form.query_one("#project", Select).value = "p-2"
        await pilot.pause()
        assert form.query_one("#class", Select).value == "c-tk"

    drive(scenario)


def test_the_form_creates_an_environment_the_way_oo_new_does(world):
    async def scenario(pilot: Pilot) -> None:
        await open_form(pilot)
        await pilot.press(*"demo", "tab", *"sam/fde-9", "enter")
        await settle(pilot)
        assert isinstance(pilot.app.screen, FleetScreen)
        where = ("--timeout", "600", "--working-dir", "/workspaces/widgets", "--")
        assert world.calls == [
            ("environment", "create", "p-1", "--class-id", "c-fr", "--name", "demo"),
            ("environment", "exec", "9999-new", *where, "git pull origin main"),
            # oo goes in unless you untick it, for the sessions there to reach the others.
            ("environment", "exec", "9999-new", *where, cli.INSTALL_OO),
            ("environment", "exec", "9999-new", *where, cli.check_out_script("sam/fde-9")),
        ]
        said = logged(pilot)
        assert "→ Creating an environment from Widgets · m7i.xlarge in Frankfurt" in said
        assert "✓ Created main in 3s" in said
        assert "✓ Ran git pull origin main in 2s" in said
        assert "✓ Checked out sam/fde-9" in said
        assert "main" in [row[1] for row in rows(pilot)]

    drive(scenario)


def test_one_made_from_a_groups_heading_goes_in_that_group(world, tmp_path):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("up")
        assert fleet(pilot).selected_group == "Inventory"
        form = await open_form(pilot)
        assert shown(form.query_one(".title", Label)) == "New environment"
        assert form.query_one("#group", Select).value == "Inventory"
        await pilot.press("enter")
        await settle(pilot)
        assert branches(pilot)[:3] == ["Inventory  2", "├─ main", "└─ sam/idle"]
        # Ona is given its group with its name, so it's in it from the moment it exists.
        assert world.calls[0][:2] == ("environment", "create")
        assert world.calls[0][-2:] == ("--name", "Inventory /")
        assert world.envs[-1].group == "Inventory"

    drive(scenario)


def slow_to_create(world, monkeypatch) -> threading.Event:
    """Have Ona list the new one as soon as it's asked to create it, and only answer once
    let go."""
    done = threading.Event()

    def quietly(*args, failed, on_tick=None):
        answer = world.quietly(*args, failed=failed)
        if args[:2] == ("environment", "create"):
            done.wait(10)
        return answer

    monkeypatch.setattr(ona, "quietly", quietly)
    return done


def test_one_ona_is_still_making_is_under_its_group_already(world, monkeypatch):
    grouped(world, "Inventory", "2222-idle")
    done = slow_to_create(world, monkeypatch)

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("up")
        await open_form(pilot)
        await pilot.press("enter")
        await until(pilot, lambda: world.calls, "Ona to be asked")
        # Ona lists it long before it's done making it, and it's never under No group.
        await pilot.press("r")
        await until(pilot, lambda: "├─ main" in branches(pilot), "it to be listed")
        assert branches(pilot)[:4] == ["Inventory  2", "├─ main", "└─ sam/idle", "No group  3"]
        done.set()
        await settle(pilot)
        assert branches(pilot)[:4] == ["Inventory  2", "├─ main", "└─ sam/idle", "No group  3"]

    drive(scenario)


def test_one_made_from_an_environment_in_a_group_starts_on_its_group(world, tmp_path):
    grouped(world, "Inventory", "2222-idle")
    grouped(world, "Stock [wip]", "4444-done")

    async def scenario(pilot: Pilot) -> None:
        assert chosen(pilot) == "2222-idle"  # on an environment in the group, not its heading
        form = await open_form(pilot)
        select = form.query_one("#group", Select)
        assert select.value == "Inventory"
        # Every group of yours is there to choose, A to Z, after no group at all.
        offered = [(str(prompt), value) for prompt, value in select._options]
        assert offered == [("No group", ""), ("Inventory",) * 2, ("Stock [wip]",) * 2]
        await pilot.press("enter")
        await settle(pilot)
        assert branches(pilot)[:3] == ["Inventory  2", "├─ main", "└─ sam/idle"]

    drive(scenario)


def test_the_form_says_which_group_it_goes_in(world, tmp_path):
    grouped(world, "Inventory", "2222-idle")
    grouped(world, "Stock [wip]", "4444-done")

    async def scenario(pilot: Pilot) -> None:
        form = await open_form(pilot)
        form.query_one("#group", Select).value = "Stock [wip]"  # not the one it started on
        await pilot.press("enter")
        await settle(pilot)
        stock = ["Stock [wip]  2", "├─ main", "└─ sam/wrapped"]
        assert branches(pilot)[:5] == ["Inventory  1", "└─ sam/idle", *stock]

    drive(scenario)


def test_one_made_with_no_group_chosen_goes_in_none(world, tmp_path):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("up")  # on the group's heading, so that's what the form starts on
        form = await open_form(pilot)
        form.query_one("#group", Select).value = ""
        await pilot.press("enter")
        await settle(pilot)
        assert branches(pilot)[:4] == ["Inventory  1", "└─ sam/idle", "No group  4", "├─ main"]
        assert "--name" not in world.calls[0]

    drive(scenario)


def test_one_made_from_an_environment_in_no_group_starts_on_none(world, tmp_path):
    grouped(world, "Inventory", "2222-idle")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down", "down")  # past the heading for what's in no group
        assert fleet(pilot).groups.of.get(chosen(pilot)) is None
        form = await open_form(pilot)
        assert form.query_one("#group", Select).value == ""

    drive(scenario)


def test_the_form_asks_for_no_group_when_you_have_none(world):
    async def scenario(pilot: Pilot) -> None:
        form = await open_form(pilot)
        assert not form.query("#group")

    drive(scenario)


def test_the_form_wont_take_a_branch_git_would_misread(world):
    async def scenario(pilot: Pilot) -> None:
        form = await open_form(pilot)
        form.query_one("#branch", Input).value = "-oops"
        await pilot.press("enter")
        await pilot.pause()
        assert pilot.app.screen is form
        assert "doesn't start with a hyphen" in shown(form.query_one("#problem", Static))
        await pilot.press("escape")
        await settle(pilot)
        assert world.calls == []

    drive(scenario)


class Lines:
    """A Say that just keeps what it was told."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def ok(self, message, note=""):
        self.said.append(f"ok: {message}")

    def warn(self, message, detail=None):
        self.said.append(f"warn: {message}")

    def fail(self, message, detail=None):
        self.said.append(f"fail: {message}")

    def doing(self, message, seconds=None):
        pass


def test_create_leaves_the_branch_alone_when_the_pull_fails(world):
    world.fail["git pull"] = "could not resolve host"
    say = Lines()
    env = ops.create(ops.NewRequest(project=WIDGETS, branch="sam/fde-9", pesterchum=True), say)
    assert env.id == "9999-new"
    assert [call[-1] for call in world.calls[1:]] == [cli.PULL, cli.INSTALL_PESTERCHUM]
    assert say.said == [
        "ok: Created main",
        "warn: git pull origin main failed in the environment.",
        "ok: Installed pesterchum",
        "warn: Left it on the default branch rather than checking out sam/fde-9.",
    ]


def test_create_has_claude_code_trust_the_repo_when_asked(world):
    say = Lines()
    ops.create(ops.NewRequest(project=WIDGETS, trust=True), say)
    assert [call[-1] for call in world.calls[1:]] == [cli.PULL, cli.TRUST]
    assert say.said[-1] == "ok: Had Claude Code trust the repo"


def test_create_says_when_it_started_the_branch_itself(world, monkeypatch):
    def quietly(*args, failed, on_tick=None):
        took, _ = world.quietly(*args, failed=failed)
        return took, cli.NEW_BRANCH if "switch -c" in args[-1] else _

    monkeypatch.setattr(ona, "quietly", quietly)
    say = Lines()
    ops.create(ops.NewRequest(project=WIDGETS, env_class=TOKYO, branch="sam/fde-9"), say)
    assert world.calls[0] == ("environment", "create", "p-1", "--class-id", "c-tk")
    assert say.said[-1] == "ok: Started sam/fde-9 as a new branch"


def test_create_fails_when_it_cant_tell_which_environment_is_new(world, monkeypatch):
    monkeypatch.setattr(ona, "quietly", lambda *args, failed, on_tick=None: (1.0, ""))
    with pytest.raises(ops.Failed, match="can't tell which"):
        ops.create(ops.NewRequest(project=WIDGETS), Lines())


@pytest.fixture
def library(world, tmp_path, monkeypatch):
    """A prompt library with three prompts in it, and a clipboard to copy them to."""
    folder = tmp_path / "prompts"
    (folder / "review").mkdir(parents=True)
    (folder / "review" / "pr.md").write_text(
        "---\ntitle: Review a pull request\ndescription: read the diff\n---\n"
        "Review {{pr}} on {{branch}}. Focus on {{focus=tests}}."
    )
    (folder / "fix-ci.md").write_text("# Fix the build\n\nFix the build for {{branch}}.")
    (folder / "standup.txt").write_text("What changed since yesterday?")
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))
    return copied


async def open_library(pilot: Pilot) -> LibraryScreen:
    await pilot.press("l")
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, LibraryScreen)
    return screen


def titles(screen: LibraryScreen) -> list[str]:
    """What's listed, by name, without the headings they're under."""
    names = screen.query_one("#names", OptionList)
    listed = [names.get_option_at_index(i) for i in range(names.option_count)]
    return [str(option.id) for option in listed if not option.disabled]


def headings(screen: LibraryScreen) -> list[str]:
    names = screen.query_one("#names", OptionList)
    listed = [names.get_option_at_index(i) for i in range(names.option_count)]
    return [str(option.prompt) for option in listed if option.disabled]


def test_the_library_lists_your_prompts_and_narrows_as_you_type(library):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        assert titles(screen) == ["fix-ci", "review/pr", "standup"]
        assert headings(screen) == ["Prompts"]  # there's no swarm to have a list of
        assert "Fix the build for {{branch}}." in shown(screen.query_one("#body", Static))
        assert "Sent to a Claude Code session, on Opus at high effort." in shown(
            screen.query_one("#facts", Static)
        )
        await pilot.press("down")
        assert "Review {{pr}}" in shown(screen.query_one("#body", Static))
        await pilot.press(*"diff")
        assert titles(screen) == ["review/pr"]
        await pilot.press("escape")
        assert isinstance(pilot.app.screen, FleetScreen)

    drive(scenario)


def test_an_empty_library_offers_to_start_one(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        assert screen.query_one("#none").display and not screen.query_one("#shelves").display
        offered = [str(b.label) for b in screen.query("#none Button").results(Button)]
        assert offered == ["New prompt", "New swarm", "Add a few to start from"]
        assert screen.focused is screen.query_one("#new-prompt")
        keys = shown(screen.query_one(".keys", Static))
        assert keys == "ctrl+n new prompt  ·  ctrl+g new swarm  ·  esc close"
        # Either can be started from here, by its button.
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(pilot.app.screen, PromptScreen)
        await pilot.press("escape")
        screen.query_one("#new-swarm", Button).press()
        await pilot.pause()
        assert isinstance(pilot.app.screen, SwarmScreen)
        await pilot.press("escape")
        await pilot.pause()
        # Or a few can be put there to start from: prompts in one list, swarms in another.
        screen.query_one("#starters", Button).press()
        await pilot.pause()
        assert not screen.query_one("#none").display
        assert headings(screen) == ["Prompts", "Swarms"]
        assert titles(screen) == [
            "address-threads", "check-ticket", "fix-checks", "review-pr", "whats-changed",
            "self-review",
        ]  # fmt: skip
        assert screen.focused is screen.query_one("#filter")
        assert len(list((tmp_path / "prompts").glob("*.md"))) == 6
        await pilot.press("escape")

    drive(scenario)


def test_blanks_start_with_what_oo_knows_and_what_you_fill_in_is_copied(library):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"review", "enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        fields = list(fill.query(".blank").results(Input))
        assert [f.value for f in fields] == ["#7", "sam/busy", "tests"]
        assert shown(fill.query_one("#body", Static)) == "Review #7 on sam/busy. Focus on tests."
        fields[2].value = "types"
        await pilot.pause()
        assert shown(fill.query_one("#body", Static)).endswith("Focus on types.")
        fill.query_one("#copy", Button).press()
        await settle(pilot)
        assert library == ["Review #7 on sam/busy. Focus on types."]
        assert isinstance(pilot.app.screen, FleetScreen)

    drive(scenario)


def test_a_blanks_name_is_on_one_line_however_long_and_apart_from_its_field(library, tmp_path):
    (tmp_path / "prompts" / "ticket.md").write_text("Implement {{ticket_number}} on {{branch}}.")

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"ticket", "enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        names = list(fill.query(".row .name").results(Label))
        fields = list(fill.query(".row Input, .row Select").results())
        assert [shown(name) for name in names] == ["ticket_number", "branch", "Model", "Effort"]
        # One column for the names, as wide as the longest and the room after it.
        assert {name.region.height for name in names} == {1}
        assert {name.region.width for name in names} == {len("ticket_number") + FillScreen.GAP}
        assert {name.content_region.width for name in names} == {len("ticket_number")}
        assert {field.region.x for field in fields} == {names[0].region.right}
        # And what's typed is in a well, a different shade from the box it's in.
        assert fields[0].styles.background != fill.query_one(".box").styles.background

    drive(scenario)


def test_a_prompt_can_be_typed_into_a_new_session_in_the_claude_app(library, world):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#desktop", Button).press()
        await settle(pilot)
        assert world.opened == [
            claude.link(
                "1111-busy",
                "/workspaces/widgets",
                host="1111-busy.claude.oo",
                prompt="What changed since yesterday?",
            )
        ]
        assert "with your prompt typed in, ready to send" in logged(pilot)
        assert library == []

    drive(scenario)


def test_a_prompt_too_long_for_a_link_goes_on_the_clipboard_instead(library, world, tmp_path):
    long = "x" * (claude.MAX_PROMPT + 1)
    (tmp_path / "prompts" / "standup.txt").write_text(long)

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#desktop", Button).press()
        await settle(pilot)
        assert "q=" not in world.opened[0]
        assert library == [long]

    drive(scenario)


def test_without_an_environment_a_prompt_can_only_be_copied(library, world):
    world.envs.clear()

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        assert [b.id for b in pilot.app.screen.query(Button)] == ["copy"]
        assert world.sessions == []

    drive(scenario)


async def writing(pilot: Pilot, key: str, kind: type = PromptScreen):
    """Press one of the library's keys for writing, and wait for somewhere to write."""
    await pilot.press(key)
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, kind)
    return screen


def field(screen, name: str) -> Input:
    return screen.query_one(f"#{name}", Input)


def area(screen, name: str) -> TextArea:
    return screen.query_one(f"#{name}", TextArea)


def test_a_prompt_can_be_written_where_there_were_none(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        library = await open_library(pilot)
        write = await writing(pilot, "ctrl+n")
        assert write.focused is field(write, "name")
        await pilot.press(*"review/pr", "enter", *"Review", "enter", *"diff", "enter")
        area(write, "text").text = "Review {{pr}} on {{branch}}.\nFocus on {{focus=tests}}."
        await pilot.pause()
        reads = shown(write.query_one("#reads", Static))
        assert "review/pr.md. A prompt. Blanks: pr, branch, focus=tests." in reads
        assert "oo fills in pr and branch from the environment." in reads
        # Where it's sent is yours to say, and it isn't saved until you have. Opus runs it
        # at high effort unless you say otherwise, and more arguments are out of the way
        # until wanted.
        sends = write.query_one("#send", Select)
        assert sends.is_blank() and write.query_one("#model", Select).value == "opus"
        assert write.query_one("#effort", Select).value == "high"
        assert not write.query_one("#more").display
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert shown(write.query_one("#problem", Static)) == "Choose where it's sent."
        sends.value = "background"
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
        # Back in the library, which now has it, under the cursor and ready to use.
        assert pilot.app.screen is library
        assert titles(library) == ["review/pr"]
        assert not library.query_one("#none").display
        assert library.focused is field(library, "filter")
        assert "review/pr.md" in shown(library.query_one("#facts", Static))
        assert "ctrl+e change it" in shown(library.query_one(".keys", Static))
        assert (tmp_path / "prompts" / "review" / "pr.md").read_text() == (
            "---\ntitle: Review\ndescription: diff\nsend: background\nmodel: opus\n"
            "effort: high\n---\n"
            "Review {{pr}} on {{branch}}.\nFocus on {{focus=tests}}.\n"
        )
        await pilot.press("enter")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FillScreen)

    drive(scenario)


def test_a_blank_goes_in_where_the_cursor_is_and_arguments_come_out_when_wanted(world):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        write = await writing(pilot, "ctrl+n")
        text = area(write, "text")
        text.focus()
        await pilot.press(*"Review", "space", "ctrl+f", *"branch")
        assert text.text == "Review {{branch}}"  # its name was picked out, to type over
        assert "ctrl+o arguments" in shown(write.query_one(".keys", Static))
        await pilot.press("ctrl+o", *"--verbose")
        assert write.query_one("#more").display and field(write, "args").value == "--verbose"
        assert "ctrl+o" not in shown(write.query_one(".keys", Static))

    drive(scenario)


SWARM = (
    "---\nsend: background\nmodel: sonnet\neffort: low\n---\nReview {{branch}}.\n\n"
    "## agent: bugs\nLook for bugs.\n\n## agent: tests x2\nLook for missing tests.\n\n"
    "## then\nMerge them.\n"
)


def agents_listed(screen: SwarmScreen) -> list[str]:
    listed = screen.query_one("#agents", OptionList)
    return [str(listed.get_option_at_index(i).prompt) for i in range(listed.option_count)]


def test_a_swarm_is_put_together_from_its_job_its_agents_and_whats_then(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        library = await open_library(pilot)
        swarm = await writing(pilot, "ctrl+g", SwarmScreen)
        assert shown(swarm.query_one(".title", Static)) == "A new swarm"
        assert agents_listed(swarm) == ["agent 1"]  # it starts with one, to say something about
        field(swarm, "name").value = "self-review"
        swarm.query_one("#send", Select).value = "background"
        swarm.query_one("#model", Select).value = "sonnet"
        swarm.query_one("#effort", Select).value = "low"
        area(swarm, "job").text = "Review {{branch}}."
        field(swarm, "agent-name").value = "bugs"
        area(swarm, "agent-body").text = "Look for bugs."
        await pilot.pause()
        assert agents_listed(swarm) == ["bugs  Look for bugs."]
        # Another agent comes with its name picked out, to type over.
        await pilot.press("ctrl+g", *"tests")
        field(swarm, "agent-copies").value = "2"
        area(swarm, "agent-body").text = "Look for missing tests."
        await pilot.pause()
        assert agents_listed(swarm) == [
            "bugs  Look for bugs.",
            "tests  x2  Look for missing tests.",
        ]
        reads = shown(swarm.query_one("#reads", Static))
        assert "A swarm of 3 agents: bugs, tests x2. Their answers go in a report." in reads
        assert "Blanks: branch." in reads
        # One with nothing to do can't be kept, and can be taken out again.
        await pilot.press("ctrl+g")
        await pilot.pause()
        assert agents_listed(swarm)[2:] == ["agent 3"]
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert shown(swarm.query_one("#problem", Static)) == "Say what agent 3 is for."
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert len(agents_listed(swarm)) == 2 and field(swarm, "agent-name").value == "tests"
        area(swarm, "then").text = "Merge them."
        await pilot.pause()
        assert "Then one more session is given their answers." in shown(
            swarm.query_one("#reads", Static)
        )
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert pilot.app.screen is library
        assert (tmp_path / "prompts" / "self-review.md").read_text() == SWARM
        assert headings(library) == ["Swarms"] and titles(library) == ["self-review"]
        assert "3 agents" in str(
            library.query_one("#names", OptionList).get_option("self-review").prompt
        )

    drive(scenario)


def test_changing_a_swarm_shows_each_agent_to_change_or_take_out(world, tmp_path):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "self-review.md").write_text(SWARM)

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        swarm = await writing(pilot, "ctrl+e", SwarmScreen)
        assert swarm.focused is area(swarm, "job")
        assert (area(swarm, "job").text, area(swarm, "then").text) == (
            "Review {{branch}}.", "Merge them.",
        )  # fmt: skip
        assert swarm.query_one("#send", Select).value == "background"
        assert swarm.query_one("#model", Select).value == "sonnet"
        assert swarm.query_one("#effort", Select).value == "low"
        assert agents_listed(swarm) == [
            "bugs  Look for bugs.",
            "tests  x2  Look for missing tests.",
        ]
        assert field(swarm, "agent-name").value == "bugs"
        # Nothing has changed yet, so there's nothing to lose by leaving.
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(pilot.app.screen, LibraryScreen)
        swarm = await writing(pilot, "ctrl+e", SwarmScreen)
        swarm.query_one("#agents", OptionList).highlighted = 1
        await pilot.pause()
        assert (field(swarm, "agent-name").value, field(swarm, "agent-copies").value) == (
            "tests", "2",
        )  # fmt: skip
        assert area(swarm, "agent-body").text == "Look for missing tests."
        field(swarm, "agent-copies").value = "1"
        await pilot.pause()
        swarm.query_one("#agents", OptionList).highlighted = 0
        await pilot.pause()
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert agents_listed(swarm) == ["tests  Look for missing tests."]
        await pilot.press("ctrl+r")  # the last one stays: a swarm needs an agent
        assert len(agents_listed(swarm)) == 1
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert (tmp_path / "prompts" / "self-review.md").read_text() == (
            "---\nsend: background\nmodel: sonnet\neffort: low\n---\nReview {{branch}}.\n\n"
            "## agent: tests\nLook for missing tests.\n\n## then\nMerge them.\n"
        )

    drive(scenario)


def test_an_agent_of_a_swarm_can_run_on_a_model_and_at_an_effort_of_its_own(world, tmp_path):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "self-review.md").write_text(SWARM)

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        swarm = await writing(pilot, "ctrl+e", SwarmScreen)
        model = swarm.query_one("#agent-model", Select)
        effort = swarm.query_one("#agent-effort", Select)
        own = swarm.query_one("#agent-own", Label)
        # One that doesn't say runs on what the swarm does.
        assert (model.value, effort.value, shown(own)) == ("sonnet", "low", "the swarm's")
        model.value = "haiku"
        await pilot.pause()
        assert shown(own) == "its own"
        assert agents_listed(swarm)[0] == "bugs  Haiku  Look for bugs."
        # Where the swarm goes the rest go with it, and that one stays put.
        swarm.query_one("#effort", Select).value = "max"
        await pilot.pause()
        assert (model.value, effort.value) == ("haiku", "max")
        swarm.query_one("#agents", OptionList).highlighted = 1
        await pilot.pause()
        assert (model.value, effort.value, shown(own)) == ("sonnet", "max", "the swarm's")
        effort.value = "xhigh"
        await pilot.pause()
        assert agents_listed(swarm)[1] == "tests  x2  extra high effort  Look for missing tests."
        reads = shown(swarm.query_one("#reads", Static))
        assert "A swarm of 3 agents: bugs on Haiku, tests x2 at extra high effort." in reads
        # Choosing what the swarm has makes it the swarm's again.
        effort.value = "max"
        await pilot.pause()
        assert shown(own) == "the swarm's" and agents_listed(swarm)[1].startswith("tests  x2  Look")
        effort.value = "xhigh"
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert (tmp_path / "prompts" / "self-review.md").read_text() == (
            "---\nsend: background\nmodel: sonnet\neffort: max\n---\nReview {{branch}}.\n\n"
            "## agent: bugs\nmodel: haiku\n\nLook for bugs.\n\n"
            "## agent: tests x2\neffort: xhigh\n\nLook for missing tests.\n\n"
            "## then\nMerge them.\n"
        )
        # Using it, what you choose for the once is for the rest: each keeps its own.
        await pilot.press("enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        assert shown(fill.query_one("#kept", Static)) == (
            "Whatever these say, bugs runs on Haiku, tests runs at extra high effort."
        )
        fill.query_one("#model", Select).value = "opus"
        await pilot.pause()
        fill.query_one("#background", Button).press()
        await until(pilot, lambda: len(world.sessions) >= 3, "the agents")
        assert sorted(s.extra for s in world.sessions[:3]) == [
            ["--model", "haiku", "--effort", "max"],
            ["--model", "opus", "--effort", "xhigh"],
            ["--model", "opus", "--effort", "xhigh"],
        ]

    drive(scenario)


def test_changing_a_prompt_can_move_it_and_say_how_its_run(library, tmp_path):
    folder = tmp_path / "prompts"
    (folder / "review" / "pr.md").write_text(
        "---\ntitle: Review a pull request\nowner: sam\nargs: --verbose\n---\nReview {{pr}}."
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        await pilot.press(*"pr")
        assert titles(screen) == ["review/pr"]
        write = await writing(pilot, "ctrl+e")
        assert shown(write.query_one(".title", Static)) == "Changing Review a pull request"
        assert write.focused is area(write, "text")
        assert [field(write, name).value for name in ("name", "title", "description", "args")] == [
            "review/pr", "Review a pull request", "", "--verbose",
        ]  # fmt: skip
        # One that has more arguments shows them. One that doesn't say where it's sent has
        # that to say before it's saved again.
        assert write.query_one("#more").display and write.query_one("#send", Select).is_blank()
        field(write, "name").value = "reviews/pull.txt"
        field(write, "description").value = "the whole diff"
        write.query_one("#send", Select).value = "desktop"
        write.query_one("#model", Select).value = "haiku"
        write.query_one("#effort", Select).value = "xhigh"
        area(write, "text").text = "Review {{pr}} closely."
        await pilot.pause()
        assert "reviews/pull.txt. A prompt." in shown(write.query_one("#reads", Static))
        await pilot.press("ctrl+s")
        await pilot.pause()
        # It's found again whatever had been typed, and what oo doesn't read is still there.
        assert pilot.app.screen is screen
        assert titles(screen) == ["fix-ci", "reviews/pull", "standup"]
        assert field(screen, "filter").value == ""
        assert screen.query_one("#names", OptionList).highlighted_option.id == "reviews/pull"
        facts = shown(screen.query_one("#facts", Static))
        assert "Sent to the Claude app, on Haiku at extra high effort." in facts
        assert "Claude Code is also given --verbose." in facts
        assert (folder / "reviews" / "pull.txt").read_text() == (
            "---\ntitle: Review a pull request\ndescription: the whole diff\nsend: desktop\n"
            "model: haiku\neffort: xhigh\nargs: --verbose\nowner: sam\n---\n"
            "Review {{pr}} closely.\n"
        )
        assert not (folder / "review").exists()

    drive(scenario)


def test_what_cant_be_saved_says_why_and_stays_to_be_put_right(library, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        write = await writing(pilot, "ctrl+n")
        write.query_one("#send", Select).value = "run"
        problem = write.query_one("#problem", Static)
        for name, text, args, why in (
            ("", "Go.", "", "It needs a name."),
            ("standup", "Go.", "", "There's already one called standup."),
            ("mine", "", "", "It has nothing in it to ask."),
            ("mine", "Go.", "--effort 'high", "Those arguments have a quote that's never closed."),
        ):
            field(write, "name").value = name
            field(write, "args").value = args
            area(write, "text").text = text
            await pilot.pause()
            assert shown(problem) == ""  # a change takes the last complaint away
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert pilot.app.screen is write and shown(problem) == why
        assert sorted(p.name for p in (tmp_path / "prompts").iterdir()) == [
            "fix-ci.md", "review", "standup.txt",
        ]  # fmt: skip

    drive(scenario)


def test_leaving_something_youve_changed_takes_a_capital_y(library, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        write = await writing(pilot, "ctrl+e")
        await pilot.press("escape")  # nothing changed, so there's nothing to ask
        await pilot.pause()
        assert pilot.app.screen is screen
        write = await writing(pilot, "ctrl+e")
        await pilot.press(*"More")
        await pilot.press("escape")
        await pilot.pause()
        assert isinstance(pilot.app.screen, ConfirmScreen)
        await pilot.press("n")
        await pilot.pause()
        assert pilot.app.screen is write
        write.query_one("#cancel", Button).press()
        await pilot.pause()
        await pilot.press("y")
        assert isinstance(pilot.app.screen, ConfirmScreen)
        await pilot.press("Y")
        await pilot.pause()
        assert pilot.app.screen is screen
        assert (tmp_path / "prompts" / "fix-ci.md").read_text().startswith("# Fix the build")

    drive(scenario)


def test_a_copy_starts_from_the_prompt_under_a_name_thats_free(library, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        await pilot.press(*"standup")
        write = await writing(pilot, "ctrl+y")
        assert shown(write.query_one(".title", Static)) == "A copy of standup"
        assert field(write, "name").value == "standup-copy.txt"
        assert area(write, "text").text == "What changed since yesterday?"
        write.query_one("#send", Select).value = "copy"
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert titles(screen) == ["standup", "standup-copy"]
        option = screen.query_one("#names", OptionList).highlighted_option
        assert option is not None and option.id == "standup-copy"
        folder = tmp_path / "prompts"
        assert (folder / "standup-copy.txt").read_text() == (
            "---\nsend: copy\nmodel: opus\neffort: high\n---\nWhat changed since yesterday?\n"
        )
        assert (folder / "standup.txt").read_text() == "What changed since yesterday?"

    drive(scenario)


def test_deleting_a_prompt_takes_a_capital_y_and_its_file(library, tmp_path):
    folder = tmp_path / "prompts"

    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        names = screen.query_one("#names", OptionList)
        await pilot.press("down", "ctrl+d")
        await pilot.pause()
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen)
        assert asked.question == "Delete Review a pull request from your library?"
        assert asked.caution == "Its file, review/pr.md, goes for good."
        await pilot.press("y", "n")
        await pilot.pause()
        assert (folder / "review" / "pr.md").exists() and len(titles(screen)) == 3
        await pilot.press("ctrl+d", "Y")
        await pilot.pause()
        assert not (folder / "review").exists()
        assert titles(screen) == ["fix-ci", "standup"]
        # The cursor stays where it was, on what has taken its place.
        option = names.highlighted_option
        assert option is not None and option.id == "standup"
        for _ in range(2):
            await pilot.press("ctrl+d")
            await pilot.pause()
            await pilot.press("Y")
            await pilot.pause()
        assert titles(screen) == [] and screen.query_one("#none").display
        assert list((tmp_path / "prompts").iterdir()) == []
        await pilot.press("ctrl+d", "ctrl+e", "ctrl+y")  # nothing there to do it to
        await pilot.pause()
        assert pilot.app.screen is screen

    drive(scenario)


def test_where_a_prompt_is_sent_comes_first_and_its_model_effort_and_arguments_reach_claude(
    library, world, tmp_path
):
    (tmp_path / "prompts" / "settings.json").write_text('{"claude_args": "--verbose"}')
    (tmp_path / "prompts" / "standup.txt").write_text(
        "---\nsend: desktop\nmodel: haiku\neffort: low\nargs: --permission-mode plan\n---\n"
        "What changed since yesterday?"
    )

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert isinstance(fill, FillScreen)
        buttons = list(fill.query(Button).results(Button))
        assert [b.id for b in buttons] == ["desktop", "background", "run", "copy"]
        assert [b.variant for b in buttons] == ["primary", "default", "default", "default"]
        assert fill.focused is buttons[0]
        # The model, its effort and what else Claude Code is given are yours to change for
        # the once.
        model, effort = fill.query_one("#model", Select), fill.query_one("#effort", Select)
        assert (model.value, effort.value) == ("haiku", "low")
        assert field(fill, "args").value == "--permission-mode plan"
        field(fill, "args").value = "--permission-mode 'pl"
        await pilot.pause()
        fill.query_one("#run", Button).press()
        await pilot.pause()
        assert pilot.app.screen is fill
        assert "never closed" in shown(fill.query_one("#problem", Static))
        field(fill, "args").value = "--permission-mode acceptEdits"
        model.value = "sonnet"
        effort.value = "max"
        await pilot.pause()
        assert shown(fill.query_one("#problem", Static)) == ""
        fill.query_one("#run", Button).press()
        await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        tab = await kept_tab(pilot, screen, "oo-1")
        # After the ones in your settings, which every session gets.
        given = "--verbose --model sonnet --effort max --permission-mode acceptEdits"
        assert f"claude oo-1: {given} What changed since yesterday?" in terminal_of(tab).text

    drive(scenario)


def test_a_prompt_with_no_more_arguments_shows_only_its_model_and_effort(library, world):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        fill = pilot.app.screen
        assert [str(b.label) for b in fill.query(Button).results(Button)] == [
            "Claude Code session", "Run in background", "Type into Claude app", "Copy",
        ]  # fmt: skip
        assert fill.query_one("#model", Select).value == "opus"
        assert fill.query_one("#effort", Select).value == "high"
        assert not fill.query("#args")

    drive(scenario)


async def results(pilot: Pilot) -> ResultsScreen:
    await pilot.press("b")
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, ResultsScreen)
    return screen


def test_a_prompt_sent_to_the_background_leaves_you_be_and_keeps_what_it_says(
    library, world, tmp_path
):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        nothing = await results(pilot)
        assert nothing.query_one("#none").display
        await pilot.press("escape")
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#background", Button).press()
        await until(pilot, lambda: world.sessions and world.sessions[0].sent, "it to start")
        await pilot.pause()
        # You're where you were, and the list says it's under way.
        assert isinstance(pilot.app.screen, FleetScreen)
        assert "Started standup in the background in sam/busy" in logged(pilot)
        assert world.sessions[0].sent == ["What changed since yesterday?"]
        assert world.sessions[0].extra == ["--model", "opus", "--effort", "high"]
        (ran,) = fleet(pilot).ran
        assert (ran.title, ran.env, ran.state) == ("standup", "sam/busy", "working")
        screen = await results(pilot)
        assert "» standup  sam/busy" in str(
            screen.query_one("#names", OptionList).get_option_at_index(0).prompt
        )
        assert "still working" in shown(screen.query_one("#facts", Static))
        # It's shown as done the moment it is, with what it said beside it.
        world.sessions[0].go.set()
        await until(pilot, lambda: ran.state == "done", "it to finish")
        await pilot.pause()
        assert "✓ standup" in str(
            screen.query_one("#names", OptionList).get_option_at_index(0).prompt
        )
        assert "Answer to: What changed since yesterday?" in text_of(screen, "#body")
        await pilot.press("u")
        assert library == ["Answer to: What changed since yesterday?"]
        kept = json.loads((tmp_path / "prompts" / "ran.json").read_text())["ran"]
        assert [(k["title"], k["state"], k["result"]) for k in kept] == [
            ("standup", "done", "Answer to: What changed since yesterday?")
        ]
        # Enter goes to it in its environment, where the agent that ran it still is.
        await pilot.press("enter")
        await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
        details = pilot.app.screen
        assert isinstance(details, DetailsScreen)
        await until(pilot, lambda: details.query_one(TabbedContent).active == "agent-1", "its tab")
        assert tab_names(details) == ["Overview", "standup"]
        await pilot.press("escape")
        screen = await results(pilot)
        await pilot.press("d")
        await pilot.pause()
        assert fleet(pilot).ran == [] and screen.query_one("#none").display
        assert json.loads((tmp_path / "prompts" / "ran.json").read_text()) == {"ran": []}

    drive(scenario)


def test_evidence_left_by_a_background_prompt_is_copied_here_and_kept_with_it(
    library, world, tmp_path, monkeypatch
):
    world.hold = True
    (tmp_path / "prompts" / "shots.md").write_text(
        "---\nsend: background\n---\nTake screenshots of {{branch}} into {{evidence}}."
    )
    fetched: list[tuple[str, str]] = []

    def fetch(env_id, folder, dest, timeout=300):
        fetched.append((env_id, folder))
        dest.mkdir(parents=True)
        (dest / "home.png").write_bytes(b"png")
        (dest / "report.md").write_text("| home | pass | home.png |")
        return True

    monkeypatch.setattr(ssh, "fetch", fetch)
    monkeypatch.setattr(ops, "ensure_ssh", lambda env_id: None)
    opened: list[Path] = []
    monkeypatch.setattr(results_module, "reveal", lambda folder: opened.append(folder) or True)

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"shots", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#background", Button).press()
        await until(pilot, lambda: world.sessions and world.sessions[0].sent, "it to start")
        (asked,) = world.sessions[0].sent
        folder = asked.removeprefix("Take screenshots of sam/busy into ").removesuffix(".")
        assert folder.startswith("/tmp/oo-evidence/")
        (ran,) = fleet(pilot).ran
        assert ran.evidence == folder
        screen = await results(pilot)
        assert "oo copies /tmp/oo-evidence/" in shown(screen.query_one("#facts", Static))
        assert "open its evidence" not in shown(screen.query_one(".keys", Static))
        # Once it's done, oo copies the folder here and says where it is.
        world.sessions[0].go.set()
        await until(pilot, lambda: bool(ran.kept), "the evidence to be copied")
        await pilot.pause()
        assert fetched == [("1111-busy", folder)]
        assert ran.kept.startswith(str(tmp_path / "prompts" / "evidence"))
        assert f"2 files in {ran.kept}" in shown(screen.query_one("#facts", Static))
        assert "o open its evidence" in shown(screen.query_one(".keys", Static))
        await pilot.press("o")
        assert opened == [Path(ran.kept)]
        kept = json.loads((tmp_path / "prompts" / "ran.json").read_text())["ran"]
        assert (kept[0]["evidence"], kept[0]["kept"]) == (folder, ran.kept)

    drive(scenario)


def test_a_background_prompt_without_an_evidence_folder_copies_nothing(library, world, monkeypatch):
    monkeypatch.setattr(ssh, "fetch", lambda *args, **kwargs: pytest.fail("copied evidence"))

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#background", Button).press()
        await until(pilot, lambda: fleet(pilot).ran, "it to start")
        (ran,) = fleet(pilot).ran
        await until(pilot, lambda: ran.state == "done", "it to finish")
        await pilot.pause()
        assert (ran.evidence, ran.kept) == ("", "")

    drive(scenario)


def test_what_an_earlier_oo_ran_is_still_there_to_read(world, tmp_path):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts" / "ran.json").write_text(
        json.dumps(
            {
                "ran": [
                    {"title": "Standup", "env": "sam/gone", "env_id": "0000-gone",
                     "started": ago(hours=2), "ended": ago(hours=1), "state": "done",
                     "result": "Nothing much."},
                    {"title": "Self-review", "env": "sam/busy", "env_id": "1111-busy",
                     "started": ago(minutes=30), "state": "working", "agents": 3},
                ]
            }
        )
    )  # fmt: skip

    async def scenario(pilot: Pilot) -> None:
        assert "b background" in shown(fleet(pilot).query_one("#hints", Static))
        screen = await results(pilot)
        listed = screen.query_one("#names", OptionList)
        said = [str(listed.get_option_at_index(i).prompt) for i in range(listed.option_count)]
        assert said == ["- Self-review  sam/busy", "✓ Standup  sam/gone"]  # newest first
        assert "3 agents · cut short when oo closed" in shown(screen.query_one("#facts", Static))
        await pilot.press("down")
        assert "finished 1h ago" in shown(screen.query_one("#facts", Static))
        assert "Nothing much." in text_of(screen, "#body")
        # Neither has anywhere to go to now.
        assert "go to it" not in shown(screen.query_one(".keys", Static))
        await pilot.press("enter")
        assert pilot.app.screen is screen

    drive(scenario)


async def open_details(pilot: Pilot, *moves: str) -> DetailsScreen:
    """Move the cursor, press Enter, and wait for the close-up to have asked what it asks."""
    await pilot.press(*moves, "enter")
    await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
    screen = pilot.app.screen
    assert isinstance(screen, DetailsScreen)
    await until(pilot, lambda: not screen._looking, "git and Claude")
    await pilot.pause()
    return screen


def keys(screen) -> str:
    """The keys named along the bottom of a screen."""
    return shown(screen.query_one("#hints", Static))


def text_of(screen, selector: str) -> str:
    """What a Static shows, whatever it was given to show."""
    console = Console(width=200, color_system=None)
    with console.capture() as capture:
        console.print(screen.query_one(selector, Static).content)
    return capture.get()


def said_in(pane: ClaudePane) -> str:
    """What's been said in a session so far."""
    return said(pane, ".talk")


def tab_names(screen: DetailsScreen) -> list[str]:
    # The first tab is named for the environment, and is "Overview" here.
    tabs = list(screen.query_one(Tabs).query(Tab).results(Tab))
    return ["Overview", *[str(tab.label) for tab in tabs][1:]]


def top(screen: DetailsScreen) -> str:
    """What the first tab is called: the environment."""
    return str(screen.query_one(TabbedContent).get_tab("overview").label)


def thread_rows(screen: DetailsScreen) -> list[str]:
    """Each unresolved thread listed in the overview, as it reads."""
    console = Console(width=200, color_system=None)
    said = []
    for row in screen.query(ThreadRow):
        with console.capture() as capture:
            console.print(row.content)
        said.append("\n".join(line.rstrip() for line in capture.get().rstrip().splitlines()))
    return said


def pane_of(screen: DetailsScreen, heading: str) -> ClaudePane:
    return next(pane for pane in screen.panes if pane.heading == heading)


async def answered(pilot: Pilot, *panes: ClaudePane) -> None:
    await until(pilot, lambda: all(p.turns and not p.busy for p in panes), "Claude to answer")
    await pilot.pause()


def test_enter_shows_an_environment_up_close(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert top(screen) == "sam/busy · running"
        # What it is, a line each, with what each line is lined up down the left.
        facts = text_of(screen, "#facts").splitlines()
        assert facts[:3] == [
            "Repository    widgets",
            "Branch        sam/busy",
            "Folder        /workspaces/widgets",
        ]
        assert f"Pull request  {PR_URL}  open" in facts and "ID            1111-busy" in facts
        found = text_of(screen, "#changes")
        assert "2 commits" in found and "1a2b3c4 add the export" in found
        assert "1 uncommitted" in found and "M a.py" in found and "a.py | 4 ++--" in found
        assert "It adds a billing export. (take 1)" in text_of(screen, "#summary")
        assert world.asked_git == ["1111-busy"]
        assert "+export" in world.summaries[0] and "Branch: sam/busy" in world.summaries[0]

    drive(scenario)


def test_the_summary_is_kept_and_rewritten_whenever_the_changes_move_on(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        assert await open_details(pilot) is screen
        # Coming back asks git again, which is quick, but Claude only if something's different.
        assert len(world.asked_git) == 2 and len(world.summaries) == 1
        assert "(take 1)" in text_of(screen, "#summary")

        world.changes = Changes(commits=("9z9z9z9 more",), diff="+more")
        await pilot.press("escape")
        await pilot.pause()
        await open_details(pilot)
        assert len(world.summaries) == 2 and "+more" in world.summaries[1]
        assert "(take 2)" in text_of(screen, "#summary")

        # r asks again whether or not anything's different.
        await pilot.press("r")
        await until(pilot, lambda: len(world.summaries) == 3, "the new summary")
        await until(pilot, lambda: not screen._looking, "it to finish")
        await pilot.pause()
        assert "(take 3)" in text_of(screen, "#summary")

    drive(scenario)


def test_the_last_summary_stays_up_while_the_next_is_written(world, monkeypatch):
    waiting = threading.Event()

    def generate(text, timeout=180):
        world.summaries.append(text)
        if len(world.summaries) > 1:
            waiting.wait(5)
        return f"Summary {len(world.summaries)}."

    monkeypatch.setattr(summary, "generate", generate)

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert "Summary 1." in text_of(screen, "#summary")
        # Ona notices a new commit while you're looking, and the list passes that on.
        world.changes = Changes(commits=("9z9z9z9 more",), diff="+more")
        world.envs[0] = Env.from_json(
            raw_env("1111-busy", "sam/busy", "running", active=ago(minutes=1), commit="c" * 40)
        )
        fleet(pilot).reload()
        await until(pilot, lambda: len(world.summaries) == 2, "Claude to be asked again")
        await pilot.pause()
        shown_now = text_of(screen, "#summary")
        assert "Summary 1." in shown_now and "Claude is writing it again" in shown_now
        waiting.set()
        await until(pilot, lambda: not screen._looking, "it to finish")
        await pilot.pause()
        assert "Summary 2." in text_of(screen, "#summary")
        assert "writing it again" not in text_of(screen, "#summary")

    drive(scenario)


def test_r_has_the_summary_rewritten_and_clears_the_last_one_meanwhile(world, monkeypatch):
    waiting = threading.Event()

    def generate(text, timeout=180):
        world.summaries.append(text)
        if len(world.summaries) > 1:
            waiting.wait(5)
        return f"Summary {len(world.summaries)}."

    monkeypatch.setattr(summary, "generate", generate)

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        # The bottom line says what r is for here, beyond looking at it all again.
        assert "r refresh, rewrite summary" in keys(screen)
        await pilot.press("r")
        await until(pilot, lambda: len(world.summaries) == 2, "Claude to be asked again")
        await pilot.pause()
        # The last one goes at once, so that it's plain it's being written again.
        shown_now = text_of(screen, "#summary")
        assert "Asking Claude…" in shown_now and "Summary 1." not in shown_now
        # Asking again while it's being written asks for nothing more: this is the one.
        await pilot.press("r")
        await pilot.pause()
        assert "Asking Claude…" in text_of(screen, "#summary")
        waiting.set()
        await until(pilot, lambda: not screen._looking, "it to finish")
        await pilot.pause()
        assert "Summary 2." in text_of(screen, "#summary")
        assert len(world.summaries) == 2

    drive(scenario)


def test_r_still_has_the_summary_rewritten_while_git_is_being_asked(world, monkeypatch):
    asking, waiting = threading.Event(), threading.Event()

    def fetch(env_id, checkout, timeout=60):
        world.asked_git.append(env_id)
        if len(world.asked_git) > 1:
            asking.set()
            waiting.wait(5)
        return world.changes

    monkeypatch.setattr(changes, "fetch", fetch)

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert len(world.summaries) == 1
        # Its time comes round, and oo looks again of its own accord: nothing's different, so
        # it wouldn't ask Claude. r is pressed while git has yet to answer.
        screen.look()
        await until(pilot, asking.is_set, "git to be asked")
        await pilot.press("r")
        await pilot.pause()
        # It's heard at once, before git has answered.
        shown_now = text_of(screen, "#summary")
        assert "Asking Claude…" in shown_now and "(take 1)" not in shown_now
        waiting.set()
        await until(pilot, lambda: not screen._looking, "it to finish")
        await pilot.pause()
        assert len(world.summaries) == 2 and "(take 2)" in text_of(screen, "#summary")
        # It was the look already under way that wrote it, with no other after it.
        assert len(world.asked_git) == 2

    drive(scenario)


def test_the_last_summary_comes_back_when_r_cant_reach_the_environment(world, monkeypatch):
    def fetch(env_id, checkout, timeout=60):
        world.asked_git.append(env_id)
        if len(world.asked_git) > 1:
            raise OnaError("the environment isn't answering")
        return world.changes

    monkeypatch.setattr(changes, "fetch", fetch)

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.press("r")
        await until(pilot, lambda: len(world.asked_git) == 2, "git to be asked again")
        await until(pilot, lambda: not screen._looking, "it to finish")
        await pilot.pause()
        assert "isn't answering" in text_of(screen, "#changes")
        assert "(take 1)" in text_of(screen, "#summary") and len(world.summaries) == 1

    drive(scenario)


def test_r_names_no_summary_to_rewrite_where_nothing_has_changed(world):
    world.changes = Changes()

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert "r refresh" in keys(screen) and "rewrite summary" not in keys(screen)
        await pilot.press("r")
        await until(pilot, lambda: len(world.asked_git) == 2, "git to be asked again")
        await until(pilot, lambda: not screen._looking, "it to finish")
        assert world.summaries == []

    drive(scenario)


def test_says_when_the_environment_has_what_the_remote_doesnt(world):
    async def scenario(pilot: Pilot) -> None:
        world.changes = Changes(commits=("1a2b3c4 one",), files=(" M a.py",), diff="+x", unpushed=2)
        screen = await open_details(pilot)
        # Worth knowing, but nothing to act on while it's running, so there's no flag.
        assert "▲" not in top(screen)
        assert "Not pushed: 2 commits to push and 1 uncommitted file." in (
            text_of(screen, "#changes")
        )
        assert "Commits not pushed yet: 2" in world.summaries[0]
        # Once it's all pushed, the flag goes.
        world.changes = Changes(commits=("1a2b3c4 one",), diff="+x")
        await pilot.press("r")
        await until(pilot, lambda: "Not pushed" not in text_of(screen, "#changes"), "that to go")
        assert "Not pushed" not in text_of(screen, "#changes")

    drive(scenario)


def test_c_copies_what_claude_wrote_about_the_changes(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))

    async def scenario(pilot: Pilot) -> None:
        await open_details(pilot)
        await pilot.press("u")
        assert copied == ["It adds a **billing export**. (take 1)"]
        # A stopped one has had nothing written about it, so there's nothing to copy.
        await pilot.press("escape")
        await pilot.pause()
        await open_details(pilot, "down", "down")
        await pilot.press("u")
        assert len(copied) == 1

    drive(scenario)


def test_copying_goes_through_pbcopy_where_there_is_one(monkeypatch):
    ran: list[tuple[list[str], bytes]] = []
    monkeypatch.setattr(clipboard.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        clipboard.subprocess, "run", lambda args, **kwargs: ran.append((args, kwargs["input"]))
    )
    clipboard.copy(OoApp(), "It adds two.")
    assert ran == [(["pbcopy"], b"It adds two.")]


def test_a_stopped_environment_says_what_ona_last_saw_rather_than_asking(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot, "down", "down")
        assert world.asked_git == [] and world.summaries == []
        said = text_of(screen, "#changes")
        assert "It's stopped, so oo can't read its changes." in said
        assert "s start" in keys(screen)
        assert "a.py" in text_of(screen, "#changes")
        assert "Stopped with 1 uncommitted file" in text_of(screen, "#flags")

    drive(scenario)


def test_nothing_changed_means_nothing_to_summarize(world):
    world.changes = Changes()

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert "None: it's where main was" in text_of(screen, "#changes")
        assert world.summaries == []

    drive(scenario)


def test_trouble_asking_git_or_claude_is_said_in_place(world, monkeypatch):
    def fetch(env_id, checkout, timeout=60):
        raise ssh.SshError("Couldn't ask git what's changed.", hint="not a git repository")

    def generate(text, timeout=180):
        raise summary.SummaryError("Claude Code couldn't write a summary.", hint="Not logged in")

    async def scenario(pilot: Pilot) -> None:
        monkeypatch.setattr(summary, "generate", generate)
        screen = await open_details(pilot)
        assert "couldn't write a summary. Not logged in" in text_of(screen, "#summary")
        monkeypatch.setattr(changes, "fetch", fetch)
        await pilot.press("r")
        await until(pilot, lambda: "not a git" in text_of(screen, "#changes"), "the error")

    drive(scenario)


def test_an_agents_tab_shows_what_happens_and_is_there_to_read(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        world.script = [
            [
                headless.Event("started", text="claude-fable-5-2", session="s-1"),
                headless.Event("tool", text="git status", name="Bash"),
                headless.Event("said", text="The build is **fixed**."),
                headless.Event("denied", text="git push", name="Bash"),
                headless.Event("done", text="Fixed.", cost=0.0423, seconds=12.4),
            ]
        ]
        pane = await screen.add_agent("bugs", "Fix the build")
        await answered(pilot, pane)
        [session] = world.sessions
        assert (session.env_id, session.checkout) == ("1111-busy", "/workspaces/widgets")
        assert session.sent == ["Fix the build"]
        talk = said_in(pane)
        assert "> Fix the build" in talk
        assert "⏺ Bash  git status" in talk
        assert "The build is fixed." in talk
        assert "! Wasn't allowed to use Bash: git push" in talk
        assert "$OO_CLAUDE_ARGS" in talk
        assert "✓ Done in 12s · $0.04" in talk
        assert pane.result == "Fixed." and not pane.failed
        assert tab_names(screen) == ["Overview", "bugs"]
        # There's nothing to type on: an agent is for reading. u copies what it said.
        assert not pane.query(Input)
        await pilot.press("u")
        assert copied == ["Fixed."]

    drive(scenario)


def test_an_agent_that_fails_is_marked_and_x_closes_one_thats_done_without_asking(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        world.script = [[headless.Event("failed", text="Not logged in")]]
        pane = await screen.add_agent("bugs", "Fix the build")
        await answered(pilot, pane)
        assert "✗ Not logged in" in said_in(pane)
        assert tab_names(screen) == ["Overview", "✕ bugs"]
        await pilot.press("x")
        await until(pilot, lambda: not screen.panes, "its tab to go")
        assert isinstance(pilot.app.screen, DetailsScreen)

    drive(scenario)


def test_x_asks_before_stopping_an_agent_in_the_middle_of_its_work(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        pane = await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: pane.busy, "it to start")
        await pilot.press("x")
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen) and confirm.question == "Stop bugs?"
        await pilot.press("y")  # not enough: it wants the capital
        await pilot.pause()
        assert screen.panes and not world.sessions[0].stopped
        await pilot.press("Y")
        await until(pilot, lambda: not screen.panes, "its tab to go")
        assert world.sessions[0].stopped

    drive(scenario)


async def kept_tab(pilot: Pilot, screen: DetailsScreen, name: str) -> KeptTab:
    """Wait for the tab of the session called `name` to be attached and saying something."""
    await until(pilot, lambda: any(t.kept == name for t in screen.kept), f"{name}'s tab")
    tab = next(t for t in screen.kept if t.kept == name)
    await until(pilot, lambda: tab.terminal and f"claude {name}" in tab.terminal.text, "Claude")
    return tab


def terminal_of(tab: KeptTab) -> Terminal:
    assert tab.terminal is not None
    return tab.terminal


def test_o_twice_opens_claude_code_itself_in_a_tab_where_every_key_is_its_own(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        tabs = screen.query_one(TabbedContent)
        await open_in(pilot, "o")
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab_names(screen)[:2] == ["Overview", "Claude 1"] and tabs.active == "kept-oo-1"
        assert tab.terminal is not None and pilot.app.focused is tab.terminal
        # n, x and Escape are Claude Code's in here, not oo's.
        await pilot.press(*"nx", "enter", "escape")
        await until(pilot, lambda: "got:nx" in terminal_of(tab).text, "the echo")
        assert len(screen.kept) == 1 and isinstance(pilot.app.screen, DetailsScreen)
        # ctrl+backslash is the way out to the tabs, where oo's keys work again.
        await pilot.press("ctrl+backslash")
        await open_in(pilot, "o")
        other = await kept_tab(pilot, screen, "oo-2")
        assert tabs.active == "kept-oo-2" and other.heading == "Claude 2"
        await pilot.press("ctrl+backslash", "left_square_bracket")
        assert tabs.active == "kept-oo-1"
        assert pilot.app.focused is not tab.terminal  # arriving doesn't put you in it
        await pilot.press("enter")
        assert pilot.app.focused is tab.terminal

    drive(scenario)


def test_tab_steps_through_the_tabs_as_the_brackets_do_but_is_claude_codes_in_a_session(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        tabs = screen.query_one(TabbedContent)
        await open_in(pilot, "o")
        tab = await kept_tab(pilot, screen, "oo-1")
        await pilot.press("tab", "shift+tab")
        await pilot.pause()
        assert tabs.active == "kept-oo-1" and pilot.app.focused is tab.terminal
        await pilot.press("ctrl+backslash")
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-2")
        await pilot.press("ctrl+backslash")
        # Out of the session, Tab goes on a tab and round to the first, and Shift+Tab back.
        for key, now in (("tab", "overview"), ("tab", "kept-oo-1"), ("shift+tab", "overview")):
            await pilot.press(key)
            await pilot.pause()
            assert tabs.active == now
        assert pilot.app.focused is screen.query_one(Tabs)  # arriving doesn't put you in it

    drive(scenario)


def test_x_ends_a_session_for_good_once_youve_said_so(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press("ctrl+backslash", "x")
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen) and confirm.question == "End Claude 1?"
        await pilot.press("n")
        await pilot.pause()
        assert len(screen.kept) == 1 and world.ended == []
        await pilot.press("x")
        await pilot.pause()
        await pilot.press("y")  # ending a session takes the capital
        await pilot.pause()
        assert world.ended == []
        await pilot.press("Y")
        await until(pilot, lambda: world.ended == [("1111-busy", "oo-1")], "it to end there")
        await until(pilot, lambda: not screen.kept, "its tab to go")
        assert tab_names(screen) == ["Overview"]

    drive(scenario)


def test_a_session_is_framed_in_claudes_orange_only_while_what_you_type_goes_to_it(world):
    orange = Color.parse(render.CLAUDE)

    def frame(tab: KeptTab) -> tuple[str, Color]:
        return tab.styles.border_top

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        hints = screen.query_one("#hints", Static)
        await open_in(pilot, "o")
        tab = await kept_tab(pilot, screen, "oo-1")
        terminal = terminal_of(tab)
        assert pilot.app.focused is terminal and frame(tab) == ("heavy", orange)
        assert str(tab.border_title) == "Typing to Claude Code"
        assert shown(hints).startswith(str(footer.typing_to_claude()))
        assert render.CLAUDE in str(footer.typing_to_claude().style)
        size = terminal.size
        # Out at the tabs the frame goes quiet and says nothing, and nothing else is orange.
        await pilot.press("ctrl+backslash")
        await pilot.pause()
        assert frame(tab)[0] == "round" and frame(tab)[1] != orange and not tab.border_title
        assert "Typing" not in shown(hints)
        assert terminal.size == size  # the session isn't redrawn for it
        await pilot.press("enter")
        await pilot.pause()
        assert frame(tab) == ("heavy", orange) and tab.border_title == "Typing to Claude Code"

    drive(scenario)


def test_a_session_whose_claude_exits_loses_its_tab(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press(*"/exit", "enter")
        await until(pilot, lambda: not screen.kept, "its tab to go")
        assert world.ended == []  # it ended itself

    drive(scenario)


def test_sessions_left_running_are_found_and_only_connected_to_when_shown(world):
    world.kept["1111-busy"] = [tmux.Kept("oo-3", "Self-review"), tmux.Kept("oo-5", "oo-5")]

    async def scenario(pilot: Pilot) -> None:
        # The list knows about them before you've opened anything.
        await until(pilot, lambda: rows(pilot)[0][-2] == "2 sessions", "the list to say so")
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 2, "their tabs")
        assert tab_names(screen) == ["Overview", "Self-review", "oo-5"]
        assert all(tab.terminal is None for tab in screen.kept)
        await pilot.press("right_square_bracket")
        tab = await kept_tab(pilot, screen, "oo-3")
        assert screen.kept[1].terminal is None
        # A new one takes the next number up from what's there.
        await open_in(pilot, "o")
        new = await kept_tab(pilot, screen, "oo-6")
        assert new.heading == "Claude 6" and tab.heading == "Self-review"
        # Coming back finds nothing new, and doesn't double up.
        await pilot.press("ctrl+backslash", "escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        world.kept["1111-busy"].append(tmux.Kept("oo-6", "Claude 6"))
        await open_details(pilot)
        await pilot.pause()
        assert [t.kept for t in screen.kept] == ["oo-3", "oo-5", "oo-6"]

    drive(scenario)


def left_behind(tmp_path) -> dict[str, tuple[str, list[tuple[str, str, str]]]]:
    """What oo is keeping of each environment's sessions: when Ona had last started it, and
    each session's name, conversation and state."""
    try:
        kept = json.loads((tmp_path / "prompts" / "sessions.json").read_text())
    except FileNotFoundError:
        return {}
    return {
        env_id: (
            each["started"],
            [(said["name"], said["session"], said["state"]) for said in each["sessions"]],
        )
        for env_id, each in kept.items()
    }


def restarted(world: World, env_id: str, at: str, phase: str = "running") -> None:
    """Ona says it started an environment at `at`, which whatever was running in it didn't
    outlive, or that it's in another `phase` now."""
    index = next(i for i, env in enumerate(world.envs) if env.id == env_id)
    if phase != "running" or at != world.envs[index].started:
        world.kept.pop(env_id, None)
    world.envs[index] = replace(world.envs[index], started=at, phase=phase)


YESTERDAY, TODAY = "2026-09-29T08:00:00Z", "2026-09-30T08:00:00Z"


def test_sessions_lost_when_their_environment_stopped_are_resumed_once_its_running_again(
    world, tmp_path
):
    restarted(world, "1111-busy", YESTERDAY)
    world.kept["1111-busy"] = [
        tmux.Kept("oo-1", "Fix", state="working", session="abc-1", args=("--model", "opus")),
        tmux.Kept("oo-2", "Notes", state="idle", session="abc-2"),
        tmux.Kept("oo-3", "An earlier oo's"),  # which conversation is in it, nothing says
    ]

    async def yesterday(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")
        # What it has going is kept as it's heard, with nothing asked of you.
        assert left_behind(tmp_path) == {
            "1111-busy": (
                YESTERDAY,
                [("oo-1", "abc-1", "working"), ("oo-2", "abc-2", "idle"), ("oo-3", "", "")],
            )
        }
        assert world.revived == {}

    drive(yesterday)
    # oo is closed, and with nothing connected to it Ona stops the environment, which ends
    # its sessions. By the time oo is next opened it's been started again.
    restarted(world, "1111-busy", TODAY)
    assert world.kept == {}

    async def today(pilot: Pilot) -> None:
        await until(pilot, lambda: "Brought back" in logged(pilot), "them to be back")
        # Each picks up its conversation, started as it first was. The one that was in the
        # middle of a turn is told it was interrupted, in a line, and carries on.
        assert world.revived == {
            "1111-busy": [
                ("oo-1", "abc-1", ("--model", "opus"), tmux.STOPPED),
                ("oo-2", "abc-2", (), ""),
            ]
        }
        assert tmux.STOPPED.startswith("You were interrupted: ") and len(tmux.STOPPED) < 250
        said = "✓ Brought back 2 sessions in sam/busy Fix was in the middle of a turn, "
        assert said + "and told to carry on" in logged(pilot)
        assert "! An earlier oo's didn't come back in sam/busy." in logged(pilot)
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")
        # They have their tabs back, and are kept as of this start: not brought back twice.
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 2, "their tabs")
        assert tab_names(screen) == ["Overview", "» Fix", "Notes"]  # and one is at work
        assert left_behind(tmp_path) == {
            "1111-busy": (TODAY, [("oo-1", "abc-1", "working"), ("oo-2", "abc-2", "idle")])
        }
        await pilot.press("escape", "r")
        await until(pilot, lambda: not fleet(pilot)._loading, "Ona to answer")
        assert len(world.revived["1111-busy"]) == 2

    drive(today)


def test_sessions_come_back_in_an_environment_stopped_and_started_while_oo_is_open(
    world, tmp_path, monkeypatch
):
    restarted(world, "1111-busy", YESTERDAY)
    world.kept["1111-busy"] = [tmux.Kept("oo-1", "Fix", state="idle", session="abc-1")]

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 session", "the list to say so")
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 1, "its tab")
        await pilot.press("escape")
        # Its sessions go a moment before Ona says it's stopping. They're still kept.
        world.kept["1111-busy"] = []
        await until(pilot, lambda: not fleet(pilot).oo.found.get("1111-busy"), "it to be heard")
        await pilot.press("r")
        await until(pilot, lambda: not fleet(pilot)._loading, "Ona to answer")
        assert left_behind(tmp_path)["1111-busy"][1] == [("oo-1", "abc-1", "idle")]
        # Stopped, it says what it has to come back, and stopping it says that they will.
        restarted(world, "1111-busy", YESTERDAY, phase="stopped")
        await pilot.press("r")
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 to resume", "the list to say so")
        assert rows(pilot)[0][1:3] == ["sam/busy", "○ stopped"]
        assert world.revived == {}
        # Its tab went with it: going into it would start another session under its name.
        # A new session there takes a name of its own, and starts the environment.
        screen = await open_details(pilot)
        await until(pilot, lambda: not screen.kept, "its tab to go")
        restarted(world, "1111-busy", TODAY)
        await open_in(pilot, "o")
        await kept_tab(pilot, screen, "oo-2")
        # Started again, it has the one it lost back without your asking, beside the new one.
        await pilot.press("ctrl+backslash", "escape", "r")
        await until(pilot, lambda: "Brought back 1 session in sam/busy" in logged(pilot), "it")
        assert world.revived == {"1111-busy": [("oo-1", "abc-1", (), "")]}
        await until(pilot, lambda: len(screen.kept) == 2, "its tab to be back")
        assert [tab.kept for tab in screen.kept] == ["oo-2", "oo-1"]

    drive(scenario)


def test_a_session_that_ended_on_purpose_isnt_resumed(world, tmp_path, monkeypatch):
    restarted(world, "1111-busy", YESTERDAY)
    world.kept["1111-busy"] = [
        tmux.Kept("oo-1", "Fix", state="idle", session="abc-1"),
        tmux.Kept("oo-2", "Notes", state="idle", session="abc-2"),
        tmux.Kept("oo-3", "Spare", state="idle", session="abc-3"),
    ]

    async def yesterday(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "3 sessions", "the list to say so")
        # One you end is forgotten at once.
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 3, "their tabs")
        await pilot.press("right_square_bracket")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press("ctrl+backslash", "x")
        await pilot.pause()
        await pilot.press("Y")
        await until(pilot, lambda: world.ended == [("1111-busy", "oo-1")], "it to end there")
        assert [name for name, _, _ in left_behind(tmp_path)["1111-busy"][1]] == ["oo-2", "oo-3"]
        world.kept["1111-busy"] = world.kept["1111-busy"][1:]
        # So is one whose Claude Code you exit.
        await kept_tab(pilot, screen, "oo-2")
        await pilot.press("enter", *"/exit", "enter")
        await until(pilot, lambda: len(screen.kept) == 1, "its tab to go")
        assert [name for name, _, _ in left_behind(tmp_path)["1111-busy"][1]] == ["oo-3"]
        world.kept["1111-busy"] = world.kept["1111-busy"][1:]
        # One that goes with nobody looking is kept until its environment has gone on
        # running without it for a while, since it may be the environment that's going.
        await pilot.press("ctrl+backslash", "escape")
        world.kept["1111-busy"] = []
        await until(pilot, lambda: not fleet(pilot).oo.found.get("1111-busy"), "it to be heard")
        await pilot.press("r")
        await until(pilot, lambda: not fleet(pilot)._loading, "Ona to answer")
        assert [name for name, _, _ in left_behind(tmp_path)["1111-busy"][1]] == ["oo-3"]
        monkeypatch.setattr(tui, "GONE_AFTER", 0.0)
        await pilot.press("r")
        await until(pilot, lambda: left_behind(tmp_path) == {}, "it to be forgotten")

    drive(yesterday)
    restarted(world, "1111-busy", TODAY)

    async def today(pilot: Pilot) -> None:
        await until(pilot, lambda: world.watches, "the watches")
        await pilot.press("r")
        await until(pilot, lambda: not fleet(pilot)._loading, "Ona to answer")
        assert world.revived == {} and "Brought back" not in logged(pilot)

    drive(today)


def test_sessions_that_cant_be_started_again_are_kept_and_r_tries_again(
    world, tmp_path, monkeypatch
):
    monkeypatch.setattr(tui, "REVIVE_IN", 0.0)
    folder = tmp_path / "prompts"
    folder.mkdir(exist_ok=True)
    kept = {"name": "oo-1", "label": "Fix", "state": "idle", "session": "abc-1", "args": []}
    gone = {"started": YESTERDAY, "sessions": [kept]}
    was = {"1111-busy": {"started": YESTERDAY, "sessions": [kept]}, "9999-gone": gone}
    (folder / "sessions.json").write_text(json.dumps(was))
    restarted(world, "1111-busy", TODAY)
    world.unreachable.add("1111-busy")

    async def scenario(pilot: Pilot) -> None:
        said = "! Couldn't bring back the sessions in sam/busy."
        await until(pilot, lambda: said in logged(pilot), "it to say so")
        assert left_behind(tmp_path)["1111-busy"] == (YESTERDAY, [("oo-1", "abc-1", "idle")])
        world.unreachable.clear()
        await pilot.press("r")
        await until(pilot, lambda: "Brought back 1 session" in logged(pilot), "it to be back")
        # What's kept is written a moment after the log says so.
        now = (TODAY, [("oo-1", "abc-1", "idle")])
        await until(pilot, lambda: left_behind(tmp_path).get("1111-busy") == now, "it to be kept")
        # What was kept for an environment that's gone went when oo looked for what's done with.
        await until(pilot, lambda: "9999-gone" not in left_behind(tmp_path), "the sweep")
        await until(
            pilot, lambda: "1 session of deleted environments" in logged(pilot), "it to say so"
        )

    drive(scenario)


def test_a_sessions_hooks_say_what_its_doing_on_its_tab_and_in_the_list(world):
    def kept(state: str) -> list[tmux.Kept]:
        # The second is one an earlier oo started, without hooks, so it has nothing to say.
        return [tmux.Kept("oo-1", "Self-review", state=state), tmux.Kept("oo-2", "Claude 2")]

    world.kept["1111-busy"] = kept("working")

    async def scenario(pilot: Pilot) -> None:
        def told() -> list[str]:
            return [notification.message for notification in pilot.app._notifications]

        # The list goes by what the hooks say, before you've opened anything.
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")
        fleet = pilot.app.screen
        assert isinstance(fleet, FleetScreen)
        screen = await open_details(pilot)
        marked = ["Overview", "» Self-review", "Claude 2"]
        await until(pilot, lambda: tab_names(screen) == marked, "its tab to say so")
        assert all(tab.terminal is None for tab in screen.kept)  # all without looking at them

        # It stops at something only you can answer, and oo says so, unasked and once.
        world.kept["1111-busy"] = kept("waiting")
        await until(pilot, lambda: tab_names(screen)[1] == "▲ Self-review", "its tab to say so")
        assert len(told()) == 1 and told()[0].startswith("Self-review wants you in ")
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        assert rows(pilot)[0][0] == "▲"
        assert rows(pilot)[0][-2:] == ["1 waiting", "Claude needs you"]

        # Back at its prompt, it's one more session, and nothing that wants a look.
        world.kept["1111-busy"] = kept("idle")
        await until(pilot, lambda: rows(pilot)[0][-2] == "2 sessions", "the list to say so")
        assert rows(pilot)[0][0] != "▲" and rows(pilot)[0][-1] == "" and len(told()) == 1
        assert tab_names(screen) == ["Overview", "Self-review", "Claude 2"]
        assert fleet is pilot.app.screen

    drive(scenario)


def test_each_running_environment_has_one_watch_on_its_sessions_for_as_long_as_it_runs(world):
    async def scenario(pilot: Pilot) -> None:
        fleet = pilot.app.screen
        assert isinstance(fleet, FleetScreen)
        await until(pilot, lambda: world.watches, "the watches")
        running = {env.id for env in fleet.envs if env.running}
        assert {watch.env_id for watch in world.watches} == running and "1111-busy" in running
        # Asking Ona again starts no more of them.
        await pilot.press("r")
        await until(pilot, lambda: not fleet._loading, "Ona to answer")
        await pilot.pause()
        assert len(world.watches) == len(running)

        # One whose connection drops is replaced the next time Ona answers.
        dropped = next(watch for watch in world.watches if watch.env_id == "1111-busy")
        dropped.stop()
        await until(pilot, lambda: "1111-busy" not in fleet._watches, "it to be noticed")
        await pilot.press("r")
        await until(pilot, lambda: len(world.watches) == len(running) + 1, "another")
        assert world.watches[-1].env_id == "1111-busy"
        world.kept["1111-busy"] = [tmux.Kept("oo-1", "Claude 1", state="working")]
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")

    drive(scenario)
    # Quitting hangs them all up.
    assert world.watches and all(watch.stopped.is_set() for watch in world.watches)


def test_a_session_without_hooks_is_never_said_to_be_doing_anything(world, monkeypatch):
    script = "echo claude oo-1; while :; do printf 'drawing\\007'; sleep 0.05; done"
    monkeypatch.setattr(tmux, "command", lambda *args, **kwargs: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        tab = await kept_tab(pilot, screen, "oo-1")
        await until(pilot, lambda: "drawing" in terminal_of(tab).text, "it to draw")
        # It's drawing, and ringing the bell, and oo reads nothing into either.
        await pilot.press("ctrl+backslash")
        await pilot.pause()
        assert tab_names(screen) == ["Overview", "Claude 1"]
        assert rows(pilot)[0][-2] == "1 session" and not list(pilot.app._notifications)

    drive(scenario)


def test_u_copies_the_link_on_a_sessions_screen_even_when_its_wrapped(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))
    link = "https://claude.ai/oauth/authorize?code=true&client_id=" + "abc123" * 30
    monkeypatch.setattr(
        tmux,
        "command",
        lambda *args, **kwargs: ["sh", "-c", f"echo 'Open this:'; echo '{link}'; read x"],
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        await until(pilot, lambda: screen.kept and screen.kept[0].terminal, "the tab")
        terminal = screen.kept[0].terminal
        assert terminal is not None
        await until(pilot, lambda: "abc123" in terminal.text, "the link")
        assert len(link) > terminal.size.width  # so it's on more than one row
        await pilot.press("ctrl+backslash", "u")
        assert copied == [link]

    drive(scenario)


def test_what_a_session_copies_lands_on_your_clipboard(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))
    script = f"printf '{ESCAPE}]52;c;aGVsbG8gdGhlcmU={BELL}'; read x"
    monkeypatch.setattr(tmux, "command", lambda *args, **kwargs: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        await open_details(pilot)
        await open_in(pilot, "o")
        await until(pilot, lambda: copied, "the copy")
        assert copied == ["hello there"]

    drive(scenario)


def test_a_session_that_copies_the_same_thing_twice_at_once_has_copied_it_once(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))
    # As Claude Code does in tmux: once by way of tmux, and once itself.
    twice = f"{ESCAPE}]52;;aGVsbG8gdGhlcmU={BELL}{ESCAPE}]52;c;aGVsbG8gdGhlcmU={BELL}"
    script = f"printf '{twice}'; sleep 0.2; printf '{ESCAPE}]52;c;bW9yZQ=={BELL}'; read x"
    monkeypatch.setattr(tmux, "command", lambda *args, **kwargs: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        await open_details(pilot)
        await open_in(pilot, "o")
        await until(pilot, lambda: "more" in copied, "the second copy")
        assert copied == ["hello there", "more"]

    drive(scenario)


def test_the_wheel_is_passed_to_a_full_screen_program_that_asks_for_the_mouse(world, monkeypatch):
    on = f"{ESCAPE}[?1049h{ESCAPE}[?1000h{ESCAPE}[?1006h"
    script = f"printf '{on}'; stty -echo; cat -v"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: terminal._vt.mouse and terminal._vt.sgr, "it to ask")
        wheel = SimpleNamespace(x=4, y=2, stop=lambda: None)
        terminal._wheel(wheel, True)  # ty: ignore[invalid-argument-type]
        terminal._wheel(wheel, False)  # ty: ignore[invalid-argument-type]
        terminal.send(chr(10))  # cat reads a line at a time
        await until(pilot, lambda: "^[[<65;5;3M" in terminal.text, "the program to hear")
        assert "^[[<64;5;3M^[[<65;5;3M" in terminal.text

    drive(scenario)


def test_clicks_and_drags_are_passed_to_a_program_that_asks_for_the_mouse(world, monkeypatch):
    on = f"{ESCAPE}[?1000h{ESCAPE}[?1002h{ESCAPE}[?1006h"
    script = f"printf '{on}'; stty -echo; cat -v"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: terminal._vt.mouse and terminal._vt.sgr, "it to ask")
        await pilot.click(Terminal, offset=(4, 2))
        await pilot.mouse_down(Terminal, offset=(1, 1))
        await pilot.hover(Terminal, offset=(6, 3))
        await pilot.hover(Terminal, offset=(6, 3))  # still in the same place: nothing to say
        await pilot.mouse_up(Terminal, offset=(6, 3))
        await pilot.hover(Terminal, offset=(8, 3))  # nothing held, and it didn't ask for that
        await pilot.click(Terminal, offset=(0, 0), button=3, control=True)
        terminal.send(chr(10))  # cat reads a line at a time
        await until(pilot, lambda: "^[[<18;1;1m" in terminal.text, "the program to hear")
        heard = terminal.text.replace(chr(10), "")
        click = "^[[<0;5;3M^[[<0;5;3m"
        drag = "^[[<0;2;2M^[[<32;7;4M^[[<0;7;4m"
        assert click + drag + "^[[<18;1;1M^[[<18;1;1m" in heard

    drive(scenario)


def test_a_program_that_asks_is_told_wherever_the_mouse_moves(world, monkeypatch):
    on = f"{ESCAPE}[?1003h{ESCAPE}[?1006h"
    script = f"printf '{on}'; stty -echo; cat -v"
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", script])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: terminal._vt.mouse and terminal._vt.sgr, "it to ask")
        await pilot.hover(Terminal, offset=(8, 3))
        terminal.send(chr(10))
        await until(pilot, lambda: "^[[<35;9;4M" in terminal.text, "the program to hear")

    drive(scenario)


def test_a_program_that_hasnt_asked_for_the_mouse_isnt_told_of_clicks(world, monkeypatch):
    monkeypatch.setattr(tui, "ssh_command", lambda env: ["sh", "-c", "stty -echo; cat -v"])

    async def scenario(pilot: Pilot) -> None:
        terminal = (await open_ssh(pilot)).terminal
        await until(pilot, lambda: terminal._master is not None, "it to start")
        await pilot.click(Terminal, offset=(4, 2))
        terminal.send("x" + chr(10))
        await until(pilot, lambda: "x" in terminal.text, "the program to hear")
        assert terminal.text == "x"
        assert pilot.app.mouse_captured is None

    drive(scenario)


def test_what_a_terminal_sends_for_the_mouse():
    assert moused(0, 5, 3, True) == f"{chr(27)}[<0;5;3M"
    assert moused(2, 5, 3, True, True) == f"{chr(27)}[<2;5;3m"
    # The older form, which can't say which button was let go, or reach far across.
    assert moused(0, 5, 3, False) == f"{chr(27)}[M %#"
    assert moused(0, 5, 3, False, True) == f"{chr(27)}[M#%#"
    assert moused(0, 224, 3, False) == ""


def test_agents_carry_on_while_youre_elsewhere_and_the_list_says_so(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        pane = await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: pane.busy and world.sessions[0].sent, "it to start")
        assert tab_names(screen) == ["Overview", "» bugs"]
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        assert rows(pilot)[0][-2] == "1 working"

        world.sessions[0].go.set()
        await answered(pilot, pane)
        assert rows(pilot)[0][-2] == "done"
        # It's the same screen to come back to, with everything as it was left.
        assert await open_details(pilot) is screen
        assert "Looked into: Fix it" in said_in(pane)
        assert tab_names(screen) == ["Overview", "bugs"]

    drive(scenario)


def test_quitting_asks_first_while_an_agent_is_working(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: screen.working == 1, "it to start")
        await pilot.press("q")  # q quits from here too
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen)
        assert confirm.question == "Quit while 1 agent is still working?"
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(pilot.app.screen, DetailsScreen)
        world.sessions[0].go.set()
        await answered(pilot, *screen.panes)

    drive(scenario)


def test_quitting_with_an_agent_mid_turn_leaves_quietly(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: screen.working == 1, "it to start")
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        await pilot.press("q")
        await pilot.pause()
        await pilot.press("Y")
        await pilot.pause()
        assert oo(pilot).leaving

    drive(scenario)
    assert world.sessions[0].stopped


def test_the_close_up_of_a_deleted_environment_is_put_away(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await screen.add_agent("bugs", "Fix it")
        await pilot.pause()
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        del world.envs[0]
        fleet(pilot).reload()
        await settle(pilot)
        assert oo(pilot).details == {}
        assert world.sessions[0].stopped

    drive(scenario)


def test_a_session_started_while_you_stay_put_starts_without_being_looked_at(
    library, world, tmp_path
):
    (tmp_path / "prompts" / "settings.json").write_text('{"follow": false}')

    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#run", Button).press()
        await until(pilot, lambda: "1111-busy" in oo(pilot).details, "its details")
        tab = await kept_tab(pilot, oo(pilot).details["1111-busy"], "oo-1")
        assert isinstance(pilot.app.screen, FleetScreen)
        assert (
            "claude oo-1: --model opus --effort high What changed since yesterday?"
            in terminal_of(tab).text
        )
        assert "Started standup in sam/busy" in logged(pilot)

    drive(scenario)


def test_running_a_prompt_starts_claude_code_itself_on_it(library, world):
    async def scenario(pilot: Pilot) -> None:
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#run", Button).press()
        await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab.terminal is not None
        assert (
            "claude oo-1: --model opus --effort high What changed since yesterday?"
            in tab.terminal.text
        )
        assert tab_names(screen) == ["Overview", "standup"]
        assert world.sessions == []  # not an agent of oo's own

    drive(scenario)


TASK = """\
---
title: Self-review
---
Review {{branch}}.

## agent: bugs
Look for bugs.

## agent: tests x2
Look for missing tests.
"""


async def run_swarm(pilot: Pilot, world: World) -> DetailsScreen:
    """Send the swarm to the background, and wait for its agents to have started.

    Gives back the details of the environment they're in, which you haven't been taken to.
    """
    await open_library(pilot)
    await pilot.press(*"self", "enter")
    await pilot.pause()
    fill = pilot.app.screen
    assert isinstance(fill, FillScreen)
    assert [str(b.label) for b in fill.query(Button).results(Button)] == [
        "Run 3 agents in background", "One Claude Code session", "Type into Claude app", "Copy",
    ]  # fmt: skip
    fill.query_one("#background", Button).press()
    await until(pilot, lambda: len(world.sessions) >= 3, "the agents")
    await until(pilot, lambda: all(s.sent for s in world.sessions[:3]), "them to start")
    await pilot.pause()
    assert isinstance(pilot.app.screen, FleetScreen)
    return oo(pilot).details["1111-busy"]


def test_a_swarm_runs_its_agents_at_once_and_reports_what_they_said(library, world, tmp_path):
    (tmp_path / "prompts" / "self-review.md").write_text(TASK)
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        library_screen = await open_library(pilot)
        assert headings(library_screen) == ["Prompts", "Swarms"]
        names = library_screen.query_one("#names", OptionList)
        assert "3 agents" in str(names.get_option("self-review").prompt)
        await pilot.press("escape")
        screen = await run_swarm(pilot, world)
        assert tab_names(screen) == ["Overview", "» bugs", "» tests 1", "» tests 2"]
        assert [s.sent for s in world.sessions] == [
            ["Review sam/busy.\n\nLook for bugs."],
            ["Review sam/busy.\n\nLook for missing tests."],
            ["Review sam/busy.\n\nLook for missing tests."],
        ]
        assert screen.working == 3
        (ran,) = fleet(pilot).ran
        assert (ran.title, ran.agents, ran.state) == ("Self-review", 3, "working")
        world.sessions[1].turns = [[headless.Event("failed", text="Not logged in")]]
        for session in world.sessions:
            session.go.set()
        await until(pilot, lambda: ran.state != "working", "them to finish")
        await pilot.pause()
        assert tab_names(screen) == [
            "Overview", "bugs", "✕ tests 1", "tests 2", "Self-review report",
        ]  # fmt: skip
        report = text_of(screen, ".report Static")
        assert "bugs" in report and "Answer to: Review sam/busy." in report
        assert "It couldn't finish: Not logged in" in report
        assert len(world.sessions) == 3
        # What they said is kept, as not all having finished, and leads to the report.
        assert (ran.state, ran.tab) == ("failed", "report-1")
        assert "## tests 1\n\nIt couldn't finish: Not logged in" in ran.result
        await results(pilot)
        await pilot.press("enter")
        await until(pilot, lambda: pilot.app.screen is screen, "the close-up")
        await until(pilot, lambda: screen.query_one(TabbedContent).active == "report-1", "it")

    drive(scenario)


def test_the_settings_keep_arguments_for_every_claude_code_oo_runs(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        given = settings.query_one("#claude-args", Input)
        given.value = "--model 'opus"
        settings.query_one("#save", Button).press()
        await pilot.pause()
        assert pilot.app.screen is settings
        assert "never closed" in shown(settings.query_one("#problem", Static))
        given.value = "--model 'my model'"
        settings.query_one("#save", Button).press()
        await pilot.pause()
        assert fleet(pilot).settings.args == ("--model", "my model")
        kept = json.loads((tmp_path / "prompts" / "settings.json").read_text())
        assert kept["claude_args"] == "--model 'my model'"
        # A session started by hand gets them too.
        screen = await open_details(pilot)
        await open_in(pilot, "o")
        tab = await kept_tab(pilot, screen, "oo-1")
        assert "claude oo-1: --model my model" in terminal_of(tab).text

    drive(scenario)


def test_a_swarms_agents_and_what_follows_them_are_given_its_model_effort_and_arguments(
    library, world, tmp_path, monkeypatch
):
    monkeypatch.setenv("OO_CLAUDE_ARGS", "--verbose")
    (tmp_path / "prompts" / "self-review.md").write_text(
        TASK.replace("---\nReview", "model: fable\neffort: low\nargs: --name mine\n---\nReview")
        + "\n## then\nMerge them.\n"
    )

    async def scenario(pilot: Pilot) -> None:
        await run_swarm(pilot, world)
        given = ["--verbose", "--model", "fable", "--effort", "low", "--name", "mine"]
        await until(pilot, lambda: len(world.sessions) == 4, "what's then")
        assert [s.extra for s in world.sessions] == [given] * 4

    drive(scenario)


def test_a_swarm_hands_its_agents_answers_to_one_more_to_make_something_of(
    library, world, tmp_path
):
    (tmp_path / "prompts" / "self-review.md").write_text(
        TASK + "\n## then\nMerge these reviews of {{branch}} into one list.\n"
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await run_swarm(pilot, world)
        (ran,) = fleet(pilot).ran
        await until(pilot, lambda: ran.state == "done", "what's then")
        await pilot.pause()
        assert tab_names(screen) == ["Overview", "bugs", "tests 1", "tests 2", "Self-review"]
        # What follows goes to one more agent, with what each of the others said.
        asked = world.sessions[3].sent[0]
        assert asked.startswith("Merge these reviews of sam/busy into one list.")
        assert "## bugs\n\nAnswer to: Review sam/busy." in asked
        assert "## tests 2\n\nAnswer to: Review sam/busy." in asked
        assert len(world.sessions) == 4
        # Its answer is what the swarm came to, kept with what each agent said under it.
        assert ran.tab == "agent-4"
        assert ran.result.startswith("Answer to: Merge these reviews of sam/busy into one list.")
        assert "# What each agent said\n\n## bugs\n\nAnswer to: Review sam/busy." in ran.result

    drive(scenario)


def ask(request: str, command: str, rule: str = "") -> headless.Event:
    """Claude Code wanting your say-so to run `command`, suggesting `rule` to stop it asking."""
    always = (f'[["Bash", "{rule}"]]', f"Bash({rule})") if rule else None
    about = {"input": {"command": command}, "tool_use_id": f"t-{request}", "always": always}
    return headless.Event("ask", text=command, name="Bash", request=request, data=about)


WAIT = headless.Event("wait")
DONE = headless.Event("done", text="Pushed.", cost=0.01, seconds=3.0)
COLOUR = {
    "question": "Which colour?",
    "header": "Colour",
    "multiSelect": False,
    "options": [{"label": "Red", "description": "warm"}, {"label": "Blue", "description": "cool"}],
}
FRUIT = {
    "question": "Which fruits?",
    "header": "Fruit",
    "multiSelect": True,
    "options": [{"label": "Apple"}, {"label": "Pear"}, {"label": "Plum"}],
}


async def session_asking(pilot: Pilot, world: World, *turn: headless.Event) -> ClaudePane:
    """Start an agent that says `turn`, and wait for it to put something to you."""
    screen = await open_details(pilot)
    world.script = [list(turn)]
    pane = await screen.add_agent("bugs", "Push it")
    await until(pilot, lambda: pane.waiting, "Claude to ask")
    await pilot.pause()
    return pane


def put_to_you(pane: ClaudePane) -> str:
    """What the pane is putting to you, as it reads."""
    console = Console(width=200, color_system=None)
    with console.capture() as capture:
        for static in pane.query(".asking Static").results(Static):
            console.print(static.content)
    return capture.get()


def test_claude_asks_before_using_a_tool_and_y_lets_it(world):
    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, ask("r-1", "git push origin HEAD"), WAIT, DONE)
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        said = put_to_you(pane)
        assert "Claude wants to use Bash" in said and "git push origin HEAD" in said
        # How to answer is along the bottom, as every key is, and not in the question.
        assert "allow" not in said
        assert keys(screen).startswith("y allow  ·  n deny  ·  ")
        assert tab_names(screen) == ["Overview", "▲ bugs"]
        assert screen.waiting == 1
        # The cursor is on the question, so the answer is one key.
        await pilot.press("y")
        await answered(pilot, pane)
        assert world.sessions[0].answered == [("allow", "r-1")]
        assert "allowed Bash: git push origin HEAD" in said_in(pane)
        assert not pane.waiting and put_to_you(pane) == ""
        assert tab_names(screen) == ["Overview", "bugs"]

    drive(scenario)


def test_n_turns_a_tool_down_rather_than_opening_a_new_session(world):
    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, ask("r-1", "rm -rf build"), WAIT, DONE)
        await pilot.press("n")
        await answered(pilot, pane)
        assert world.sessions[0].answered == [("deny", "r-1", "The user said no.")]
        assert "denied Bash: rm -rf build" in said_in(pane)
        assert not pilot.app.screen.kept  # ty: ignore[unresolved-attribute]

    drive(scenario)


def test_a_key_pressed_before_a_request_could_be_read_doesnt_answer_it(world, monkeypatch):
    monkeypatch.setattr(asking, "BEAT", 60)

    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, ask("r-1", "rm -rf build"), WAIT, DONE)
        await pilot.press("y")
        await pilot.pause()
        assert pane.waiting and world.sessions[0].answered == []
        monkeypatch.setattr(asking, "BEAT", 0)
        await pilot.press("y")
        await answered(pilot, pane)

    drive(scenario)


def test_a_allows_the_likes_of_it_for_the_rest_of_the_session(world):
    turn = [
        ask("r-1", "git push origin HEAD", "git push:*"),
        WAIT,
        ask("r-2", "git push --tags", "git push:*"),
        ask("r-3", "rm -rf build", "rm:*"),
        WAIT,
        DONE,
    ]

    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, *turn)
        assert "y allow  ·  a always allow Bash(git push:*)  ·  n deny" in keys(pilot.app.screen)
        await pilot.press("a")
        # The second push goes through unasked. The rm is another matter.
        await until(pilot, lambda: len(world.sessions[0].answered) == 2, "the second push")
        await until(pilot, lambda: "rm -rf build" in put_to_you(pane), "the next question")
        assert world.sessions[0].answered == [("allow", "r-1"), ("allow", "r-2")]
        assert "allowed, as always: Bash(git push:*)" in said_in(pane)
        await pilot.press("n")
        await answered(pilot, pane)
        assert world.sessions[0].answered[2] == ("deny", "r-3", "The user said no.")

    drive(scenario)


def test_requests_that_come_together_are_asked_one_at_a_time(world):
    turn = [ask("r-1", "make lint"), ask("r-2", "make test"), WAIT, DONE]

    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, *turn)
        await until(pilot, lambda: len(pane.waiting) == 2, "both")
        assert "make lint" in put_to_you(pane) and "make test" not in put_to_you(pane)
        await pilot.press("y")
        await until(pilot, lambda: "make test" in put_to_you(pane), "the second")
        await pilot.press("n")
        await answered(pilot, pane)
        assert world.sessions[0].answered == [
            ("allow", "r-1"),
            ("deny", "r-2", "The user said no."),
        ]

    drive(scenario)


def test_claudes_questions_are_answered_from_their_choices(world):
    question = headless.Event(
        "question",
        request="q-1",
        data={"input": {"questions": [COLOUR, FRUIT]}, "tool_use_id": "t"},
    )

    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, question, WAIT, DONE)
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        said = put_to_you(pane)
        assert "Colour" in said and "1 of 2" in said and "Which colour?" in said
        choices = pane.query_one(".choices", OptionList)
        assert pilot.app.focused is choices
        assert "Red  warm" in str(choices.get_option_at_index(0).prompt)
        # One choice: Enter on it answers, and the next question comes up.
        await pilot.press("down", "enter")
        await pilot.pause()
        assert "Which fruits?" in put_to_you(pane) and "2 of 2" in put_to_you(pane)
        # Several: Enter ticks, something of your own can be added, and Done moves on.
        await pilot.press("enter", "down", "down", "enter")
        await pilot.pause()
        assert str(choices.get_option_at_index(0).prompt).startswith("[x] Apple")
        assert str(choices.get_option_at_index(1).prompt).startswith("[ ] Pear")
        await pilot.press("down", "enter")  # Something else…
        await pilot.pause()
        await pilot.press(*"Fig", "enter")
        await pilot.pause()
        await pilot.press("enter")  # Done, where the cursor is left
        await answered(pilot, pane)
        assert world.sessions[0].answered == [
            ("reply", "q-1", {"Which colour?": "Blue", "Which fruits?": "Apple, Plum, Fig"})
        ]
        talk = said_in(pane)
        assert "? Which colour?  Blue" in talk and "? Which fruits?  Apple, Plum, Fig" in talk

    drive(scenario)


def test_a_question_is_only_left_unanswered_by_saying_so(world):
    question = headless.Event(
        "question", request="q-1", data={"input": {"questions": [COLOUR]}, "tool_use_id": "t"}
    )

    async def scenario(pilot: Pilot) -> None:
        pane = await session_asking(pilot, world, question, WAIT, DONE)
        # Escape backs out of typing an answer, and no more than that.
        await pilot.press("down", "down", "enter")  # Something else…
        await pilot.pause()
        await pilot.press(*"hm", "tab")
        await pilot.pause()
        assert pilot.app.focused is pane.query_one(Input)  # Tab changes no tabs while you type
        await pilot.press("escape")
        await pilot.pause()
        assert pane.waiting and world.sessions[0].answered == []
        assert pilot.app.focused is pane.query_one(".choices", OptionList)
        # From the choices it's the way back to the list, with the question still waiting.
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        assert pane.waiting and rows(pilot)[0][-1] == "Claude needs you"
        await open_details(pilot)
        await pilot.press("end", "enter")  # Don't answer
        await answered(pilot, pane)
        assert world.sessions[0].answered == [("deny", "q-1", "The user chose not to answer.")]
        assert "left Claude's question unanswered" in said_in(pane)

    drive(scenario)


def test_an_agent_waiting_on_you_shows_in_the_list_and_takes_the_cursor_when_you_return(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        world.script = [[ask("r-1", "git push"), WAIT, DONE]]
        pane = await screen.add_agent("bugs", "Push it")
        await until(pilot, lambda: pane.busy, "it to start")
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        world.sessions[0].go.set()
        await until(pilot, lambda: pane.waiting, "Claude to ask")
        await pilot.pause()
        assert rows(pilot)[0][0] == "▲" and rows(pilot)[0][-1] == "Claude needs you"
        assert "to look at" in pilot.app.sub_title
        # Back in its details, y is all it takes.
        assert await open_details(pilot) is screen
        await pilot.press("y")
        await answered(pilot, pane)
        assert world.sessions[0].answered == [("allow", "r-1")]
        assert rows(pilot)[0][0] == ""

    drive(scenario)


def test_what_a_tool_would_do_is_spelled_out():
    def reads(tool: str, asked: dict) -> str:
        return describe(tool, asked).plain

    assert reads("Bash", {"command": "git push\ngit status"}) == (
        "Claude wants to use Bash\n  git push\n  git status"
    )
    edit = reads("Edit", {"file_path": "a.py", "old_string": "one", "new_string": "two\nthree"})
    assert edit == "Claude wants to use Edit\n  a.py\n  - one\n  + two\n  + three"
    written = reads(
        "Write", {"file_path": "b.py", "content": "\n".join(f"l{i}" for i in range(12))}
    )
    assert written.startswith("Claude wants to use Write\n  b.py\n  + l0")
    assert written.endswith("and 4 more lines")
    assert reads("WebFetch", {"url": "https://example.com", "prompt": "x"}) == (
        "Claude wants to use WebFetch\n  https://example.com"
    )
    assert '"depth": 2' in reads("Odd", {"depth": 2})


async def pick_task(pilot: Pilot, button: str) -> None:
    """Pick the task from the library, and send it where `button` says."""
    await open_library(pilot)
    await pilot.press(*"self", "enter")
    await pilot.pause()
    pilot.app.screen.query_one(button, Button).press()


def test_a_task_can_go_to_one_session_of_claude_code_to_run_as_its_own_subagents(
    library, world, tmp_path
):
    (tmp_path / "prompts" / "self-review.md").write_text(TASK + "\n## then\nMerge them.\n")

    async def scenario(pilot: Pilot) -> None:
        await pick_task(pilot, "#run")
        await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
        screen = pilot.app.screen
        assert isinstance(screen, DetailsScreen)
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab.heading == "Self-review" and tab_names(screen) == ["Overview", "Self-review"]
        # Claude Code itself is given the lot, to run as subagents. None are oo's own.
        assert tab.prompt.startswith("Use subagents for this. Start all 3 of the agents below")
        assert "## agent: tests 2\n\nReview sam/busy.\n\nLook for missing tests." in tab.prompt
        assert tab.prompt.endswith("## once they have all finished\n\nMerge them.")
        assert world.sessions == []

    drive(scenario)


def test_a_task_can_be_typed_into_the_claude_app_as_one_prompt(library, world, tmp_path):
    (tmp_path / "prompts" / "self-review.md").write_text(TASK)

    async def scenario(pilot: Pilot) -> None:
        await pick_task(pilot, "#desktop")
        await settle(pilot)
        [link] = world.opened
        asked = parse_qs(urlsplit(link).query)["q"][0]
        assert asked.startswith("Use subagents for this.")
        assert asked.endswith("Tell me what each agent said, under its name.")
        assert world.sessions == [] and isinstance(pilot.app.screen, FleetScreen)

    drive(scenario)


def test_ssh_and_the_library_open_from_the_close_up_too(library, world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot, "down")
        terminal = await open_ssh(pilot)
        await until(pilot, lambda: "in 2222-idle" in terminal.terminal.text, "the session")
        await pilot.press("ctrl+backslash")
        await until(pilot, lambda: pilot.app.screen is screen, "the close-up")
        await open_library(pilot)
        await pilot.press(*"standup", "enter")
        await pilot.pause()
        pilot.app.screen.query_one("#run", Button).press()
        await until(pilot, lambda: screen.kept, "the session")
        assert pilot.app.screen is screen
        assert screen.kept[0].env.id == "2222-idle"

    drive(scenario)


def test_oo_ui_needs_a_terminal():
    result = CliRunner().invoke(cli.app, ["ui"])
    assert result.exit_code == 1
    assert "oo ui needs a terminal" in result.output


def test_the_pilots_wait_is_still_the_one_these_tests_shorten():
    """conftest.py shortens how long Textual's pilot sleeps after each key, by setting two
    numbers in a module Textual keeps to itself. Were a new Textual to move or rename them,
    nothing would break: these tests would just take three times as long again. So this
    fails instead, and conftest.py is where to put it right.
    """
    wait = textual._wait.wait_for_idle
    # The pilot and the app both wait with it, and it reads both numbers each time it's called.
    assert textual.pilot.wait_for_idle is wait and textual.app.wait_for_idle is wait
    assert {"SLEEP_GRANULARITY", "SLEEP_IDLE"} <= set(wait.__code__.co_names)
    assert textual._wait.SLEEP_GRANULARITY == 0.002
    # It waits for what's being animated as well, which conftest.py has be nothing.
    assert "wait_until_complete" in textual.app.App._press_keys.__code__.co_names
    assert OoApp().animation_level == "none"

    # And once the app is idle it's over in about that long, not Textual's own fiftieth of a
    # second. The best of a few, since anything else going on only makes it longer.
    async def waits() -> float:
        took = []
        for _ in range(5):
            start = time.monotonic()
            await wait(0)
            took.append(time.monotonic() - start)
        return min(took)

    assert asyncio.run(waits()) < 0.015


def blue(pilot: Pilot, row: int = 0) -> bool:
    """Whether the pull request's number in a row of the list is blue."""
    number = fleet(pilot).query_one(EnvTable).get_row_at(row)[4]
    color = number.get_style_at_offset(Console(), 0).color
    return color is not None and color.name == render.BLUE


def test_g_then_a_has_github_merge_a_pull_request_itself_and_its_number_goes_blue(world):
    waiting = PullRequest(7, "open", PR_URL, title="Add it", id="PR_7", mine=True)
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        assert not blue(pilot)
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Have GitHub merge it once it can"
        await until(pilot, lambda: world.merging, "GitHub to be asked")
        await settle(pilot)
        assert world.merging == [("PR_7", True)]
        assert "✓ GitHub will merge #7 on sam/busy itself once it can" in logged(pilot)
        # The number says so there and then, and goes on saying so once GitHub does.
        assert blue(pilot) and rows(pilot)[0][4] == "#7 open"  # the colour is all that says so
        world.github["1111-busy"] = BranchStatus(pr=replace(waiting, automerge=True), pushed=True)
        await asked_again(pilot)
        assert blue(pilot)
        # The same key turns it off again, here or in its details.
        await open_details(pilot)
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Stop GitHub merging it once it can"
        await until(pilot, lambda: len(world.merging) == 2, "GitHub to be asked")
        await settle(pilot)
        assert world.merging[1] == ("PR_7", False)
        assert "✓ GitHub won't merge #7 on sam/busy itself any more" in logged(pilot)
        await pilot.press("escape")
        await pilot.pause()
        assert not blue(pilot)
        # Turning it off yourself isn't news when GitHub next answers.
        world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)
        await asked_again(pilot)
        assert "won't be merging" not in logged(pilot)

    drive(scenario)


def test_github_saying_no_to_auto_merge_is_passed_on(world):
    ready = PullRequest(7, "approved", PR_URL, id="PR_7", checks=github.Checks("passing", passed=3))
    world.github["1111-busy"] = BranchStatus(pr=ready, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        # With no merge queue to join, one that's ready has nothing for GitHub to wait for.
        world.wont_merge = github.Clean("Pull request is in clean status")
        await on_github(pilot, "a")
        await until(pilot, lambda: world.merging, "GitHub to be asked")
        await settle(pilot)
        assert isinstance(pilot.app.screen, FleetScreen)
        assert "! #7 on sam/busy can be merged as it stands" in logged(pilot)
        world.wont_merge = github.GitHubError("Auto merge is not allowed for this repository")
        await on_github(pilot, "a")
        await until(pilot, lambda: len(world.merging) == 2, "GitHub to be asked")
        await settle(pilot)
        said = "! Couldn't turn auto-merge on for #7 on sam/busy.\n  Auto merge is not allowed"
        assert said in logged(pilot) and not blue(pilot)

    drive(scenario)


def test_one_thats_ready_goes_in_the_merge_queue_only_once_you_say_so(world):
    passed = github.Checks("passing", passed=3)
    ready = PullRequest(7, "approved", PR_URL, id="PR_7", checks=passed)
    world.github["1111-busy"] = BranchStatus(pr=ready, pushed=True, queue=21)

    async def scenario(pilot: Pilot) -> None:
        await on_github(pilot, "a")
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen) and asked.key == "y"
        assert asked.question == "Put #7 on sam/busy in the merge queue?"
        await pilot.press("n")
        await settle(pilot)
        assert world.merging == []
        await on_github(pilot, "a")
        await pilot.press("y")
        await until(pilot, lambda: world.merging, "GitHub to be asked")
        await settle(pilot)
        assert world.merging == [("PR_7", True)]
        # Going into the queue is the news then, and not that it's no longer waiting to.
        world.github["1111-busy"] = BranchStatus(
            pr=replace(ready, queued=22, queue=22), pushed=True, queue=22
        )
        await asked_again(pilot)
        assert "#7 on sam/busy: it's in the merge queue" in logged(pilot)
        assert "won't be merging" not in logged(pilot)

    drive(scenario)


def test_g_then_a_takes_a_pull_request_out_of_the_merge_queue_once_you_mean_it(world):
    queued = PullRequest(7, "approved", PR_URL, id="PR_7", queued=3, queue=22)
    world.github["1111-busy"] = BranchStatus(pr=queued, pushed=True, queue=22)

    async def scenario(pilot: Pilot) -> None:
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Take it out of the merge queue"
        assert menu.missing[GitHubScreen.UPDATE] == "the merge queue sees to that"
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen)
        assert asked.caution == "It loses its place there, 3 of 22."
        await pilot.press("y")  # it takes the capital
        await pilot.pause()
        assert pilot.app.screen is asked and world.dequeued == []
        await pilot.press("Y")
        await until(pilot, lambda: world.dequeued, "GitHub to be asked")
        await settle(pilot)
        assert world.dequeued == ["PR_7"] and world.merging == []
        assert "✓ Took #7 on sam/busy out of the merge queue" in logged(pilot)
        assert rows(pilot)[0][5] == ""  # it's no longer queued 3
        # An answer GitHub was already putting together doesn't put it back.
        fleet(pilot)._github_answered(dict(world.github), time.monotonic() - 60)
        assert rows(pilot)[0][5] == ""
        assert "out of the merge queue\n" not in logged(pilot).replace("✓ Took", "")

    drive(scenario)


def test_g_then_a_ticks_the_box_of_a_merge_queue_that_isnt_githubs(world):
    waiting = PullRequest(7, "open", PR_URL, title="Add it", id="PR_7", mine=True, box="IC_1")
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        assert not blue(pilot)
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Have the merge queue take it once it can"
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked == [("PR_7", True)] and world.merging == []
        assert "✓ The merge queue will take #7 on sam/busy once it can" in logged(pilot)
        assert blue(pilot)
        world.github["1111-busy"] = BranchStatus(pr=replace(waiting, ticked=True), pushed=True)
        await asked_again(pilot)
        assert blue(pilot)
        # The same key unticks it.
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Take it back from the merge queue"
        await until(pilot, lambda: len(world.ticked) == 2, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked[1] == ("PR_7", False)
        assert "✓ Took #7 on sam/busy back from the merge queue" in logged(pilot)
        assert not blue(pilot)
        # Unticking it yourself isn't news when GitHub next answers.
        world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)
        await asked_again(pilot)
        assert "it's out of the merge queue" not in logged(pilot)

    drive(scenario)


def test_one_thats_ready_has_its_box_ticked_or_unticked_only_once_you_say_so(world):
    passed = github.Checks("passing", passed=3)
    ready = PullRequest(7, "approved", PR_URL, id="PR_7", checks=passed, box="IC_1")
    # GitHub was told to merge it before the queue changed hands, which counts for nothing.
    world.github["1111-busy"] = BranchStatus(pr=replace(ready, automerge=True), pushed=True)
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        assert not blue(pilot)
        await on_github(pilot, "a")
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen) and asked.key == "y"
        assert asked.question == "Put #7 on sam/busy in the merge queue?"
        await pilot.press("y")
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked == [("PR_7", True)] and world.merging == []
        world.github["1111-busy"] = BranchStatus(pr=replace(ready, ticked=True), pushed=True)
        await asked_again(pilot)
        await on_github(pilot, "a")
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen) and asked.key == "Y"
        assert asked.question == "Take #7 on sam/busy back from the merge queue?"
        await pilot.press("Y")
        await until(pilot, lambda: len(world.ticked) == 2, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked[1] == ("PR_7", False)

    drive(scenario)


def test_a_box_that_went_unseen_is_ticked_when_github_wont_merge_it_itself(world):
    waiting = PullRequest(7, "open", PR_URL, id="PR_7")
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)
    world.wont_merge = github.GitHubError("Auto merge is not allowed for this repository")
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        await on_github(pilot, "a")
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.merging == [("PR_7", True)] and world.ticked == [("PR_7", True)]
        assert "✓ The merge queue will take #7 on sam/busy once it can" in logged(pilot)
        assert "Couldn't" not in logged(pilot) and blue(pilot)

    drive(scenario)


def test_the_merge_queue_unticking_a_pull_requests_box_is_bad_news(world):
    waiting = PullRequest(7, "approved", PR_URL, id="PR_7", box="IC_1", ticked=True)
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        assert blue(pilot)
        world.github["1111-busy"] = BranchStatus(pr=replace(waiting, ticked=False), pushed=True)
        await asked_again(pilot)
        assert "! #7 on sam/busy: it's out of the merge queue" in logged(pilot)
        assert not blue(pilot)

    drive(scenario)


def test_a_merge_queue_that_isnt_githubs_says_when_its_taken_one_and_why_it_let_go(world):
    passed = github.Checks("passing", passed=3)
    ticked = PullRequest(7, "approved", PR_URL, id="PR_7", checks=passed, box="IC_1", ticked=True)
    world.github["1111-busy"] = BranchStatus(pr=replace(ticked, stage="waiting"), pushed=True)
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        assert rows(pilot)[0][5] == "✓"
        world.github["1111-busy"] = BranchStatus(pr=replace(ticked, stage="queued"), pushed=True)
        await asked_again(pilot)
        assert "✓ #7 on sam/busy: it's in the merge queue" in logged(pilot)
        assert rows(pilot)[0][5] == "queued" and blue(pilot)
        # Moving on within the queue isn't news, but the list keeps up.
        world.github["1111-busy"] = BranchStatus(pr=replace(ticked, stage="testing"), pushed=True)
        await asked_again(pilot)
        assert logged(pilot).count("it's in the merge queue") == 1
        assert rows(pilot)[0][5] == "testing"
        # It's taken out as one in GitHub's queue is: only once you mean it.
        menu = await on_github(pilot, "a")
        assert menu.things[0][2] == "Take it out of the merge queue"
        assert menu.missing[GitHubScreen.UPDATE] == "the merge queue sees to that"
        asked = pilot.app.screen
        assert isinstance(asked, ConfirmScreen) and asked.key == "Y"
        assert asked.caution == "It loses its place there."
        await pilot.press("n")
        await settle(pilot)
        assert world.ticked == []
        # The queue's own checks failing on it is bad news, though it's still in there,
        # and its going back to waiting its turn is none.
        why = "queue CI failed on 89c1729: acme/tests failed"
        failed = replace(ticked, stage="failed", note=why)
        world.github["1111-busy"] = BranchStatus(pr=failed, pushed=True)
        await asked_again(pilot)
        assert f"! #7 on sam/busy: the merge queue has it as failed: {why}" in logged(pilot)
        assert rows(pilot)[0][5] == "failed" and blue(pilot)
        world.github["1111-busy"] = BranchStatus(pr=replace(ticked, stage="queued"), pushed=True)
        await asked_again(pilot)
        assert logged(pilot).count("it's in the merge queue") == 1
        # When the queue lets go of it, it says why.
        why = "failed queue CI at the front of its lane"
        gone = replace(ticked, ticked=False, stage="removed", note=why)
        world.github["1111-busy"] = BranchStatus(pr=gone, pushed=True)
        await asked_again(pilot)
        assert f"! #7 on sam/busy: it's out of the merge queue: {why}" in logged(pilot)
        assert rows(pilot)[0][5] == "✓" and not blue(pilot)

    drive(scenario)


def test_g_then_a_takes_one_out_of_a_merge_queue_that_isnt_githubs(world):
    passed = github.Checks("passing", passed=3)
    queued = PullRequest(
        7, "approved", PR_URL, id="PR_7", checks=passed, box="IC_1", ticked=True, stage="queued"
    )
    world.github["1111-busy"] = BranchStatus(pr=queued, pushed=True)
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        await on_github(pilot, "a")
        await pilot.press("Y")
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked == [("PR_7", False)] and world.dequeued == []
        assert "✓ Took #7 on sam/busy out of the merge queue" in logged(pilot)
        assert rows(pilot)[0][5] == "✓" and not blue(pilot)  # its checks again, not `queued`
        # The queue is a while letting go of it, and none of that is news: you did it.
        world.github["1111-busy"] = BranchStatus(pr=replace(queued, ticked=False), pushed=True)
        await asked_again(pilot)
        gone = replace(queued, ticked=False, stage="removed", note="removed by request (sam)")
        world.github["1111-busy"] = BranchStatus(pr=gone, pushed=True)
        await asked_again(pilot)
        assert "it's in the merge queue" not in logged(pilot)
        assert "it's out of the merge queue" not in logged(pilot)

    drive(scenario)


def test_zippy_is_asked_after_github_for_the_place_and_how_long_the_line_is(world, monkeypatch):
    passed = github.Checks("passing", passed=3)
    queued = PullRequest(
        7,
        "approved",
        PR_URL,
        id="PR_7",
        checks=passed,
        box="IC_1",
        ticked=True,
        stage="queued",
        site="https://zippy.example.com",
    )
    world.github["1111-busy"] = BranchStatus(pr=queued, pushed=True)
    world.box = "IC_1"
    asked: list[tuple[str, tuple[str, str], str, str]] = []
    apps: list[textual.app.App] = []

    def ask(env_id, repo, site):
        # Said apart from GitHub at the end of the strip, while it's being asked.
        strip = ""
        if apps:
            time.sleep(0.2)
            strip = shown(apps[0].screen.query_one("#asking", Static))
        asked.append((env_id, repo, site, strip))
        return zippy.Line({41: 1, 12: 2, 7: 3} | {n: n for n in range(100, 175)})

    monkeypatch.setattr(zippy, "ask", ask)

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][5] == "queued 3", "Zippy's answer")
        apps.append(pilot.app)
        await pilot.press("r")
        await until(pilot, lambda: asked and asked[-1][3], "Zippy to be asked again")
        assert asked[-1][:3] == ("1111-busy", ("acme", "widgets"), "https://zippy.example.com")
        assert asked[-1][3].endswith("syncing Zippy")
        corner = str(fleet(pilot).query_one("#detail", Static).border_title)
        assert corner == "mq length 78"
        await on_github(pilot, "a")
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen)
        assert confirm.caution == "It loses its place there, 3 of 78."

    drive(scenario, size=(140, 40))


def test_the_settings_say_where_zippy_is_for_when_its_comment_doesnt(world, tmp_path, monkeypatch):
    passed = github.Checks("passing", passed=3)
    # Not in the queue, so the queue's comment has no link to say where its site is.
    waiting = PullRequest(
        7, "approved", PR_URL, id="PR_7", checks=passed, box="IC_1", stage="not queued"
    )
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)
    asked: list[str] = []

    def ask(env_id, repo, site):
        asked.append(site)
        return zippy.Line({n: n for n in range(1, 41)})

    monkeypatch.setattr(zippy, "ask", ask)

    async def scenario(pilot: Pilot) -> None:
        corner = lambda: str(fleet(pilot).query_one("#detail", Static).border_title)  # noqa: E731
        await settle(pilot)
        assert asked == [] and corner() == ""
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        where = settings.query_one("#zippy", Input)
        assert where.value == ""
        # Only the address of a site: it's told who the environment is.
        for odd in (
            "zippy.example.com",
            "http://zippy.example.com",
            "https://zippy.example.com/api",
        ):
            where.value = odd
            settings.query_one("#save", Button).press()
            await pilot.pause()
            assert pilot.app.screen is settings
            assert "the address of a site alone" in shown(settings.query_one("#problem", Static))
        where.value = "https://zippy.example.com/"
        settings.query_one("#save", Button).press()
        await pilot.pause()
        kept = json.loads((tmp_path / "prompts" / "settings.json").read_text())
        assert kept["zippy"] == "https://zippy.example.com"
        await pilot.press("r")
        await until(pilot, lambda: corner() == "mq length 40", "Zippy's answer")
        assert asked[-1] == "https://zippy.example.com"
        assert rows(pilot)[0][5] == "✓"  # it isn't in the queue, so it's its checks as ever

    drive(scenario, size=(140, 40))


def test_a_merge_queue_unticking_the_box_as_it_comes_to_merge_one_isnt_news(world):
    passed = github.Checks("passing", passed=3)
    queued = PullRequest(
        7, "approved", PR_URL, id="PR_7", checks=passed, box="IC_1", ticked=True, stage="queued"
    )
    world.github["1111-busy"] = BranchStatus(pr=queued, pushed=True)
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        landing = replace(queued, ticked=False)
        world.github["1111-busy"] = BranchStatus(pr=landing, pushed=True)
        await asked_again(pilot)
        assert "merge queue" not in logged(pilot)
        assert rows(pilot)[0][5] == "queued" and blue(pilot)
        # There's no box left to untick, so it can't be taken out from here.
        menu = await on_github(pilot, "a")
        assert pilot.app.screen is menu
        assert menu.missing[GitHubScreen.MERGE] == "the merge queue is finishing with it"
        await pilot.press("escape")
        await settle(pilot)
        assert world.ticked == []
        # If it can't be landed after all, that's news, with why.
        why = "could not land: GitHub was too slow"
        world.github["1111-busy"] = BranchStatus(
            pr=replace(landing, stage="removed", note=why), pushed=True
        )
        await asked_again(pilot)
        assert f"! #7 on sam/busy: it's out of the merge queue: {why}" in logged(pilot)

    drive(scenario)


def test_a_box_the_queue_unticks_for_oos_own_update_is_ticked_again(world):
    waits = {"box": "IC_1", "ticked": True, "stage": "waiting"}
    pushed = {"ticked": False, "stage": "removed", "note": "new commits were pushed"}
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        failing(world, **waits)
        await asked_again(pilot)
        await on_github(pilot, "m")
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        # The update is on GitHub, and the queue hasn't got round to it yet.
        failing(world, head="d" * 40, **waits)
        await asked_again(pilot)
        assert world.ticked == []
        # Then it lets go of it, which oo puts right without calling it news.
        failing(world, head="d" * 40, **{**waits, **pushed})
        await asked_again(pilot)
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked == [("PR_7", True)]
        said = "✓ Asked the merge queue to take #7 on sam/busy again since updating its branch"
        assert said in logged(pilot)
        assert "it's out of the merge queue" not in logged(pilot)
        assert blue(pilot)
        # Only the once: unticked again after that, it's news like any other.
        world.github["1111-busy"] = replace(
            world.github["1111-busy"],
            pr=replace(world.github["1111-busy"].pr, ticked=True, stage="waiting", note=""),
        )
        await asked_again(pilot)
        failing(world, head="d" * 40, **{**waits, **pushed})
        await asked_again(pilot)
        assert world.ticked == [("PR_7", True)]
        assert "it's out of the merge queue: new commits were pushed" in logged(pilot)

    drive(scenario)


def test_a_box_unticked_for_someone_elses_push_or_by_you_is_left_unticked(world):
    waits = {"box": "IC_1", "ticked": True, "stage": "waiting"}
    pushed = {"ticked": False, "stage": "removed", "note": "new commits were pushed"}
    world.box = "IC_1"

    async def scenario(pilot: Pilot) -> None:
        failing(world, **waits)
        await asked_again(pilot)
        await on_github(pilot, "m")
        await until(pilot, lambda: world.updated, "GitHub to be asked")
        await settle(pilot)
        failing(world, head="d" * 40, **waits)
        await asked_again(pilot)
        # More is pushed after oo's update, and it's that the queue lets go of it for.
        failing(world, head="e" * 40, **{**waits, **pushed})
        await asked_again(pilot)
        assert world.ticked == []
        assert "it's out of the merge queue: new commits were pushed" in logged(pilot)
        # One you untick yourself after an update stays unticked, too.
        failing(world, head="e" * 40, **waits)
        await asked_again(pilot)
        await on_github(pilot, "m")
        await until(pilot, lambda: len(world.updated) == 2, "GitHub to be asked")
        await settle(pilot)
        failing(world, head="f" * 40, **waits)
        await asked_again(pilot)
        await on_github(pilot, "a")
        await until(pilot, lambda: world.ticked, "GitHub to be asked")
        await settle(pilot)
        assert world.ticked == [("PR_7", False)]
        failing(world, head="f" * 40, **{**waits, "ticked": False})
        await asked_again(pilot)
        assert world.ticked == [("PR_7", False)]

    drive(scenario)


def test_github_no_longer_merging_a_pull_request_itself_is_bad_news(world):
    waiting = PullRequest(7, "open", PR_URL, id="PR_7", automerge=True)
    world.github["1111-busy"] = BranchStatus(pr=waiting, pushed=True)

    async def scenario(pilot: Pilot) -> None:
        assert blue(pilot)
        world.github["1111-busy"] = BranchStatus(pr=replace(waiting, automerge=False), pushed=True)
        await asked_again(pilot)
        assert "! #7 on sam/busy: GitHub won't be merging it itself any more" in logged(pilot)
        assert not blue(pilot)

    drive(scenario)


def test_the_github_menu_greys_out_what_cant_be_done_and_needs_a_pull_request(world):
    async def scenario(pilot: Pilot) -> None:
        # sam/idle has no pull request, so there's nothing to ask about, and no key for it.
        await pilot.press("down")
        assert chosen(pilot) == "2222-idle" and "g GitHub" not in keys(fleet(pilot))
        await pilot.press("g")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen)
        # sam/wrapped's is merged, with nowhere GitHub said it is.
        await pilot.press("down", "down")
        assert chosen(pilot) == "4444-done"
        menu = await on_github(pilot, "a")
        assert pilot.app.screen is menu and world.merging == []
        assert menu.missing == {
            GitHubScreen.MERGE: "it's merged",
            GitHubScreen.UPDATE: "it's merged",
            GitHubScreen.LEAVE: "that's off in the settings",
            GitHubScreen.OPEN: "it has no address yet",
        }
        await pilot.press("g")  # the key that brought it up puts it away
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen)
        # o opens the pull request in the browser, as o then p does.
        await pilot.press("up", "up", "up")
        await on_github(pilot, "o")
        assert world.opened == [PR_URL]

    drive(scenario)


# Shutting down for the day, and starting up again.


def going(name: str, label: str, state: str = "idle", *args: str) -> tmux.Kept:
    """A session that's running, whose conversation is called after it: `abc-3` for `oo-3`."""
    return tmux.Kept(name, label, None, state, f"abc-{tmux.number(name)}", args)


async def shutting_down(pilot: Pilot) -> ShutDownScreen:
    """Press S, and wait to be asked whether you meant it."""
    await pilot.press("S")
    await until(pilot, lambda: isinstance(pilot.app.screen, ShutDownScreen), "the question")
    asked = pilot.app.screen
    assert isinstance(asked, ShutDownScreen)
    return asked


async def shut_down(pilot: Pilot, key: str = "y") -> AsleepScreen:
    """Shut down, saying yes with `key`, and wait for everything to have stopped."""
    await shutting_down(pilot)
    await pilot.press(key)
    return await slept(pilot)


async def slept(pilot: Pilot) -> AsleepScreen:
    """Wait for oo to be shut down, with nothing left on its way there."""
    await until(pilot, lambda: isinstance(pilot.app.screen, AsleepScreen), "it to shut down")
    screen = pilot.app.screen
    assert isinstance(screen, AsleepScreen)
    await until(pilot, lambda: screen.phase == asleep.ASLEEP, "everything to stop")
    await settle(pilot)
    return screen


async def started_up(pilot: Pilot) -> None:
    """Wait for oo to be back at the list, with everything it set going come back."""
    await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "it to start up")
    await settle(pilot)


def stake(asked: ShutDownScreen) -> list[str]:
    """What shutting down would cost, a paragraph each, as the question puts it."""
    return shown(asked.query_one("#what", Static)).split("\n\n")


def night(screen: AsleepScreen, what: str) -> str:
    """One of the things oo says while it's shut down."""
    return shown(screen.query_one(f"#{what}", Static))


def kept_asleep(tmp_path: Path) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """What oo has on file to bring back: each environment, and its sessions with which
    conversation each is and what it was doing."""
    kept = json.loads((tmp_path / "prompts" / "asleep.json").read_text())
    return [
        (env["id"], [(s["name"], s["session"], s["state"]) for s in env["sessions"]])
        for env in kept["environments"]
    ]


def test_shift_s_shuts_down_for_the_day_and_enter_starts_it_all_up_again(world, tmp_path):
    world.kept["1111-busy"] = [
        going("oo-3", "Self-review", "idle", "--model", "opus"),
        going("oo-5", "Claude 5"),
    ]

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "2 sessions", "the list to say so")
        assert "S shut down" in keys(fleet(pilot))
        asked = await shutting_down(pilot)
        assert shown(asked.query_one("#question", Label)) == "Shut down for the day?"
        assert stake(asked) == [
            "It stops 2 environments and ends all 2 Claude Code sessions in them. Starting up "
            "starts the environments again, and each session where it left off."
        ]
        assert shown(asked.query_one("#keys", Static)) == "y shut down  ·  n cancel"
        await pilot.press("n")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen) and world.calls == []

        screen = await shut_down(pilot)
        # Every session was ended and every running environment stopped, and waited for.
        assert sorted(world.ended_all) == ["1111-busy", "2222-idle"]
        assert sorted(world.calls) == [
            ("environment", "stop", "1111-busy"),
            ("environment", "stop", "2222-idle"),
        ]
        assert world.kept == {} and [e.phase for e in world.envs] == ["stopped"] * 4
        assert kept_asleep(tmp_path) == [
            ("1111-busy", [("oo-3", "abc-3", "idle"), ("oo-5", "abc-5", "idle")]),
            ("2222-idle", []),
        ]
        assert night(screen, "headline") == "oo is asleep  ·  just now"
        assert night(screen, "summary") == "2 environments stopped  ·  2 sessions to bring back"
        assert night(screen, "rows").splitlines() == [
            "sam/busy   2 sessions    ○ stopped",
            "sam/idle   no sessions   ○ stopped",
        ]
        assert keys(screen) == "enter start up  ·  q quit"
        assert "✓ Shut down for the day 2 environments stopped, 2 sessions ended" in logged(pilot)

        # Shut down, it asks nothing of anyone: no watch is left, and Ona isn't asked again.
        assert world.watches and all(watch.stopped.is_set() for watch in world.watches)
        asked_ona = world.listed
        fleet(pilot).reload()
        fleet(pilot).action_reload()
        await settle(pilot)
        assert world.listed == asked_ona and len(world.calls) == 2
        # Nor do the list's keys do anything from here.
        await pilot.press("n", "s", "d", "o", "l", "S")
        await pilot.pause()
        assert pilot.app.screen is screen and len(world.calls) == 2

        await pilot.press("enter")
        await started_up(pilot)
        assert sorted(world.calls[2:]) == [
            ("environment", "start", "1111-busy"),
            ("environment", "start", "2222-idle"),
        ]
        # Each session is started again on the conversation it had, as it was first started.
        assert world.revived == {
            "1111-busy": [("oo-3", "abc-3", ("--model", "opus"), ""), ("oo-5", "abc-5", (), "")]
        }
        assert not (tmp_path / "prompts" / "asleep.json").exists()
        assert "✓ Started sam/busy 2 sessions back" in logged(pilot)
        assert "✓ Started up 2 environments started, 2 sessions back" in logged(pilot)
        # The list is kept up to date again, and finds them there.
        await until(pilot, lambda: rows(pilot)[0][-2] == "2 sessions", "the list to say so")
        assert world.listed > asked_ona
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 2, "their tabs")
        assert tab_names(screen) == ["Overview", "Self-review", "Claude 5"]

    drive(scenario, size=(200, 40))


def test_sessions_mid_turn_can_be_waited_for_before_shutting_down(world, tmp_path):
    def kept(state: str) -> list[tmux.Kept]:
        return [going("oo-1", "Fix", state), going("oo-2", "Ask", "waiting"), going("oo-3", "Rest")]

    world.kept["1111-busy"] = kept("working")

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 waiting", "the list to say so")
        asked = await shutting_down(pilot)
        assert stake(asked)[1:] == [
            "1 session is in the middle of a turn: Fix in sam/busy. Cut short, a session is "
            "told what happened once it's back, and carries on.",
            "1 session is waiting on you: Ask in sam/busy. Each is told what happened once "
            "it's back, and asks again.",
        ]
        said = "w shut down when they finish  ·  Y cut them short now  ·  n cancel"
        assert shown(asked.query_one("#keys", Static)) == said
        # Cutting a turn short takes a capital. A y typed out of habit does nothing.
        await pilot.press("y")
        await pilot.pause()
        assert pilot.app.screen is asked and world.calls == []
        await pilot.press("w")
        await pilot.pause()
        assert shown(asked.query_one("#question", Label)) == (
            "Shutting down once every turn has finished"
        )
        assert stake(asked) == ["1 session is still in the middle of a turn: Fix in sam/busy."]
        assert shown(asked.query_one("#keys", Static)) == "Y cut them short now  ·  n cancel"
        await pilot.pause(0.1)
        assert pilot.app.screen is asked and world.calls == [] and world.ended_all == []

        # Its turn ends, and oo shuts down without being asked again.
        world.kept["1111-busy"] = kept("idle")
        screen = await slept(pilot)
        assert kept_asleep(tmp_path)[0] == (
            "1111-busy",
            [("oo-1", "abc-1", "idle"), ("oo-2", "abc-2", "waiting"), ("oo-3", "abc-3", "idle")],
        )
        # The one that was waiting on you would never have finished, and was cut short.
        assert night(screen, "rows").splitlines()[0] == (
            "sam/busy   3 sessions, 1 cut mid-turn   ○ stopped"
        )
        await pilot.press("enter")
        await started_up(pilot)
        told = {name: said for name, _, _, said in world.revived["1111-busy"]}
        assert told["oo-1"] == told["oo-3"] == ""
        assert told["oo-2"].startswith("This session was ended at ")
        assert "✓ Started sam/busy 3 sessions back, 1 carrying on from where it was cut" in logged(
            pilot
        )
        assert "3 sessions back, 1 carrying on from where it was cut" in logged(pilot)

    drive(scenario)


def test_sessions_cut_short_mid_turn_are_told_what_happened_once_theyre_back(world, tmp_path):
    world.kept["1111-busy"] = [going("oo-1", "Fix", "working"), going("oo-2", "Rest")]
    world.kept["2222-idle"] = [going("oo-1", "Port", "working")]

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[1][-2] == "1 working", "the list to say so")
        asked = await shutting_down(pilot)
        assert stake(asked)[1].startswith(
            "2 sessions are in the middle of a turn: Fix in sam/busy, Port in sam/idle."
        )
        await pilot.press("Y")
        screen = await slept(pilot)
        assert night(screen, "summary") == "2 environments stopped  ·  3 sessions to bring back"
        await pilot.press("enter")
        await started_up(pilot)
        [(_, _, _, fix), (_, _, _, rest)] = world.revived["1111-busy"]
        [(_, _, _, port)] = world.revived["2222-idle"]
        assert rest == "" and fix == port
        # It's told when it was ended, that nothing went wrong, and to carry on.
        at = datetime.fromisoformat(json.loads(json.dumps(fix.split(" at ")[1][:16])))
        assert abs((at.replace(tzinfo=UTC) - NOW).total_seconds()) < 300
        assert "routine end-of-day shut down to save compute" in fix
        assert "Then continue what you were doing." in fix
        said = "2 environments started, 3 sessions back, 2 carrying on from where they were cut"
        assert f"✓ Started up {said}" in logged(pilot)
        # They're at work again by the time the list is back.
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")

    drive(scenario)


def test_oo_opened_while_shut_down_is_still_asleep_and_asks_nothing(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    # Counted from now, not from when the tests began, which may be a minute ago by here.
    since = datetime.now(UTC) - timedelta(hours=14, minutes=2, seconds=20)
    at = since.isoformat(timespec="seconds")
    session = {"name": "oo-1", "label": "Fix", "state": "working", "session": "abc-1", "args": []}
    environments = [{"id": "1111-busy", "name": "sam/busy", "sessions": [session]}]
    (tmp_path / "prompts" / "asleep.json").write_text(
        json.dumps({"at": at, "environments": environments})
    )
    world.envs[0] = replace(world.envs[0], phase="stopped")

    async def scenario(pilot: Pilot) -> None:
        screen = pilot.app.screen
        assert isinstance(screen, AsleepScreen) and screen.phase == asleep.ASLEEP
        await pilot.pause(0.1)
        assert world.listed == 0 and world.watches == [] and world.signed_in == []
        assert night(screen, "headline") == "oo is asleep  ·  14h 02m"
        assert night(screen, "summary") == (
            "1 environment stopped  ·  1 session to bring back  ·  "
            "about 14 environment-hours not run"
        )
        assert night(screen, "rows") == "sam/busy   1 session, 1 cut mid-turn"
        # Its eyes are shut, and stay that way.
        assert "╶───╴ ╶───╴" in night(screen, "sky") and "●" not in night(screen, "sky")
        await pilot.press("enter")
        await started_up(pilot)
        assert world.calls == [("environment", "start", "1111-busy")]
        [(name, conversation, _, told)] = world.revived["1111-busy"]
        assert (name, conversation) == ("oo-1", "abc-1")
        assert told.startswith(f"This session was ended at {at[:16].replace('T', ' ')} UTC")

    drive(scenario)


def test_q_quits_and_leaves_oo_shut_down(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        await shut_down(pilot)
        await pilot.press("q")
        await pilot.pause()
        assert oo(pilot).leaving

    drive(scenario)
    assert [env for env, _ in kept_asleep(tmp_path)] == ["1111-busy", "2222-idle"]


def test_an_environment_that_wont_start_is_yours_to_try_again_or_leave_behind(world, tmp_path):
    world.kept["1111-busy"] = [going("oo-1", "Fix")]

    async def scenario(pilot: Pilot) -> None:
        screen = await shut_down(pilot)
        world.fail["start 2222-idle"] = "quota exceeded"
        await pilot.press("enter")
        await until(pilot, lambda: screen.phase == asleep.STUCK, "it to give up")
        assert night(screen, "headline") == "oo couldn't bring everything back"
        assert night(screen, "rows").splitlines() == [
            "sam/busy   1 session     ✓ started, 1 session back",
            "sam/idle   no sessions   ✕ Ona couldn't start sam/idle. quota exceeded",
        ]
        said = "enter try again  ·  W wake up without them  ·  q quit"
        assert keys(screen) == said
        # What's back is no longer something to bring back. The other still is.
        assert kept_asleep(tmp_path) == [("2222-idle", [])]
        assert "✗ Couldn't bring sam/idle back." in logged(pilot)
        # Trying again tries only what's left.
        world.fail.clear()
        await pilot.press("enter")
        await started_up(pilot)
        starts = [call for call in world.calls if call[1] == "start"]
        assert sorted(starts) == [
            ("environment", "start", "1111-busy"),
            ("environment", "start", "2222-idle"),
            ("environment", "start", "2222-idle"),
        ]
        assert len(world.revived["1111-busy"]) == 1
        assert not (tmp_path / "prompts" / "asleep.json").exists()

    drive(scenario)


def test_shift_w_wakes_up_without_what_couldnt_be_brought_back(world, tmp_path):
    world.kept["2222-idle"] = [going("oo-1", "Fix")]

    async def scenario(pilot: Pilot) -> None:
        screen = await shut_down(pilot)
        # W is for when something's been left behind, and does nothing before then.
        await pilot.press("W")
        await pilot.pause()
        assert pilot.app.screen is screen
        # It starts, but can't be reached to start its session again.
        world.unreachable.add("2222-idle")
        await pilot.press("enter")
        await until(pilot, lambda: screen.phase == asleep.STUCK, "it to give up")
        assert night(screen, "rows").splitlines()[1] == (
            "sam/idle   1 session     ✕ Couldn't start the sessions again in the environment."
        )
        await pilot.press("W")
        await started_up(pilot)
        assert "! Started up without sam/idle." in logged(pilot)
        assert not (tmp_path / "prompts" / "asleep.json").exists()

    drive(scenario)


def test_what_cant_be_brought_back_is_said_and_holds_nothing_up(world, tmp_path):
    # One an earlier oo started, whose conversation nothing says, and one whose conversation
    # Claude Code has lost track of by the morning.
    world.kept["1111-busy"] = [
        going("oo-1", "Fix"),
        tmux.Kept("oo-2", "Old"),
        going("oo-3", "Gone"),
    ]

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "3 sessions", "the list to say so")
        asked = await shutting_down(pilot)
        assert stake(asked)[1:] == [
            "1 session has no conversation on record, and won't come back: Old in sam/busy."
        ]
        assert shown(asked.query_one("#keys", Static)) == "Y shut down  ·  n cancel"
        await pilot.press("y")
        await pilot.pause()
        assert pilot.app.screen is asked  # losing one takes the capital
        await pilot.press("Y")
        screen = await slept(pilot)
        assert night(screen, "rows").splitlines()[0] == (
            "sam/busy   3 sessions, 1 can't come back   ○ stopped"
        )
        assert night(screen, "summary") == "2 environments stopped  ·  3 sessions to bring back"
        # One of the two is deleted overnight.
        world.forgotten.add("abc-3")
        world.envs = [env for env in world.envs if env.id != "2222-idle"]
        await pilot.press("enter")
        await started_up(pilot)
        assert world.revived == {
            "1111-busy": [("oo-1", "abc-1", (), ""), ("oo-3", "abc-3", (), "")]
        }
        assert "! Started sam/busy, but Gone, Old didn't come back." in logged(pilot)
        assert "! sam/idle was deleted while oo was asleep." in logged(pilot)
        assert "✓ Started up 1 environment started, 1 session back" in logged(pilot)
        assert [call for call in world.calls if call[1] == "start"] == [
            ("environment", "start", "1111-busy")
        ]

    drive(scenario)


def test_shutting_down_from_an_environments_details_cuts_oos_own_agents_short(world, tmp_path):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert "S shut down" in keys(screen)
        await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: screen.working == 1, "it to start")
        ran = fleet(pilot).began("standup", fleet(pilot).envs[0])
        await open_in(pilot, "t")  # an SSH session too, left open on it
        await until(pilot, lambda: isinstance(pilot.app.screen, TerminalScreen), "the terminal")
        await pilot.press("ctrl+backslash")
        await until(pilot, lambda: pilot.app.screen is screen, "its details")
        asked = await shutting_down(pilot)
        assert stake(asked)[1:] == [
            "1 agent of oo's own is at work, and will be cut short for good."
        ]
        await pilot.press("Y")
        night = await slept(pilot)
        # Everything that was open on an environment is put away, and what was running is over.
        assert pilot.app.screen_stack == [fleet(pilot), night]
        assert oo(pilot).details == {} and oo(pilot).terminals == {}
        assert world.sessions[0].stopped and screen.over
        assert ran.state == "cut short"
        # Its agent finding out it was stopped changes nothing, and tells nobody.
        fleet(pilot).ended(ran, False, "It stopped before finishing.")
        await pilot.pause()
        assert ran.state == "cut short" and not pilot.app._notifications
        kept = json.loads((tmp_path / "prompts" / "ran.json").read_text())["ran"]
        assert [each["state"] for each in kept] == ["cut short"]

    drive(scenario, size=(200, 40))


def test_an_environment_ona_wont_stop_can_be_asked_about_again(world, tmp_path):
    world.kept["1111-busy"] = [going("oo-1", "Fix", "working")]
    world.unreachable.add("1111-busy")
    world.fail["stop 2222-idle"] = "quota exceeded"

    async def scenario(pilot: Pilot) -> None:
        await until(pilot, lambda: rows(pilot)[0][-2] == "1 working", "the list to say so")
        screen = await shut_down(pilot, "Y")
        # One that can't be reached to end its sessions is stopped all the same, which ends
        # them, and what its watch last heard of them is what's kept.
        assert world.ended_all == ["2222-idle"]
        assert kept_asleep(tmp_path)[0] == ("1111-busy", [("oo-1", "abc-1", "working")])
        assert night(screen, "rows").splitlines() == [
            "sam/busy   1 session, 1 cut mid-turn   ○ stopped",
            "sam/idle   no sessions                 ✕ Ona couldn't stop sam/idle. quota exceeded",
        ]
        assert keys(screen) == "enter start up  ·  s stop them again  ·  q quit"
        assert "✗ Ona couldn't stop sam/idle. quota exceeded" in logged(pilot)
        assert "✓ Shut down for the day 1 environment stopped, 1 session ended" in logged(pilot)
        world.fail.clear()
        await pilot.press("s")
        await until(pilot, lambda: not screen.unstopped, "it to stop")
        await slept(pilot)
        assert (
            night(screen, "rows").splitlines()[1]
            == "sam/idle   no sessions                 ○ stopped"
        )
        assert keys(screen) == "enter start up  ·  q quit"
        assert world.calls.count(("environment", "stop", "2222-idle")) == 2
        await pilot.press("s")  # with nothing left to stop, it does nothing
        await pilot.pause()
        assert world.calls.count(("environment", "stop", "2222-idle")) == 2

    drive(scenario)


def test_with_nothing_running_theres_nothing_to_shut_down(world):
    world.envs = [replace(env, phase="stopped") for env in world.envs]

    async def scenario(pilot: Pilot) -> None:
        assert "shut down" not in keys(fleet(pilot))
        await pilot.press("S")
        await pilot.pause()
        assert isinstance(pilot.app.screen, FleetScreen)
        [told] = pilot.app._notifications
        assert told.message == "Nothing is running, so there's nothing to shut down."

    drive(scenario)


def test_starting_up_waits_for_ona_to_answer(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        screen = await shut_down(pilot)
        world.ona_down = True
        await pilot.press("enter")
        await until(pilot, lambda: screen.problem, "it to say so")
        await settle(pilot)
        assert screen.phase == asleep.ASLEEP
        assert night(screen, "problem") == (
            "ona couldn't list your environments. connection refused"
        )
        assert keys(screen) == "enter start up  ·  q quit"
        assert [env for env, _ in kept_asleep(tmp_path)] == ["1111-busy", "2222-idle"]
        world.ona_down = False
        await pilot.press("enter")
        await started_up(pilot)
        assert not (tmp_path / "prompts" / "asleep.json").exists()

    drive(scenario)


def test_an_environment_still_stopping_is_waited_for_before_its_started(world, tmp_path):
    async def scenario(pilot: Pilot) -> None:
        await shut_down(pilot)
        # Ona is still on its way to stopping one when you start up again.
        world.envs[1] = replace(world.envs[1], phase="stopping")
        asked = world.listed
        await pilot.press("enter")
        await until(pilot, lambda: world.listed > asked + 2, "Ona to be asked how it's going")
        assert ("environment", "start", "2222-idle") not in world.calls
        world.envs[1] = replace(world.envs[1], phase="stopped")
        await started_up(pilot)
        assert ("environment", "start", "2222-idle") in world.calls

    drive(scenario)


def test_oos_eyes_are_shut_while_its_asleep_and_open_when_its_up():
    shut = [asleep.sky(frame, asleep.SHUT).plain.splitlines() for frame in range(6)]
    assert all(len(lines) == 5 and "╶───╴ ╶───╴" in lines[2] for lines in shut)
    # Z's drift up from them, and then there are none for a moment.
    assert ["".join(lines[1:4]).count("z") + "".join(lines[1:4]).count("Z") for lines in shut] == [
        1, 2, 3, 2, 1, 0,
    ]  # fmt: skip
    opened = asleep.sky(0, asleep.OPEN).plain.splitlines()
    assert opened[1:4] == [
        "    ╭───╮ ╭───╮    ",
        "    │●  │ │●  │    ",
        "    ╰───╯ ╰───╯    ",
    ]
    assert "│ ● │ │ ● │" in asleep.sky(3, asleep.OPEN).plain  # and they look about
    drowsy = asleep.sky(0, asleep.DROWSY).plain.splitlines()
    assert [line.strip() for line in drowsy[1:4]] == ["", "╭───╮ ╭───╮", "╰───╯ ╰───╯"]
    # The stars around them come and go.
    assert shut[0][0] != shut[2][0] and len(shut[0][0]) == asleep.WIDE


def test_how_long_oo_has_been_asleep_is_said_as_youd_say_it_of_a_night():
    said = [asleep.lasted(seconds) for seconds in (0, 59, 60, 3599, 3600, 50_520, 172_800 + 7200)]
    assert said == ["just now", "just now", "1m", "59m", "1h 00m", "14h 02m", "2d 2h"]


# The messages agents send each other (OOCP), under the list and in the log.


def sent(world, env_id, session, text, when=None, n=[0]):  # noqa: B006
    """A session in an environment is sent a message, which its watch tells of."""
    n[0] += 1
    when = when or datetime.now(UTC)
    world.mail.setdefault(env_id, []).append(
        tmux.Mailed(session, f"{when:%Y%m%dT%H%M%S}-1-{n[0]}", text)
    )


def from_agent(to, body, address="busy", session="oo-1", label="Exports"):
    return agents.envelope(agents.Sender(address, session, label), to, body)


def lines_of(pilot: Pilot, within=None) -> list[MessageLine]:
    return list((within or fleet(pilot)).query(MessageLine))


def going_to(panel: Messages) -> str:
    """Who the next message written is for, as it says beside where it's written."""
    return str(panel.query_one("#to", Static).content)


def reads(line: MessageLine) -> str:
    """What a message's line shows, as it's laid out."""
    console = Console(width=line.size.width, color_system=None)
    with console.capture() as capture:
        console.print(line.content)
    return "\n".join(each.rstrip() for each in capture.get().splitlines()).rstrip()


def test_the_messages_agents_send_show_under_the_list_two_lines_each_until_clicked(world):
    long = "Rebased onto main. " + "The export job now pages its results. " * 12 + "\n\nDone."

    async def scenario(pilot: Pilot) -> None:
        panel = fleet(pilot).query_one(Messages)
        assert panel.display and panel.border_title == "OOCP · messages between agents"
        # With none yet, it says so, and the line under them says how one is sent.
        assert str(panel.query_one("#none-yet").render()) == "No messages yet."
        write = panel.query_one(Write)
        assert write.placeholder == "Message your agents: enter sends it, tab picks who it's to"
        assert going_to(panel) == "<all>"
        table = fleet(pilot).query_one(EnvTable)
        assert panel.size.height * 2 <= table.size.height + 2  # the bottom third

        sent(world, "2222-idle", "oo-2", from_agent(agents.YOU, long))
        await until(pilot, lambda: lines_of(pilot), "the message")
        assert not panel.query("#none-yet")
        (line,) = lines_of(pilot)
        await pilot.pause()
        said = reads(line)
        assert "busy oo-1 → idle oo-2  Rebased onto main." in said
        assert line.size.height == 2 and said.endswith("…") and "Done." not in said

        await pilot.click(MessageLine)
        await pilot.pause()
        said = reads(line)
        assert line.size.height > 2 and said.endswith("  Done.") and "…" not in said
        assert isinstance(pilot.app.focused, EnvTable)  # the keys are still the list's

        await pilot.click(MessageLine)
        await pilot.pause()
        assert line.size.height == 2

    drive(scenario)


def test_a_short_message_is_a_line_and_one_from_you_says_so(world):
    async def scenario(pilot: Pilot) -> None:
        sent(
            world, "1111-busy", "oo-1", agents.envelope(None, agents.EVERYONE, "Stop for the day.")
        )
        await until(pilot, lambda: lines_of(pilot), "the message")
        (line,) = lines_of(pilot)
        await pilot.pause()
        assert line.size.height == 1
        assert reads(line).endswith("you → everyone  Stop for the day.")

    drive(scenario)


def test_a_message_to_several_agents_shows_once_and_says_who_has_it(world):
    async def scenario(pilot: Pilot) -> None:
        text = from_agent(agents.IN_GROUP + "Exports epic", "Main moved: rebase.", "work")
        at = datetime.now(UTC)
        sent(world, "1111-busy", "oo-1", text, at)
        sent(world, "2222-idle", "oo-1", text, at + timedelta(seconds=1))
        sent(world, "2222-idle", "oo-2", text, at + timedelta(seconds=2))
        sent(world, "2222-idle", "oo-2", from_agent(agents.YOU, "And you: push."), at)
        await until(pilot, lambda: len(lines_of(pilot)) == 2, "both messages")
        await pilot.pause(0.1)
        first, second = sorted(lines_of(pilot), key=lambda line: line.said.to)
        assert first.said.to == "group Exports epic"
        assert sorted(first.said.reached) == ["busy oo-1", "idle oo-1", "idle oo-2"]
        assert second.said.to == "idle oo-2"
        first.toggle()
        await pilot.pause()
        assert "Given to 3 agents: " in reads(first)

    drive(scenario)


def test_messages_are_shown_in_the_order_they_were_sent_whichever_watch_tells_first(world):
    async def scenario(pilot: Pilot) -> None:
        at = datetime.now(UTC)
        sent(world, "1111-busy", "oo-1", from_agent(agents.YOU, "Third."), at)
        await until(pilot, lambda: len(lines_of(pilot)) == 1, "the first told")
        sent(world, "2222-idle", "oo-1", from_agent(agents.YOU, "First."), at - timedelta(hours=30))
        sent(world, "2222-idle", "oo-1", from_agent(agents.YOU, "Second."), at - timedelta(hours=1))
        await until(pilot, lambda: len(lines_of(pilot)) == 3, "them all")
        assert [line.said.body for line in lines_of(pilot)] == ["First.", "Second.", "Third."]
        # One from another day says which.
        await pilot.pause()
        old = at.astimezone() - timedelta(hours=30)
        assert f"{old:%b} {old.day} {old:%H:%M}" in reads(lines_of(pilot)[0])

    drive(scenario)


def test_shift_m_puts_the_messages_away_and_brings_them_back_and_its_remembered(world):
    async def scenario(pilot: Pilot) -> None:
        panel = fleet(pilot).query_one(Messages)
        await pilot.press("M")
        assert not panel.display and store.Settings.load().messages is False
        # What's sent meanwhile is there when they're brought back.
        sent(world, "1111-busy", "oo-1", from_agent(agents.YOU, "Still here."))
        await until(pilot, lambda: lines_of(pilot), "the message")
        # Saving the settings leaves them away.
        await pilot.press("comma")
        await pilot.pause()
        pilot.app.screen.query_one("#save", Button).press()
        await until(pilot, lambda: pilot.app.screen is fleet(pilot), "the settings to close")
        assert not panel.display and store.Settings.load().messages is False
        await pilot.press("M")
        assert panel.display and store.Settings.load().messages is True
        # Put away while you're writing in them, the keys are the list's again.
        await pilot.press("m")
        assert panel.writing
        fleet(pilot).action_messages()
        await pilot.pause()
        assert not panel.display and isinstance(pilot.app.focused, EnvTable)
        # And m, to write one, brings them back.
        await pilot.press("m")
        assert panel.display and panel.writing and store.Settings.load().messages is True

    drive(scenario)
    # And oo opens next time the way it was left.
    store.Settings(messages=False).save()

    async def again(pilot: Pilot) -> None:
        assert not fleet(pilot).query_one(Messages).display

    drive(again)


@pytest.fixture
def agents_at_work(world):
    """Sessions in the two running environments, one of which is in a group."""
    grouped(world, "Exports epic", "2222-idle")
    world.kept["1111-busy"] = [tmux.Kept("oo-1", "Fix the build", state="working")]
    world.kept["2222-idle"] = [
        tmux.Kept("oo-1", "Plan", state="idle"),
        tmux.Kept("oo-2", "Notes", state="waiting"),
    ]


async def messaging(pilot: Pilot) -> Messages:
    """Go to where a message is written, once the list knows of the sessions there are."""
    await until(pilot, lambda: len(fleet(pilot).oo.found) == 2, "the sessions")
    await pilot.press("m")
    panel = fleet(pilot).query_one(Messages)
    assert panel.writing
    return panel


def test_m_writes_a_message_to_every_agent_and_enter_sends_it(world, agents_at_work):
    async def scenario(pilot: Pilot) -> None:
        panel = await messaging(pilot)
        assert keys(fleet(pilot)) == "enter send  ·  tab who it's to  ·  esc back to the list"
        assert panel.query_one("#to").has_class("-on")
        # What's typed is the message's, whatever the letters do in the list.
        await pilot.press(*"stop, all of you? q")
        assert pilot.app.screen is fleet(pilot) and not world.calls
        assert panel.query_one(Write).value == "stop, all of you? q"
        await pilot.press("enter")
        await until(pilot, lambda: len(world.posted) == 2, "it to be sent")
        text = agents.envelope(None, agents.EVERYONE, "stop, all of you? q")
        assert sorted(world.posted) == [("1111-busy", text, ""), ("2222-idle", text, "")]
        # The line is empty again, and still where you type, for the next one.
        assert panel.query_one(Write).value == "" and panel.writing
        await until(pilot, lambda: "Sent your message to 3 agents" in logged(pilot), "the log")
        assert 'oo send --all "…"' in logged(pilot)
        # It shows among the messages once the environments have it, as one message.
        await until(pilot, lambda: lines_of(pilot), "the message")
        await pilot.pause(0.1)
        (line,) = lines_of(pilot)
        assert (line.said.by, line.said.to, len(line.said.reached)) == ("you", "everyone", 3)
        # Nothing written is nothing sent.
        await pilot.press("space", "enter")
        await pilot.pause(0.1)
        assert len(world.posted) == 2
        # Esc goes back to the list, and its keys.
        await pilot.press("escape")
        assert isinstance(pilot.app.focused, EnvTable) and "m message" in keys(fleet(pilot))
        assert not panel.query_one("#to").has_class("-on")

    drive(scenario, size=(200, 40))


def test_tab_lists_who_a_message_can_be_for_to_choose_from(world, agents_at_work):
    async def scenario(pilot: Pilot) -> None:
        panel = await messaging(pilot)
        await pilot.press("tab")
        picking = pilot.app.screen
        assert isinstance(picking, ToScreen)
        listed = picking.query_one(OptionList)
        said = [str(listed.get_option_at_index(i).prompt) for i in range(listed.option_count)]
        assert [" ".join(line.split()) for line in said] == [
            "<all> 3 agents in 2 environments ✓",
            "<group Exports epic> 2 agents",
            "<busy> 1 agent",
            "<busy oo-1> Fix the build · working",
            "<idle> 2 agents",
            "<idle oo-1> Plan · idle",
            "<idle oo-2> Notes · waiting",
        ]
        # Esc leaves it going where it was.
        await pilot.press("down", "escape")
        assert pilot.app.screen is fleet(pilot) and panel.writing
        assert going_to(panel) == "<all>"

        # The arrows move over it, and so does Tab. Enter chooses.
        await pilot.press("tab", "down", "tab", "up", "enter")
        assert pilot.app.screen is fleet(pilot) and panel.writing
        assert going_to(panel) == "<group Exports epic>"
        await pilot.press(*"rebase", "enter")
        await until(pilot, lambda: world.posted, "it to be sent")
        text = agents.envelope(None, agents.IN_GROUP + "Exports epic", "rebase")
        assert world.posted == [("2222-idle", text, "")]
        await until(pilot, lambda: "oo send --group 'Exports epic'" in logged(pilot), "the log")

        # The list opens on who it's going to now. One session is the last of them here.
        await pilot.press("tab")
        assert pilot.app.screen.query_one(OptionList).highlighted == 1
        await pilot.press("end", "enter")
        assert going_to(panel) == "<idle oo-2>"
        await pilot.press(*"you?", "enter")
        await until(pilot, lambda: len(world.posted) == 2, "it to be sent")
        assert world.posted[1] == ("2222-idle", agents.envelope(None, agents.YOU, "you?"), "oo-2")
        await until(pilot, lambda: 'oo send idle -s oo-2 "…"' in logged(pilot), "the log")
        # And one environment.
        await pilot.press("tab", "up", "up", "enter")
        assert going_to(panel) == "<idle>"
        await pilot.press(*"both", "enter")
        await until(pilot, lambda: len(world.posted) == 3, "it to be sent")
        text = agents.envelope(None, agents.IN + "idle", "both")
        assert world.posted[2] == ("2222-idle", text, "")

    drive(scenario)


def test_a_message_nobody_can_be_given_says_so(world, agents_at_work):
    async def scenario(pilot: Pilot) -> None:
        panel = await messaging(pilot)
        await pilot.press("tab", "end", "enter")
        assert going_to(panel) == "<idle oo-2>"
        # The session it was for hasn't begun, so it can't be given anything.
        world.kept["2222-idle"][1] = tmux.Kept("oo-2", "Notes")
        await pilot.press(*"hello", "enter")
        await until(pilot, lambda: "Nobody got your message." in logged(pilot), "the log")
        assert "idle oo-2 (Notes) didn't get your message" in logged(pilot)
        # Its environment stops, and there's nothing to send to at all.
        world.envs[1] = replace(world.envs[1], phase="stopped")
        fleet(pilot).reload()
        await until(pilot, lambda: not fleet(pilot).envs[1].running, "Ona's next answer")
        await pilot.press(*"hello?", "enter")
        said = "Nothing it's for is running, so there's no session to send your message to."
        await until(pilot, lambda: said in logged(pilot), "the log")
        assert len(world.posted) == 1

    drive(scenario)


def test_messages_sent_while_oo_is_open_are_in_the_log_and_open_on_a_click(world):
    long = "Checks are red on the exports branch. " * 10 + "\n\nLast line."

    async def scenario(pilot: Pilot) -> None:
        before = datetime.now(UTC) - timedelta(hours=2)
        sent(world, "1111-busy", "oo-1", from_agent(agents.YOU, "From before."), before)
        sent(world, "2222-idle", "oo-2", from_agent(agents.YOU, long))
        await until(pilot, lambda: len(lines_of(pilot)) == 2, "both messages")
        assert "✉ busy oo-1 → idle oo-2: Checks are red" in logged(pilot)
        assert "From before." not in logged(pilot)

        await pilot.press("L")
        log = pilot.app.screen
        assert isinstance(log, LogScreen)
        (line,) = lines_of(pilot, log)
        await pilot.pause()
        assert line.size.height == 2 and "Last line." not in reads(line)
        await pilot.click(line)
        await pilot.pause()
        assert pilot.app.screen is log  # a click opens the message, and the log stays
        assert line.size.height > 2 and "Last line." in reads(line)
        await pilot.press("x")
        assert pilot.app.screen is fleet(pilot)

    drive(scenario)
