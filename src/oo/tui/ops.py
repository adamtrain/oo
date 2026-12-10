"""What the TUI does to environments: the same things the commands do, said rather than printed.

Everything here blocks, so the screens run it off to one side. None of it touches the screen:
it reports through a `Say`, which the app turns into lines in its log.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from rich.text import Text

from .. import agents, claude, ona, render, ssh, tmux
from ..buildkite import BuildkiteError
from ..cli import (
    CHECK_OUT_TIMEOUT,
    GH_HOSTS,
    HOW,
    INSTALL_OO,
    INSTALL_PESTERCHUM,
    INSTALL_TIMEOUT,
    NEW_BRANCH,
    NO_ONA,
    PULL,
    PULL_TIMEOUT,
    TRUST,
    TRUST_TIMEOUT,
    check_out_script,
)
from ..envs import Env, branch_prefix, sort_envs
from ..groups import fitted
from ..ona import OnaError
from ..projects import ChoiceError, EnvClass, Project

# What can go wrong in a way worth telling you about, rather than a bug.
ERRORS = (OnaError, ssh.SshError, claude.ClaudeError, BuildkiteError, ChoiceError)


class Say(Protocol):
    """Where an operation reports to."""

    def ok(self, message: str, note: str = "") -> None: ...

    def warn(self, message: str, detail: str | None = None) -> None: ...

    def fail(self, message: str, detail: str | None = None) -> None: ...

    def doing(self, message: str, seconds: float | None = None) -> None:
        """What's under way right now, and for how long. Nothing means nothing is."""
        ...


class Failed(Exception):
    """An operation that couldn't finish, for a reason of oo's own."""

    def __init__(self, message: str, detail: str | None = None):
        super().__init__(message)
        self.detail = detail


def problem(e: Exception) -> tuple[str, str | None]:
    """An error from any of oo's layers, as a message and whatever more it had to say."""
    more = getattr(e, "detail", None) or getattr(e, "hint", None)
    # Hints are written with Rich's markup, for the commands to print.
    return str(e), Text.from_markup(more).plain if more else None


def flag_set(var: str) -> bool:
    """Whether a setting like $OO_GH_HOSTS is turned on, read the way the commands read it."""
    return os.environ.get(var, "").strip().lower() in ("1", "true", "t", "yes", "y", "on")


def flag_unset(var: str) -> bool:
    """Whether a setting like $OO_OO is turned off, rather than just not there."""
    return os.environ.get(var, "").strip().lower() in ("0", "false", "f", "no", "n", "off")


def short(env: Env) -> str:
    """What you'd type after `oo c` to mean `env`."""
    return env.short_branch(branch_prefix())


def _ona(say: Say, doing: str, *args: str, failed: str) -> tuple[float, str]:
    """Run an ona command, showing `doing` with a timer for as long as it takes."""
    say.doing(doing)
    try:
        return ona.quietly(*args, failed=failed, on_tick=lambda s: say.doing(doing, s))
    finally:
        say.doing("")


def ensure_ssh(env_id: str) -> None:
    """Have ona teach ssh about its environments, if it hasn't yet."""
    if ssh.configured(env_id):
        return
    try:
        ona.quietly("environment", "ssh-config", failed="Ona couldn't set up SSH.")
    except OnaError as e:
        raise ssh.SshError(str(e), hint=e.detail) from e
    if not ssh.configured(env_id):
        raise ssh.SshError(
            "Ona set up SSH, but ssh still can't reach the environment.",
            hint="Check what ona environment ssh-config added to ~/.ssh/config.",
        )


def start(env: Env, say: Say, *, wait: bool = False) -> None:
    label = render.names([env])
    took, _ = _ona(
        say,
        f"Starting {label}…",
        "environment",
        "start",
        env.id,
        *([] if wait else ["--dont-wait"]),
        failed=f"Ona couldn't start {label}.",
    )
    if wait:
        say.ok(f"Started {label}", f"in {render.duration(took)}")
    else:
        say.ok(f"Starting {label}", f"oo start {short(env)}")


def wake(env: Env, say: Say) -> None:
    """Start `env` and wait for it, if it's stopped."""
    if env.phase == "stopped":
        start(env, say, wait=True)


def stop(env: Env, say: Say) -> None:
    label = render.names([env])
    _ona(
        say,
        f"Stopping {label}…",
        "environment",
        "stop",
        env.id,
        "--dont-wait",
        failed=f"Ona couldn't stop {label}.",
    )
    say.ok(f"Stopping {label}", f"oo stop {short(env)}")


