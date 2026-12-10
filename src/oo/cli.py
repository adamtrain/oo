"""`oo`: hop into your Ona environments by branch name."""

from __future__ import annotations

import contextlib
import dataclasses
import difflib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.prompt import Confirm, IntPrompt

from . import (
    __version__,
    agents,
    buildkite,
    claude,
    github,
    groups,
    ona,
    prompts,
    render,
    report,
    ssh,
    store,
    tmux,
    transcript,
    zippy,
)
from . import envs as envs_
from .buildkite import BuildkiteError
from .envs import PREFIX_VAR, Ambiguous, Env, NoMatch, branch_prefix, pick, sort_envs
from .github import BranchStatus, GitHubError, NoGh
from .ona import OnaError
from .projects import CLASS_VAR, PROJECT_VAR, ChoiceError, pick_class, pick_project

out = Console(highlight=False)
err = Console(stderr=True, highlight=False)

app = typer.Typer(
    rich_markup_mode="rich",
    context_settings={"help_option_names": ["-h", "--help"]},
)

ACTIVE = ("running", "starting", "creating", "updating")
NO_ENVS_HINT = "Create one with [bold]ona environment create <repo-url>[/]."
GH_HOSTS_VAR = "OO_GH_HOSTS"
GH_HOSTS = ".config/gh/hosts.yml"  # where the GitHub CLI keeps its logins, under home
BK_TOKEN_VAR = "OO_BK_TOKEN"
PESTERCHUM_VAR = "OO_PESTERCHUM"
TRUST_VAR = "OO_TRUST"
OO_VAR = "OO_OO"
# Your Ona token, for oo to be you with wherever it runs: on this machine, or in an
# environment that has it as a secret. ona takes it from its own variable, for as long as
# the command lasts, and nothing is written down.
TOKEN_VAR = "OO_ONA_TOKEN"
ONA_TOKEN_VAR = "ONA_TOKEN"


def _fail(message: str, *, detail: str | None = None, hint: str | None = None) -> NoReturn:
    render.error(err, message, detail=detail, hint=hint)
    raise typer.Exit(1)


def _interactive() -> bool:
    """Whether there's someone at a terminal to answer questions."""
    return sys.stdin.isatty() and err.is_terminal


def _cancelled() -> NoReturn:
    err.print("\n[dim]Cancelled.[/]")
    raise typer.Exit(130)


def _load() -> list[Env]:
    try:
        with err.status(render.working("Asking Ona…"), spinner_style=render.ACCENT):
            found = sort_envs(ona.list_envs())
            # The groups an earlier oo kept on this machine go into their names on Ona.
            found, moved, problems = groups.move(found)
    except OnaError as e:
        _fail(str(e), detail=e.detail, hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    if moved:
        render.success(
            err,
            f"Moved the group of {moved} environment{'' if moved == 1 else 's'} into "
            f"{'its name' if moved == 1 else 'their names'} on Ona",
            "where every oo of yours reads it",
        )
    for problem in problems:
        render.warning(err, f"Couldn't move an environment's group to Ona. {problem}")
    return found


def _github(envs: list[Env]) -> dict[str, BranchStatus] | None:
    """What GitHub says about each branch, or None if we can't ask."""
    try:
        with err.status(render.working("Asking GitHub…"), spinner_style=render.ACCENT):
            return github.lookup(envs)
    except NoGh:
        return None
    except GitHubError as e:
        render.warning(err, "Couldn't get pull requests from GitHub.", detail=str(e))
        return None
    except KeyboardInterrupt:
        _cancelled()


def _ask_which(envs: list[Env]) -> Env:
    """Show `envs` numbered and have the person at the terminal pick one."""
    err.print()
    err.print(render.env_table(envs, branch_prefix(), width=err.width, numbered=True))
    err.print()
    try:
        choice = IntPrompt.ask(
            f"[{render.ACCENT}]Which one?[/] [dim](1-{len(envs)})[/]",
            console=err,
            choices=[str(i) for i in range(1, len(envs) + 1)],
            show_choices=False,
        )
    except (KeyboardInterrupt, EOFError):
        _cancelled()
    return envs[choice - 1]


def _find(envs: list[Env], query: str) -> Env:
    """The environment `query` names, asking which one if it names several."""
    prefix = branch_prefix()
    try:
        return pick(envs, query, prefix)
    except NoMatch:
        if not envs:
            _fail("You don't have any environments yet.", hint=NO_ENVS_HINT)
        close = difflib.get_close_matches(query, [e.short_branch(prefix) for e in envs], n=3)
        hint = "Run [bold]oo[/] to see your environments."
        if close:
            hint = "Did you mean " + " or ".join(f"[bold]{name}[/]" for name in close) + "?"
        _fail(f'No environment matches "{query}".', hint=hint)
    except Ambiguous as e:
        message = f'"{query}" matches {len(e.candidates)} environments.'
        if _interactive():
            render.question(err, message)
            return _ask_which(e.candidates)
        render.error(err, message)
        err.print()
        err.print(render.env_table(e.candidates, prefix, width=err.width))
        err.print()
        twins = len({c.short_branch(prefix) for c in e.candidates}) < len(e.candidates)
        err.print("  Pass one of the IDs above instead." if twins else "  Be more specific.")
        raise typer.Exit(1) from None


def _find_all(envs: list[Env], queries: list[str]) -> list[Env]:
    found = [_find(envs, q) for q in queries]
    return list({env.id: env for env in found}.values())


def _choose(envs: list[Env], query: str | None, verb: str) -> Env:
    """The environment `query` names; without one, the obvious choice or else ask."""
    if query:
        return _find(envs, query)
    if not envs:
        _fail("You don't have any environments yet.", hint=NO_ENVS_HINT)
    running = [e for e in envs if e.running]
    if len(envs) == 1:
        return envs[0]
    if len(running) == 1:
        return running[0]
    if not _interactive():
        _fail(f"Which environment should I {verb}?", hint="Pass its branch name.")
    return _ask_which(envs)


def _quietly(
    doing: str, *args: str, failed: str, cancelled: str = "", harmless: str = ""
) -> tuple[float, str]:
    """Run an ona command behind a spinner, showing its error nicely if it fails.

    Returns how many seconds it took and what ona printed. An error mentioning `harmless`
    doesn't count as failing.
    """
    started = time.monotonic()
    try:
        with err.status(render.working(doing), spinner_style=render.ACCENT) as status:
            return ona.quietly(
                *args, failed=failed, on_tick=lambda s: status.update(render.working(doing, s))
            )
    except OnaError as e:
        if harmless and harmless in (e.detail or ""):
            return time.monotonic() - started, e.detail or ""
        _fail(str(e), detail=e.detail, hint=e.hint)
    except KeyboardInterrupt:
        if cancelled:
            err.print(f"\n[dim]{cancelled}[/]")
        _cancelled()


def _start_if_stopped(env: Env) -> str:
    """Start `env` if it's stopped, so ona has nothing to say before connecting."""
    if env.phase != "stopped":
        return ""
    label = render.names([env])
    took, _ = _quietly(
        f"Starting {label}…", "environment", "start", env.id, failed=f"Ona couldn't start {label}."
    )
    return f"started in {render.duration(took)}"


def _complete_branch(incomplete: str) -> list[tuple[str, str]]:
    try:
        envs = sort_envs(ona.list_envs(timeout=5))
    except (OnaError, OSError):
        return []
    prefix = branch_prefix()
    names = [(e.short_branch(prefix), e.phase) for e in envs]
    return [(name, phase) for name, phase in names if name.startswith(incomplete)]


BRANCH_HELP = (
    f"Branch name, leaving off your ${PREFIX_VAR} if you set one. "
    "Any unique part of it, an environment name or an ID works too."
)
Branch = Annotated[
    str, typer.Argument(help=BRANCH_HELP, autocompletion=_complete_branch, show_default=False)
]
MaybeBranch = Annotated[
    str | None,
    typer.Argument(help=BRANCH_HELP, autocompletion=_complete_branch, show_default=False),
]
Branches = Annotated[
    list[str],
    typer.Argument(help=BRANCH_HELP, autocompletion=_complete_branch, show_default=False),
]
MaybeBranches = Annotated[
    list[str] | None,
    typer.Argument(help=BRANCH_HELP, autocompletion=_complete_branch, show_default=False),
]
Wait = Annotated[bool, typer.Option("--wait", "-w", help="Wait for ona to finish.")]
Editor = Annotated[
    str | None,
    typer.Option(
        "--editor",
        "-e",
        envvar="OO_EDITOR",
        help="Editor alias like [bold]cursor[/] or [bold]vscode[/] "
        "(see [bold]ona environment list-editors[/]).",
        show_default=False,
    ),
]
Json = Annotated[bool, typer.Option("--json", help="Print it as JSON, for a script to read.")]
Session = Annotated[
    str,
    typer.Argument(
        help="The session: its name, like [bold]oo-2[/], its number, or what it's called in "
        "[bold]oo ui[/].",
        show_default=False,
    ),
]
MAX_NAME = 80  # the longest name Ona takes for an environment

# What oo new can do once the environment is ready, in the order it does them. ssh comes
# last because it replaces oo.
THEN = ("open", "claude", "ssh", "none")


def _complete_then(incomplete: str) -> list[str]:
    done, _, last = incomplete.rpartition(",")
    prefix = f"{done}," if done else ""
    return [prefix + step for step in THEN if step.startswith(last.lower())]


def _then_steps(values: list[str] | None) -> list[str]:
    """What `--then` asks for, without repeats, in the order to do them. Fails on bad ones."""
    asked = {v.strip().lower() for value in values or [] for v in value.split(",") if v.strip()}
    if unknown := sorted(asked - set(THEN)):
        _fail(
            f"oo new can't --then {', '.join(unknown)}.",
            hint=f"Use {', '.join(f'[bold]{s}[/]' for s in THEN)}.",
        )
    if "none" in asked and len(asked) > 1:
        _fail(
            "--then none can't go with other steps.",
            hint="Use [bold]-t none[/] alone, or leave it out.",
        )
    return [step for step in THEN if step in asked] or ["ssh"]


def _version(value: bool) -> None:
    if value:
        out.print(f"oo {__version__}")
        raise typer.Exit()


EPILOG = (
    "[bold]Examples[/]\n\n"
    "  [cyan]oo[/]                           list your environments\n"
    "  [cyan]oo ui[/]                        …in a live, full-screen list with keys for all this\n"
    "  [cyan]oo c login-fix[/]               SSH into the one on adam/login-fix\n"
    "  [cyan]oo c[/]                         …the only running one, or pick from a list\n"
    "  [cyan]oo c login -- git status[/]     run a command instead of a shell\n"
    "  [cyan]oo c --all -- git status[/]     …in every running one\n"
    "  [cyan]oo open login -e cursor[/]      open it in Cursor\n"
    "  [cyan]oo claude login[/]              open it in the Claude desktop app\n"
    "  [cyan]oo cp notes.md login:[/]        copy a file into its repo\n"
    "  [cyan]oo cp login:out.csv .[/]        …or out of it\n"
    "  [cyan]oo new[/]                       create an environment and connect to it\n"
    "  [cyan]oo gh-hosts --all[/]            sign gh in on every running one, as it is here\n"
    "  [cyan]oo bk-token --all[/]            …and bk, with a fresh Buildkite token\n"
    "  [cyan]oo new -b pr-9[/]               …check out branch pr-9 first\n"
    "  [cyan]oo new -t open,ssh[/]           …open it in your editor, then connect\n"
    "  [cyan]oo stop --all[/]                stop everything that's running\n"
    "  [cyan]oo sessions[/]                  list the Claude Code sessions in every running one\n"
    "  [cyan]oo run login 'Fix the build'[/] start one on adam/login-fix, and leave it running\n"
    "  [cyan]oo tell login 2 'Rebase'[/]     tell its session oo-2 something\n"
    "  [cyan]oo said login 2[/]              print what Claude last said in it\n"
    "  [cyan]ona env logs $(oo id login)[/]  hand an ID to any other ona command\n\n"
    "[bold]Branch prefix[/]\n\n"
    "If you always start your branch names the same way, like [dim]adam/[/]login-fix, tell oo "
    f"by setting [bold]${PREFIX_VAR}[/], ideally in your shell profile:\n\n"
    f"  [cyan]export {PREFIX_VAR}=adam/[/]\n\n"
    "Then you can leave the prefix off whenever you name a branch, as in [cyan]oo c login-fix[/], "
    "and lists dim it so the part you'd type stands out. With or without a prefix, any unique "
    "part of a branch name works too, like [cyan]oo c login[/]."
)


# What a login shell is asked to print ahead of your token, to tell it from anything the
# shell's own start-up prints.
TOKEN_MARK = "\x1e"


def _token() -> str:
    """Your Ona token, as oo is given it: in a variable, where Ona puts a secret of yours.

    A Claude Code session that began before Ona had the secret hasn't got the variable,
    and never will. A shell that logs in there now has, so in an environment oo asks one.
    It's kept for as long as this command runs, and written nowhere.
    """
    if token := os.environ.get(TOKEN_VAR, "").strip():
        return token
    if not os.environ.get(agents.HERE_VAR, "").strip():
        return ""
    try:
        said = subprocess.run(
            ["bash", "-lc", f'printf "{TOKEN_MARK}%s" "${TOKEN_VAR}"'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return said.stdout.rpartition(TOKEN_MARK)[2].strip() if TOKEN_MARK in said.stdout else ""


@app.callback(invoke_without_command=True, epilog=EPILOG)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version, is_eager=True, help="Show version."),
    ] = None,
) -> None:
    """Hop into your [bold]Ona[/] environments by branch name.

    With no command, lists your environments. If you're a Claude Code session, start with
    [bold]oo guide[/].
    """
    if token := _token():
        # An environment's own ona is signed in as the environment, and sees only itself.
        os.environ[ONA_TOKEN_VAR] = token
    if ctx.invoked_subcommand is None:
        ls()


