"""`oo`: hop into your Ona environments by branch name."""

from __future__ import annotations

import difflib
import shlex
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Annotated, NoReturn

import typer
from rich.console import Console
from rich.prompt import Confirm, IntPrompt

from . import __version__, buildkite, claude, github, ona, render, ssh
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
            return sort_envs(ona.list_envs())
    except OnaError as e:
        _fail(str(e), detail=e.detail, hint=e.hint)
    except KeyboardInterrupt:
        _cancelled()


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
    "  [cyan]ona env logs $(oo id login)[/]  hand an ID to any other ona command\n\n"
    "[bold]Branch prefix[/]\n\n"
    "If you always start your branch names the same way, like [dim]adam/[/]login-fix, tell oo "
    f"by setting [bold]${PREFIX_VAR}[/], ideally in your shell profile:\n\n"
    f"  [cyan]export {PREFIX_VAR}=adam/[/]\n\n"
    "Then you can leave the prefix off whenever you name a branch, as in [cyan]oo c login-fix[/], "
    "and lists dim it so the part you'd type stands out. With or without a prefix, any unique "
    "part of a branch name works too, like [cyan]oo c login[/]."
)


@app.callback(invoke_without_command=True, epilog=EPILOG)
def root(
    ctx: typer.Context,
    version: Annotated[
        bool | None,
        typer.Option("--version", "-V", callback=_version, is_eager=True, help="Show version."),
    ] = None,
) -> None:
    """Hop into your [bold]Ona[/] environments by branch name.

    With no command, lists your environments.
    """
    if ctx.invoked_subcommand is None:
        ls()


@app.command("ls")
def ls() -> None:
    """List your environments, running ones first, with their pull requests."""
    envs = _load()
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


def _copy_targets(branches: list[str] | None, everything: bool) -> list[Env]:
    """The environments a copy goes to: every running one, the ones named, or the obvious one.

    Says so and returns none when `everything` finds nothing running.
    """
    if everything and branches:
        _fail("--all copies to every running environment, so it takes no branch.")
    envs = _load()
    if branches:
        return _find_all(envs, branches)
    if not everything:
        return [_choose(envs, None, "copy to")]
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


def _copy_bk_token_to_new(env: Env) -> None:
    """Sign bk in on an environment `oo new` just made, with your token from this machine.

    A copy that fails gets a warning rather than keeping you out of a new environment.
    """
    try:
        login = _bk_login()
    except BuildkiteError as e:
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
        bool,
        typer.Option(
            "--gh-hosts/--no-gh-hosts",
            envvar=GH_HOSTS_VAR,
            help=f"Copy your GitHub CLI logins, [bold]~/{GH_HOSTS}[/], into it, so gh is signed "
            "in there too.",
        ),
    ] = False,
    bk_token: Annotated[
        bool,
        typer.Option(
            "--bk-token/--no-bk-token",
            envvar=BK_TOKEN_VAR,
            help="Copy your Buildkite CLI token into it, so bk is signed in there too, "
            "until the token expires.",
        ),
    ] = False,
    pesterchum: Annotated[
        bool,
        typer.Option(
            "--pesterchum/--no-pesterchum",
            envvar=PESTERCHUM_VAR,
            help="Install pesterchum in it with [bold]uv tool install[/], once it's set up.",
        ),
    ] = False,
) -> None:
    """Create an environment, then connect to it or open it (see [bold]--then[/])."""
    name = (name or "").strip()
    if len(name) > MAX_NAME:
        _fail(f"Ona takes names of up to {MAX_NAME} characters.", hint=f"That one has {len(name)}.")
    if branch is not None and not safe_branch(branch):
        _fail(
            f"{branch!r} can't be a branch name.",
            hint="Give a branch without spaces that doesn't start with a hyphen.",
        )
    steps = _then_steps(then)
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
    if gh_hosts:
        _copy_gh_hosts_to_new(created)
    if bk_token:
        _copy_bk_token_to_new(created)
    render.heading(
        err, "Setting up", created, branch_prefix(), f"created in {render.duration(took)}"
    )
    note = ""
    # A new branch starts from wherever the environment is, so it waits on the pull.
    on_latest = _pull(created)
    if pesterchum:
        _install_pesterchum(created)
    if branch and on_latest:
        _check_out(created, branch)
    elif branch:
        render.warning(err, f"Left it on the default branch rather than checking out {branch}.")
    if steps == ["none"]:
        render.success(err, f"Created {render.names([created])}", note)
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


# Where pesterchum comes from, for uv to install as a tool.
PESTERCHUM = "git+https://github.com/adamtrain/pesterchum"
# The shell that installs it, from home so that the repo's own uv settings don't apply.
INSTALL_PESTERCHUM = f"cd && uv tool install {PESTERCHUM}"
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


# What the checkout prints when it had to start the branch, for want of one on GitHub.
NEW_BRANCH = "oo: new branch"
# Seconds to give the fetch and switch: more than ona's default of 120, for big repos.
CHECK_OUT_TIMEOUT = 600


def check_out_script(branch: str) -> str:
    """The shell that switches to `branch`: GitHub's if it has one, else a new one from here.

    ls-remote exits with 2 when GitHub has no such branch, and that alone starts a new one, so
    not reaching GitHub is a failure. An existing branch is fetched by name, and its switch
    retried once git has been told to track it, so it works on single-branch clones too.
    """
    b = shlex.quote(branch)
    return (
        f"git ls-remote --exit-code --heads origin refs/heads/{b} >/dev/null; "
        "case $? in "
        f"0) git fetch origin {b}:refs/remotes/origin/{b} && "
        f"{{ git switch {b} 2>/dev/null || "
        f"{{ git remote set-branches --add origin {b} && git switch {b}; }}; }} ;; "
        f"2) git switch -c {b} && echo {shlex.quote(NEW_BRANCH)} ;; "
        "*) exit 1 ;; "
        "esac"
    )


def safe_branch(branch: str) -> bool:
    """Whether `branch` can go to git as a branch, not be taken for an option."""
    return bool(branch) and not branch.startswith("-") and not any(c.isspace() for c in branch)


def _check_out(env: Env, branch: str, note: str = "") -> None:
    """Have ona switch `env` to `branch`, and carry on. Only warns if it can't."""
    render.heading(
        err, "Checking out", env, branch_prefix(), ", ".join(n for n in (note, branch) if n)
    )
    done = _run_in(
        env,
        f"Checking out {branch}…",
        check_out_script(branch),
        timeout=CHECK_OUT_TIMEOUT,
        failed=f"Ona couldn't check out {branch}.",
    )
    if done and NEW_BRANCH in done[1]:
        render.success(err, f"Started {branch} as a new branch", "GitHub doesn't have one yet")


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
