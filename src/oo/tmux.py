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

import base64
import json
import re
import shlex
import subprocess
from collections.abc import Callable, Iterable, Iterator, Sequence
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
# Where a session's messages from other sessions are kept, under home in its environment,
# in a folder of its name: `new` for the ones its hooks have yet to hand its Claude, and
# `seen` for the ones it's had.
MAIL = ".oo/mail"
# The folder there, beside the sessions' own, for what a session writes to you. Nothing in
# the environment reads it: a watch tells whoever is looking of what's left in it.
FOR_PERSON = "person"
# Set on a session whose hooks hand it its mail, so that whoever writes to it knows a
# message left for it in the middle of a turn will reach it.
MAILED = "@oo_mail"
# The hooks that hand a session its mail, and how each says it to Claude Code: after a
# tool, as something more for Claude to read, and at the end of a turn, as a reason not to
# end it yet. Between them a session at work has a message within a step or two.
MAIL_HOOKS = (
    ("PostToolUse", '{hookSpecificOutput:{hookEventName:"PostToolUse",additionalContext:$m}}'),
    ("Stop", '{decision:"block",reason:$m}'),
)
# How much mail a hook hands over at once, in bytes. Claude Code takes up to 10,000
# characters of what a hook adds, and what's over that would be lost. One message alone is
# always handed over, and is no longer than that.
AT_ONCE = 9000
# What starts a line of a watch's that carries a message, and how many of the messages from
# before it began a watch tells of.
MAIL_LINE = "MAIL"
BACKLOG = 20
# The commands of oo's own that a session oo starts may run without Claude Code judging each
# one first: the ones that look, and the ones that pass messages. A message from another
# session asks for an answer, and Claude Code otherwise takes sending one for something
# nobody asked of it, and refuses. So are naming and grouping environments, which is how
# sessions sort themselves out, and is undone as easily as it's done. Creating, starting,
# stopping and deleting environments and sessions are still judged like anything else.
MAY = ("guide", "me", "ls", "sessions", "said", "inbox", "send", "groups", "group", "name")
# What a message for a session came to: typed at its prompt, as it was back at it; left
# for its hooks to hand it, as it was in the middle of a turn; not left, as it's in the
# middle of one and has no such hooks; or not left, as it has no hooks to say what it's
# doing at all.
TYPED_IN, QUEUED, BUSY = "typed", "queued", "busy"
# What a session that has yet to begin can be stopped at: a screen of Claude Code's own that
# comes before any conversation, and that only a person gets it past. Signing in, the
# first-run screens that lead to signing in, and whether the folder is to be trusted. Each
# goes by words its screen has, as Claude Code 2.1 shows it.
SIGN_IN, SET_UP, TRUST = "sign-in", "setup", "trust"
STOPS = (
    (SIGN_IN, ("Select login method",)),
    (SET_UP, ("Choose the text style",)),
    (TRUST, ("a project you created or one you trust", "Do you trust the files")),
)
# What sets one session's screen apart from the next, where several are read at once.
SCREEN = "\x1e"
# What finds a conversation's ID in what Claude Code hands a hook, and in the file it keeps on
# each of its running processes. Either way it's JSON, and the ID has nothing in it to escape.
ID_IN_HOOK = r's/.*"session_id"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
ID_IN_FILE = r's/.*"sessionId"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
# Where Claude Code keeps those files, one to a process, named for its number.
RUNNING = "$HOME/.claude/sessions"
# The size a session is started at with nobody looking. It takes the size of whoever looks.
UNSEEN = (200, 50)
# Seconds a session started with nobody looking gets to show that it couldn't be, by ending.
SETTLE = 3
# What telling a session something comes to: it was typed at its prompt and sent, or there's
# no such session. Anything else is the state it was in instead of back at its prompt, with
# nothing sent.
SENT, GONE, UNKNOWN = "sent", "gone", "unknown"
# Seconds between typing something at a session's prompt and sending it, so that Claude Code
# has taken all of it in first.
TYPED = 0.5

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