def _print_json(data: object) -> None:
    """Print `data` as JSON on stdout, where nothing else of oo's goes."""
    print(json.dumps(data, indent=2))


def _environments(envs: list[Env]) -> list[dict[str, object]]:
    """Each environment as `oo ui` lists it, for JSON: with its pull request's checks and
    reviews, your group for it, and what it wants of you."""
    settings = store.Settings.load()
    statuses: dict[str, BranchStatus] = {}
    try:
        with err.status(render.working("Asking GitHub…"), spinner_style=render.ACCENT):
            statuses = github.lookup(
                envs, more=True, ignored=store.load_ignored(), blocking=settings.blocking
            )
    except NoGh:
        pass
    except GitHubError as e:
        render.warning(err, "Couldn't get pull requests from GitHub.", detail=str(e))
    except KeyboardInterrupt:
        _cancelled()
    if zippy.wanted(envs, statuses, settings.zippy):
        # A merge queue that isn't GitHub's says where each pull request is in its line
        # only on its own site.
        try:
            with err.status(render.working(f"Asking {zippy.NAME}…"), spinner_style=render.ACCENT):
                statuses = zippy.placed(envs, statuses, settings.zippy)
        except KeyboardInterrupt:
            _cancelled()
    return [
        report.environment(env, statuses.get(env.id), env.group or None, settings.threads)
        for env in envs
    ]


@app.command("ls")
def ls(as_json: Json = False) -> None:
    """List your environments, running ones first, with their pull requests."""
    envs = _load()
    if as_json:
        _print_json(_environments(envs))
        return
    if not envs:
        render.error(err, "You don't have any environments yet.", hint=NO_ENVS_HINT)
        return
    render.listing(out, envs, branch_prefix(), _github(envs))


@app.command("c")
def connect(
    branch: MaybeBranch = None,
    command: Annotated[
        list[str] | None,
        typer.Argument(
            help="A command to run instead of a shell, after [bold]--[/].", show_default=False
        ),
    ] = None,
    everything: Annotated[
        bool,
        typer.Option(
            "--all",
            "-a",
            help="Run the command in every running one, one after another, instead of naming one.",
        ),
    ] = False,
) -> None:
    """SSH into an environment, starting it first if it's stopped.

    With [bold]--all[/] and a command, runs it in every running one instead.
    """
    if everything:
        # --all names the environments, so what would have been the branch starts the command.
        _run_in_each([*([branch] if branch else []), *(command or [])])
        return
    env = _choose(_load(), branch, "connect to")
    render.heading(err, "Connecting to", env, branch_prefix(), _start_if_stopped(env))
    ona.replace_with("environment", "ssh", env.id, *(["--", *command] if command else []))


def _run_in_each(command: list[str]) -> None:
    """Run `command` over SSH in every running environment, one after another, showing its output.

    One it fails in gets a warning, the rest still run it, and oo exits with an error at the end.
    """
    if not command:
        _fail(
            "--all runs a command in every running environment, so it needs one.",
            hint="Like [bold]oo c --all -- git status[/].",
        )
    targets = [e for e in _load() if e.running]
    if not targets:
        render.success(err, "Nothing is running.")
        return
    prefix = branch_prefix()
    failed = []
    for i, env in enumerate(targets, 1):
        render.heading(err, "Running in", env, prefix, f"{i} of {len(targets)}")
        started = time.monotonic()
        try:
            code = ona.run("environment", "ssh", env.id, "--", *command)
        except OnaError as e:
            _fail(str(e), detail=e.detail, hint=e.hint)
        except KeyboardInterrupt:
            _cancelled()
        label = render.names([env])
        if code:
            failed.append(env)
            render.warning(err, f"It exited with {code} in {label}.")
        else:
            took = render.duration(time.monotonic() - started)
            render.success(err, f"Ran it in {label}", f"in {took}")
    if failed:
        _fail(f"It failed in {render.names(failed)}.")


@app.command("open")
def open_(branch: MaybeBranch = None, editor: Editor = None) -> None:
    """Open an environment in your editor, starting it first if it's stopped."""
    env = _choose(_load(), branch, "open")
    notes = [_start_if_stopped(env), f"in {editor}" if editor else ""]
    render.heading(err, "Opening", env, branch_prefix(), ", ".join(n for n in notes if n))
    ona.replace_with(
        "environment", "open", env.id, "--start", *(["--editor", editor] if editor else [])
    )


def _set_up_ssh(env: Env) -> None:
    """Have ona teach ssh about its environments, if it hasn't yet, and say so."""
    try:
        if ssh.configured(env.id):
            return
        _quietly("Setting up SSH…", "environment", "ssh-config", failed="Ona couldn't set up SSH.")
        if not ssh.configured(env.id):
            _fail(
                "Ona set up SSH, but ssh still can't reach the environment.",
                hint="Check what [bold]ona environment ssh-config[/] added to ~/.ssh/config.",
            )
    except ssh.SshError as e:
        _fail(str(e), hint=e.hint)
    render.success(err, "Set up SSH for Ona environments", "with ona environment ssh-config")


def _has(tool: str) -> bool:
    """Whether `tool` is installed on this machine."""
    return shutil.which(tool) is not None


def _gh_hosts_file() -> Path | None:
    """Where your GitHub CLI logins are on this machine, if you have any."""
    path = Path.home() / GH_HOSTS
    return path if path.is_file() else None


def _send_gh_hosts(env: Env, source: Path) -> None:
    """Write your GitHub CLI logins into `env`, so gh there is signed in as it is here.

    Raises ssh.SshError if they don't get there.
    """
    _set_up_ssh(env)
    doing = f"Copying GitHub CLI logins to {render.names([env])}…"
    try:
        with err.status(render.working(doing), spinner_style=render.ACCENT):
            ssh.put_in_home(env.id, source, GH_HOSTS)
    except KeyboardInterrupt:
        _cancelled()


def _copy_gh_hosts_to_new(env: Env) -> None:
    """Copy your GitHub CLI logins into an environment `oo new` just made.

    A copy that fails gets a warning rather than keeping you out of a new environment.
    """
    source = _gh_hosts_file()
    if not source:
        render.warning(err, "No GitHub CLI logins to copy.", detail=f"~/{GH_HOSTS} doesn't exist.")
        return
    try:
        _send_gh_hosts(env, source)
    except ssh.SshError as e:
        render.warning(err, f"Couldn't copy your GitHub CLI logins. {e}", detail=e.hint)
        return
    render.success(err, "Copied your GitHub CLI logins", f"to ~/{GH_HOSTS}")


@app.command("gh-hosts")
def gh_hosts_(
    branches: MaybeBranches = None,
    everything: Annotated[
        bool, typer.Option("--all", "-a", help="Copy them to every running one.")
    ] = False,
) -> None:
    """Copy your GitHub CLI logins into environments, so gh is signed in there too.

    With no branch, copies to the only running one. Replaces the environment's
    ~/.config/gh/hosts.yml with yours, starting a stopped environment first.
    """
    source = _gh_hosts_file()
    if not source:
        _fail(
            "No GitHub CLI logins to copy.",
            detail=f"~/{GH_HOSTS} doesn't exist.",
            hint="Log in with [bold]gh auth login[/] first.",
        )
    targets = _copy_targets(branches, everything)
    _copy_to_each(targets, "GitHub CLI logins", lambda env: _send_gh_hosts(env, source))


def _copy_targets(
    branches: list[str] | None,
    everything: bool,
    doing: str = "copy to",
    does: str = "copies to",
) -> list[Env]:
    """The environments a copy goes to: every running one, the ones named, or the obvious one.

    Says so and returns none when `everything` finds nothing running. `doing` and `does`
    are what's being done to them, when it isn't copying.
    """
    if everything and branches:
        _fail(f"--all {does} every running environment, so it takes no branch.")
    envs = _load()
    if branches:
        return _find_all(envs, branches)
    if not everything:
        return [_choose(envs, None, doing)]
    running = [e for e in envs if e.running]
    if not running:
        render.success(err, "Nothing is running.")
    return running


def _copy_to_each(
    targets: list[Env], what: str, send: Callable[[Env], None], also: str = ""
) -> None:
    """Copy `what` into each of `targets` with `send`, starting stopped ones first.

    One that fails gets a warning, the rest still get theirs, and oo exits with an error at the
    end. `also` is anything more to say about each copy that worked.
    """
    failures = 0
    for env in targets:
        label = render.names([env])
        started = _start_if_stopped(env)
        try:
            send(env)
        except ssh.SshError as e:
            failures += 1
            render.warning(err, f"Couldn't copy your {what} to {label}. {e}", e.hint)
            continue
        notes = (f"to {label}", started, also)
        render.success(err, f"Copied your {what}", ", ".join(n for n in notes if n))
    if failures:
        raise typer.Exit(1)


def _bk_login() -> buildkite.Login:
    """The token bk is signed in with on this machine. Raises BuildkiteError without one."""
    try:
        with err.status(render.working("Asking bk for your token…"), spinner_style=render.ACCENT):
            return buildkite.login()
    except KeyboardInterrupt:
        _cancelled()


def _send_bk_token(env: Env, login: buildkite.Login) -> None:
    """Sign bk in on `env` with your token. Raises ssh.SshError if it doesn't take."""
    _set_up_ssh(env)
    doing = f"Signing bk in on {render.names([env])}…"
    try:
        with err.status(render.working(doing), spinner_style=render.ACCENT):
            buildkite.sign_in(env.id, login)
    except KeyboardInterrupt:
        _cancelled()


def _copy_bk_token_to_new(env: Env, quiet: bool = False) -> None:
    """Sign bk in on an environment `oo new` just made, with your token from this machine.

    A copy that fails gets a warning rather than keeping you out of a new environment.
    With `quiet`, having no token to copy is nothing to say.
    """
    try:
        login = _bk_login()
    except BuildkiteError as e:
        if quiet:
            return
        render.warning(err, f"No Buildkite CLI token to copy. {e}", detail=e.hint)
        return
    try:
        _send_bk_token(env, login)
    except ssh.SshError as e:
        render.warning(err, f"Couldn't copy your Buildkite CLI token. {e}", detail=e.hint)
        return
    notes = (f"for {login.org}", login.expiry())
    render.success(err, "Copied your Buildkite CLI token", ", ".join(n for n in notes if n))


