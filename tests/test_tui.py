from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import raw_env
from rich.console import Console
from textual.pilot import Pilot
from textual.widgets import (
    Button,
    Checkbox,
    Input,
    OptionList,
    RichLog,
    Select,
    Static,
    Tab,
    TabbedContent,
    Tabs,
)
from typer.testing import CliRunner

from oo import buildkite, changes, claude, cli, github, headless, ona, render, ssh, summary, tmux
from oo.buildkite import Login
from oo.changes import Changes
from oo.envs import Env
from oo.github import BranchStatus, PullRequest
from oo.ona import OnaError
from oo.projects import EnvClass, Project
from oo.tui import app as tui
from oo.tui import asking, clipboard, ops
from oo.tui import details as details_module
from oo.tui.app import EnvTable, FleetScreen, OoApp
from oo.tui.asking import describe
from oo.tui.details import DetailsScreen
from oo.tui.kept import KeptTab
from oo.tui.library import FillScreen, LibraryScreen
from oo.tui.modals import (
    ConfirmScreen,
    GroupScreen,
    NameScreen,
    SettingsScreen,
    ThreadsScreen,
)
from oo.tui.new import NewScreen
from oo.tui.session import ClaudePane
from oo.tui.terminal import Terminal, TerminalScreen, typed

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
        # The pull request GitHub describes in full when asked, and the numbers asked about.
        self.pull = github.Detail(7, "Add the export", PR_URL, "open", base="main")
        self.asked_github: list[int] = []
        self.ended: list[tuple[str, str]] = []

    def detail(self, repo_url, number, ignored=None, blocking=()):
        self.asked_github.append(number)
        return self.pull

    def listing(self, env_id, timeout=30):
        return list(self.kept.get(env_id, []))

    def end(self, env_id, name, timeout=30):
        self.ended.append((env_id, name))

    def fetch(self, env_id, checkout, timeout=60):
        self.asked_git.append(env_id)
        return self.changes

    def generate(self, text, timeout=180):
        self.summaries.append(text)
        return f"It adds a **billing export**. (take {len(self.summaries)})"

    def session(self, env_id, checkout=""):
        made = FakeSession(env_id, checkout, hold=self.hold)
        made.turns, self.script = self.script, []
        self.sessions.append(made)
        return made

    def list_envs(self, timeout=None):
        if self.ona_down:
            raise OnaError("ona couldn't list your environments.", detail="connection refused")
        return list(self.envs)

    def quietly(self, *args, failed, on_tick=None):
        self.calls.append(args)
        if why := next((w for word, w in self.fail.items() if word in " ".join(args)), ""):
            raise OnaError(failed, detail=why)
        if args[:2] == ("environment", "create"):
            self.envs.append(Env.from_json(raw_env("9999-new", "main", "running", active=ago())))
            return 3.0, "9999-new\n"
        return 2.0, ""


@pytest.fixture
def world(monkeypatch, tmp_path):
    world = World()
    monkeypatch.setattr(ona, "list_envs", world.list_envs)
    monkeypatch.setattr(ona, "list_projects", lambda: [WIDGETS, GADGETS])
    monkeypatch.setattr(ona, "list_classes", lambda: [TOKYO, FRANKFURT])
    monkeypatch.setattr(ona, "quietly", world.quietly)
    monkeypatch.setattr(
        github, "lookup", lambda envs, more=False, ignored=None, blocking=(): dict(world.github)
    )
    monkeypatch.setattr(github, "detail", world.detail)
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
    monkeypatch.setattr(tmux, "listing", world.listing)
    monkeypatch.setattr(tmux, "end", world.end)
    # Claude Code itself is a real command on a real pseudo-terminal too.
    monkeypatch.setattr(
        tmux,
        "command",
        lambda env_id, checkout, name, label, prompt="": ["sh", "-c", CLAUDE, name, prompt],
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
    for _ in range(400):
        await pilot.pause()
        if done():
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"Gave up waiting for {what}.")