# What a session that was in the middle of a turn when oo last heard from it is told, once
# it's been started again after its environment stopped without oo having shut down. It's
# brief, and allows for the turn having ended before the environment did, which oo can't know.
STOPPED = (
    "You were interrupted: your environment was stopped and has been started again, so "
    "anything you had running in the background is gone. Please continue where you left "
    "off. If you had already finished, just say where things stand."
)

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

    @property
    def begun(self) -> bool:
        """Whether its hooks have said anything yet. They first do as its conversation
        starts, so one oo started that hasn't begun is at a screen that comes before that."""
        return bool(self.state)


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


def _mail(name: str, says: str) -> str:
    """The shell of a hook that hands the session `name` the mail that's waiting for it,
    as the JSON `says`, in jq's words, with the mail as $m. No mail is nothing said.

    Each message is whole by the time it's in `new`, and is moved to `seen` as it's read,
    so none is handed over twice. Several that are waiting go together, oldest first, as
    far as AT_ONCE allows: the rest wait for the hook's next turn, which is a tool call
    away. Without jq, it's said the way a hook says anything: on stderr, with an exit code
    of 2.
    """
    box = f'"$HOME/{MAIL}/{name}"'
    return (
        f'd={box}; set -- "$d"/new/*.msg; [ -e "$1" ] || exit 0; mkdir -p "$d/seen"; '
        'm=; n=0; for f in "$@"; do s=$(wc -c < "$f"); '
        f'[ -n "$m" ] && [ $((n + s)) -gt {AT_ONCE} ] && break; '
        """m="$m$(cat "$f"; printf '\\n\\n.')"; m="${m%.}"; n=$((n + s)); """
        'mv "$f" "$d/seen/"; done; m=$(printf %s "$m"); '
        f'if command -v jq >/dev/null; then jq -n --arg m "$m" {shlex.quote(says)}; '
        'else printf %s "$m" >&2; exit 2; fi'
    )


def hooks(name: str) -> str:
    """The settings that have Claude Code keep tmux told of the state of the session `name`,
    and of which conversation is in it, hand it its mail, and let it look and pass messages
    with oo, and commit and push with git, without asking.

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
    for event, says in MAIL_HOOKS:
        found[event].append(
            {"hooks": [{"type": "command", "command": _mail(name, says), "timeout": HOOK_TIMEOUT}]}
        )
    allowed = [*(f"Bash(oo {command}:*)" for command in MAY), *headless.ALLOWED]
    settings = {"hooks": found, "permissions": {"allow": allowed}}
    return json.dumps(settings, separators=(",", ":"))


def _runs(name: str, prompt: str = "", args: Iterable[str] = (), resume: str = "") -> str:
    """What a new session called `name` runs: Claude Code, with oo's hooks, once tmux has been
    told what it was started with.

    With `resume`, it picks up the conversation that has that ID rather than starting one.
    """
    args = list(args)
    again = ["--resume", resume] if resume else []
    asked = [prompt] if prompt else []
    mode, more = headless.MODE, headless.extra_args()
    claude = ["claude", "--settings", hooks(name), *mode, *again, *more, *args, *asked]
    kept = f"{_keep(name, ARGS, shlex.quote(pack(args)))}; {_keep(name, MAILED, '1')}"
    return f"{kept}; exec {shlex.join(claude)}"


def attach(checkout: str, name: str, label: str, prompt: str = "", args: Iterable[str] = ()) -> str:
    """The shell that shows the session called `name`, starting it first if it isn't there.

    A new one runs `claude` in the repo, on `prompt` if there is one, with whatever
    $OO_CLAUDE_ARGS adds and then `args`, and with the hooks that say what it's doing. One
    that's already running is left exactly as it is. It goes through a login bash, so that
    `claude` and `tmux` are on the PATH as they are in your shell there.
    """
    args = list(args)
    # Without tmux there's nowhere for its hooks to keep the state, so it goes without them.
    asked = [prompt] if prompt else []
    bare = shlex.join(
        [
            "claude",
            *headless.MODE,
            "--settings",
            headless.SETTINGS,
            *headless.extra_args(),
            *args,
            *asked,
        ]
    )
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


def _telling() -> str:
    """The shell a watch tells of messages with: `mailed` lists every message any session
    there has been sent, a line each of its session and its name, and `tell` sends one,
    whether its session has had it yet or not. A message goes by the one name from the
    moment it's left for a session to long after it has been read."""
    box = f'"$HOME/{MAIL}"'
    named = r"s|.*/\([^/]*\)/[a-z]*/\([^/]*\)\.msg$|\1/\2|p"
    return (
        f"mailed() {{ find {box} -name '*.msg' 2>/dev/null | sed -n {shlex.quote(named)} "
        "| sort -u; }; "
        f"tell() {{ s=${{1%%/*}}; i=${{1#*/}}; d={box}/$s; "
        'b=$({ cat "$d/new/$i.msg" 2>/dev/null || cat "$d/seen/$i.msg" 2>/dev/null; } '
        "| base64 | tr -d '\\n'); "
        f"[ -n \"$b\" ] && printf '{MAIL_LINE}{DIVIDER}%s{DIVIDER}%s{DIVIDER}%s\\n' "
        '"$s" "$i" "$b"; }; '
    )


