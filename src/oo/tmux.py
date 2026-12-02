"""Claude Code sessions that live in an environment, kept going there by tmux.

Each one is the real `claude`, running in a tmux session on the box. oo shows a session by
attaching to it over ssh, and leaves it running when it stops looking: quit oo, or lose the
connection, and Claude carries on. The next oo to look finds them all still there.

They're on a tmux server of oo's own, apart from any tmux you use in the environment yourself,
and with none of your tmux settings, so that they behave the same everywhere. They last as
long as the environment stays running: stopping it ends them.

Each session says what it's doing through Claude Code's own hooks, which oo gives it when it
starts it. A hook writes the session's state where tmux keeps it, and a listing reads it back,
so oo knows whether or not it's looking. oo goes by nothing else: a session without the hooks,
like one an earlier oo started, has no state to show.

oo hears of it through a watch: one connection to the environment, left open, down which a
new listing comes whenever anything in the last one has changed.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Iterable, Iterator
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

# What a session can be doing: at its prompt with nothing asked of it, in the middle of a
# turn, or stopped at something only you can answer, like leave to use a tool, or a question.
IDLE, WORKING, WAITING = "idle", "working", "waiting"
STATES = (IDLE, WORKING, WAITING)
# Where tmux keeps a session's state, next to its label.
STATE = "@oo_state"
# The hooks that say so: the event, what it has to match if anything, and the state it means.
#
# Permission to use a tool is asked for with PermissionRequest, and so are Claude's questions.
# The notification that follows a few seconds later is there for a prompt that a tool
# finishing elsewhere in the same turn has since been taken for work.
#
# Nothing fires when you turn a tool down or interrupt a turn, so the state stands as it was
# until the next thing happens in the session.
HOOKS = (
    ("SessionStart", "startup|resume|clear", IDLE),
    ("UserPromptSubmit", "", WORKING),
    ("PermissionRequest", "", WAITING),
    ("Notification", "permission_prompt|elicitation_dialog", WAITING),
    ("PostToolUse", "", WORKING),
    ("PostToolUseFailure", "", WORKING),
    ("Stop", "", IDLE),
    ("StopFailure", "", IDLE),
)
# Seconds a hook gets to tell tmux, so that one that hangs can't hold Claude Code up.
HOOK_TIMEOUT = 5

# What a watch sends on a line of its own after each listing, and every so often when nothing
# has changed. The second is how a watch that nobody's reading any more finds out, and stops.
END, BEAT = ".", ":"
# Seconds between a watch's looks at the sessions, and how many looks between beats.
WATCH_EVERY, BEAT_AFTER = 1, 15
# How long ssh lets the environment go unheard from before it gives the connection up.
ALIVE = ("-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3")

# Said once to the server, before any session starts, so that they apply to every one of them.
# No status line, since oo has its own. The mouse, so that the wheel scrolls back and what you
# drag over is copied. A right click is only ever Claude Code's: tmux's own menu for one splits
# and kills panes, which a session has no use for. Copying reaches your clipboard. And no pause
# after Escape, which Claude Code uses a lot.
SETTINGS = (
    "set -g status off",
    "set -g mouse on",
    "bind -n MouseDown3Pane send -M",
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
    state: str = ""  # one of STATES, as its hooks last said, or nothing if it has none


def _tmux(*commands: str) -> str:
    """A tmux command line for oo's own server, running `commands` one after another."""
    return f"tmux -L {SERVER} -f /dev/null " + " \\; ".join(commands)


def clean(label: str) -> str:
    """A label as tmux can keep it: on one line, without the character listings are cut at."""
    return re.sub(r"\s+", " ", label.replace(DIVIDER, "/")).strip()


def hooks(name: str) -> str:
    """The settings that have Claude Code keep tmux told of the state of the session `name`.

    They go to `claude` on its command line, so they add to whatever hooks the environment
    has of its own, and nothing in the environment is changed.
    """
    found: dict[str, list[dict[str, object]]] = {}
    for event, matcher, state in HOOKS:
        told = _tmux(f"set -t {shlex.quote(f'={name}:')} {STATE} {state}") + " >/dev/null 2>&1"
        hook = {"type": "command", "command": told, "timeout": HOOK_TIMEOUT}
        found[event] = [{"matcher": matcher, "hooks": [hook]} if matcher else {"hooks": [hook]}]
    return json.dumps({"hooks": found}, separators=(",", ":"))