async def settle(pilot: Pilot) -> None:
    """Wait for everything the list set going in the background to come back."""
    await until(pilot, lambda: not any(t.is_alive() for t in fleet(pilot).threads), "threads")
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
    return "\n".join(fleet(pilot).history)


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
    """Press g on what the cursor is on, and type a new group's name."""
    await pilot.press("g")
    await pilot.pause()
    assert isinstance(pilot.app.screen, GroupScreen)
    if not pilot.app.screen.names:
        await pilot.press(*typed, "enter")
    else:
        pilot.app.screen.query_one("#new", Input).focus()
        await pilot.press(*typed, "enter")
    await pilot.pause()


def test_g_puts_an_environment_in_a_group_of_your_own(world, tmp_path):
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
        await pilot.press("g")
        await pilot.pause()
        await pilot.press("enter")  # the first in the list: Inventory
        await pilot.pause()
        await pilot.press("down", "down", "down", "down")
        assert chosen(pilot) == "4444-done"
        await group(pilot, *"billing")
        assert branches(pilot) == [
            "billing  1", "└─ sam/wrapped",
            "Inventory  2", "├─ sam/busy", "└─ sam/work",
            "No group  1", "└─ sam/idle",
        ]  # fmt: skip
        kept = json.loads((tmp_path / "prompts" / "groups.json").read_text())
        assert kept == {
            "groups": [
                {"name": "Inventory", "environments": ["1111-busy", "3333-work"]},
                {"name": "billing", "environments": ["4444-done"]},
            ]
        }
        assert world.calls == []  # Ona hears nothing of it

    drive(scenario)


def test_groups_are_there_the_next_time_and_an_environment_can_leave_one(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "groups.json").write_text(
        json.dumps({"groups": [{"name": "Inventory", "environments": ["2222-idle", "long-gone"]}]})
    )

    async def scenario(pilot: Pilot) -> None:
        # Each environment is joined by a line to the heading of the group it's under.
        assert branches(pilot)[:2] == ["Inventory  1", "└─ sam/idle"]
        assert chosen(pilot) == "2222-idle"  # it starts on an environment, not a heading
        await pilot.press("g")
        await pilot.pause()
        picker = pilot.app.screen
        assert isinstance(picker, GroupScreen) and picker.current == "Inventory"
        await pilot.press("down", "enter")  # No group
        await pilot.pause()
        # The group stays, empty, until it's deleted.
        assert branches(pilot) == [
            "Inventory  0",
            "No group  4", "├─ sam/busy", "├─ sam/idle", "├─ sam/work", "└─ sam/wrapped",
        ]  # fmt: skip

    drive(scenario)


def test_a_groups_heading_can_be_renamed_and_deleted_but_not_acted_on(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "groups.json").write_text(
        json.dumps({"groups": [{"name": "Inventory", "environments": ["2222-idle"]}]})
    )

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("up")
        assert fleet(pilot).selected_group == "Inventory" and fleet(pilot).selected is None
        assert "is a group of yours" in shown(pilot.app.screen.query_one("#detail", Static))
        await pilot.press("s", "c", "t", "enter")  # there's no environment here to act on
        await settle(pilot)
        assert world.calls == [] and isinstance(pilot.app.screen, FleetScreen)
        await pilot.press("g")
        await pilot.pause()
        assert isinstance(pilot.app.screen, NameScreen)
        # The name it has is there to add to, or to type over.
        await pilot.press("end", *" Two", "enter")
        await pilot.pause()
        assert branches(pilot)[0] == "Inventory Two  1"
        assert fleet(pilot).selected_group == "Inventory Two"  # the cursor stayed on it
        await pilot.press("d")
        await pilot.pause()
        confirm = pilot.app.screen
        assert isinstance(confirm, ConfirmScreen)
        assert confirm.question == "Delete the group Inventory Two?"
        await pilot.press("y")
        await pilot.pause()
        assert branches(pilot) == ["sam/busy", "sam/idle", "sam/work", "sam/wrapped"]
        assert world.calls == []  # the environments are untouched
        assert json.loads((tmp_path / "prompts" / "groups.json").read_text()) == {"groups": []}

    drive(scenario)