def send(
    targets: list[Env], to: str, only: str, said: str, say: Say, command: str = "oo send"
) -> None:
    """Send the sessions in `targets` a message from you, as `oo send` does: every one of
    them, or just the one called `only`. `to` is who the message says it went to, and
    `command` the command that would have sent it."""
    say.doing("Sending your message…")
    ensure_ssh(targets[0].id)
    message = agents.envelope(None, to, said)

    def post(env: Env) -> list[tmux.Posted] | ssh.SshError:
        try:
            return tmux.post(env.id, message, only=only)
        except ssh.SshError as e:
            return e

    with ThreadPoolExecutor() as pool:
        answers = list(pool.map(post, targets))
    reached = 0
    for env, answer in zip(targets, answers, strict=True):
        if isinstance(answer, ssh.SshError):
            say.warn(f"Couldn't reach {render.names([env])} with your message. {answer}")
            continue
        for posted in answer:
            reached += posted.reached
            if not posted.reached:
                who = f"{short(env)} {posted.name} ({posted.label})"
                say.warn(f"{who} didn't get your message", HOW.get(posted.how, posted.how))
    if reached:
        say.ok(f"Sent your message to {reached} agent{'' if reached == 1 else 's'}", command)
    else:
        say.fail("Nobody got your message.", "No session it was for could be given it.")


def delete(env: Env, say: Say) -> None:
    """Delete `env`, and take it out of the Claude desktop app's SSH connections."""
    label = render.names([env])
    _ona(
        say,
        f"Deleting {label}…",
        "environment",
        "delete",
        env.id,
        "--dont-wait",
        failed=f"Ona couldn't delete {label}.",
    )
    say.ok(f"Deleting {label}", f"oo rm {short(env)}")
    try:
        dropped = claude.forget(lambda env_id: env_id == env.id)
    except claude.ClaudeError as e:
        say.warn("Couldn't tidy up the Claude desktop app.", str(e))
        return
    if dropped:
        say.ok(f"Removed {', '.join(dropped)} from the Claude desktop app")


def open_editor(env: Env, editor: str | None, say: Say) -> None:
    label = render.names([env])
    _ona(
        say,
        f"Opening {label} in your editor…",
        "environment",
        "open",
        env.id,
        "--start",
        *(["--editor", editor] if editor else []),
        failed="Ona couldn't open your editor.",
    )
    say.ok(f"Opened {label} in {editor or 'your editor'}", f"oo open {short(env)}")


def open_in_claude(env: Env, envs: list[Env], say: Say, prompt: str = "") -> bool:
    """Open a Claude Code session on `env` in the Claude desktop app, with `prompt` typed in.

    Returns whether the prompt went with it: one too long for a link is left for you to paste.
    """
    claude.check_installed()
    ensure_ssh(env.id)
    wake(env, say)
    label = render.names([env])
    say.doing("Setting up SSH for Claude…")
    try:
        host = claude.set_up_host(env.id, {e.id for e in envs})
    except claude.ClaudeError as e:
        say.warn(f"{e} Opening with Ona's own SSH host instead.", e.hint)
        host = ssh.host(env.id)
    finally:
        say.doing("")
    try:
        claude.name_connection(host, short(env))
    except claude.ClaudeError as e:
        say.warn("Couldn't name the connection in the Claude desktop app.", str(e))
    fits = len(prompt) <= claude.MAX_PROMPT
    claude.open_link(claude.link(env.id, env.checkout, host=host, prompt=prompt))
    if prompt and fits:
        say.ok(f"Opened {label} in the Claude app", "with your prompt typed in, ready to send")
    elif prompt:
        say.warn(f"Opened {label} in the Claude app, but the prompt is too long for a link.")
    else:
        say.ok(f"Opened {label} in the Claude app", f"oo claude {short(env)}")
    return fits


@dataclass(frozen=True, slots=True)
class NewRequest:
    """What the new-environment form asks for."""

    project: Project
    env_class: EnvClass | None = None
    name: str = ""
    branch: str = ""
    gh_hosts: bool = False
    pesterchum: bool = False
    oo: bool = False  # install oo there, for its sessions to reach your other environments
    trust: bool = False  # have Claude Code there trust the repo, so sessions start unasked
    group: str = ""  # the group it goes in, if any, which is the front of its name on Ona