@app.command("bk-token")
def bk_token_(
    branches: MaybeBranches = None,
    everything: Annotated[
        bool, typer.Option("--all", "-a", help="Copy it to every running one.")
    ] = False,
) -> None:
    """Copy your Buildkite CLI token into environments, so bk is signed in there too.

    With no branch, copies to the only running one. Asks bk on this machine for
    its token each time, so run it again once the one in an environment expires.
    Starts a stopped environment first.
    """
    targets = _copy_targets(branches, everything)
    if not targets:
        return
    try:
        login = _bk_login()
    except BuildkiteError as e:
        _fail(f"No Buildkite CLI token to copy. {e}", hint=e.hint)
    _copy_to_each(
        targets, "Buildkite CLI token", lambda env: _send_bk_token(env, login), login.expiry()
    )


@app.command("install")
def install_(
    branches: MaybeBranches = None,
    everything: Annotated[
        bool, typer.Option("--all", "-a", help="Install it in every running one.")
    ] = False,
) -> None:
    """Install oo in environments you already have, for the Claude Code sessions in them
    to work together with: to see your other environments, and send each other messages.

    With no branch, installs in the only running one. It's the latest oo, in place of any
    that's there, so run it again to bring them up to date. Starts a stopped environment
    first. oo new --oo does the same for a new one.

    Where your token signs Claude Code in, it also has Claude Code there start past its
    first-run screens, as oo new --trust does, so that a session nobody has open isn't
    left at them.
    """
    targets = _copy_targets(branches, everything, "install oo in", "installs oo in")
    if not targets:
        return
    for env in targets:
        if started := _start_if_stopped(env):
            render.success(err, f"Started {render.names([env])}", started.removeprefix("started "))

    def install(env: Env) -> tuple[float, str] | OnaError:
        try:
            return ona.quietly(
                "environment",
                "exec",
                env.id,
                "--timeout",
                str(INSTALL_TIMEOUT),
                "--",
                REINSTALL_OO,
                failed=f"Couldn't install oo in {render.names([env])}.",
            )
        except OnaError as e:
            return e

    where = render.names(targets) if len(targets) == 1 else f"{len(targets)} environments"
    try:
        with (
            err.status(render.working(f"Installing oo in {where}…"), spinner_style=render.ACCENT),
            ThreadPoolExecutor() as pool,
        ):
            answers = list(pool.map(install, targets))
    except KeyboardInterrupt:
        _cancelled()
    failures, without, past, not_past = 0, [], [], []
    for env, answer in zip(targets, answers, strict=True):
        label = render.names([env])
        if isinstance(answer, OnaError):
            failures += 1
            render.warning(err, str(answer), detail=answer.detail)
            continue
        took, said = answer
        render.success(err, f"Installed oo in {label}", f"in {render.duration(took)}")
        if NO_ONA in said:
            render.warning(err, f"ona isn't in {label}, and oo can't do anything there without it.")
        if NO_TOKEN in said:
            without.append(env)
        if NOT_PAST in said:
            not_past.append(env)
        elif PAST in said:
            past.append(env)
    if past:
        render.success(
            err,
            f"Claude Code in {render.names(past)} now starts past its first-run screens",
            "your token signs it in",
        )
    if not_past:
        render.warning(
            err,
            f"Couldn't have Claude Code in {render.names(not_past)} start past its first-run "
            "screens.",
            detail="It's noted in ~/.claude.json there, which takes jq.",
        )
    if without:
        render.warning(
            err,
            f"{TOKEN_VAR} isn't set in {render.names(without)}, so oo there can't see your "
            "other environments.",
            detail=f"Keep your Ona personal access token as an Ona secret called {TOKEN_VAR}, "
            "mounted as an environment variable. Ona gives it to the environments that are "
            "running too, and oo there finds it.",
        )
    if failures < len(targets):
        note = (
            "  Sessions started from now on find oo by themselves. One that was already "
            "running may not have it on its path, and has to be told it's there: "
            "~/.local/bin/oo guide tells it the rest."
        )
        err.print(note, markup=False, style="dim")
    if failures:
        raise typer.Exit(1)


def _forget_in_claude(stale: Callable[[str], bool], *, quiet: bool = False) -> None:
    """Take connections to deleted environments out of the Claude desktop app's picker.

    `quiet` says nothing when there was nothing to take out.
    """
    try:
        dropped = claude.forget(stale)
    except claude.ClaudeError as e:
        render.warning(err, "Couldn't tidy up the Claude desktop app.", detail=str(e))
        return
    if dropped:
        render.success(err, f"Removed {', '.join(dropped)} from the Claude desktop app")
    elif not quiet:
        render.success(err, "The Claude desktop app has nothing left over to remove.")


def _clean_claude(yes: bool) -> None:
    """Take every deleted environment out of the Claude desktop app, once you've seen which."""
    alive = {e.id for e in _load()}

    def stale(env_id: str) -> bool:
        return env_id not in alive

    try:
        doomed = claude.forget(stale, dry_run=True)
    except claude.ClaudeError as e:
        _fail("Couldn't tidy up the Claude desktop app.", detail=str(e))
    # Ona only lists the environments in your current context, so one signed in elsewhere would
    # make every connection look deleted. Show which before taking any out.
    if doomed and not yes:
        render.question(
            err,
            f"Ona doesn't list {len(doomed)} of the Claude desktop app's environments: "
            f"{', '.join(doomed)}.",
        )
        if not _interactive():
            _fail(
                "Not removing them without asking.",
                hint="Run it in a terminal to confirm, or pass [bold]--yes[/].",
            )
        try:
            sure = Confirm.ask(
                f"[{render.ACCENT}]Remove them from the app?[/]", console=err, default=False
            )
        except (KeyboardInterrupt, EOFError):
            _cancelled()
        if not sure:
            _cancelled()
    _forget_in_claude(stale)


@app.command("claude")
def claude_(
    branch: MaybeBranch = None,
    clean: Annotated[
        bool,
        typer.Option(
            "--clean",
            help="Instead, remove environments you've deleted from the app's SSH connections.",
        ),
    ] = False,
    label: Annotated[
        str | None,
        typer.Option(
            "--label",
            help="What to call the connection in the app's SSH picker. Without it, an unnamed "
            "one is named after the branch, and one you've named keeps its name.",
            show_default=False,
        ),
    ] = None,
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="With --clean, remove them without asking.")
    ] = False,
) -> None:
    """Open a Claude Code session on an environment in the Claude desktop app, over SSH."""
    if clean:
        if branch or label:
            _fail("--clean tidies up every deleted environment, so it takes no branch or label.")
        _clean_claude(yes)
        return
    if yes:
        _fail("--yes only goes with --clean.")
    try:
        claude.check_installed()
    except claude.ClaudeError as e:
        _fail(str(e), hint=e.hint)
    envs = _load()
    env = _choose(envs, branch, "open in Claude")
    _set_up_ssh(env)
    note = _start_if_stopped(env)
    try:
        _open_in_claude(env, envs, note, label or "")
    except claude.ClaudeError as e:
        _fail(str(e), hint=e.hint)


def _open_in_claude(env: Env, envs: list[Env], note: str = "", label: str = "") -> None:
    """Open a Claude Code session on `env` in the Claude app. Raises ClaudeError if it can't.

    Names the app's connection `label`, or after the branch if you haven't named it.
    """
    host = _claude_host(env, envs)
    render.heading(err, "Opening in Claude", env, branch_prefix(), note)
    label = label.strip()
    try:
        named = label or env.short_branch(branch_prefix())
        if called := claude.name_connection(host, named, rename=bool(label)):
            render.success(err, f"Shows as {called} in the app's SSH connections")
    except claude.ClaudeError as e:
        render.warning(err, "Couldn't name the connection in the Claude desktop app.", str(e))
    claude.open_link(claude.link(env.id, env.checkout, host=host))


def _claude_host(env: Env, envs: list[Env]) -> str:
    """The SSH host for the Claude app: the environment's own sshd if it works, else Ona's."""
    try:
        with err.status(render.working("Setting up SSH for Claude…"), spinner_style=render.ACCENT):
            return claude.set_up_host(env.id, {e.id for e in envs})
    except claude.ClaudeError as e:
        render.warning(err, f"{e} Opening with Ona's own SSH host instead.", detail=e.hint)
        return ssh.host(env.id)


@app.command("cp")
def copy(
    paths: Annotated[
        list[str],
        typer.Argument(
            help="Where to copy from, then where to. Write paths in an environment as "
            "[bold]branch:path[/], or [bold]:path[/] for the only running one. Relative ones "
            "start in the repo.",
            show_default=False,
        ),
    ],
) -> None:
    """Copy files and folders between here and an environment, like scp."""
    example = "Like [bold]oo cp notes.md login:[/] or [bold]oo cp login:out.csv .[/]"
    if len(paths) < 2:
        _fail("Copy what, and where to?", hint=example)
    spots = [ssh.Spot.parse(p) for p in paths]
    *sources, dest = spots
    remotes = [s for s in spots if s.remote]
    if not remotes:
        _fail("None of those are in an environment.", hint=example)
    if any(s.remote == dest.remote for s in sources):
        _fail("oo cp copies between here and an environment, one way at a time.", hint=example)

    verb = "copy to" if dest.remote else "copy from"
    envs = _load()
    chosen = {branch: _choose(envs, branch or None, verb) for branch in {s.branch for s in remotes}}
    if len({e.id for e in chosen.values()}) > 1:
        _fail("Those are in more than one environment.", hint="Copy from one at a time.")
    env = next(iter(chosen.values()))
    _set_up_ssh(env)
    note = _start_if_stopped(env)
    render.heading(err, "Copying to" if dest.remote else "Copying from", env, branch_prefix(), note)
    where = ssh.host(env.id)
    args = [f"{where}:{s.resolved(env.checkout)}" if s.remote else s.path for s in spots]
    # -O: Ona's SFTP server writes files as root, so they'd be stuck read-only in your shell.
    ssh.replace_with_scp("-O", "-r", "--", *args)