def test_an_environment_stays_in_its_group_until_it_has_been_deleted(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "groups.json").write_text(
        json.dumps({"groups": [{"name": "Inventory", "environments": ["2222-idle"]}]})
    )

    def kept() -> list[str]:
        saved = json.loads((tmp_path / "prompts" / "groups.json").read_text())
        return saved["groups"][0]["environments"]

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("d")
        await pilot.pause()
        await pilot.press("y")
        await settle(pilot)
        assert world.calls == [("environment", "delete", "2222-idle", "--dont-wait")]
        # Ona takes a while over it, and meanwhile it's still listed, under its group.
        world.envs[1] = Env.from_json(
            raw_env("2222-idle", "sam/idle", "running", active=ago(hours=3), desired="deleted")
        )
        fleet(pilot).reload()
        await settle(pilot)
        assert branches(pilot)[:2] == ["Inventory  1", "└─ sam/idle"]
        assert rows(pilot)[1][2] == "✕ deleting" and kept() == ["2222-idle"]
        # Once it's gone, it's gone from the group too.
        del world.envs[1]
        fleet(pilot).reload()
        await settle(pilot)
        assert branches(pilot)[0] == "Inventory  0" and kept() == []

    drive(scenario)


def test_an_environment_ona_just_isnt_listing_keeps_its_group(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "groups.json").write_text(
        json.dumps({"groups": [{"name": "Inventory", "environments": ["2222-idle"]}]})
    )

    async def scenario(pilot: Pilot) -> None:
        del world.envs[1]  # as when you're signed in to Ona somewhere else for a while
        fleet(pilot).reload()
        await settle(pilot)
        saved = json.loads((tmp_path / "prompts" / "groups.json").read_text())
        assert saved["groups"][0]["environments"] == ["2222-idle"]

    drive(scenario)


def test_a_grouped_environments_name_reads_as_it_does_anywhere_else(world, tmp_path):
    (tmp_path / "prompts").mkdir(exist_ok=True)
    (tmp_path / "prompts" / "groups.json").write_text(
        json.dumps({"groups": [{"name": "Inventory", "environments": ["2222-idle"]}]})
    )

    async def scenario(pilot: Pilot) -> None:
        cell = fleet(pilot).query_one(EnvTable).get_row_at(1)[1]
        assert cell.plain == "└─ sam/idle"
        # Only the line is dim. The cell as a whole isn't, and the part you'd type is bold.
        assert str(cell.style) == ""
        looks = {cell.plain[span.start : span.end]: str(span.style) for span in cell.spans}
        assert looks == {"└─ ": render.FAINT, "sam/": render.FAINT, "idle": "bold"}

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
                reviews=github.Reviews(approved=("sam",), threads=3),
                comments=2,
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


def test_an_environments_details_have_its_pull_request_in_full(world, monkeypatch):
    copied: list[str] = []
    monkeypatch.setattr(clipboard, "copy", lambda app, text: copied.append(text))
    world.pull = github.Detail(
        7,
        "Add the export",
        PR_URL,
        "open",
        base="main",
        additions=335,
        deletions=53,
        files=4,
        checks=(github.Check("buildkite/web", "failed"), github.Check("unit", "passed")),
        reviewers=(github.Reviewer("platform", "asked"),),
        remarks=(github.Remark("thread", "alex", "Why not reuse?", where="src/a.py:12"),),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: 7 in world.asked_github, "GitHub to be asked")
        await until(pilot, lambda: screen.pull is not None, "its answer")
        tabs = screen.query_one(TabbedContent)
        await pilot.press("right_square_bracket")
        assert tabs.active == "pull"
        page = text_of(screen, "#pull-page")
        assert "#7 Add the export" in page and "+335 -53 in 4 files" in page
        assert "Not ready to merge: 1 check failed; a review is needed from platform" in page
        assert "✕ buildkite/web" in page and "platform  asked" in page
        assert "alex" in page and "src/a.py:12 · unresolved" in page and "Why not reuse?" in page
        # u copies its link, and r asks GitHub again.
        await pilot.press("u")
        assert copied == [PR_URL]
        asked = len(world.asked_github)
        await pilot.press("r")
        await until(pilot, lambda: len(world.asked_github) > asked, "GitHub to be asked again")

    drive(scenario)