def attach(checkout: str, name: str, label: str, prompt: str = "", args: Iterable[str] = ()) -> str:
    """The shell that shows the session called `name`, starting it first if it isn't there.

    A new one runs `claude` in the repo, on `prompt` if there is one, with whatever
    $OO_CLAUDE_ARGS adds and then `args`, and with the hooks that say what it's doing. One
    that's already running is left exactly as it is. It goes through a login bash, so that
    `claude` and `tmux` are on the PATH as they are in your shell there.
    """
    given = [*headless.extra_args(), *args]
    asked = [prompt] if prompt else []
    # Without tmux there's nowhere for its hooks to keep the state, so it goes without them.
    bare = shlex.join(["claude", *given, *asked])
    claude = shlex.join(["claude", "--settings", hooks(name), *given, *asked])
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
        + f"command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX)}; exec {bare}; }}; "
        + f"exec {start}"
    )
    return f"bash -lc {shlex.quote(script)}"


def command(
    env_id: str, checkout: str, name: str, label: str, prompt: str = "", args: Iterable[str] = ()
) -> list[str]:
    """What to run here, on a terminal, to be looking at a session in an environment."""
    shell = attach(checkout, name, label, prompt, args)
    return [ssh.binary("ssh"), "-t", ssh.host(env_id), shell]


def _listing() -> str:
    """The tmux command that lists oo's sessions, a line each. It fails if there are none."""
    fields = DIVIDER.join(
        ("#{session_name}", "#{session_created}", f"#{{{STATE}}}", "#{@oo_label}")
    )
    return _tmux(f"list-sessions -F {shlex.quote(fields)}") + " 2>/dev/null"


def listing_script() -> str:
    """The shell that lists oo's sessions in an environment, a line each. None is no lines."""
    return f"bash -lc {shlex.quote(f'command -v tmux >/dev/null || exit 0; {_listing()}; true')}"


def watching_script() -> str:
    """The shell that goes on saying what oo's sessions in an environment are doing.

    It sends a listing, then END, and another whenever the listing has changed since. Without
    tmux, or before any session has started, a listing is no lines. It stops when there's
    nobody left to send to, which it finds out by sending something.
    """
    script = (
        "last=none; quiet=0; while :; do "
        f"now=$({_listing()}); "
        'if [ "$now" != "$last" ]; then '
        f"last=$now; quiet=0; printf '%s\\n{END}\\n' \"$now\" || exit 0; "
        f"elif [ $quiet -ge {BEAT_AFTER} ]; then quiet=0; echo {shlex.quote(BEAT)} || exit 0; fi; "
        f"quiet=$((quiet + 1)); sleep {WATCH_EVERY}; done"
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
        state, _, label = rest.partition(DIVIDER)
        if name.startswith(PREFIX):
            state = state if state in STATES else ""
            found.append(Kept(name, label.strip() or name, _when(created), state))
    return sorted(found, key=lambda kept: (number(kept.name), kept.name))


def frames(lines: Iterable[str]) -> Iterator[list[Kept]]:
    """The listings a watch sends, each as soon as all of it has arrived."""
    held: list[str] = []
    for line in lines:
        line = line.rstrip("\r\n")
        if line == END:
            yield parse("\n".join(held))
            held = []
        elif line != BEAT:
            held.append(line)


class Watch:
    """A standing watch on the sessions in one environment, over a connection left open.

    That's one connection for as long as oo is looking, rather than one every time it wants
    to know, and what changes there is heard of within a moment.
    """

    def __init__(self, env_id: str):
        self.env_id = env_id
        self._process: subprocess.Popen[str] | None = None
        self._stopped = False

    def listings(self) -> Iterator[list[Kept]]:
        """The sessions there now, and again each time anything about them changes.

        It ends when the connection does, or on `stop`. Raises ssh.SshError if ssh isn't
        there to connect with.
        """
        if self._stopped:
            return
        ssh_to = [ssh.binary("ssh"), "-o", "BatchMode=yes", *ALIVE, ssh.host(self.env_id)]
        process = subprocess.Popen(
            [*ssh_to, watching_script()],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._process = process
        assert process.stdout
        try:
            if self._stopped:  # it was stopped while it was starting
                return
            yield from frames(process.stdout)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
            self._process = None

    def stop(self) -> None:
        """Hang up. Whoever is reading its listings finds that they've ended."""
        self._stopped = True
        process = self._process
        if process is not None and process.poll() is None:
            process.terminate()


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