@app.command()
def new(
    project: Annotated[
        str | None,
        typer.Option(
            "--project",
            "-p",
            envvar=PROJECT_VAR,
            help="Project to create from, by ID or name. "
            "Defaults to the one your newest environment came from.",
            show_default=False,
        ),
    ] = None,
    env_class: Annotated[
        str | None,
        typer.Option(
            "--class",
            "-c",
            envvar=CLASS_VAR,
            help="Where to run it: a region like [bold]frankfurt[/], optionally with a machine "
            "like [bold]m7i[/], or a class ID. Defaults to what your newest environment runs on.",
            show_default=False,
        ),
    ] = None,
    name: Annotated[
        str | None,
        typer.Option(
            "--name",
            "-n",
            help="A name for it, like [bold]login-fix[/], to find it by before it has a branch.",
            show_default=False,
        ),
    ] = None,
    branch: Annotated[
        str | None,
        typer.Option(
            "--branch",
            "-b",
            help="Branch to switch to once it's set up, before it connects: one on GitHub, or "
            "a new one like [bold]adam/fde-123[/]. Skipped, with a warning, if the pull fails.",
            show_default=False,
        ),
    ] = None,
    then: Annotated[
        list[str] | None,
        typer.Option(
            "--then",
            "-t",
            help="What to do once it's ready: [bold]ssh[/] (the default), [bold]open[/] to open "
            "it in your editor, [bold]claude[/] to open it in the Claude desktop app, or "
            "[bold]none[/]. Give more than one, like [bold]-t open -t ssh[/] or "
            "[bold]-t open,ssh[/]; ssh always goes last.",
            autocompletion=_complete_then,
            show_default=False,
        ),
    ] = None,
    editor: Editor = None,
    gh_hosts: Annotated[
        bool | None,
        typer.Option(
            "--gh-hosts/--no-gh-hosts",
            envvar=GH_HOSTS_VAR,
            help=f"Copy your GitHub CLI logins, [bold]~/{GH_HOSTS}[/], into it, so gh is signed "
            "in there too. On unless you say, where you have any.",
            show_default=False,
        ),
    ] = None,
    bk_token: Annotated[
        bool | None,
        typer.Option(
            "--bk-token/--no-bk-token",
            envvar=BK_TOKEN_VAR,
            help="Copy your Buildkite CLI token into it, so bk is signed in there too, "
            "until the token expires. On unless you say, where bk has one.",
            show_default=False,
        ),
    ] = None,
    pesterchum: Annotated[
        bool,
        typer.Option(
            "--pesterchum/--no-pesterchum",
            envvar=PESTERCHUM_VAR,
            help="Install pesterchum in it with [bold]uv tool install[/], once it's set up.",
        ),
    ] = False,
    oo: Annotated[
        bool,
        typer.Option(
            "--oo/--no-oo",
            envvar=OO_VAR,
            help="Install oo in it with [bold]uv tool install[/], for its Claude Code sessions "
            "to reach your other environments with.",
        ),
    ] = False,
    trust: Annotated[
        bool,
        typer.Option(
            "--trust/--no-trust",
            envvar=TRUST_VAR,
            help="Have Claude Code in it trust the repo and turn on the MCP servers it sets up, "
            "as you'd tell its first session there, so that sessions start without asking. "
            "Where your token signs it in, its first-run screens are skipped too.",
        ),
    ] = False,
    group: Annotated[
        str | None,
        typer.Option(
            "--group",
            "-g",
            help="The group to put it in. A new name makes the group.",
            show_default=False,
        ),
    ] = None,
    on: Annotated[
        str | None,
        typer.Option(
            "--on",
            help="The branch on GitHub to start a new [bold]--branch[/] from, in place of "
            "main: the one it's stacked on, like [bold]adam/fde-122[/].",
            show_default=False,
        ),
    ] = None,
    run: Annotated[
        str | None,
        typer.Option(
            "--run",
            help="Start a Claude Code session in it on this once it's set up, as [bold]oo "
            "run[/] does, and leave it running. [bold]-[/] reads it from stdin. It turns on "
            "[bold]--oo[/] and [bold]--trust[/], and [bold]--then[/] is [bold]none[/] unless "
            "you say.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Create an environment, then connect to it or open it (see [bold]--then[/]).

    With [bold]--then none[/], its ID is printed once it's set up, for a script to go on with.

    With [bold]--run[/], it's one command for a new agent: an environment on its own
    branch, started from the one it's stacked on with [bold]--on[/], with a Claude Code
    session begun on what you give it. That session has oo to answer with, and nothing of
    Claude Code's own to stop at first.
    """
    name = (name or "").strip()
    group = (group or "").strip()
    name = _title(group, name)
    for given in (branch, on):
        if given is not None and not safe_branch(given):
            _fail(
                f"{given!r} can't be a branch name.",
                hint="Give a branch without spaces that doesn't start with a hyphen.",
            )
    if on is not None and branch is None:
        _fail(
            "--on is the branch a new one starts from, so it needs --branch.",
            hint="Like [bold]oo new -b adam/fde-123 --on adam/fde-122[/].",
        )
    task = None
    if run is not None:
        # It's read before anything else runs, as what runs could take stdin for its own.
        task = (sys.stdin.read() if run == "-" else run).strip()
        # Nobody's looking at a session that's started this way, so it can't stop to ask
        # about the folder, and it needs oo to say how it got on.
        oo = trust = True
    # gh and bk are signed in there as they are here unless you say not to, wherever here
    # is: an agent that makes an environment from inside one can't do much of its work
    # without them, and nobody is there to sign them in. Where there's nothing to copy,
    # that's only worth saying if you asked for it.
    asked_gh, asked_bk = gh_hosts is not None, bk_token is not None
    gh_hosts = True if gh_hosts is None else gh_hosts
    bk_token = True if bk_token is None else bk_token
    steps = ["none"] if task is not None and not then else _then_steps(then)
    if "claude" in steps:
        try:
            claude.check_installed()
        except claude.ClaudeError as e:
            _fail(str(e), hint=e.hint)
    try:
        with (
            err.status(render.working("Asking Ona…"), spinner_style=render.ACCENT),
            ThreadPoolExecutor() as pool,
        ):
            envs_job = pool.submit(ona.list_envs)
            projects_job = pool.submit(ona.list_projects)
            classes_job = pool.submit(ona.list_classes)
            envs, projects, classes = envs_job.result(), projects_job.result(), classes_job.result()
    except OnaError as e:
        _fail(str(e), detail=e.detail, hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    try:
        chosen = pick_project(projects, envs, project)
        where = pick_class(classes, chosen, envs, env_class)
    except ChoiceError as e:
        _fail(str(e), hint=e.hint)

    render.creating(err, chosen, where)
    before = {e.id for e in envs}
    took, output = _quietly(
        "Waiting for Ona to set it up…",
        "environment",
        "create",
        chosen.id,
        *(["--class-id", where.id] if where else []),
        *(["--name", name] if name else []),
        failed="Ona couldn't create the environment.",
        cancelled="Ona may still finish creating it. Run oo to check.",
    )
    now = _load()
    fresh = [e for e in now if e.id not in before]
    # Another oo new running alongside makes more than one new environment, so go by the ID
    # ona printed, and only by there being just the one new environment if it didn't print one.
    created = next((e for e in fresh if e.id in output), fresh[0] if len(fresh) == 1 else None)
    if created is None:
        _fail(
            "Ona created it, but I can't tell which environment is yours to connect.",
            hint="Run [bold]oo[/] to look.",
        )
    if group:
        render.success(err, f"Put it in {envs_.clean_group(group)}", "its group")
    if gh_hosts and (asked_gh or _gh_hosts_file()):
        _copy_gh_hosts_to_new(created)
    if bk_token and (asked_bk or _has("bk")):
        _copy_bk_token_to_new(created, quiet=not asked_bk)
    render.heading(
        err, "Setting up", created, branch_prefix(), f"created in {render.duration(took)}"
    )
    note = ""
    # A new branch starts from wherever the environment is, so it waits on the pull.
    on_latest = _pull(created)
    if pesterchum:
        _install_pesterchum(created)
    if oo:
        _install_oo(created)
    if trust:
        _trust(created)
    there = True
    if branch and on_latest:
        there = _check_out(created, branch, on=on or "")
    elif branch:
        render.warning(err, f"Left it on the default branch rather than checking out {branch}.")
        there = False
    if task is not None:
        if not there:
            # An agent that starts on the wrong branch does its work on the wrong branch.
            _fail(
                f"Created {render.names([created])}, but didn't start a session in it, as "
                f"it isn't on {branch}.",
                hint="Once it is, start one with [bold]oo run[/].",
            )
        if branch:
            created = dataclasses.replace(created, branch=branch)
        _run_in_new(created, task)
    if steps == ["none"]:
        render.success(err, f"Created {render.names([created])}", note)
        print(created.id)
        return
    if "open" in steps:
        _open_in_editor(created, editor, note)
        note = ""
    if "claude" in steps:
        try:
            _open_in_claude(created, now, note)
        except claude.ClaudeError as e:
            render.warning(err, str(e), detail=e.hint)
        note = ""
    if "ssh" in steps:
        render.heading(err, "Connecting to", created, branch_prefix(), note)
        ona.replace_with("environment", "ssh", created.id)


def _title(group: str, name: str) -> str:
    """What Ona is to call an environment that's in `group` and called `name`, either of
    which can be nothing. Fails if that's more than Ona takes, or the name would be taken
    for a group and a name."""
    name = " ".join(name.split())
    if envs_.split_title(name)[0]:
        _fail(
            f'A name can\'t have "{envs_.GROUP_SEP.strip()}" in it with a space either side.',
            detail="That's what sets an environment's group apart from its name, on Ona.",
        )
    title = envs_.join_title(group, name)
    if len(title) > MAX_NAME:
        _fail(
            f"Ona takes names of up to {MAX_NAME} characters, the group included.",
            hint=f'"{title}" has {len(title)}.',
        )
    return title


def _open_in_editor(env: Env, editor: str | None, note: str = "") -> None:
    """Have ona open `env` in your editor, and carry on. Only warns if it can't."""
    notes = (note, f"in {editor}" if editor else "")
    render.heading(err, "Opening", env, branch_prefix(), ", ".join(n for n in notes if n))
    try:
        with err.status(render.working("Opening your editor…"), spinner_style=render.ACCENT):
            ona.quietly(
                "environment",
                "open",
                env.id,
                *(["--editor", editor] if editor else []),
                failed="Ona couldn't open your editor.",
            )
    except OnaError as e:
        render.warning(err, str(e), detail=e.detail)
    except KeyboardInterrupt:
        _cancelled()


def _run_in(
    env: Env, doing: str, script: str, *, timeout: int, failed: str
) -> tuple[float, str] | None:
    """Run a shell script in `env`'s repo, behind a spinner with a timer.

    Returns how many seconds it took and what it printed, or None after warning that it failed.
    """
    try:
        with err.status(render.working(doing), spinner_style=render.ACCENT) as status:
            return ona.quietly(
                "environment",
                "exec",
                env.id,
                "--timeout",
                str(timeout),
                *(["--working-dir", env.checkout] if env.checkout else []),
                "--",
                # ona joins what follows with spaces and hands it to sh, so the script goes as
                # one argument, and can't be given arguments of its own.
                script,
                failed=failed,
                on_tick=lambda s: status.update(render.working(doing, s)),
            )
    except OnaError as e:
        render.warning(err, str(e), detail=e.detail)
        return None
    except KeyboardInterrupt:
        _cancelled()


# What every new environment gets before you're let in: the latest main.
PULL = "git pull origin main"
# Seconds to give it: more than ona's default of 120, for big repos.
PULL_TIMEOUT = 600


def _pull(env: Env) -> bool:
    """Run PULL in `env`, and say how it went. Returns whether it worked."""
    done = _run_in(
        env,
        f"Running {PULL}…",
        PULL,
        timeout=PULL_TIMEOUT,
        failed=f"{PULL} failed in the environment.",
    )
    if done is None:
        return False
    render.success(err, f"Ran {PULL}", f"in {render.duration(done[0])}")
    return True


# Where uv's own installer comes from, and the shell that makes sure uv is there to install
# a tool with: it's installed first in an environment that hasn't got it, under home, where
# it puts the tools it installs too. An environment with neither curl nor wget to fetch it
# with goes without, and what follows says that uv wasn't found.
UV = "https://astral.sh/uv/install.sh"
WITH_UV = (
    'export PATH="$HOME/.local/bin:$PATH"; '
    "command -v uv >/dev/null || { "
    f"if command -v curl >/dev/null; then curl -LsSf {UV} | sh; "
    f"elif command -v wget >/dev/null; then wget -qO- {UV} | sh; fi; }}; "
)
# Where pesterchum comes from, for uv to install as a tool.
PESTERCHUM = "git+https://github.com/adamtrain/pesterchum"
# The shell that installs it, from home so that the repo's own uv settings don't apply.
INSTALL_PESTERCHUM = f"{WITH_UV}cd && uv tool install {PESTERCHUM}"
# Seconds to give it: more than ona's default of 120, in case uv has a Python to fetch first.
INSTALL_TIMEOUT = 600


def _install_pesterchum(env: Env) -> None:
    """Have uv install pesterchum in `env`, and carry on. Only warns if it can't."""
    done = _run_in(
        env,
        "Installing pesterchum…",
        INSTALL_PESTERCHUM,
        timeout=INSTALL_TIMEOUT,
        failed="Couldn't install pesterchum in the environment.",
    )
    if done:
        render.success(err, "Installed pesterchum", f"in {render.duration(done[0])}")


# Where oo comes from, for uv to install as a tool, and the shell that installs it, with uv
# first if that's missing. It needs ona, which Ona puts in every environment, and says so
# if that's ever missing.
OO = "git+https://github.com/adamtrain/oo"
NO_ONA = "ona isn't in this environment, and oo can't do anything there without it."
INSTALL_OO = (
    f"{WITH_UV}cd && uv tool install {OO} && "
    f"{{ command -v ona >/dev/null || bash -lc 'command -v ona' >/dev/null || "
    f"echo {shlex.quote(NO_ONA)}; }}"
)


# What an environment that has oo still lacks for its sessions to see your others with it:
# your Ona token, which oo there looks for under this name. Whether it's there is all that's
# looked at, never what it is.
NO_TOKEN = f"{TOKEN_VAR} isn't set in this environment."
# What the shell below prints once it has Claude Code start past its first-run screens,
# and when it should have and couldn't.
PAST = "Claude Code here now starts past its first-run screens."
NOT_PAST = "Couldn't have Claude Code here start past its first-run screens."
# The shell that has Claude Code in an environment start past its first-run screens, as
# TRUST does in a new one, and for the same reason: where your token for it is there,
# they're all that stops a session nobody has open. It says so only when it's news: an
# environment without the token is left alone, and so is one that's past them already.
PAST_FIRST_RUN = (
    'if [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ] || '
    "bash -lc '[ -n \"$CLAUDE_CODE_OAUTH_TOKEN\" ]' >/dev/null 2>&1; then "
    'f="$HOME/.claude.json"; '
    "if ! jq -e '.hasCompletedOnboarding == true' \"$f\" >/dev/null 2>&1; then "
    '[ -s "$f" ] || echo "{}" > "$f"; '
    'if t=$(mktemp) && jq \'.hasCompletedOnboarding = true\' "$f" > "$t" '
    '&& cat "$t" > "$f"; '
    f"then echo {shlex.quote(PAST)}; else echo {shlex.quote(NOT_PAST)}; fi; "
    'rm -f "$t"; fi; fi'
)
# The shell `oo install` runs in an environment that may have an oo already: the latest oo
# in place of whatever is there, then what's missing for it to be any use, a line each,
# and then the above.
REINSTALL_OO = (
    f"{WITH_UV}cd && uv tool install --reinstall {OO} || exit 1; "
    f"{{ command -v ona >/dev/null || bash -lc 'command -v ona' >/dev/null || "
    f"echo {shlex.quote(NO_ONA)}; }}; "
    f'{{ [ -n "${TOKEN_VAR}" ] || bash -lc \'[ -n "${TOKEN_VAR}" ]\' || '
    f"echo {shlex.quote(NO_TOKEN)}; }}; "
    f"{PAST_FIRST_RUN}"
)


def _install_oo(env: Env) -> None:
    """Have uv install oo in `env`, and carry on. Only warns if it can't."""
    done = _run_in(
        env,
        "Installing oo…",
        INSTALL_OO,
        timeout=INSTALL_TIMEOUT,
        failed="Couldn't install oo in the environment.",
    )
    if done is None:
        return
    render.success(err, "Installed oo", f"in {render.duration(done[0])}")
    if NO_ONA in done[1]:
        render.warning(err, NO_ONA)


# The shell that has Claude Code take the repo it's run in for a folder you trust, and
# turn on the MCP servers the repo sets up. Those are what its first session there stops
# to ask, one after the other, and nobody's looking at a session oo starts. Each is Claude
# Code's own note of your answer, where it keeps it: the first in its file at home, under
# the repo's folder, and the second in the repo's local settings, which git is to ignore.
#
# Before either, a Claude Code that's never run there shows its first-run screens: a theme
# to pick, a note on security to read, and signing in. Where your token for it is in the
# environment there's no signing in for those to lead to, and they're all that's left to
# stop a session, so it's noted as having been through them. Without the token they're how
# you get to sign in, and are left. The token is one of your Ona secrets, which a login
# shell has even where this one doesn't. Only whether it's there is looked at.
TRUST = """set -e
f="$HOME/.claude.json"
[ -s "$f" ] || echo "{}" > "$f"
tmp=$(mktemp)
past=false
if [ -n "$CLAUDE_CODE_OAUTH_TOKEN" ] ||
  bash -lc '[ -n "$CLAUDE_CODE_OAUTH_TOKEN" ]' >/dev/null 2>&1; then past=true; fi
jq --arg at "$(pwd -P)" --argjson past "$past" '.projects[$at].hasTrustDialogAccepted = true
  | if $past then .hasCompletedOnboarding = true else . end' "$f" > "$tmp"
cat "$tmp" > "$f"
if [ -s .mcp.json ]; then
  l=.claude/settings.local.json
  mkdir -p .claude
  [ -s "$l" ] || echo "{}" > "$l"
  jq --slurpfile mcp .mcp.json '.enabledMcpjsonServers = ((.enabledMcpjsonServers // [])
    + (($mcp[0].mcpServers // {}) | keys) - (.disabledMcpjsonServers // []) | unique)' \
    "$l" > "$tmp"
  cat "$tmp" > "$l"
  if [ -d .git ] && ! git check-ignore -q "$l"; then echo "/$l" >> .git/info/exclude; fi
fi
rm -f "$tmp"
"""
TRUST_TIMEOUT = 120


def _trust(env: Env) -> None:
    """Have Claude Code in `env` trust its repo, and carry on. Only warns if it can't."""
    done = _run_in(
        env,
        "Having Claude Code trust the repo…",
        TRUST,
        timeout=TRUST_TIMEOUT,
        failed="Couldn't have Claude Code trust the repo in the environment.",
    )
    if done:
        render.success(err, "Had Claude Code trust the repo")


# What the checkout prints when it had to start the branch, for want of one on GitHub.
NEW_BRANCH = "oo: new branch"
# Seconds to give the fetch and switch: more than ona's default of 120, for big repos.
CHECK_OUT_TIMEOUT = 600


def check_out_script(branch: str, on: str = "") -> str:
    """The shell that switches to `branch`: GitHub's if it has one, else a new one from here,
    or from GitHub's `on` if that's given.

    ls-remote exits with 2 when GitHub has no such branch, and that alone starts a new one, so
    not reaching GitHub is a failure. An existing branch is fetched by name, and its switch
    retried once git has been told to track it, so it works on single-branch clones too.

    A new branch that starts from `on` starts from what GitHub has of it, and isn't set to
    follow it: what's pushed from the new one is never to land on the one under it.
    """
    b = shlex.quote(branch)
    new = f"git switch -c {b}"
    if on:
        o = shlex.quote(on)
        new = (
            f"git fetch origin {o}:refs/remotes/origin/{o} && "
            f"git switch -c {b} --no-track origin/{o}"
        )
    return (
        f"git ls-remote --exit-code --heads origin refs/heads/{b} >/dev/null; "
        "case $? in "
        f"0) git fetch origin {b}:refs/remotes/origin/{b} && "
        f"{{ git switch {b} 2>/dev/null || "
        f"{{ git remote set-branches --add origin {b} && git switch {b}; }}; }} ;; "
        f"2) {new} && echo {shlex.quote(NEW_BRANCH)} ;; "
        "*) exit 1 ;; "
        "esac"
    )


def safe_branch(branch: str) -> bool:
    """Whether `branch` can go to git as a branch, not be taken for an option."""
    return bool(branch) and not branch.startswith("-") and not any(c.isspace() for c in branch)


def _check_out(env: Env, branch: str, note: str = "", on: str = "") -> bool:
    """Have ona switch `env` to `branch`, a new one starting from `on` if that's given, and
    carry on. Only warns if it can't. Returns whether it's on the branch."""
    render.heading(
        err, "Checking out", env, branch_prefix(), ", ".join(n for n in (note, branch) if n)
    )
    done = _run_in(
        env,
        f"Checking out {branch}…",
        check_out_script(branch, on),
        timeout=CHECK_OUT_TIMEOUT,
        failed=f"Ona couldn't check out {branch}.",
    )
    if done and NEW_BRANCH in done[1]:
        render.success(
            err,
            f"Started {branch} as a new branch",
            f"from {on}" if on else "GitHub doesn't have one yet",
        )
    elif done and on:
        render.warning(
            err, f"GitHub has {branch} already, so it's as it is there, not started from {on}."
        )
    return done is not None


def _run_in_new(env: Env, task: str) -> None:
    """Start the first Claude Code session in `env`, which has just been created, on `task`,
    and say how it's getting on. Fails if it can't be started."""
    _set_up_ssh(env)
    name = tmux.next_name(set())
    called = f"Claude {tmux.number(name)}"
    try:
        with err.status(render.working(f"Starting Claude Code in {render.names([env])}…")):
            now = tmux.start(env.id, env.checkout, name, called, task, store.Settings.load().args)
    except ssh.SshError as e:
        _fail(str(e), hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    _begun(env, now, name)


@app.command()
def start(branches: Branches, wait: Wait = False) -> None:
    """Start environments without connecting, to warm them up."""
    prefix = branch_prefix()
    targets = []
    for env in _find_all(_load(), branches):
        if env.phase in ACTIVE:
            render.heading(err, "Skipping", env, prefix, f"already {env.phase}")
        else:
            targets.append(env)
    if not targets:
        return
    label = render.names(targets)
    took, _ = _quietly(
        f"Starting {label}…",
        "environment",
        "start",
        *(e.id for e in targets),
        *([] if wait else ["--dont-wait"]),
        failed=f"Ona couldn't start {label}.",
    )
    if wait:
        render.success(err, f"Started {label}", f"in {render.duration(took)}")
    else:
        render.success(err, f"Starting {label} in the background.", "oo c waits if it has to.")


@app.command()
def stop(
    branches: MaybeBranches = None,
    everything: Annotated[
        bool, typer.Option("--all", "-a", help="Stop every running one.")
    ] = False,
    wait: Wait = False,
) -> None:
    """Stop environments. With no branch, stops the only running one."""
    prefix = branch_prefix()
    envs = _load()
    running = [e for e in envs if e.phase in ACTIVE]
    if branches:
        targets = []
        for env in _find_all(envs, branches):
            if env.phase in ACTIVE:
                targets.append(env)
            else:
                render.heading(err, "Skipping", env, prefix, f"already {env.phase}")
        if not targets:
            return
    elif everything or len(running) <= 1:
        targets = running
    else:
        _fail(
            f"{len(running)} environments are running.",
            hint="Name the ones to stop, or stop them all with [bold]oo stop --all[/].",
        )
    if not targets:
        render.success(err, "Nothing is running.")
        return
    label = render.names(targets)
    took, _ = _quietly(
        f"Stopping {label}…",
        "environment",
        "stop",
        *(e.id for e in targets),
        *([] if wait else ["--dont-wait"]),
        failed=f"Ona couldn't stop {label}.",
    )
    if wait:
        render.success(err, f"Stopped {label}", f"in {render.duration(took)}")
    else:
        render.success(err, f"Stopping {label} in the background.")


def _until_gone(envs: list[Env], doing: str, elapsed: float) -> float:
    """Wait for `envs` to leave the list, carrying on the timer from `elapsed` seconds in.

    Returns how many seconds it took altogether.
    """
    ids = {e.id for e in envs}
    started = time.monotonic() - elapsed
    try:
        with err.status(render.working(doing, elapsed), spinner_style=render.ACCENT) as status:
            while ids & {e.id for e in ona.list_envs() if e.phase != "deleted"}:
                time.sleep(2)
                status.update(render.working(doing, time.monotonic() - started))
    except OnaError as e:
        _fail(str(e), detail=e.detail, hint=e.hint)
    except KeyboardInterrupt:
        err.print("\n[dim]Ona will still finish deleting. Run oo to check.[/]")
        _cancelled()
    return time.monotonic() - started


@app.command("rm")
def remove(branches: Branches, wait: Wait = False) -> None:
    """Delete environments. Ona finishes the job in the background."""
    targets = _find_all(_load(), branches)
    label = render.names(targets)
    doing = f"Deleting {label}…"
    took, _ = _quietly(
        doing,
        "environment",
        "delete",
        *(e.id for e in targets),
        *([] if wait else ["--dont-wait"]),
        failed=f"Ona couldn't delete {label}.",
        # Deleting stops a running environment first, and ona's waiting takes that as failure.
        harmless="unexpectedly stopped" if wait else "",
    )
    if wait:
        took = _until_gone(targets, doing, took)
        render.success(err, f"Deleted {label}", f"in {render.duration(took)}")
    else:
        render.success(err, f"Deleting {label} in the background.")
    deleted = {e.id for e in targets}
    _forget_in_claude(lambda env_id: env_id in deleted, quiet=True)


# Driving Claude Code sessions from outside `oo ui`: listing them, starting one, telling one
# something and reading what it said. It's what a person does in `oo ui` with keys, for a
# script to do, or a Claude Code session that looks after others.

# What a session's state is called when it's said to a person.
DOING = {
    tmux.IDLE: "at its prompt",
    tmux.WORKING: "working",
    tmux.WAITING: "waiting on you",
    "": "no state",
}
# What a session that has yet to begin is called, by the screen of Claude Code's own that
# it's stopped at, and what that takes: something only a person can do, in the session.
NEEDS = {
    tmux.SIGN_IN: "needs signing in",
    tmux.SET_UP: "needs setting up",
    tmux.TRUST: "asks about trust",
}
NEEDED = {
    tmux.SIGN_IN: "Claude Code there isn't signed in, and is asking how to be.",
    tmux.SET_UP: "Claude Code there is at its first-run screens: a theme, then signing in.",
    tmux.TRUST: "Claude Code there is asking whether the folder is one to trust.",
}
FOR_A_PERSON = (
    "That's for a person to answer, in the session itself: from oo ui, or over oo c. "
    "If you're an agent, tell yours, and don't wait on this session."
)


def _doing(kept: tmux.Kept, needs: dict[str, str]) -> str:
    """What a session is doing, as it's said to a person."""
    return NEEDS.get(needs.get(kept.name, ""), DOING[kept.state])


def _needs(env: Env, sessions: list[tmux.Kept]) -> dict[str, str]:
    """What each of `sessions` that has yet to begin is stopped at, by its name. Not being
    able to look is no reason to fail whatever wanted to know."""
    try:
        return tmux.stops(env.id, sessions)
    except ssh.SshError:
        return {}


def _sessions_in(envs: list[Env]) -> dict[str, list[tmux.Kept]]:
    """The sessions running in each of `envs`, by its ID, asked all at once.

    One that can't be asked gets a warning, and is left out.
    """
    if not envs:
        return {}
    _set_up_ssh(envs[0])

    def ask(env: Env) -> list[tmux.Kept] | ssh.SshError:
        try:
            return tmux.sessions(env.id)
        except ssh.SshError as e:
            return e

    try:
        with (
            err.status(render.working("Asking each environment…"), spinner_style=render.ACCENT),
            ThreadPoolExecutor() as pool,
        ):
            answers = list(pool.map(ask, envs))
    except KeyboardInterrupt:
        _cancelled()
    found = {}
    for env, answer in zip(envs, answers, strict=True):
        if isinstance(answer, ssh.SshError):
            render.warning(err, f"Couldn't ask {render.names([env])}. {answer}", answer.hint)
        else:
            found[env.id] = answer
    return found


@app.command("sessions")
def sessions_(branches: MaybeBranches = None, as_json: Json = False) -> None:
    """List the Claude Code sessions in your environments, and what each is doing.

    With no branch, that's every running environment. A session is [bold]idle[/] at its
    prompt, [bold]working[/] in the middle of a turn, or [bold]waiting[/] on something only
    you can answer. A stopped environment has none running.
    """
    envs = _load()
    targets = _find_all(envs, branches) if branches else [e for e in envs if e.running]
    found = _sessions_in([e for e in targets if e.running])
    needs = {e.id: _needs(e, found.get(e.id, [])) for e in targets}
    if as_json:
        _print_json(
            [
                report.session(e, kept, needs[e.id].get(kept.name, ""))
                for e in targets
                for kept in found.get(e.id, [])
            ]
        )
        return
    prefix = branch_prefix()
    for env in targets:
        if not env.running:
            render.heading(err, "Skipping", env, prefix)
    if not any(found.values()):
        render.success(err, "No sessions are running.")
        return
    for env in targets:
        for i, kept in enumerate(found.get(env.id, [])):
            if i == 0:
                out.print(render.branch(env, prefix))
            doing = _doing(kept, needs[env.id])
            out.print(f"  {kept.name:<6} {doing:<17} {kept.label}", markup=False)


def _session_called(env: Env, query: str) -> tmux.Kept:
    """The session in `env` that `query` names: by its name, its number, or what it's called."""
    label = render.names([env])
    if not env.running:
        _fail(f"{label} is {env.phase}, so nothing is running in it.")
    _set_up_ssh(env)
    try:
        with err.status(render.working(f"Asking {label}…"), spinner_style=render.ACCENT):
            running = tmux.sessions(env.id)
    except ssh.SshError as e:
        _fail(str(e), hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    wanted = query.strip().lower()
    found = [
        kept
        for kept in running
        if kept.name == wanted or (wanted.isdigit() and tmux.number(kept.name) == int(wanted))
    ] or [kept for kept in running if kept.label.lower() == wanted]
    if len(found) == 1:
        return found[0]
    if not running:
        _fail(f"No sessions are running in {label}.")
    has = ", ".join(f"[bold]{kept.name}[/] ({kept.label})" for kept in running)
    if found:
        _fail(f'{len(found)} sessions in {label} are called "{query}".', hint=f"It has {has}.")
    _fail(f'No session in {label} is called "{query}".', hint=f"It has {has}.")


def _from_library(name: str) -> prompts.Prompt:
    """The prompt or swarm in your library that `name` names: its file's, or else its title."""
    library = prompts.library()
    wanted = name.strip().lower()
    for suffix in prompts.SUFFIXES:
        wanted = wanted.removesuffix(suffix)
    found = [p for p in library if p.name.lower() == wanted] or [
        p for p in library if p.title.lower() == wanted
    ]
    if len(found) == 1:
        return found[0]
    close = difflib.get_close_matches(wanted, [p.name for p in library], n=3)
    hint = f"Your library is in {prompts.folder()}."
    if close:
        hint = "Did you mean " + " or ".join(f"[bold]{each}[/]" for each in close) + "?"
    _fail(f'Your library has nothing called "{name}".', hint=hint)


def _values(pairs: list[str] | None) -> dict[str, str]:
    """What `--set` gave, by the blank's name. A value of `-` is read from stdin."""
    found: dict[str, str] = {}
    piped = False
    for pair in pairs or []:
        name, equals, value = pair.partition("=")
        if not equals or not name.strip():
            _fail(f"--set takes name=value, not {pair!r}.")
        if value == "-":
            if piped:
                _fail("Only one --set can read its value from stdin.")
            piped, value = True, sys.stdin.read().strip()
        found[name.strip()] = value
    return found


def _asked(
    env: Env, text: str | None, prompt: str | None, values: list[str] | None
) -> tuple[str, tuple[str, ...], str]:
    """What a new session is asked, what its Claude Code is given, and what to call it.

    That's `text` as it is, or a prompt from your library with its blanks filled in: by what
    oo knows of the environment, and then by `values`. Nobody's there to ask, so a blank
    with nothing to fill it in fails, and so does a value for a blank it hasn't got.
    """
    settings = store.Settings.load()
    if prompt is None:
        if values:
            _fail("--set fills in a prompt's blanks, so it needs --prompt.")
        asked = sys.stdin.read() if text == "-" else text or ""
        return asked.strip(), settings.args, ""
    if text is not None:
        _fail(
            "Give --prompt or something to ask, not both.",
            hint="Put what varies in a blank of the prompt's, and fill it in with --set.",
        )
    found = _from_library(prompt)
    given = _values(values)
    blanks = {blank.name: blank.default for blank in found.blanks}
    if unknown := sorted(given.keys() - blanks.keys()):
        has = ", ".join(blanks) or "none"
        _fail(
            f"{found.name} has no blank called {', '.join(unknown)}.",
            hint=f"Its blanks: {has}.",
        )
    status = None
    if blanks.keys() & {"pr", "pr_url"}:
        status = (_github([env]) or {}).get(env.id)
    filled = {**prompts.about(env, status, tickets=settings.ticket_url), **given}
    missing = [
        name
        for name, default in blanks.items()
        if not default and not filled.get(name) and name not in prompts.KNOWN
    ]
    if missing:
        _fail(
            f"{found.name} has blanks with nothing to fill them in: {', '.join(missing)}.",
            hint="Fill each in with [bold]--set name=value[/].",
        )
    try:
        run = found.run(filled)
    except prompts.Unusable as e:
        _fail(str(e))
    return run.orchestration, (*settings.args, *run.args), run.title


@app.command("run")
def run_(
    branch: Branch,
    text: Annotated[
        str | None,
        typer.Argument(
            help="What to ask it, or [bold]-[/] to read that from stdin. Leave it out with "
            "[bold]--prompt[/], or to start a session that's asked nothing.",
            show_default=False,
        ),
    ] = None,
    prompt: Annotated[
        str | None,
        typer.Option(
            "--prompt",
            "-p",
            help="A prompt or swarm from your library to ask it, by its file's name, like "
            "[bold]review/pr[/].",
            show_default=False,
        ),
    ] = None,
    values: Annotated[
        list[str] | None,
        typer.Option(
            "--set",
            "-s",
            help="Fill in a blank of the prompt's, as [bold]name=value[/]. [bold]name=-[/] "
            "reads the value from stdin. Repeatable.",
            show_default=False,
        ),
    ] = None,
    label: Annotated[
        str | None,
        typer.Option(
            "--label", "-l", help="What to call the session in [bold]oo ui[/].", show_default=False
        ),
    ] = None,
    another: Annotated[
        bool,
        typer.Option(
            "--another",
            help="Start it even though the environment already has a session, beside that one.",
        ),
    ] = False,
    as_json: Json = False,
) -> None:
    """Start a Claude Code session in an environment, and leave it running.

    It's the session [bold]o[/] [bold]o[/] opens in [bold]oo ui[/], with nobody looking: it
    has a tab there, carries on after this returns, and says what it's doing as any other
    does. A stopped environment is started first. Prints the session's name, like
    [bold]oo-2[/], to give [bold]oo tell[/] and [bold]oo said[/].

    A prompt from your library is asked as [bold]oo ui[/] would ask it, on its model and at
    its effort. Its blanks for the environment, like its branch and its ticket, are filled
    in for you, and the rest are yours to fill in with [bold]--set[/].

    An environment is for one session: one piece of work, that a person can follow. So one
    that already has a session isn't given a second unless you say [bold]--another[/].
    Send the one it has what you want done, with [bold]oo send[/].
    """
    envs = _load()
    env = _find(envs, branch)
    asked, args, title = _asked(env, text, prompt, values)
    note = _start_if_stopped(env)
    _set_up_ssh(env)
    names = render.names([env])
    try:
        with err.status(render.working(f"Starting Claude Code in {names}…")):
            left = store.load_left().get(env.id)
            there = tmux.sessions(env.id)
            if there and not another:
                now = None
            else:
                taken = {kept.name for kept in there}
                taken |= {kept.name for kept in left.sessions} if left else set()
                name = tmux.next_name(taken)
                called = (label or "").strip() or title or f"Claude {tmux.number(name)}"
                now = tmux.start(env.id, env.checkout, name, called, asked, args)
    except ssh.SshError as e:
        _fail(str(e), hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    if now is None:
        _has_one_already(env, envs, there)
    started, needs = _begun(env, now, name, note)
    if as_json:
        _print_json(report.session(env, started, needs))
    else:
        print(name)


def _begun(env: Env, now: list[tmux.Kept], name: str, note: str = "") -> tuple[tmux.Kept, str]:
    """Say that the session `name` has been started in `env`, where `now` is what's running
    there, and whether it has begun. Returns it, and what it's stopped at if it hasn't.
    Fails if it isn't running at all."""
    names = render.names([env])
    started = next((kept for kept in now if kept.name == name), None)
    if started is None:
        _fail(
            f"Claude Code ended as soon as it started in {names}.",
            hint="Open a session there from [bold]oo ui[/] to see why: it may want /login.",
        )
    render.success(err, f"Started {started.label} in {names}", note or name)
    started = _once_begun(env, started)
    needs = "" if started.begun else _needs(env, [started]).get(name, "")
    if not started.begun:
        # Nobody's looking at it, so nobody would see why it's sitting there.
        render.warning(
            err,
            f"{started.label} hasn't begun on it. "
            + NEEDED.get(needs, "It's at a screen of Claude Code's own."),
            detail=FOR_A_PERSON,
        )
    return started, needs


# How long a session that's just been started is given to begin its conversation, in
# seconds. It does within a few, unless Claude Code has stopped at a screen of its own first.
BEGUN_WITHIN = 12


def _once_begun(env: Env, started: tmux.Kept) -> tmux.Kept:
    """A session that's just been started, as it is once it's begun its conversation, or
    as it is when it's had long enough to and hasn't. One that can't be asked is taken to
    have begun, and one that's gone is left as it was."""
    try:
        for _ in range(BEGUN_WITHIN):
            if started.begun:
                break
            time.sleep(1)
            now = next((k for k in tmux.sessions(env.id) if k.name == started.name), None)
            if now is None:
                break
            started = now
    except ssh.SshError:
        return dataclasses.replace(started, state=started.state or tmux.IDLE)
    return started


def _has_one_already(env: Env, envs: list[Env], there: list[tmux.Kept]) -> NoReturn:
    """Say that `env` has a session, so `oo run` hasn't started another, and what to do
    in place of that: send the one it has the work, or ask for a second outright."""
    names = render.names([env])
    address = shlex.quote(agents.address(env, envs, branch_prefix()))
    first = there[0]
    more = f", and {len(there) - 1} more" if len(there) > 1 else ""
    _fail(
        f"{names} already has a session: {first.name} ({first.label}), {DOING[first.state]}{more}.",
        detail="An environment is for one session, so that a person can follow its work.",
        hint=f'Send it what you want done: [bold]oo send {address} -s {first.name} "…"[/]. '
        "To start a second beside it all the same, add [bold]--another[/].",
    )


# What `oo tell` says when a session isn't back at its prompt, by the state it's in instead,
# and what to do about it.
NOT_TOLD = {
    tmux.WORKING: (
        "is in the middle of a turn",
        "Wait for it with [bold]--wait[/] and a number of seconds.",
    ),
    tmux.WAITING: (
        "is waiting on you",
        "What's typed there now would answer what it's asking. Answer it in [bold]oo ui[/].",
    ),
    tmux.UNKNOWN: (
        "has no hooks to say what it's doing",
        "It wasn't started by this oo. [bold]--now[/] types it regardless.",
    ),
}


@app.command("tell")
def tell(
    branch: Branch,
    session: Session,
    text: Annotated[
        str,
        typer.Argument(
            help="What to tell it, or [bold]-[/] to read that from stdin.", show_default=False
        ),
    ],
    wait: Annotated[
        int,
        typer.Option(
            "--wait",
            "-w",
            help="Seconds to wait for it to be back at its prompt, if it isn't.",
        ),
    ] = 0,
    now: Annotated[
        bool,
        typer.Option(
            "--now",
            help="Type it whatever the session is doing. If it's waiting on you, what's typed "
            "answers what it's asking.",
        ),
    ] = False,
) -> None:
    """Tell a Claude Code session something: type it at its prompt, and send it.

    Only a session that's back at its prompt is told. One in the middle of a turn can stop
    for your say-so at any moment, and what was typed would answer that instead, so nothing
    is sent and this fails, saying what the session is doing. [bold]--wait[/] gives it time
    to finish first.
    """
    env = _find(_load(), branch)
    kept = _session_called(env, session)
    said = sys.stdin.read() if text == "-" else text
    if not said.strip():
        _fail("There's nothing to tell it.")
    names = render.names([env])
    doing = f"Waiting for {kept.label} to be back at its prompt…" if wait else "Telling it…"
    try:
        with err.status(render.working(doing), spinner_style=render.ACCENT):
            came = tmux.tell(env.id, kept.name, said.strip(), wait, now)
    except ssh.SshError as e:
        _fail(str(e), hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()
    if came == tmux.SENT:
        render.success(err, f"Told {kept.label} in {names}", kept.name)
    elif came == tmux.GONE:
        _fail(f"{kept.label} in {names} ended before it could be told.")
    else:
        why, hint = NOT_TOLD.get(came, NOT_TOLD[tmux.UNKNOWN])
        _fail(f"{kept.label} in {names} {why}, so nothing was sent.", hint=hint)


@app.command("said")
def said_(branch: Branch, session: Session, as_json: Json = False) -> None:
    """Print what Claude last said in a session.

    It's read from the conversation Claude Code keeps in the environment, so it's all of
    what was said, not what fits on the session's screen. With [bold]--json[/], it comes
    with what the session is doing.
    """
    env = _find(_load(), branch)
    kept = _session_called(env, session)
    names = render.names([env])
    if not kept.session:
        _fail(
            f"oo doesn't know which conversation {kept.label} in {names} is in.",
            hint="It wasn't started by this oo, or its Claude Code hasn't got going yet.",
        )
    try:
        with err.status(render.working("Reading its conversation…"), spinner_style=render.ACCENT):
            said = transcript.said(env.id, kept.session)
    except (ssh.SshError, ValueError) as e:
        _fail(str(e), hint=getattr(e, "hint", None))
    except KeyboardInterrupt:
        _cancelled()
    if as_json:
        _print_json({**report.session(env, kept), "said": said})
    elif said:
        print(said)
    else:
        render.warning(err, f"{kept.label} in {names} hasn't said anything yet.")


def _me(envs: list[Env]) -> agents.Sender | None:
    """Who oo is being run by, if that's a session in one of your environments."""
    env = agents.here(envs)
    if env is None:
        return None
    name, label = agents.session_here()
    return agents.Sender(agents.address(env, envs, branch_prefix()), name, label, env.id)


@app.command("me")
def me(as_json: Json = False) -> None:
    """Print which environment and session this is run in: what others send to you by."""
    envs = _load()
    env, found = agents.here(envs), _me(envs)
    if env is None or found is None:
        if as_json:
            _print_json(None)
        else:
            render.warning(err, "This isn't one of your environments, so there's nobody to be.")
        raise typer.Exit(0 if as_json else 1)
    if as_json:
        _print_json(
            {
                "environment": found.address,
                "branch": env.branch,
                "name": env.name,
                "group": env.group or None,
                "session": found.session or None,
                "label": found.label or None,
            }
        )
        return
    print(found.shown)
    if env.group:
        err.print(f"  In the group {env.group}.", markup=False, style="dim")
    if found.session:
        err.print(f"[dim]  Others answer you with: {found.answer}[/]", markup=True)
    else:
        err.print("[dim]  This isn't run in a session oo started, so there's none to name.[/]")


def _group_called(envs: list[Env], group: str) -> str:
    """A group's name as it's spelt already, if a group of that name exists in any case."""
    wanted = envs_.clean_group(group)
    return next((e.group for e in envs if e.group.lower() == wanted.lower()), wanted)


def _own(envs: list[Env], doing: str) -> Env:
    """The environment this is run in, for a command given no other to act on."""
    env = agents.here(envs)
    if env is None:
        _fail(
            "This isn't run in one of your environments, so say which one.",
            hint=f"Like [bold]{doing}[/].",
        )
    return env


def _retitle(envs: list[Env], changes: dict[str, tuple[str, str]], doing: str) -> list[Env]:
    """Have Ona rename environments, each to the group and name `changes` has for its ID,
    and tell the sessions in each that somebody else just renamed. Returns the
    environments as they are now. Fails if Ona wouldn't rename any of them."""
    titles = {env_id: _title(group, name) for env_id, (group, name) in changes.items()}

    def rename(env_id: str) -> OnaError | None:
        try:
            ona.rename(env_id, titles[env_id])
        except OnaError as e:
            return e
        return None

    try:
        with (
            err.status(render.working(doing), spinner_style=render.ACCENT),
            ThreadPoolExecutor() as pool,
        ):
            problems = dict(zip(changes, pool.map(rename, changes), strict=True))
    except KeyboardInterrupt:
        _cancelled()
    done = {env_id for env_id, problem in problems.items() if problem is None}
    now = [
        dataclasses.replace(e, group=envs_.clean_group(changes[e.id][0]), name=changes[e.id][1])
        if e.id in done
        else e
        for e in envs
    ]
    _say_renamed(envs, now, done)
    for env_id, problem in problems.items():
        if problem is not None:
            env = next(e for e in envs if e.id == env_id)
            render.error(err, f"{render.names([env])}: {problem}", detail=problem.detail)
    if len(done) < len(changes):
        raise typer.Exit(1)
    return now


def _say_renamed(before: list[Env], now: list[Env], done: set[str]) -> None:
    """Tell the sessions in each environment somebody else has renamed or regrouped what
    it's called now, so that none goes on by a name that's gone. It's a message like any
    other. An environment that isn't running has nobody to tell, and one that can't be
    reached is only warned about."""
    mine, prefix = agents.here(now), branch_prefix()
    sender = _me(now)
    was = {e.id: e for e in before}
    told = [e for e in now if e.id in done and e.running and not (mine and e.id == mine.id)]
    if not told:
        return
    _set_up_ssh(told[0])

    def tell(env: Env) -> None:
        old, parts = was[env.id], []
        if old.name != env.name:
            parts.append(f'is now called "{env.name}"' if env.name else "now has no name")
        if old.group != env.group:
            parts.append(f'is now in the group "{env.group}"' if env.group else "is in no group")
        where = agents.address(env, now, prefix)
        said = (
            f"Your environment {' and '.join(parts)}. Others reach you as: {where}. "
            "Nothing else about it has changed, and this needs no answer."
        )
        with contextlib.suppress(ssh.SshError):
            tmux.post(
                env.id,
                agents.envelope(sender, f"every agent in {where}", said),
                sender=sender.env_id if sender else "",
            )

    with ThreadPoolExecutor() as pool:
        list(pool.map(tell, told))


@app.command("name")
def name_(
    words: Annotated[
        list[str] | None,
        typer.Argument(
            help="The new name, for the environment this is run in. Or an environment, by "
            "branch or name, and then its new name.",
            show_default=False,
        ),
    ] = None,
    none: Annotated[
        bool, typer.Option("--none", help="Leave it with no name, in place of giving it one.")
    ] = False,
    as_json: Json = False,
) -> None:
    """Rename an environment, or print the name of the one this is run in.

    Its name is what it's called on Ona, beside its branch: something to find it by and say
    what it's for, like [bold]FDE-122 exports API[/]. Its group stays as it is. The sessions
    in an environment somebody else renames are told its new name.
    """
    words = words or []
    envs = _load()
    if len(words) > 2 or (none and len(words) > 1):
        _fail(
            "That's too much to go on.",
            hint='Like [bold]oo name fde-122 "FDE-122 exports API"[/], or [bold]oo name "…"[/] '
            "for the environment this is run in.",
        )
    if not words and not none:
        env = _own(envs, 'oo name fde-122 "…"')
        if as_json:
            _print_json(_named(env, envs))
        elif env.name:
            print(env.name)
        else:
            render.warning(err, f"{render.names([env])} has no name.")
        return
    if none or len(words) == 2:
        env = _find(envs, words[0]) if words else _own(envs, "oo name fde-122 --none")
    else:
        env = _own(envs, 'oo name fde-122 "…"')
    name = "" if none else " ".join(words[-1].split())
    if not none and not name:
        _fail("That's no name.", hint="[bold]--none[/] leaves it with none.")
    now = _retitle(envs, {env.id: (env.group, name)}, f"Renaming {render.names([env])}…")
    renamed = next(e for e in now if e.id == env.id)
    render.success(
        err,
        f"{render.names([env])} is called {name}" if name else f"{render.names([env])} has no name",
    )
    if as_json:
        _print_json(_named(renamed, now))


def _named(env: Env, envs: list[Env]) -> dict[str, object]:
    """An environment as the commands that name and group it print it, for a script."""
    return {
        "environment": agents.address(env, envs, branch_prefix()),
        "branch": env.branch,
        "name": env.name,
        "group": env.group or None,
        "phase": env.phase,
    }


@app.command("group")
def group_(
    words: Annotated[
        list[str] | None,
        typer.Argument(
            help="The group, for the environment this is run in. Or environments, by branch "
            "or name, and then the group to put them in.",
            show_default=False,
        ),
    ] = None,
    none: Annotated[
        bool,
        typer.Option("--none", help="Take them out of whatever group they're in."),
    ] = False,
    rename: Annotated[
        bool,
        typer.Option(
            "--rename",
            help="Call a group something else: its name now, and then its new one.",
        ),
    ] = False,
    as_json: Json = False,
) -> None:
    """Put environments in a group, or print the group of the one this is run in.

    A group is a name several environments share, for the ones that belong to one piece of
    work: [bold]oo ui[/] lists them under it, and [bold]oo send --group[/] reaches all of
    them. A new name makes the group, and a group with nothing in it is gone. It's kept at
    the front of each environment's name on Ona, so every oo of yours sees the same groups.
    The sessions in an environment somebody else regroups are told.
    """
    words = words or []
    envs = _load()
    if rename:
        if none or len(words) != 2:
            _fail("--rename takes a group's name, and then its new one.")
        old, new = _group_called(envs, words[0]), envs_.clean_group(words[1])
        members = [e for e in envs if e.group == old]
        if not members or not new:
            _fail(
                f'No environment is in a group called "{words[0]}".'
                if not members
                else "That's no name.",
                hint="[bold]oo groups[/] lists them.",
            )
        changes = {e.id: (new, e.name) for e in members}
        now = _retitle(envs, changes, f"Renaming {old}…")
        render.success(err, f"{old} is called {new}", _count(len(members)))
    elif not words and not none:
        env = _own(envs, 'oo group fde-122 "Exports"')
        if as_json:
            _print_json(_named(env, envs))
        elif env.group:
            print(env.group)
        else:
            render.warning(err, f"{render.names([env])} is in no group.")
        return
    else:
        if none:
            members = _find_all(envs, words) if words else [_own(envs, "oo group fde-122 --none")]
            group = ""
        elif len(words) == 1:
            members, group = [_own(envs, 'oo group fde-122 "Exports"')], words[0]
        else:
            members, group = _find_all(envs, words[:-1]), words[-1]
        group = _group_called(envs, group)
        if not none and not group:
            _fail("That's no name.", hint="[bold]--none[/] takes them out of their group.")
        changes = {e.id: (group, e.name) for e in members if e.group != group}
        doing = f"Putting {render.names(members)} in {group}…" if group else "Ungrouping…"
        now = _retitle(envs, changes, doing) if changes else envs
        where = f"in {group}" if group else "in no group"
        verb = "is" if len(members) == 1 else "are"
        render.success(err, f"{render.names(members)} {verb} {where}")
    if as_json:
        ids = {e.id for e in members}
        _print_json([_named(e, now) for e in now if e.id in ids])


def _count(n: int) -> str:
    return f"{n} environment{'' if n == 1 else 's'}"


@app.command("groups")
def groups_(as_json: Json = False) -> None:
    """List your groups, and the environments in each.

    The ones in no group come last. With [bold]--json[/], each environment has what
    [bold]oo send[/] and the rest take for it, its branch, its name and its phase.
    """
    envs = _load()
    prefix = branch_prefix()
    named = sorted({e.group for e in envs if e.group}, key=str.lower)
    sections = [(group, [e for e in envs if e.group == group]) for group in named]
    if rest := [e for e in envs if not e.group]:
        sections.append(("", rest))
    if as_json:
        _print_json(
            [
                {"group": group or None, "environments": [_named(e, envs) for e in members]}
                for group, members in sections
            ]
        )
        return
    if not named:
        render.success(
            err, "No groups yet.", 'oo group <environment> "<group>" puts one in a group'
        )
        return
    for group, members in sections:
        out.print(f"{group or 'No group'}  ({_count(len(members))})", markup=False)
        for env in members:
            where = agents.address(env, envs, prefix)
            out.print(f"  {where:<24} {env.phase:<9} {env.name}".rstrip(), markup=False)


HOW = {
    tmux.TYPED_IN: "typed at its prompt",
    tmux.QUEUED: "queued: it'll have it within a step or two",
    tmux.BUSY: "not reached: it's in the middle of a turn, and its session predates oo's mail",
    tmux.UNKNOWN: "not reached: it hasn't begun, or oo can't tell what it's doing. "
    "`oo sessions` says which",
}


@app.command("send")
def send(
    words: Annotated[
        list[str],
        typer.Argument(
            help="An environment, by branch or name, and then the message. With "
            "[bold]--branch[/] or [bold]--all[/], just the message. A message of [bold]-[/] "
            "is read from stdin.",
            show_default=False,
        ),
    ],
    session: Annotated[
        str | None,
        typer.Option(
            "--session",
            "-s",
            help="Only this session in the environment: its name, its number, or its label.",
            show_default=False,
        ),
    ] = None,
    branch: Annotated[
        str | None,
        typer.Option(
            "--branch",
            "-b",
            help="Every session in every environment on this branch.",
            show_default=False,
        ),
    ] = None,
    group: Annotated[
        str | None,
        typer.Option(
            "--group",
            "-g",
            help="Every session in every environment in this group.",
            show_default=False,
        ),
    ] = None,
    everyone: Annotated[
        bool, typer.Option("--all", "-a", help="Every session in every environment.")
    ] = False,
    person: Annotated[
        bool,
        typer.Option(
            "--person",
            help="From a session in an environment, the person it works for: it shows "
            "among the messages in their [bold]oo ui[/].",
        ),
    ] = False,
    as_json: Json = False,
) -> None:
    """Send a message to the Claude Code sessions in an environment, on a branch, in a
    group, or everywhere, or from one of them to you.

    Each gets it with who it's from and how to answer. One at its prompt gets it as its
    next prompt. One in the middle of a turn gets it after its next tool call, or as its
    turn ends, without being interrupted. The session that sends it isn't sent it.
    [bold]oo guide[/] says what's expected of whoever gets one.
    """
    ways = sum((everyone, branch is not None, group is not None, person))
    wide = ways > 0
    if wide and (len(words) != 1 or session or ways > 1):
        _fail(
            "--branch, --group, --all and --person each take just the message, and not each other.",
            hint='Like [bold]oo send --all "main is broken"[/].',
        )
    if not wide and len(words) != 2:
        _fail(
            "Say who it's for, and then the message.",
            hint='Like [bold]oo send fde-121 "…"[/], or [bold]--branch[/], [bold]--group[/] '
            "or [bold]--all[/] with just the message.",
        )
    said = (sys.stdin.read() if words[-1] == "-" else words[-1]).strip()
    if not said:
        _fail("There's nothing to send.")
    if len(said) > agents.LIMIT:
        _fail(
            f"That's {len(said):,} characters, and a message can be {agents.LIMIT:,}.",
            hint="Put the rest in a file in your repo, or in the pull request, and point to it.",
        )
    envs = _load()
    prefix = branch_prefix()
    sender, mine = _me(envs), agents.here(envs)
    only = ""
    if person:
        if sender is None:
            _fail(
                "--person is how a session in an environment writes to you, and this isn't one.",
                hint="[bold]oo send[/] with an environment, or [bold]--all[/], writes to them.",
            )
        agents.leave_for_person(agents.envelope(sender, agents.TO_PERSON, said))
        render.success(err, "Left for your person", "it shows in oo ui on their machine")
        if as_json:
            _print_json([{"to": "person", "delivery": "left"}])
        return
    if everyone:
        targets, to = envs, agents.EVERYONE
    elif branch is not None:
        wanted = branch.strip().lower()
        targets = [e for e in envs if wanted in (e.branch.lower(), e.short_branch(prefix).lower())]
        if not targets:
            _fail(f'No environment is on "{branch}".', hint="Run [bold]oo[/] to see them.")
        to = f"{agents.ON_BRANCH}{targets[0].branch}"
    elif group is not None:
        called = _group_called(envs, group)
        targets = [e for e in envs if e.group == called]
        if not targets:
            _fail(
                f'No environment is in a group called "{group}".',
                hint="[bold]oo groups[/] lists them.",
            )
        to = f"{agents.IN_GROUP}{called}"
    else:
        env = _find(envs, words[0])
        targets = [env]
        if session:
            only = _session_called(env, session).name
            to = agents.YOU
        else:
            to = f"{agents.IN}{agents.address(env, envs, prefix)}"
    running = [e for e in targets if e.running]
    if not running:
        _fail(
            "Nothing it's for is running, so there's no session to send it to.",
            hint="[bold]oo start[/] starts an environment, and [bold]oo run[/] a session in it.",
        )
    _set_up_ssh(running[0])
    message = agents.envelope(sender, to, said)

    def post(env: Env) -> list[tmux.Posted] | ssh.SshError:
        skip = sender.session if sender and mine and env.id == mine.id else ""
        try:
            return tmux.post(
                env.id, message, only=only, skip=skip, sender=sender.env_id if sender else ""
            )
        except ssh.SshError as e:
            return e

    try:
        with (
            err.status(render.working("Sending it…"), spinner_style=render.ACCENT),
            ThreadPoolExecutor() as pool,
        ):
            answers = list(pool.map(post, running))
    except KeyboardInterrupt:
        _cancelled()
    sent = []
    for env, answer in zip(running, answers, strict=True):
        where = agents.address(env, envs, prefix)
        if isinstance(answer, ssh.SshError):
            render.warning(err, f"Couldn't reach {where}. {answer}", detail=answer.hint)
            continue
        for posted in answer:
            sent.append(
                {
                    "environment": where,
                    "branch": env.branch,
                    "session": posted.name,
                    "label": posted.label,
                    "delivery": posted.how,
                }
            )
            line = f"{where} {posted.name} ({posted.label}): {HOW.get(posted.how, posted.how)}"
            if posted.reached:
                render.success(err, line)
            else:
                render.warning(err, line)
    if as_json:
        _print_json(sent)
    if not any(each["delivery"] in (tmux.TYPED_IN, tmux.QUEUED) for each in sent):
        _fail(
            "Nobody got it." if sent else "There's no session there to get it.",
            hint="[bold]oo sessions[/] lists the sessions that are running.",
        )


@app.command("inbox")
def inbox(
    most: Annotated[
        int, typer.Option("--last", "-n", help="How many of the ones you've had to show.")
    ] = agents.RECENT,
    as_json: Json = False,
) -> None:
    """Print the messages this session has been sent, oldest first.

    Any that were waiting for its next step are shown too, and count as had from then on.
    """
    name, _ = agents.session_here()
    if not name:
        _fail(
            "This isn't run in a session oo started, so it has no messages.",
            hint="[bold]oo sessions[/] lists the sessions that are.",
        )
    found = agents.inbox(name, most)
    if as_json:
        _print_json([{"received": m.when, "new": m.waiting, "message": m.text} for m in found])
        return
    if not found:
        render.success(err, "No messages yet.")
        return
    print("\n\n".join(message.text for message in found))


@app.command("guide")
def guide() -> None:
    """Print what a Claude Code session needs to know to work with others through oo."""
    print(agents.GUIDE, end="")


@app.command("ui")
def ui() -> None:
    """Watch and work your environments in a full-screen list that keeps itself up to date.

    While it's open, it also keeps bk signed in on every running environment.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        _fail("oo ui needs a terminal to draw in.", hint="Run [bold]oo[/] for a plain list.")
    # Only this command pays for loading the full-screen toolkit.
    from .tui import run

    run()


@app.command("id")
def id_(branch: Branch) -> None:
    """Print an environment's ID, to hand to other ona commands."""
    print(_find(_load(), branch).id)


# Longhand spellings, for muscle memory from ona and friends.
app.command("ssh", hidden=True)(connect)
app.command("list", hidden=True)(ls)
app.command("delete", hidden=True)(remove)


def main() -> None:
    app()