def _forgetting(before: datetime) -> str:
    """The shell that deletes every message left in an environment in a second before
    `before`'s that has been handed over: what a session has had, and what's been left for
    you. One still waiting for its session to be handed it is left to reach it, and goes
    the next time this runs."""
    box = f'"$HOME/{MAIL}"'
    return (
        f"stamp={before.astimezone(UTC):%Y%m%dT%H%M%S}; "
        f"find {box} -path '*/seen/*.msg' 2>/dev/null | while IFS= read -r f; do "
        'n=${f##*/}; if [ "${n%%-*}" \\< "$stamp" ]; then rm -f "$f"; fi; done'
    )


def forgetting_script(before: datetime) -> str:
    """The shell that deletes the messages in an environment from before `before`."""
    return f"bash -lc {shlex.quote(_forgetting(before) + '; true')}"


def forget(env_id: str, before: datetime, timeout: float = 30) -> None:
    """Delete the messages in an environment from before `before`, as `_forgetting` does."""
    ssh.capture(
        env_id,
        forgetting_script(before),
        failed="Couldn't delete the messages in the environment.",
        timeout=timeout,
    )


def watching_script(before: datetime | None = None) -> str:
    """The shell that goes on saying what oo's sessions in an environment are doing, and
    what they're sent.

    It sends a listing, then END, and another whenever the listing has changed since. Without
    tmux, or before any session has started, a listing is no lines. Between listings it
    sends each message a session there is sent, a line each, as it's sent: first the last
    few there were before it began, so whoever is watching has something to go on, and then
    every new one. It stops when there's nobody left to send to, which it finds out by
    sending something.

    With `before`, it first deletes the messages there from before then, which you've
    cleared, so that they aren't among the ones it tells of.
    """
    latest = f"sort -t/ -k2 | tail -n {BACKLOG}"
    forgetting = f"{_forgetting(before)}; " if before else ""
    script = (
        f"{forgetting}{_telling()}{_filling()}; last=none; quiet=0; "
        f"known=$(mailed); for k in $(printf '%s\\n' \"$known\" | {latest}); do "
        'tell "$k" || true; done; '
        "while :; do "
        f"now=$({_listing()}); "
        'if [ "$now" != "$last" ]; then '
        f"last=$now; quiet=0; printf '%s\\n{END}\\n' \"$now\" || exit 0; "
        f"elif [ $quiet -ge {BEAT_AFTER} ]; then quiet=0; echo {shlex.quote(BEAT)} || exit 0; fi; "
        'all=$(mailed); if [ "$all" != "$known" ]; then '
        "for k in $(comm -13 <(printf '%s\\n' \"$known\") <(printf '%s\\n' \"$all\") "
        "| sort -t/ -k2); do "
        # One that can't be read yet, because it's still being written, is told of next time.
        'tell "$k" || all=$(printf \'%s\\n\' "$all" | grep -vxF "$k"); done; '
        "known=$all; fi; "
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


@dataclass(frozen=True, slots=True)
class Mailed:
    """A message a session in an environment was sent, as a watch on it tells of it."""

    session: str  # the name of the session it was for, or FOR_PERSON if it was for you
    id: str  # the message's own name there, which starts with when it was sent
    text: str  # all of it, as the session reads it

    @property
    def sender(self) -> str:
        """The ID of the environment it was sent from, where its name says: whatever that
        environment's called now, or was called then."""
        return self.id.partition(FROM)[2]

    @property
    def when(self) -> datetime | None:
        try:
            sent = datetime.strptime(self.id.split("-")[0], "%Y%m%dT%H%M%S")
        except ValueError:
            return None
        return sent.replace(tzinfo=UTC)


def mailed(line: str) -> Mailed | None:
    """The message a line of a watch's tells of, if it tells of one."""
    kind, _, rest = line.partition(DIVIDER)
    session, _, rest = rest.partition(DIVIDER)
    name, _, packed = rest.partition(DIVIDER)
    known = session == FOR_PERSON or session.startswith(PREFIX)
    if kind != MAIL_LINE or not known or not name:
        return None
    try:
        text = base64.b64decode(packed, validate=True).decode(errors="replace")
    except ValueError:
        return None
    return Mailed(session, name, text) if text else None


def frames(
    lines: Iterable[str], mail: Callable[[Mailed], None] | None = None
) -> Iterator[list[Kept]]:
    """The listings a watch sends, each as soon as all of it has arrived. The messages it
    tells of in between go to `mail`, each as it arrives."""
    held: list[str] = []
    for line in lines:
        line = line.rstrip("\r\n")
        if line == END:
            yield parse("\n".join(held))
            held = []
        elif line.startswith(MAIL_LINE + DIVIDER):
            if mail is not None and (told := mailed(line)) is not None:
                mail(told)
        elif line != BEAT:
            held.append(line)


class Watch:
    """A standing watch on the sessions in one environment, over a connection left open.

    That's one connection for as long as oo is looking, rather than one every time it wants
    to know, and what changes there is heard of within a moment.
    """

    def __init__(self, env_id: str, before: datetime | None = None):
        self.env_id = env_id
        self.before = before  # the messages there from before then are deleted as it starts
        self._process: subprocess.Popen[str] | None = None
        self._stopped = False

    def listings(self, mail: Callable[[Mailed], None] | None = None) -> Iterator[list[Kept]]:
        """The sessions there now, and again each time anything about them changes. Each
        message a session there is sent goes to `mail`, as do the last few from before.

        It ends when the connection does, or on `stop`. Raises ssh.SshError if ssh isn't
        there to connect with.
        """
        if self._stopped:
            return
        ssh_to = [ssh.binary("ssh"), "-o", "BatchMode=yes", *ALIVE, ssh.host(self.env_id)]
        process = subprocess.Popen(
            [*ssh_to, watching_script(self.before)],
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
            yield from frames(process.stdout, mail)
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


def _unseen(checkout: str, starts: str) -> str:
    """The shell that starts sessions in an environment with nobody looking, as `starts`
    does, and then lists what's running there.

    It needs Claude Code and tmux both, and says so on stderr if either is missing. A session
    whose Claude Code can't start ends at once, which is why the listing waits a moment: what
    isn't in it didn't start.
    """
    script = (
        (f"cd {shlex.quote(checkout)} 2>/dev/null; " if checkout else "")
        + 'PATH="$HOME/.local/bin:$PATH"; export PATH; '
        + f"command -v claude >/dev/null || {{ echo {shlex.quote(headless.NOT_INSTALLED)} >&2; "
        + "exit 127; }; "
        + f"command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX_AT_ALL)} >&2; exit 127; }}; "
        + starts
        + f"sleep {SETTLE}; {_listing()}; true"
    )
    return f"bash -lc {shlex.quote(script)}"


def starting_script(
    checkout: str, name: str, label: str, prompt: str = "", args: Iterable[str] = ()
) -> str:
    """The shell that starts a new session called `name` with nobody looking, and then lists
    what's running there.

    It's what `attach` starts, without the looking: Claude Code in the repo, on `prompt` if
    there is one, with whatever $OO_CLAUDE_ARGS adds and then `args`, and with the hooks that
    say what it's doing. A name that's taken starts nothing, and fails.
    """
    width, height = UNSEEN
    where = f"-c {shlex.quote(checkout)} " if checkout else ""
    session = shlex.quote(name)
    start = _tmux(
        "start-server",
        *SETTINGS,
        f"new-session -d -s {session} -x {width} -y {height} {where}"
        f"{shlex.quote(_runs(name, prompt, args))}",
        f"set -t {session} @oo_label {shlex.quote(clean(label))}",
    )
    return _unseen(checkout, f"{start} || exit 1; ")


def start(
    env_id: str,
    checkout: str,
    name: str,
    label: str,
    prompt: str = "",
    args: Iterable[str] = (),
    timeout: float = 120,
) -> list[Kept]:
    """Start a new session in an environment with nobody looking. Returns the sessions
    running there once that's done: if it isn't among them, its Claude Code ended at once."""
    said = ssh.capture(
        env_id,
        starting_script(checkout, name, label, prompt, args),
        failed="Couldn't start a session in the environment.",
        timeout=timeout,
    )
    return parse(said)


def sessions(env_id: str, timeout: float = 30) -> list[Kept]:
    """The sessions running in an environment right now."""
    said = ssh.capture(
        env_id,
        listing_script(),
        failed="Couldn't ask the environment what it has running.",
        timeout=timeout,
    )
    return parse(said)


def stopped_at(screen: str) -> str:
    """Which of Claude Code's own screens `screen` is, of the ones a session can be stopped
    at before it begins: SIGN_IN, SET_UP or TRUST. Nothing if it's none of them."""
    words = " ".join(screen.split())
    for stop, phrases in STOPS:
        if any(phrase in words for phrase in phrases):
            return stop
    return ""


def screens_script(names: Sequence[str]) -> str:
    """The shell that prints what's on the screen of each session in `names`, each after a
    line of SCREEN and its name. One that's gone has nothing on it."""
    shows = "; ".join(
        f"printf '{SCREEN}%s\\n' {shlex.quote(name)}; "
        + _tmux(f"capture-pane -p -t {_pane(name)}")
        + " 2>/dev/null"
        for name in names
    )
    return f"bash -lc {shlex.quote(f'command -v tmux >/dev/null || exit 0; {shows}; true')}"


def screens(env_id: str, names: Sequence[str], timeout: float = 30) -> dict[str, str]:
    """What's on the screen of each of the sessions `names` in an environment, by name."""
    if not names:
        return {}
    said = ssh.capture(
        env_id,
        screens_script(names),
        failed="Couldn't look at the sessions in the environment.",
        timeout=timeout,
    )
    found = {}
    for part in said.split(SCREEN)[1:]:
        name, _, screen = part.partition("\n")
        found[name.strip()] = screen
    return found


def stops(env_id: str, sessions: Iterable[Kept], timeout: float = 30) -> dict[str, str]:
    """What each session in `sessions` that has yet to begin is stopped at, by its name:
    SIGN_IN, SET_UP or TRUST. One that's begun, or is at none of those, isn't in it."""
    waiting = [kept.name for kept in sessions if not kept.begun]
    found = {name: stopped_at(screen) for name, screen in screens(env_id, waiting, timeout).items()}
    return {name: stop for name, stop in found.items() if stop}


def telling_script(name: str, wait: int = 0, whatever: bool = False) -> str:
    """The shell that types what's on its stdin at the prompt of the session `name`, and
    sends it, once the session is back at its prompt.

    It only types at a session whose hooks say it's at its prompt. One in the middle of a
    turn may stop for your say-so at any moment, and what was typed would then answer that
    instead. So it looks every second for up to `wait` seconds, and types the moment the
    session is back. It prints SENT once it has. Otherwise it types nothing, and prints GONE
    if there's no such session, or else the state the session was still in: UNKNOWN for one
    with no hooks to say. With `whatever`, it types whatever the session is doing.

    It's pasted, as text from a clipboard is, so that its new lines don't send it early.
    """
    pane = _pane(name)
    there = _tmux(f"has-session -t {shlex.quote('=' + name)}") + " 2>/dev/null"
    state = _tmux(f"show-options -t {pane} -qv {STATE}") + " 2>/dev/null"
    buffer = shlex.quote(f"oo-tell-{name}")
    typed = " && ".join(
        (
            _tmux(f"load-buffer -b {buffer} -"),
            _tmux(f"paste-buffer -p -d -b {buffer} -t {pane}"),
            f"sleep {TYPED}",
            _tmux(f"send-keys -t {pane} Enter"),
            f"echo {SENT}",
        )
    )
    waits = (
        ""
        if whatever
        else f"left={max(wait, 0)}; while :; do "
        f"{there} || {{ echo {GONE}; exit 0; }}; "
        f"state=$({state}); "
        f'[ "$state" = {IDLE} ] && break; '
        f'[ "$left" -le 0 ] && {{ echo "${{state:-{UNKNOWN}}}"; exit 0; }}; '
        "left=$((left - 1)); sleep 1; done; "
    )
    script = (
        "said=$(cat); "
        f"command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX_AT_ALL)} >&2; exit 127; }}; "
        f"{there} || {{ echo {GONE}; exit 0; }}; "
        f'{waits}printf %s "$said" | {typed}'
    )
    return f"bash -lc {shlex.quote(script)}"


def tell(
    env_id: str, name: str, said: str, wait: int = 0, whatever: bool = False, timeout: float = 60
) -> str:
    """Type `said` at the prompt of a session in an environment, and send it, once the
    session is back at its prompt. Returns SENT, GONE, or the state it was in instead after
    `wait` seconds, with nothing typed."""
    return ssh.capture(
        env_id,
        telling_script(name, wait, whatever),
        data=said.encode(),
        failed="Couldn't tell the session in the environment.",
        timeout=timeout + max(wait, 0),
    ).strip()


@dataclass(frozen=True, slots=True)
class Posted:
    """What a message for one session came to: TYPED_IN, QUEUED, BUSY or UNKNOWN."""

    name: str
    how: str
    label: str = ""

    @property
    def reached(self) -> bool:
        return self.how in (TYPED_IN, QUEUED)


# What comes before the ID of the environment a message is from, at the end of its name.
FROM = "-from-"


def posting_script(only: str = "", skip: str = "", sender: str = "") -> str:
    """The shell that gives what's on its stdin to oo's sessions in an environment, as a
    message for each, and says what came of it: a line a session, of its name, how, and
    its label.

    That's every session, or just the one called `only`, and never the one called `skip`.
    Each message's name ends with `sender`, the ID of the environment it's from, if it's
    from one.
    One back at its prompt has it typed there and sent, as `oo tell` would. One in the
    middle of a turn can stop for a person's say-so at any moment, and what was typed would
    answer that instead, so nothing is typed: the message is left where the session's hooks
    find it, and they hand it to Claude after its next tool, or as its turn ends. A session
    that ends its turn in the moment the message is being left has it typed after all.
    """
    tmux = f"tmux -L {SERVER} -f /dev/null"
    script = f"""said=$(cat)
command -v tmux >/dev/null || {{ echo {shlex.quote(NO_TMUX_AT_ALL)} >&2; exit 127; }}
only={shlex.quote(only)}; skip={shlex.quote(skip)}; from={shlex.quote(sender)}
option() {{ {tmux} show-options -t "=$1:" -qv "$2" 2>/dev/null; }}
type_it() {{
  printf %s "$said" > "$box/seen/.$id" && mv "$box/seen/.$id" "$box/seen/$id.msg"
  printf %s "$said" | {tmux} load-buffer -b "oo-mail-$s" - \\
    && {tmux} paste-buffer -p -d -b "oo-mail-$s" -t "=$s:" \\
    && sleep {TYPED} && {tmux} send-keys -t "=$s:" Enter
}}
for s in $({tmux} list-sessions -F '#{{session_name}}' 2>/dev/null); do
  [ "$s" = "$skip" ] && continue
  [ -n "$only" ] && [ "$s" != "$only" ] && continue
  state=$(option "$s" {STATE}); box="$HOME/{MAIL}/$s"
  id="$(date -u +%Y%m%dT%H%M%S)-$$-$RANDOM${{from:+{FROM}$from}}"
  mkdir -p "$box/new" "$box/seen"
  how={BUSY}
  if [ "$state" = {IDLE} ]; then
    type_it && how={TYPED_IN}
  elif [ -z "$state" ]; then
    how={UNKNOWN}
  elif [ -n "$(option "$s" {MAILED})" ]; then
    printf %s "$said" > "$box/new/.$id" && mv "$box/new/.$id" "$box/new/$id.msg" && how={QUEUED}
    sleep 1
    if [ "$(option "$s" {STATE})" = {IDLE} ] && [ -e "$box/new/$id.msg" ]; then
      rm -f "$box/new/$id.msg"; type_it && how={TYPED_IN}
    fi
  fi
  printf '%s{DIVIDER}%s{DIVIDER}%s\\n' "$s" "$how" "$(option "$s" @oo_label)"
done
"""
    return f"bash -lc {shlex.quote(script)}"


def post(
    env_id: str,
    said: str,
    *,
    only: str = "",
    skip: str = "",
    sender: str = "",
    timeout: float = 120,
) -> list[Posted]:
    """Give `said` to oo's sessions in an environment as a message, and say what came of it
    for each. See `posting_script`."""
    found = ssh.capture(
        env_id,
        posting_script(only, skip, sender),
        data=said.encode(),
        failed="Couldn't leave the message in the environment.",
        timeout=timeout,
    )
    posted = []
    for line in found.splitlines():
        name, _, rest = line.partition(DIVIDER)
        how, _, label = rest.partition(DIVIDER)
        if name:
            posted.append(Posted(name, how, label))
    return posted


def reviving_script(checkout: str, sessions: Sequence[tuple[Kept, str]]) -> str:
    """The shell that starts sessions again in an environment, each where it left off, and
    then lists what's running there.

    Each comes as it was, with something to tell it once it's back, or nothing. It keeps its
    name and its label, and Claude Code resumes the conversation that was in it, started the
    way it was the first time. One that's already running is left alone, so this can be run
    again. A conversation Claude Code can't find ends its session at once, which is why the
    listing waits a moment: what isn't in it didn't come back.
    """
    width, height = UNSEEN
    where = f"-c {shlex.quote(checkout)} " if checkout else ""
    starts = []
    for kept, prompt in sessions:
        session = shlex.quote(kept.name)
        runs = _runs(kept.name, prompt, kept.args, resume=kept.session)
        there = _tmux(f"has-session -t {shlex.quote('=' + kept.name)}") + " 2>/dev/null"
        start = _tmux(
            "start-server",
            *SETTINGS,
            f"new-session -d -s {session} -x {width} -y {height} {where}{shlex.quote(runs)}",
            f"set -t {session} @oo_label {shlex.quote(clean(kept.label))}",
            f"set -t {session} {SESSION} {shlex.quote(kept.session)}",
        )
        starts.append(f"{there} || {start}; ")
    return _unseen(checkout, "".join(starts))


def revive(
    env_id: str, checkout: str, sessions: Sequence[tuple[Kept, str]], timeout: float = 120
) -> list[Kept]:
    """Start sessions again in an environment, each where it left off. Returns the sessions
    running there once that's done: one that isn't among them didn't come back."""
    said = ssh.capture(
        env_id,
        reviving_script(checkout, sessions),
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
