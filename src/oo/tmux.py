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

A session also keeps, the same way, which of Claude Code's conversations it is, and what its
Claude Code was started with. That's what it takes to start it again where it left off, once
stopping its environment has ended it: shutting down for the day does that to all of them, and
starting up brings them back. So does Ona stopping an environment by itself, which it does
once nothing has been connected to it for a while, as when oo has been closed: oo starts
its sessions again when it next finds it running.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Iterable, Iterator, Sequence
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
NO_TMUX_AT_ALL = "tmux isn't installed there."

# What a session can be doing: at its prompt with nothing asked of it, in the middle of a
# turn, or stopped at something only you can answer, like leave to use a tool, or a question.
IDLE, WORKING, WAITING = "idle", "working", "waiting"
STATES = (IDLE, WORKING, WAITING)
# Where tmux keeps a session's state, next to its label. Then which of Claude Code's
# conversations it is, by the ID Claude Code gives it, and the arguments its Claude Code was
# started with, besides the ones every session gets.
STATE = "@oo_state"
SESSION = "@oo_session"
ARGS = "@oo_args"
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
# What finds a conversation's ID in what Claude Code hands a hook, and in the file it keeps on
# each of its running processes. Either way it's JSON, and the ID has nothing in it to escape.
ID_IN_HOOK = r's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
ID_IN_FILE = r's/.*"sessionId"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
# Where Claude Code keeps those files, one to a process, named for its number.
RUNNING = "$HOME/.claude/sessions"
# The size a session is started at with nobody looking. It takes the size of whoever looks.
UNSEEN = (200, 50)
# Seconds a session started again gets to show that it couldn't be, by ending.
SETTLE = 3

# What a session that was in the middle of a turn is told, once it's been started again.
RESTARTED = """\
This session was ended at {stopped} by a routine end-of-day shut down to save compute, and \
its environment has been started again at {now}. Nothing went wrong.

Your last turn was cut off part-way. Before carrying on:
- The last tool call may not have run, or may have half-finished. Check the actual state \
(files, git status) instead of assuming either way.
- Anything you had running in the background is gone: dev servers, watchers, background \
shells, subagents. Start again whatever you still need.
- Time has passed. CI runs, pull requests and remote branches may have moved.

Then continue what you were doing. If your last turn was instead interrupted by the user \
before the shut down, don't continue: say where things stand and wait."""

# What's typed at the prompt of a session that was in the middle of a turn when oo last heard
# from it, once it's been started again after its environment stopped without oo being told
# to shut down. It's left for you to send, since the turn may have ended before the
# environment did, which oo can't know. It's one line: a new one would send it.
STOPPED = (
    "This session ended when its environment stopped, and has been started again now that "
    "the environment is running. Nothing went wrong. Your last turn may have been cut off "
    "part-way: if it was, check the actual state (files, git status) instead of assuming the "
    "last tool call ran, start again anything you had running in the background, and "
    "continue what you were doing. If you had finished it, say where things stand and wait."
)
# Seconds a session started again gets to reach its prompt before something is typed there,
# and how long the typing waits once it says it has.
READY_FOR, READY_PAUSE = 20, 1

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
    session: str = ""  # Claude Code's ID for the conversation in it, once that's known
    args: tuple[str, ...] = ()  # what its Claude Code was started with, besides the usual

    @property
    def cut(self) -> bool:
        """Whether ending it now would cut a turn short: it's at work, or waiting on you."""
        return self.state in (WORKING, WAITING)


def _tmux(*commands: str) -> str:
    """A tmux command line for oo's own server, running `commands` one after another."""
    return f"tmux -L {SERVER} -f /dev/null " + " \\; ".join(commands)


def clean(label: str) -> str:
    """A label as tmux can keep it: on one line, without the character listings are cut at."""
    return re.sub(r"\s+", " ", label.replace(DIVIDER, "/")).strip()


def pack(args: Iterable[str]) -> str:
    """Arguments as tmux can keep them and a listing can carry them: on one line of JSON,
    without the character listings are cut at."""
    return json.dumps(list(args), separators=(",", ":")).replace(DIVIDER, "\\u007c")


def unpack(kept: str) -> tuple[str, ...]:
    """The arguments `pack` put away. Anything else is none."""
    try:
        args = json.loads(kept)
    except ValueError:
        return ()
    good = isinstance(args, list) and all(isinstance(arg, str) for arg in args)
    return tuple(args) if good else ()


def _pane(name: str) -> str:
    """The session called `name`, as tmux is told which one is meant, quoted for a shell.

    It's in quotes whether or not it needs them: tmux runs what a session is started with
    in your own shell there, and to zsh a bare `=name` is something to look up.
    """
    return "'" + f"={name}:".replace("'", "'\"'\"'") + "'"


def _keep(name: str, option: str, value: str) -> str:
    """The shell that has tmux keep `value`, already quoted, for the session `name`."""
    return _tmux(f"set -t {_pane(name)} {option} {value}") + " >/dev/null 2>&1"