def _exec(
    env: Env, say: Say, doing: str, script: str, *, timeout: int, failed: str
) -> tuple[float, str] | None:
    """Run a shell script in `env`'s repo. Returns None, after a warning, if it fails."""
    try:
        return _ona(
            say,
            doing,
            "environment",
            "exec",
            env.id,
            "--timeout",
            str(timeout),
            *(["--working-dir", env.checkout] if env.checkout else []),
            "--",
            script,
            failed=failed,
        )
    except OnaError as e:
        say.warn(str(e), e.detail)
        return None


def create(request: NewRequest, say: Say) -> Env:
    """Create an environment the way `oo new` does, and return it once it's set up.

    Like `oo new`, only the creating itself can fail: a step after that which doesn't work gets
    a warning, and the rest carry on.
    """
    before = {e.id for e in ona.list_envs()}
    title = fitted(request.group, request.name)
    took, output = _ona(
        say,
        "Waiting for Ona to set it up…",
        "environment",
        "create",
        request.project.id,
        *(["--class-id", request.env_class.id] if request.env_class else []),
        *(["--name", title] if title else []),
        failed="Ona couldn't create the environment.",
    )
    fresh = [e for e in sort_envs(ona.list_envs()) if e.id not in before]
    # Something else creating one alongside makes more than one new environment, so go by the
    # ID ona printed, and only by there being just the one if it didn't print one.
    created = next((e for e in fresh if e.id in output), fresh[0] if len(fresh) == 1 else None)
    if created is None:
        raise Failed("Ona created it, but I can't tell which environment it is.")
    label = render.names([created])
    say.ok(f"Created {label}", f"in {render.duration(took)}")

    if request.gh_hosts:
        _copy_gh_hosts(created, say)
    pulled = _exec(
        created,
        say,
        f"Running {PULL}…",
        PULL,
        timeout=PULL_TIMEOUT,
        failed=f"{PULL} failed in the environment.",
    )
    if pulled:
        say.ok(f"Ran {PULL}", f"in {render.duration(pulled[0])}")
    if request.pesterchum:
        installed = _exec(
            created,
            say,
            "Installing pesterchum…",
            INSTALL_PESTERCHUM,
            timeout=INSTALL_TIMEOUT,
            failed="Couldn't install pesterchum in the environment.",
        )
        if installed:
            say.ok("Installed pesterchum", f"in {render.duration(installed[0])}")
    if request.oo:
        installed = _exec(
            created,
            say,
            "Installing oo…",
            INSTALL_OO,
            timeout=INSTALL_TIMEOUT,
            failed="Couldn't install oo in the environment.",
        )
        if installed:
            say.ok("Installed oo", f"in {render.duration(installed[0])}")
            if NO_ONA in installed[1]:
                say.warn(NO_ONA)
    if request.trust:
        trusted = _exec(
            created,
            say,
            "Having Claude Code trust the repo…",
            TRUST,
            timeout=TRUST_TIMEOUT,
            failed="Couldn't have Claude Code trust the repo in the environment.",
        )
        if trusted:
            say.ok("Had Claude Code trust the repo")
    # A new branch starts from wherever the environment is, so it waits on the pull.
    if request.branch and pulled:
        switched = _exec(
            created,
            say,
            f"Checking out {request.branch}…",
            check_out_script(request.branch),
            timeout=CHECK_OUT_TIMEOUT,
            failed=f"Ona couldn't check out {request.branch}.",
        )
        if switched and NEW_BRANCH in switched[1]:
            say.ok(f"Started {request.branch} as a new branch", "GitHub doesn't have one yet")
        elif switched:
            say.ok(f"Checked out {request.branch}")
    elif request.branch:
        say.warn(f"Left it on the default branch rather than checking out {request.branch}.")
    return created


def has_gh_hosts() -> bool:
    """Whether this machine has GitHub CLI logins to copy."""
    return (Path.home() / GH_HOSTS).is_file()


def _copy_gh_hosts(env: Env, say: Say) -> None:
    source = Path.home() / GH_HOSTS
    if not source.is_file():
        say.warn("No GitHub CLI logins to copy.", f"~/{GH_HOSTS} doesn't exist.")
        return
    say.doing("Copying your GitHub CLI logins…")
    try:
        ensure_ssh(env.id)
        ssh.put_in_home(env.id, source, GH_HOSTS)
    except ssh.SshError as e:
        say.warn(f"Couldn't copy your GitHub CLI logins. {e}", e.hint)
        return
    finally:
        say.doing("")
    say.ok("Copied your GitHub CLI logins", f"to ~/{GH_HOSTS}")
