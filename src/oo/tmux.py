"""Claude Code sessions that live in an environment, kept going there by tmux.

Each one is the real `claude`, running in a tmux session on the box. oo shows a session by
attaching to it over ssh, and leaves it running when it stops looking: quit oo, or lose the
connection, and Claude carries on. The next oo to look finds them all still there.

They're on a tmux server of oo's own, apart from any tmux you use in the environment yourself,
and with none of your tmux settings, so that they behave the same everywhere. They last as
long as the environment stays running: stopping it ends them.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from . import headless, ssh

# The name of the tmux server oo keeps to itself in each environment.
SERVER = "oo"
# What its sessions are called, with a number after.
PREFIX = "oo-"
# How a session's lines in a listing are divided up. Labels can't contain it.
DIVIDER = "|"
NO_TMUX = "tmux isn't installed there, so this session will end when oo does."

# Said once to the server, before any session starts, so that they apply to every one of them.
# No status line, since oo has its own. The mouse, so that the wheel scrolls back. Copying
# reaches your clipboard. And no pause after Escape, which Claude Code uses a lot.
SETTINGS = (
    "set -g status off",
    "set -g mouse on",
    "set -g set-clipboard on",
    "set -sg escape-time 10",
    "set -g history-limit 50000",
    "set -g default-terminal screen-256color",
)


@dataclass(frozen=True, slots=True)
class Kept:
    """A session that's running in an environment."""

    name: str  # tmux's name for it, like `oo-2`
    label: str  # what to call it in oo, like `Self-review`
    created: datetime | None = None
    active: datetime | None = None  # when anything last happened in it


def _tmux(*commands: str) -> str:
    """A tmux command line for oo's own server, running `commands` one after another."""
    return f"tmux -L {SERVER} -f /dev/null " + " \\; ".join(commands)


def clean(label: str) -> str:
    """A label as tmux can keep it: on one line, without the character listings are cut at."""
    return re.sub(r"\s+", " ", label.replace(DIVIDER, "/")).strip()


def attach(checkout: str, name: str, label: str, prompt: str = "") -> str:
    """The shell that shows the session called `name`, starting it first if it isn't there.

    A new one runs `claude` in the repo, on `prompt` if there is one, with whatever
    $OO_CLAUDE_ARGS adds. One that's already running is left exactly as it is. It goes through
    a login bash, so that `claude` and `tmux` are on the PATH as they are in your shell there.
    """
    claude = shlex.join(["claude", *headless.extra_args(), *([prompt] if prompt else [])])
    where = f"-c {shlex.quote(checkout)} " if checkout else ""
    session = shlex.quote(name)
    start = _tmux(
        "start-server",
        *SETTINGS,
        f"new-session -A -s {session} {where}{shlex.quote(claude)}",
        f"set -t {session} @oo_label {shlex.quote(clean(label))}",
    )
    script = (
        (f"cd {shlex.quote(checkout)} 2>/dev/null; " if checkout else "")
        + 'PATH="$HOME/.local/bin:$PATH"; export PATH; '
        + f"command -v claude >/dev/null || {{ echo {shlex.quote(headless.NOT_INSTALLED)}; "
        + "exit 127; }; "
        + f"command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX)}; exec {claude}; }}; "
        + f"exec {start}"
    )
    return f"bash -lc {shlex.quote(script)}"


def command(env_id: str, checkout: str, name: str, label: str, prompt: str = "") -> list[str]:
    """What to run here, on a terminal, to be looking at a session in an environment."""
    return [ssh.binary("ssh"), "-t", ssh.host(env_id), attach(checkout, name, label, prompt)]


def listing_script() -> str:
    """The shell that lists oo's sessions in an environment, a line each. None is no lines."""
    fields = DIVIDER.join(
        ("#{session_name}", "#{session_created}", "#{session_activity}", "#{@oo_label}")
    )
    script = (
        "command -v tmux >/dev/null || exit 0; "
        + _tmux(f"list-sessions -F {shlex.quote(fields)}")
        + " 2>/dev/null; true"
    )
    return f"bash -lc {shlex.quote(script)}"


def _when(seconds: str) -> datetime | None:
    return datetime.fromtimestamp(int(seconds), UTC) if seconds.isdigit() else None


def parse(output: str) -> list[Kept]:
    """The sessions a listing lists, in the order they were started."""
    found = []
    for line in output.splitlines():
        name, _, rest = line.partition(DIVIDER)
        created, _, rest = rest.partition(DIVIDER)
        active, _, label = rest.partition(DIVIDER)
        if name.startswith(PREFIX):
            found.append(Kept(name, label.strip() or name, _when(created), _when(active)))
    return sorted(found, key=lambda kept: (number(kept.name), kept.name))


def listing(env_id: str, timeout: float = 30) -> list[Kept]:
    """The sessions running in an environment. Raises ssh.SshError if it can't be asked."""
    return parse(
        ssh.capture(
            env_id,
            listing_script(),
            failed="Couldn't ask the environment for its sessions.",
            timeout=timeout,
        )
    )


def end(env_id: str, name: str, timeout: float = 30) -> None:
    """End a session, and Claude with it. One that's already gone is none the worse."""
    script = _tmux(f"kill-session -t {shlex.quote('=' + name)}") + " 2>/dev/null; true"
    ssh.capture(
        env_id,
        f"bash -lc {shlex.quote(script)}",
        failed="Couldn't end the session in the environment.",
        timeout=timeout,
    )


def number(name: str) -> int:
    """The number in a session's name, or 0 if it has none."""
    digits = name.removeprefix(PREFIX)
    return int(digits) if digits.isdigit() else 0


def next_name(names: Iterable[str]) -> str:
    """A name for a new session that none of `names` has."""
    return f"{PREFIX}{max((number(name) for name in names), default=0) + 1}"