def test_unresolved_threads_only_flag_a_pull_request_once_you_say_they_block(world):
    reviewed(world)

    async def scenario(pilot: Pilot) -> None:
        assert rows(pilot)[0][-1] == "CI failing"
        await pilot.press("comma")
        await pilot.pause()
        settings = pilot.app.screen
        assert isinstance(settings, SettingsScreen)
        settings.query_one("#threads-block", Checkbox).value = True
        settings.query_one("#save", Button).press()
        await pilot.pause()
        assert rows(pilot)[0][-1] == "CI failing, 2 threads"

    drive(scenario, size=(140, 40))


def test_a_thread_can_be_ignored_until_more_is_said_in_it(world, tmp_path):
    def pull(*, ignored: bool = False, replies: int = 0) -> github.Detail:
        thread = github.Remark(
            "thread", "kim", "FYI only.", where="b.py:2", id="T1", ignored=ignored, replies=replies
        )
        return github.Detail(7, "Add the export", PR_URL, "open", remarks=(thread,))

    world.pull = pull()
    kept = tmp_path / "prompts" / "ignored.json"

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.press("right_square_bracket")
        assert "Unresolved threads  1" in text_of(screen, "#pull-page")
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
        page = text_of(screen, "#pull-page")
        assert "Unresolved threads" not in page and "b.py:2 · ignored" in page
        # Someone replies, so it's a thread to answer again, and no longer one to ignore.
        world.pull = pull(replies=1)
        await pilot.press("r")
        await until(pilot, lambda: screen.pull is world.pull, "GitHub's next answer")
        assert json.loads(kept.read_text()) == {}
        assert "Unresolved threads  1" in text_of(screen, "#pull-page")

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
        assert top(screen) == "sam/busy · running  #7 queued 3 of 22"

    drive(scenario, size=(140, 40))


def test_an_environments_details_keep_themselves_up_to_date(world, monkeypatch):
    world.pull = github.Detail(7, "Add the export", PR_URL, "open")

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        asked, looked = len(world.asked_github), len(world.asked_git)
        await pilot.pause(1.2)
        assert (len(world.asked_github), len(world.asked_git)) == (asked, looked)
        # Its time comes round: it asks again without being told to.
        monkeypatch.setattr(details_module, "EVERY", 0.0)
        await until(pilot, lambda: len(world.asked_github) > asked, "GitHub to be asked again")
        await until(pilot, lambda: len(world.asked_git) > looked, "git to be asked again")

    drive(scenario)