def hooks(name: str) -> str:
    """The settings that have Claude Code keep tmux told of the state of the session `name`,
    and of which conversation is in it.

    They go to `claude` on its command line, so they add to whatever hooks the environment
    has of its own, and nothing in the environment is changed.
    """
    found: dict[str, list[dict[str, object]]] = {}
    for event, matcher, state in HOOKS:
        hook = {"type": "command", "command": _keep(name, STATE, state), "timeout": HOOK_TIMEOUT}
        found[event] = [{"matcher": matcher, "hooks": [hook]} if matcher else {"hooks": [hook]}]
    # Claude Code says which conversation it's in whenever that changes: at the start, and
    # when you /clear it or /resume another.
    noted = (
        f"id=$(sed -n {shlex.quote(ID_IN_HOOK)} | head -n 1); "
        f'[ -n "$id" ] && {_keep(name, SESSION, '"$id"')}'
    )
    found["SessionStart"].append(
        {"hooks": [{"type": "command", "command": noted, "timeout": HOOK_TIMEOUT}]}
    )
    return json.dumps({"hooks": found}, separators=(",", ":"))


def _runs(name: str, prompt: str = "", args: Iterable[str] = (), resume: str = "") -> str:
    """What a new session called `name` runs: Claude Code, with oo's hooks, once tmux has been
    told what it was started with.

    With `resume`, it picks up the conversation that has that ID rather than starting one.
    """
    args = list(args)
    again = ["--resume", resume] if resume else []
    asked = [prompt] if prompt else []
    claude = ["claude", "--settings", hooks(name), *again, *headless.extra_args(), *args, *asked]
    return f"{_keep(name, ARGS, shlex.quote(pack(args)))}; exec {shlex.join(claude)}"


def attach(checkout: str, name: str, label: str, prompt: str = "", args: Iterable[str] = ()) -> str:
    """The shell that shows the session called `name`, starting it first if it isn't there.

    A new one runs `claude` in the repo, on `prompt` if there is one, with whatever
    $OO_CLAUDE_ARGS adds and then `args`, and with the hooks that say what it's doing. One
    that's already running is left exactly as it is. It goes through a login bash, so that
    `claude` and `tmux` are on the PATH as they are in your shell there.
    """
    args = list(args)
    # Without tmux there's nowhere for its hooks to keep the state, so it goes without them.
    bare = shlex.join(["claude", *headless.extra_args(), *args, *([prompt] if prompt else [])])
    where = f"-c {shlex.quote(checkout)} " if checkout else ""
    session = shlex.quote(name)
    start = _tmux(
        "start-server",
        *SETTINGS,
        f"new-session -A -s {session} {where}{shlex.quote(_runs(name, prompt, args))}",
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
        (
            "#{session_name}",
            "#{session_created}",
            f"#{{{STATE}}}",
            f"#{{{SESSION}}}",
            f"#{{{ARGS}}}",
            "#{@oo_label}",
        )
    )
    return _tmux(f"list-sessions -F {shlex.quote(fields)}") + " 2>/dev/null"


def _filling() -> str:
    """The shell that finds which conversation is in each session that hasn't said.

    One an earlier oo started has no hook to say so. Claude Code keeps a file on each of its
    running processes that does, which this goes by. That's nothing Claude Code promises, so
    a session it turns nothing up for just goes on without.
    """
    fields = DIVIDER.join(("#{session_name}", "#{pane_pid}", f"#{{{SESSION}}}"))
    listed = _tmux(f"list-sessions -F {shlex.quote(fields)}") + " 2>/dev/null"
    told = _tmux(f'set -t "=$name:" {SESSION} "$id"') + " >/dev/null 2>&1"
    return (
        f"{listed} | while IFS='{DIVIDER}' read -r name pid id; do "
        '[ -n "$id" ] && continue; '
        'for p in $pid $(pgrep -P "$pid" 2>/dev/null); do '
        f'[ -f "{RUNNING}/$p.json" ] || continue; '
        f'id=$(sed -n {shlex.quote(ID_IN_FILE)} "{RUNNING}/$p.json" | head -n 1); '
        f'[ -n "$id" ] && {{ {told}; break; }}; '
        "done; done"
    )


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
        f"{_filling()}; last=none; quiet=0; while :; do "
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
        state, _, rest = rest.partition(DIVIDER)
        session, _, rest = rest.partition(DIVIDER)
        args, _, label = rest.partition(DIVIDER)
        if name.startswith(PREFIX):
            state = state if state in STATES else ""
            found.append(
                Kept(name, label.strip() or name, _when(created), state, session, unpack(args))
            )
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


def ending_script() -> str:
    """The shell that ends every one of oo's sessions in an environment, and lists them as
    they were just before: a line each, as a listing has them. None is no lines."""
    script = (
        "command -v tmux >/dev/null || exit 0; "
        f"{_filling()}; {_listing()}; {_tmux('kill-server')} 2>/dev/null; true"
    )
    return f"bash -lc {shlex.quote(script)}"


def end_all(env_id: str, timeout: float = 60) -> list[Kept]:
    """End every session in an environment, and Claude with each. Returns them as they were
    at the last: what each was doing, and which conversation was in it."""
    said = ssh.capture(
        env_id,
        ending_script(),
        failed="Couldn't end the sessions in the environment.",
        timeout=timeout,
    )
    return parse(said)


def restarted(stopped: datetime, now: datetime | None = None) -> str:
    """What a session that was cut short mid-turn at `stopped` is told when it's started again."""

    def at(when: datetime) -> str:
        return f"{when.astimezone(UTC):%Y-%m-%d %H:%M} UTC"

    return RESTARTED.format(stopped=at(stopped), now=at(now or datetime.now(UTC)))


def reviving_script(
    checkout: str, sessions: Sequence[tuple[Kept, str]], typed: bool = False
) -> str:
    """The shell that starts sessions again in an environment, each where it left off, and
    then lists what's running there.

    Each comes as it was, with something to tell it once it's back, or nothing. It keeps its
    name and its label, and Claude Code resumes the conversation that was in it, started the
    way it was the first time. One that's already running is left alone, so this can be run
    again. A conversation Claude Code can't find ends its session at once, which is why the
    listing waits a moment: what isn't in it didn't come back.

    With `typed`, what a session is told isn't sent to it: it's typed at its prompt once it
    has one, and left there for you to send. Only a session this starts is typed in.
    """
    width, height = UNSEEN
    where = f"-c {shlex.quote(checkout)} " if checkout else ""
    starts, typing = [], []
    for at, (kept, prompt) in enumerate(sessions):
        session = shlex.quote(kept.name)
        runs = _runs(kept.name, "" if typed else prompt, kept.args, resume=kept.session)
        there = _tmux(f"has-session -t {shlex.quote('=' + kept.name)}") + " 2>/dev/null"
        start = _tmux(
            "start-server",
            *SETTINGS,
            f"new-session -d -s {session} -x {width} -y {height} {where}{shlex.quote(runs)}",
            f"set -t {session} @oo_label {shlex.quote(clean(kept.label))}",
            f"set -t {session} {SESSION} {shlex.quote(kept.session)}",
        )
        if not typed:
            starts.append(f"{there} || {start}; ")
            continue
        # Which of them this started is kept, since only those are typed in.
        starts.append(f'{there} || {{ {start}; new="$new {at} "; }}; ')
        if prompt:
            pane = _pane(kept.name)
            state = _tmux(f"display-message -p -t {pane} '#{{{STATE}}}'") + " 2>/dev/null"
            line = re.sub(r"\s+", " ", prompt).strip()  # a new line would send it
            types = _tmux(f"send-keys -t {pane} -l -- {shlex.quote(line)}")
            # Its hooks say when Claude Code is up. One without any is typed in regardless.
            typing.append(
                f'case "$new" in *" {at} "*) n=0; while [ $n -lt {READY_FOR} ] && {there}; do '
                f'[ "$({state})" = {IDLE} ] && break; sleep 1; n=$((n + 1)); done; '
                f"{there} && {{ sleep {READY_PAUSE}; {types} >/dev/null 2>&1; }};; esac; "
            )
    script = (
        (f"cd {shlex.quote(checkout)} 2>/dev/null; " if checkout else "")
        + 'PATH="$HOME/.local/bin:$PATH"; export PATH; '
        + f"command -v claude >/dev/null || {{ echo {shlex.quote(headless.NOT_INSTALLED)} >&2; "
        + "exit 127; }; "
        + f"command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX_AT_ALL)} >&2; exit 127; }}; "
        + 'new=""; ' * typed
        + "".join(starts)
        + "".join(typing)
        + f"sleep {SETTLE}; {_listing()}; true"
    )
    return f"bash -lc {shlex.quote(script)}"


def revive(
    env_id: str,
    checkout: str,
    sessions: Sequence[tuple[Kept, str]],
    timeout: float = 120,
    typed: bool = False,
) -> list[Kept]:
    """Start sessions again in an environment, each where it left off. Returns the sessions
    running there once that's done: one that isn't among them didn't come back.

    With `typed`, what each is told is typed at its prompt for you to send, not sent.
    """
    said = ssh.capture(
        env_id,
        reviving_script(checkout, sessions, typed),
        failed="Couldn't start the sessions again in the environment.",
        timeout=timeout,
    )
    return parse(said)


def number(name: str) -> int:
    """The number in a session's name, or 0 if it has none."""
    digits = name.removeprefix(PREFIX)
    return int(digits) if digits.isdigit() else 0


def next_name(names: Iterable[str]) -> str:
    """A name for a new session that none of `names` has."""
    return f"{PREFIX}{max((number(name) for name in names), default=0) + 1}"