def test_a_pull_requests_loose_ends_can_be_handed_to_claude(world):
    world.pull = github.Detail(
        7,
        "Add the export",
        PR_URL,
        "open",
        checks=(github.Check("buildkite/web", "failed", "https://buildkite.com/b/1"),),
        remarks=(
            github.Remark("thread", "alex", "Why not reuse?\nSee b.py.", where="src/a.py:12"),
            github.Remark("thread", "kim", "Done.", where="b.py:2", resolved=True),
        ),
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.press("a")  # only from its pull request's tab
        await pilot.pause()
        assert not screen.kept
        await pilot.press("right_square_bracket")
        # The keys for it are along the bottom, and nowhere in the page itself.
        assert "a have Claude address threads  ·  f have Claude fix checks" in keys(screen)
        assert "Claude" not in text_of(screen, "#pull-page")
        await pilot.press("a")
        threads = await kept_tab(pilot, screen, "oo-1")
        assert threads.heading == "Threads on #7"
        assert threads.prompt.startswith(
            "Pull request #7 (" + PR_URL + ") has 1 unresolved review thread."
        )
        assert "- src/a.py:12 (alex):\n  Why not reuse?\n  See b.py." in threads.prompt
        assert "Done." not in threads.prompt and "Don't push" in threads.prompt
        await pilot.press("ctrl+backslash", "left_square_bracket", "f")
        checks = await kept_tab(pilot, screen, "oo-2")
        assert checks.heading == "Checks on #7"
        assert "- buildkite/web: https://buildkite.com/b/1" in checks.prompt

    drive(scenario)


def test_theres_nothing_to_hand_on_from_a_tidy_pull_request(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await until(pilot, lambda: screen.pull is not None, "GitHub's answer")
        await pilot.press("right_square_bracket", "a", "f")
        await pilot.pause()
        assert not screen.kept
        assert "has Claude" not in text_of(screen, "#pull-page")

    drive(scenario)


def test_j_opens_the_ticket_a_branch_is_named_for(world, monkeypatch):
    world.envs[0] = Env.from_json(raw_env("1111-busy", "sam/fde-390-1", "running", active=ago()))

    async def scenario(pilot: Pilot) -> None:
        assert "Ticket FDE-390" in shown(fleet(pilot).query_one("#detail", Static))
        await pilot.press("j")  # oo doesn't know where tickets live yet
        assert world.opened == [] and "j ticket" not in keys(fleet(pilot))
        monkeypatch.setenv("OO_TICKET_URL", "https://tickets.example/browse/{}")
        await pilot.press("j")
        assert world.opened == ["https://tickets.example/browse/FDE-390"]
        # And from its details, where it's named too.
        screen = await open_details(pilot)
        assert "Ticket        FDE-390" in text_of(screen, "#facts")
        await pilot.press("j")
        assert len(world.opened) == 2

    drive(scenario)


def test_whats_under_the_list_stays_under_it_however_wide_the_screen(world):
    reviewed(world)
    world.github["1111-busy"] = BranchStatus(
        pr=PullRequest(
            7,
            "open",
            PR_URL,
            title="Add the export",
            checks=github.Checks("failing", passed=26, failed=1),
            reviews=github.Reviews(waiting=4),
        ),
        pushed=True,
    )

    async def scenario(pilot: Pilot) -> None:
        detail = fleet(pilot).query_one("#detail", Static)
        table = fleet(pilot).query_one(EnvTable)
        assert detail.region.y > table.region.y and detail.region.x == table.region.x
        said = shown(detail)
        assert "#7 Add the export" in said and "✕ 1  in review" in said

    drive(scenario, size=(200, 40))


def test_an_environment_without_a_pull_request_has_no_tab_for_one(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot, "down")
        assert world.asked_github == []
        tab = screen.query_one(TabbedContent).get_tab("pull")
        assert not tab.display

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


def test_no_environments_points_at_making_one(world):
    world.envs.clear()

    async def scenario(pilot: Pilot) -> None:
        assert shown(fleet(pilot).query_one("#detail", Static)) == (
            "You don't have any environments yet."
        )
        assert keys(fleet(pilot)).startswith("n new  ·  r refresh")
        await pilot.press("s", "d", "c", "t", "enter")  # nothing to act on, and nothing breaks
        await settle(pilot)
        assert world.calls == []

    drive(scenario)


def test_s_stops_a_running_environment_and_starts_a_stopped_one(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("s")
        await settle(pilot)
        await pilot.press("down", "down", "s")
        await settle(pilot)
        assert world.calls == [
            ("environment", "stop", "1111-busy", "--dont-wait"),
            ("environment", "start", "3333-work", "--dont-wait"),
        ]
        assert "✓ Stopping sam/busy oo stop busy" in logged(pilot)
        assert "✓ Starting sam/work oo start work" in logged(pilot)

    drive(scenario)


def test_a_failure_goes_in_the_log_with_what_ona_said(world):
    world.fail["stop"] = "quota exceeded"

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("s")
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


async def open_ssh(pilot: Pilot, key: str = "t") -> TerminalScreen:
    await pilot.press(key)
    await until(pilot, lambda: isinstance(pilot.app.screen, TerminalScreen), "the terminal")
    screen = pilot.app.screen
    assert isinstance(screen, TerminalScreen)
    return screen


def test_t_opens_ssh_in_a_terminal_over_the_list(world):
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


def test_c_opens_the_environment_in_the_claude_app(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("c")
        await settle(pilot)
        assert world.opened == [
            claude.link("1111-busy", "/workspaces/widgets", host="1111-busy.claude.oo")
        ]
        assert "✓ Opened sam/busy in the Claude app oo claude busy" in logged(pilot)

    drive(scenario)


def test_c_starts_a_stopped_environment_first(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("down", "down", "c")
        await settle(pilot)
        assert world.calls == [("environment", "start", "3333-work")]
        assert len(world.opened) == 1

    drive(scenario)


def test_o_opens_your_editor(world, monkeypatch):
    monkeypatch.setenv("OO_EDITOR", "cursor")

    async def scenario(pilot: Pilot) -> None:
        await pilot.press("o")
        await settle(pilot)
        assert world.calls == [
            ("environment", "open", "1111-busy", "--start", "--editor", "cursor")
        ]

    drive(scenario)


def test_p_opens_the_pull_request_or_says_there_isnt_one(world):
    async def scenario(pilot: Pilot) -> None:
        await pilot.press("p", "down", "p")
        await pilot.pause()
        assert world.opened == [PR_URL]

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

    monkeypatch.setattr(FleetScreen, "action_pull_request", stuck)

    async def scenario(pilot: Pilot) -> None:
        await signed_in(pilot, world, 2)
        await pilot.press("p")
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
            "threads_block": False,
            "blocking": ["branch-freshness"],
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
            ("environment", "exec", "9999-new", *where, cli.check_out_script("sam/fde-9")),
        ]
        said = logged(pilot)
        assert "→ Creating an environment from Widgets · m7i.xlarge in Frankfurt" in said
        assert "✓ Created main in 3s" in said
        assert "✓ Ran git pull origin main in 2s" in said
        assert "✓ Checked out sam/fde-9" in said
        assert "main" in [row[1] for row in rows(pilot)]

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
    names = screen.query_one("#names", OptionList)
    return [str(names.get_option_at_index(i).id) for i in range(names.option_count)]


def test_the_library_lists_your_prompts_and_narrows_as_you_type(library):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        assert titles(screen) == ["fix-ci", "review/pr", "standup"]
        assert "Fix the build for {{branch}}." in shown(screen.query_one("#body", Static))
        await pilot.press("down")
        assert "Review {{pr}}" in shown(screen.query_one("#body", Static))
        await pilot.press(*"diff")
        assert titles(screen) == ["review/pr"]
        await pilot.press("escape")
        assert isinstance(pilot.app.screen, FleetScreen)

    drive(scenario)


def test_an_empty_library_says_where_to_put_prompts(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_library(pilot)
        assert "Put .md or .txt files in that folder" in shown(screen.query_one("#empty", Static))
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
    # The first tab is named for the environment, and is "Overview" here. Its pull request's
    # tab is always there when it has one, and is left out.
    tabs = list(screen.query_one(Tabs).query(Tab).results(Tab))
    names = [str(tab.label) for tab in tabs if not (tab.id or "").endswith("-pull")]
    return ["Overview", *names[1:]]


def top(screen: DetailsScreen) -> str:
    """What the first two tabs are called: the environment, and its pull request."""
    tabs = screen.query_one(TabbedContent)
    shown = [tabs.get_tab("overview"), tabs.get_tab("pull")]
    return "  ".join(str(tab.label) for tab in shown if tab.display)


def pane_of(screen: DetailsScreen, heading: str) -> ClaudePane:
    return next(pane for pane in screen.panes if pane.heading == heading)


async def answered(pilot: Pilot, *panes: ClaudePane) -> None:
    await until(pilot, lambda: all(p.turns and not p.busy for p in panes), "Claude to answer")
    await pilot.pause()


def test_enter_shows_an_environment_up_close(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        assert top(screen) == "sam/busy · running  #7 open"
        # What it is, a line each, with what each line is lined up down the left.
        facts = text_of(screen, "#facts").splitlines()
        assert facts[:3] == [
            "Repository    widgets",
            "Branch        sam/busy",
            "Folder        /workspaces/widgets",
        ]
        assert f"Pull request  {PR_URL}" in facts and "ID            1111-busy" in facts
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


def test_n_opens_claude_code_itself_in_a_tab_where_every_key_is_its_own(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        tabs = screen.query_one(TabbedContent)
        await pilot.press("n")
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab_names(screen)[:2] == ["Overview", "Claude 1"] and tabs.active == "kept-oo-1"
        assert tab.terminal is not None and pilot.app.focused is tab.terminal
        # n, x and Escape are Claude Code's in here, not oo's.
        await pilot.press(*"nx", "enter", "escape")
        await until(pilot, lambda: "got:nx" in terminal_of(tab).text, "the echo")
        assert len(screen.kept) == 1 and isinstance(pilot.app.screen, DetailsScreen)
        # ctrl+backslash is the way out to the tabs, where oo's keys work again.
        await pilot.press("ctrl+backslash", "n")
        other = await kept_tab(pilot, screen, "oo-2")
        assert tabs.active == "kept-oo-2" and other.heading == "Claude 2"
        await pilot.press("ctrl+backslash", "left_square_bracket")
        assert tabs.active == "kept-oo-1"
        assert pilot.app.focused is not tab.terminal  # arriving doesn't put you in it
        await pilot.press("enter")
        assert pilot.app.focused is tab.terminal

    drive(scenario)


def test_x_ends_a_session_for_good_once_youve_said_so(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.press("n")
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


def test_a_session_whose_claude_exits_loses_its_tab(world):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.press("n")
        await kept_tab(pilot, screen, "oo-1")
        await pilot.press(*"/exit", "enter")
        await until(pilot, lambda: not screen.kept, "its tab to go")
        assert world.ended == []  # it ended itself

    drive(scenario)


def test_sessions_left_running_are_found_and_only_connected_to_when_shown(world):
    world.kept["1111-busy"] = [tmux.Kept("oo-3", "Self-review"), tmux.Kept("oo-5", "oo-5")]

    async def scenario(pilot: Pilot) -> None:
        # The list knows about them before you've opened anything.
        await until(pilot, lambda: rows(pilot)[0][-1] == "2 sessions", "the list to say so")
        screen = await open_details(pilot)
        await until(pilot, lambda: len(screen.kept) == 2, "their tabs")
        assert tab_names(screen) == ["Overview", "Self-review", "oo-5"]
        assert all(tab.terminal is None for tab in screen.kept)
        await pilot.press("right_square_bracket", "right_square_bracket")  # past its pull request
        tab = await kept_tab(pilot, screen, "oo-3")
        assert screen.kept[1].terminal is None
        # A new one takes the next number up from what's there.
        await pilot.press("n")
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


def test_a_session_drawing_shows_as_working_on_its_tab_and_in_the_list(world, monkeypatch):
    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        await pilot.press("n")
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab.terminal is not None
        tab.terminal.heard = time.monotonic() + 60  # as if it won't stop drawing
        screen._pulse()
        assert tab_names(screen) == ["Overview", "» Claude 1"]
        assert rows(pilot)[0][-1] == "1 working"
        tab.terminal.heard = 0
        screen._pulse()
        assert tab_names(screen) == ["Overview", "Claude 1"]
        assert rows(pilot)[0][-1] == "1 session"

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
        await pilot.press("n")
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
        await pilot.press("n")
        await until(pilot, lambda: copied, "the copy")
        assert copied == ["hello there"]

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


def test_agents_carry_on_while_youre_elsewhere_and_the_list_says_so(world):
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        screen = await open_details(pilot)
        pane = await screen.add_agent("bugs", "Fix it")
        await until(pilot, lambda: pane.busy and world.sessions[0].sent, "it to start")
        assert tab_names(screen) == ["Overview", "» bugs"]
        await pilot.press("escape")
        await until(pilot, lambda: isinstance(pilot.app.screen, FleetScreen), "the list")
        assert rows(pilot)[0][-1] == "1 working"

        world.sessions[0].go.set()
        await answered(pilot, pane)
        assert rows(pilot)[0][-1] == "agents done"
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
        assert "claude oo-1: What changed since yesterday?" in tab.terminal.text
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


async def run_task(pilot: Pilot, world: World) -> DetailsScreen:
    """Pick the task from the library, run it, and wait for its agents to have started."""
    await open_library(pilot)
    await pilot.press(*"self", "enter")
    await pilot.pause()
    fill = pilot.app.screen
    assert isinstance(fill, FillScreen)
    assert [str(b.label) for b in fill.query(Button).results(Button)] == [
        "Run 3 agents", "One Claude Code session", "Type into Claude app", "Copy",
    ]  # fmt: skip
    fill.query_one("#agents", Button).press()
    await until(pilot, lambda: isinstance(pilot.app.screen, DetailsScreen), "the close-up")
    screen = pilot.app.screen
    assert isinstance(screen, DetailsScreen)
    await until(pilot, lambda: len(world.sessions) >= 3 and len(screen.panes) >= 3, "the agents")
    await until(pilot, lambda: all(s.sent for s in world.sessions[:3]), "them to start")
    return screen


def test_a_task_runs_its_agents_at_once_and_reports_what_they_said(library, world, tmp_path):
    (tmp_path / "prompts" / "self-review.md").write_text(TASK)
    world.hold = True

    async def scenario(pilot: Pilot) -> None:
        names = (await open_library(pilot)).query_one("#names", OptionList)
        assert "3 agents" in str(names.get_option("self-review").prompt)
        await pilot.press("escape")
        screen = await run_task(pilot, world)
        assert tab_names(screen) == ["Overview", "» bugs", "» tests 1", "» tests 2"]
        assert [s.sent for s in world.sessions] == [
            ["Review sam/busy.\n\nLook for bugs."],
            ["Review sam/busy.\n\nLook for missing tests."],
            ["Review sam/busy.\n\nLook for missing tests."],
        ]
        assert screen.working == 3
        world.sessions[1].turns = [[headless.Event("failed", text="Not logged in")]]
        for session in world.sessions:
            session.go.set()
        tabs = screen.query_one(TabbedContent)
        # You were watching the first agent, so the report is where you end up.
        await until(pilot, lambda: tabs.active == "report-1", "the report")
        assert tab_names(screen) == [
            "Overview", "bugs", "✕ tests 1", "tests 2", "Self-review report",
        ]  # fmt: skip
        report = text_of(screen, ".report Static")
        assert "bugs" in report and "Answer to: Review sam/busy." in report
        assert "It couldn't finish: Not logged in" in report
        assert len(world.sessions) == 3

    drive(scenario)


def test_a_task_hands_its_agents_answers_to_a_session_of_claude_code(library, world, tmp_path):
    (tmp_path / "prompts" / "self-review.md").write_text(
        TASK + "\n## then\nMerge these reviews of {{branch}} into one list.\n"
    )

    async def scenario(pilot: Pilot) -> None:
        screen = await run_task(pilot, world)
        tab = await kept_tab(pilot, screen, "oo-1")
        assert tab_names(screen) == ["Overview", "bugs", "tests 1", "tests 2", "Self-review"]
        # What follows goes to Claude Code itself, which is where you carry on, and it lasts.
        assert tab.prompt.startswith("Merge these reviews of sam/busy into one list.")
        assert "## bugs\n\nAnswer to: Review sam/busy." in tab.prompt
        assert "## tests 2\n\nAnswer to: Review sam/busy." in tab.prompt
        assert len(world.sessions) == 3  # the agents, and no more of oo's own
        assert screen.query_one(TabbedContent).active == "kept-oo-1"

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
        await pilot.press(*"hm", "escape")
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


def test_the_list_fits_a_narrow_pane(world):
    async def scenario(pilot: Pilot) -> None:
        assert len(rows(pilot)) == 4

    drive(scenario, size=(80, 24))


def test_oo_ui_needs_a_terminal():
    result = CliRunner().invoke(cli.app, ["ui"])
    assert result.exit_code == 1
    assert "oo ui needs a terminal" in result.output


def test_refresh_is_often_enough_to_feel_live():
    assert tui.REFRESH <= 10
