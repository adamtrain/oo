"""Shutting down for the day, and starting up again.

Shutting down ends every Claude Code session and stops every environment that's running,
having noted what was going in each. While it's shut down oo asks nothing of anyone: no list
from Ona, nothing from GitHub, no connection to any environment, so that nothing it does
keeps one up. All there is on screen is that it's asleep, and for how long. Starting up
starts the same environments again, and in each starts its sessions where they left off.
It's back at the list as soon as one of them is, with the rest carrying on from there.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import TYPE_CHECKING, ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import Label, Static

from .. import ona, render, ssh, store, tmux
from ..envs import Env
from ..ona import OnaError
from . import footer, ops

if TYPE_CHECKING:
    from .app import FleetScreen

# Seconds between looks at how things stand, and between frames of what's drawn.
TICK = 0.5
# Seconds oo stays on this screen once everything is back, with its eyes open.
LINGER = 1.2
# How many times to try reaching an environment that's only just started, and how long between.
TRIES, RETRY_IN = 3, 5.0
# Seconds between asking Ona whether an environment has finished stopping, and how long to
# go on asking before trying to start it regardless.
POLL, STOPPING_FOR = 3.0, 300.0

# Where things stand: on the way down, shut down, on the way up, up with nothing brought
# back, and up.
DOWN, ASLEEP, UP, STUCK, AWAKE = "down", "asleep", "up", "stuck", "awake"

# oo's two eyes, three lines of them: open, half shut, and shut. Open ones look somewhere.
OPEN, DROWSY, SHUT = "open", "drowsy", "shut"
LOOKS = ("●  ", " ● ", "  ●", " ● ")
EYES = {
    OPEN: ("╭───╮ ╭───╮", "│{0}│ │{0}│", "╰───╯ ╰───╯"),
    DROWSY: ("           ", "╭───╮ ╭───╮", "╰───╯ ╰───╯"),
    SHUT: ("           ", "╶───╴ ╶───╴", "           "),
}
# What drifts up from them while they're shut, a frame at a time, top line first.
ZS = (
    ("   ", "   ", "z  "),
    ("   ", " z ", "z  "),
    ("  Z", " z ", "z  "),
    ("  Z", " z ", "   "),
    ("  Z", "   ", "   "),
    ("   ", "   ", "   "),
)
# The night around them: how wide it is, where its stars are above and below, and what each
# star is from one moment to the next.
WIDE = 45
ABOVE, BELOW = (2, 12, 21, 33, 41), (6, 17, 28, 38)
TWINKLE = ("·", "✦", "·", " ")


def lasted(seconds: float) -> str:
    """How long something has gone on, as you'd say it of a night: `14h 02m`."""
    minutes = int(max(seconds, 0) // 60)
    hours, minutes = divmod(minutes, 60)
    if hours >= 48:
        return f"{hours // 24}d {hours % 24}h"
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m" if minutes else "just now"


def count(n: int, what: str) -> str:
    """`1 session`, `2 sessions`."""
    return f"{n} {what}{'' if n == 1 else 's'}"


def sky(frame: int, eyes: str) -> Text:
    """The night, with oo's eyes in the middle of it, as it looks at `frame`."""

    def stars(where: Sequence[int], offset: int) -> Text:
        line = [" "] * WIDE
        for i, at in enumerate(where):
            line[at] = TWINKLE[(frame // 2 + i * 3 + offset) % len(TWINKLE)]
        return Text("".join(line), style=render.FAINT)

    look = LOOKS[(frame // 3) % len(LOOKS)]
    drift = ZS[frame % len(ZS)] if eyes == SHUT else ZS[-1]
    lines = [stars(ABOVE, 0)]
    for drawn, zs in zip(EYES[eyes], drift, strict=True):
        middle = drawn.format(look)
        # The z's go to the right of the eyes, with as much room to their left to balance.
        lines.append(
            Text.assemble("    ", (middle, f"bold {render.ACCENT}"), " ", (zs, render.FAINT))
        )
    lines.append(stars(BELOW, 1))
    return Text("\n").join(lines)


@dataclass(frozen=True, slots=True)
class Stake:
    """What shutting down now would stop and end.

    Each session is named with where it is, like `Self-review in sam/busy`.
    """

    envs: int = 0  # the environments running, or on their way to it
    sessions: int = 0  # the Claude Code sessions going in them
    working: tuple[str, ...] = ()  # the ones in the middle of a turn
    waiting: tuple[str, ...] = ()  # the ones stopped at something only you can answer
    lost: tuple[str, ...] = ()  # the ones with no conversation on record to come back to
    agents: int = 0  # how many of oo's own agents are at work

    @property
    def caution(self) -> bool:
        """Whether shutting down now loses or cuts short anything."""
        return bool(self.working or self.waiting or self.lost or self.agents)


class ShutDownScreen(ModalScreen[bool]):
    """Whether to shut down, with what that stops and ends as it stands just now.

    With sessions in the middle of a turn, there are two ways to: once they've finished, or
    now, which cuts them short. Waiting for them is done here, with the list still going on
    underneath, and ends by itself when the last turn does.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "yes(False)", show=False),
        Binding("Y", "yes(True)", show=False),
        Binding("w", "hold", show=False),
        Binding("n,escape", "cancel", show=False),
    ]
    DEFAULT_CSS = """
    ShutDownScreen .box { width: 78; }
    ShutDownScreen #what { height: auto; }
    """

    def __init__(self, stake: Callable[[], Stake]):
        super().__init__()
        self.stake = stake
        self.holding = False  # whether it's waiting for turns to finish before it shuts down

    def compose(self) -> ComposeResult:
        with Vertical(classes="box"):
            yield Label("", id="question", classes="title", markup=False)
            yield Static("", id="what")
            yield Static("", id="keys", classes="keys")

    def on_mount(self) -> None:
        self.set_interval(TICK, self.look)
        self.look()

    def look(self) -> None:
        """Say how things stand now, and shut down if that's all it was waiting for."""
        stake = self.stake()
        if not stake.envs:
            self.dismiss(False)  # everything has stopped in the meantime
            return
        if self.holding and not stake.working:
            self.dismiss(True)
            return
        self.query_one("#question", Label).update(self.question(stake))
        self.query_one("#what", Static).update(Text("\n\n").join(self.said(stake)))
        self.query_one("#keys", Static).update(footer.line(self.keys(stake)))

    def question(self, stake: Stake) -> str:
        if self.holding:
            return "Shutting down once every turn has finished"
        return "Shut down for the day?"

    def said(self, stake: Stake) -> list[Text]:
        """What shutting down does, and then each thing it costs, a paragraph each."""

        def named(names: Sequence[str]) -> str:
            return ", ".join(names)

        amber = render.AMBER
        if self.holding:
            still = count(len(stake.working), "session")
            are = "is" if len(stake.working) == 1 else "are"
            return [Text(f"{still} {are} still in the middle of a turn: {named(stake.working)}.")]
        stops = f"It stops {count(stake.envs, 'environment')}"
        one = stake.envs == 1
        if stake.sessions:
            ends = "the" if stake.sessions == 1 else f"all {stake.sessions}"
            going = count(stake.sessions, "Claude Code session").partition(" ")[2]
            what = f"{stops} and ends {ends} {going} in {'it' if one else 'them'}."
            again = "the environment again" if one else "the environments again"
            each = "its session" if one and stake.sessions == 1 else "each session"
            back = f" Starting up starts {again}, and {each} where it left off."
        else:
            what, back = f"{stops}.", f" Starting up starts {'it' if one else 'them'} again."
        said = [Text(what + back)]
        if stake.working:
            are = "is" if len(stake.working) == 1 else "are"
            said.append(
                Text(
                    f"{count(len(stake.working), 'session')} {are} in the middle of a turn: "
                    f"{named(stake.working)}. Cut short, a session is told what happened once "
                    "it's back, and carries on.",
                    style=amber,
                )
            )
        if stake.waiting:
            are = "is" if len(stake.waiting) == 1 else "are"
            said.append(
                Text(
                    f"{count(len(stake.waiting), 'session')} {are} waiting on you: "
                    f"{named(stake.waiting)}. Each is told what happened once it's back, and "
                    "asks again.",
                    style=amber,
                )
            )
        if stake.lost:
            has = "has" if len(stake.lost) == 1 else "have"
            said.append(
                Text(
                    f"{count(len(stake.lost), 'session')} {has} no conversation on record, and "
                    f"won't come back: {named(stake.lost)}.",
                    style=amber,
                )
            )
        if stake.agents:
            are = "is" if stake.agents == 1 else "are"
            said.append(
                Text(
                    f"{count(stake.agents, 'agent')} of oo's own {are} at work, and will be "
                    "cut short for good.",
                    style=amber,
                )
            )
        return said

    def keys(self, stake: Stake) -> list[footer.Key]:
        if self.holding:
            return [("Y", "cut them short now"), ("n", "cancel")]
        if stake.working:
            return [
                ("w", "shut down when they finish"),
                ("Y", "cut them short now"),
                ("n", "cancel"),
            ]
        return [("Y" if stake.caution else "y", "shut down"), ("n", "cancel")]

    def action_yes(self, capital: bool) -> None:
        """Shut down now. Where that costs something, it takes the capital."""
        if (self.holding or self.stake().caution) and not capital:
            self.app.bell()
        else:
            self.dismiss(True)

    def action_hold(self) -> None:
        """Shut down once the sessions in the middle of a turn have finished it."""
        if self.holding or not self.stake().working:
            self.app.bell()
            return
        self.holding = True
        self.look()

    def action_cancel(self) -> None:
        self.dismiss(False)


class AsleepScreen(Screen[None]):
    """All there is to oo while it's shut down: that it is, what it stopped, and the way back.

    Given `down`, the environments to stop, it shuts them down first. Otherwise it's found
    that way, as it is when oo is opened again the next morning.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter", "start_up", show=False),
        Binding("s", "stop_again", show=False),
        Binding("W", "wake", show=False),
        Binding("q", "leave", show=False),
    ]
    DEFAULT_CSS = """
    AsleepScreen #night { width: 100%; height: 1fr; align: center middle; }
    AsleepScreen #sky, AsleepScreen #headline, AsleepScreen #summary, AsleepScreen #problem {
        width: 100%; height: auto; text-align: center;
    }
    AsleepScreen #headline { margin-top: 1; text-style: bold; }
    AsleepScreen #envs {
        width: 100%; height: auto; max-height: 50%; margin-top: 2; align-horizontal: center;
    }
    AsleepScreen #rows { width: auto; height: auto; }
    AsleepScreen #hints { height: 1; padding: 0 1; }
    """

    def __init__(self, fleet: FleetScreen, record: store.Asleep, down: Sequence[Env] = ()):
        super().__init__()
        self.fleet = fleet
        self.record = record
        self.phase = DOWN if down else ASLEEP
        # Every environment it stopped, for as long as this is up: the ones that are back
        # are listed still, as back.
        self.shown: list[store.Slept] = list(record.envs)
        self.notes: dict[str, Text] = {}  # how each one stands, where there's something to say
        self.unstopped: dict[str, Env] = {}  # the ones Ona wouldn't stop, to ask again about
        self.problem = ""  # why starting up couldn't begin, if it couldn't
        self._down = list(down)
        self._left = 0  # how many are still being stopped
        self._frame = 0
        # What starting up has brought back so far: environments, sessions, and the sessions
        # among them that are carrying on from where they were cut.
        self.back = [0, 0, 0]
        self.starting: set[str] = set()  # the ones starting up is still bringing back
        self.woken = False  # whether it's back at the list, with some still to come

    def compose(self) -> ComposeResult:
        with Vertical(id="night"):
            yield Static("", id="sky")
            yield Static("", id="headline")
            yield Static("", id="summary")
            yield Static("", id="problem")
            with VerticalScroll(id="envs", can_focus=False):
                yield Static("", id="rows")
        yield Static("", id="hints")

    def on_mount(self) -> None:
        self.set_interval(TICK, self._tick)
        self.draw()
        if self._down:
            self._shut(self._down)

    def on_resize(self) -> None:
        self.draw()

    def _tick(self) -> None:
        self._frame += 1
        self.draw()

    def _on_ui(self, callback: Callable[..., object], *args: object) -> None:
        # Through the list, which is there still once this screen has gone and starting up
        # carries on without it.
        self.fleet.on_ui(callback, *args)

    def note(self, env_id: str, said: str, style: str = render.FAINT, seconds: float = 0) -> None:
        """Say how one environment stands, from whatever thread."""
        line = Text(said, style=style)
        if seconds >= 1:
            line.append(f" · {render.duration(seconds)}", style=render.FAINT)
        if threading.current_thread() is threading.main_thread():
            self._noted(env_id, line)
        else:
            self._on_ui(self._noted, env_id, line)

    def _noted(self, env_id: str, line: Text) -> None:
        self.notes[env_id] = line
        self.draw()

    # What's on the screen.

    @property
    def eyes(self) -> str:
        """How open oo's eyes are: shut while it's asleep, and blinking on its way there or back."""
        if self.phase == ASLEEP:
            return SHUT
        if self.phase == AWAKE:
            return OPEN
        if self.phase == UP:
            return DROWSY if self._frame % 6 == 5 else OPEN
        return SHUT if self._frame % 6 == 5 else DROWSY

    def headline(self) -> Text:
        if self.phase == ASLEEP:
            since = (datetime.now(UTC) - self.record.when).total_seconds()
            return Text.assemble("oo is asleep", (f"  ·  {lasted(since)}", render.FAINT))
        said = {
            DOWN: "oo is shutting down",
            UP: "oo is starting up",
            STUCK: "oo couldn't bring anything back",
            AWAKE: "oo is awake",
        }
        return Text(said[self.phase])

    def summary(self) -> Text:
        """What it stopped, and what that's saved so far, while it's asleep."""
        if self.phase != ASLEEP:
            return Text("")
        hours = (datetime.now(UTC) - self.record.when).total_seconds() / 3600
        spared = round(hours * len(self.record.envs))
        parts = [
            f"{count(len(self.record.envs), 'environment')} stopped",
            f"{count(self.record.sessions, 'session')} to bring back" * bool(self.record.sessions),
            f"about {count(spared, 'environment-hour')} not run" * bool(spared),
        ]
        return Text("  ·  ".join(part for part in parts if part), style=render.FAINT)

    @staticmethod
    def going(slept: store.Slept) -> str:
        """What was going in an environment when it was stopped, in a few words."""
        cut = sum(1 for kept in slept.sessions if kept.cut and kept.session)
        lost = sum(1 for kept in slept.sessions if not kept.session)
        parts = [
            count(len(slept.sessions), "session") if slept.sessions else "no sessions",
            f"{cut} cut mid-turn" * bool(cut),
            f"{lost} can't come back" * bool(lost),
        ]
        return ", ".join(part for part in parts if part)

    def rows(self) -> Text:
        """Each environment it stopped, what was going in it, and how it stands now."""
        named = max((len(slept.name) for slept in self.shown), default=0)
        went = max((len(self.going(slept)) for slept in self.shown), default=0)
        lines = []
        for slept in self.shown:
            line = Text.assemble(
                (f"{slept.name:<{named}}", "bold"),
                "   ",
                (f"{self.going(slept):<{went}}", render.FAINT),
            )
            if note := self.notes.get(slept.id):
                line.append("   ")
                line.append_text(note)
            lines.append(line)
        return Text("\n").join(lines)

    def keys(self) -> list[footer.Key]:
        """The keys that do something as things stand. On the way down or up, none does."""
        if self.phase == ASLEEP:
            again = ("s", "stop them again") if self.unstopped else None
            return [("enter", "start up"), again, ("q", "quit")]
        if self.phase == STUCK:
            return [("enter", "try again"), ("W", "wake up without them"), ("q", "quit")]
        return []

    def draw(self) -> None:
        if not self.is_mounted or self.woken:
            return  # once it's back at the list, what's still starting is said there
        self.query_one("#sky", Static).update(sky(self._frame, self.eyes))
        self.query_one("#headline", Static).update(self.headline())
        self.query_one("#summary", Static).update(self.summary())
        problem = self.query_one("#problem", Static)
        problem.display = bool(self.problem)
        problem.update(Text(self.problem, style=render.ERROR))
        self.query_one("#rows", Static).update(self.rows())
        self.query_one("#hints", Static).update(footer.line(self.keys(), self.size.width - 2))

    # Shutting down.

    def _shut(self, envs: Sequence[Env]) -> None:
        """End the sessions in each of `envs` and stop it, all of them at once."""
        self.phase, self._left = DOWN, len(envs)
        by_id = {slept.id: slept for slept in self.record.envs}
        for env in envs:
            self.fleet.spawn(partial(self._stop, env, by_id.get(env.id)))
        self.draw()

    def _stop(self, env: Env, slept: store.Slept | None) -> None:
        """End one environment's sessions, and stop it. Runs off to one side.

        What its sessions were doing at the last is what's kept of them. If it can't be
        reached to ask, what its watch last heard stands, and stopping it ends them anyway.
        """
        if env.running and slept is not None:
            self.note(env.id, "ending its sessions…", render.ACCENT)
            with contextlib.suppress(*ops.ERRORS):
                with self.fleet.ssh_setup:
                    ops.ensure_ssh(env.id)
                self._on_ui(self._ended, slept, tmux.end_all(env.id))
        why = ""
        try:
            ona.quietly(
                "environment",
                "stop",
                env.id,
                failed=f"Ona couldn't stop {render.names([env])}.",
                on_tick=lambda s: self.note(env.id, "stopping…", render.ACCENT, s),
            )
        except OnaError as e:
            why = " ".join(part for part in ops.problem(e) if part)
        self._on_ui(self._stopped, env, why)

    def _ended(self, slept: store.Slept, found: list[tmux.Kept]) -> None:
        """Keep what an environment's sessions were at the moment they were ended."""
        slept.sessions = found
        store.save_asleep(self.record)
        self.draw()

    def _stopped(self, env: Env, why: str) -> None:
        if why:
            self.unstopped[env.id] = env
            self.note(env.id, f"✕ {why}", render.ERROR)
            self.fleet.log_line(render.error_line(why))
        else:
            self.unstopped.pop(env.id, None)
            self.note(env.id, "○ stopped")
        self._left -= 1
        if self._left <= 0:
            self.phase = ASLEEP
            stopped = len(self.record.envs) - len(self.unstopped)
            ended = count(self.record.sessions, "session")
            said = f"{count(stopped, 'environment')} stopped, {ended} ended"
            self.fleet.log_line(render.success_line("Shut down for the day", said))
        self.draw()

    def action_stop_again(self) -> None:
        """Ask Ona again to stop the ones it wouldn't."""
        if self.phase != ASLEEP or not self.unstopped:
            self.app.bell()
            return
        again, self.unstopped = list(self.unstopped.values()), {}
        self._shut(again)

    # Starting up.

    def action_start_up(self) -> None:
        """Start again every environment that's still to come back, and its sessions."""
        if self.phase not in (ASLEEP, STUCK):
            self.app.bell()
            return
        self.phase, self.problem = UP, ""
        for slept in self.record.envs:
            self.notes.pop(slept.id, None)
            self.starting.add(slept.id)
            self.fleet.resuming(slept.id, True)
        self.draw()
        self.fleet.spawn(self._start_all)

    def _start_all(self) -> None:
        """Start them all at once, and wait for the last. Runs off to one side."""
        try:
            listed = {env.id: env for env in ona.list_envs(timeout=30)}
        except OnaError as e:
            self._on_ui(self._not_begun, " ".join(part for part in ops.problem(e) if part))
            return
        starting = [
            threading.Thread(target=self._start, args=(slept, listed.get(slept.id)), daemon=True)
            for slept in list(self.record.envs)
        ]
        for thread in starting:
            thread.start()
        for thread in starting:
            thread.join()
        self._on_ui(self._all_up)

    def _not_begun(self, why: str) -> None:
        self.phase, self.problem = ASLEEP, why
        for env_id in self.starting:
            self.fleet.resuming(env_id, False)
        self.starting.clear()
        self.draw()

    def _done_with(self, slept: store.Slept) -> None:
        """Starting up has done what it can for `slept`, so it's the list's to look after."""
        self.starting.discard(slept.id)
        self.fleet.resuming(slept.id, False)

    def _start(self, slept: store.Slept, env: Env | None) -> None:
        """Start one environment, and its sessions in it. Runs off to one side."""
        if env is None or env.phase in ("deleting", "deleted"):
            self._on_ui(self._back, slept, [], [], True)
            return
        # Each session that has a conversation to pick up, and what it's told once it has:
        # something only if it was in the middle of a turn.
        told = tmux.restarted(self.record.when)
        again = [(kept, told if kept.cut else "") for kept in slept.sessions if kept.session]
        try:
            env = self._up(slept, env)
            found = self._revive(slept, env, again) if again else []
        except ops.ERRORS as e:
            self._on_ui(self._not_back, slept, " ".join(part for part in ops.problem(e) if part))
            return
        self._on_ui(self._back, slept, [kept for kept, _ in again], found, False)

    def _up(self, slept: store.Slept, env: Env) -> Env:
        """Have `env` running, waiting first for it to finish stopping if it still is."""
        waited = 0.0
        while env.phase == "stopping" and waited < STOPPING_FOR:
            self.note(slept.id, "waiting for it to finish stopping…", render.ACCENT, waited)
            time.sleep(POLL)
            waited += POLL
            env = next((e for e in ona.list_envs(timeout=30) if e.id == env.id), env)
        if not env.running:
            ona.quietly(
                "environment",
                "start",
                env.id,
                failed=f"Ona couldn't start {slept.name}.",
                on_tick=lambda s: self.note(slept.id, "starting…", render.ACCENT, s),
            )
        return env

    def _revive(
        self, slept: store.Slept, env: Env, again: Sequence[tuple[tmux.Kept, str]]
    ) -> list[tmux.Kept]:
        """Start `env`'s sessions again. One that's only just started can take a moment to reach."""
        self.note(slept.id, f"bringing back {count(len(again), 'session')}…", render.ACCENT)
        with self.fleet.ssh_setup:
            ops.ensure_ssh(env.id)
        for attempt in range(TRIES):
            try:
                return tmux.revive(env.id, env.checkout, again)
            except ssh.SshError:
                if attempt == TRIES - 1:
                    raise
                time.sleep(RETRY_IN)
        return []

    def _not_back(self, slept: store.Slept, why: str) -> None:
        self._done_with(slept)
        self.note(slept.id, f"✕ {why}", render.ERROR)
        self.fleet.log_line(render.error_line(f"Couldn't bring {slept.name} back."), why)
        if self.woken:
            self._leave_behind(slept)

    def _back(
        self, slept: store.Slept, again: list[tmux.Kept], found: list[tmux.Kept], gone: bool
    ) -> None:
        """An environment is back, with what could be brought back of its sessions.

        It's no longer something to bring back, whatever became of its sessions: the ones
        that didn't make it are said, and can't be tried again. One that was deleted while
        oo was asleep has nothing to bring back at all.
        """
        self._done_with(slept)
        if slept in self.record.envs:
            self.record.envs.remove(slept)
            if not self.woken:
                store.save_asleep(self.record)  # once awake, there's no record left to keep
        if gone:
            self.note(slept.id, "deleted while oo was asleep")
            self.fleet.log_line(
                render.warning_line(f"{slept.name} was deleted while oo was asleep.")
            )
            return
        running = {kept.name for kept in found}
        back = [kept for kept in again if kept.name in running]
        carrying = sum(1 for kept in back if kept.cut)
        missing = [kept.label for kept in again if kept.name not in running]
        missing += [kept.label for kept in slept.sessions if not kept.session]
        self.back = [self.back[0] + 1, self.back[1] + len(back), self.back[2] + carrying]
        parts = [
            count(len(back), "session") + " back" if slept.sessions else "",
            f"{carrying} carrying on from where {'it was' if carrying == 1 else 'they were'} cut"
            * bool(carrying),
        ]
        parts = [part for part in parts if part]
        said = ", ".join(["started", *parts])
        if missing:
            lost = f"{', '.join(missing)} didn't come back"
            self.note(slept.id, f"▲ {said}, but {lost}", render.AMBER)
            self.fleet.log_line(render.warning_line(f"Started {slept.name}, but {lost}."))
        else:
            self.note(slept.id, f"✓ {said}", render.GREEN)
            self.fleet.log_line(render.success_line(f"Started {slept.name}", ", ".join(parts)))
        if self.starting and not self.woken:
            # Back at the list without waiting for the rest, which carry on from there.
            self._wake()

    def _leave_behind(self, slept: store.Slept) -> None:
        """Hand an environment that couldn't be brought back to the list, once oo is
        awake, with its sessions to bring back whenever it's running."""
        # Not when Ona last started it, so that whenever it's running they're due back.
        self.fleet.resume_later(slept.id, slept.sessions, f"before {self.record.at}")

    def _all_up(self) -> None:
        """Every one has been tried. If none could be brought back, that's for you to say."""
        if self.woken:
            return  # it's been back at the list since the first came back
        if self.record.envs and not self.back[0]:
            self.phase = STUCK
            self.draw()
            return
        self.phase = AWAKE
        self.draw()
        self.set_timer(LINGER, self._wake)

    def summed(self) -> str:
        """What starting up brought back, in a line."""
        envs, sessions, carrying = self.back
        parts = [
            count(envs, "environment") + " started",
            count(sessions, "session") + " back" if sessions else "",
            f"{carrying} carrying on from where {'it was' if carrying == 1 else 'they were'} cut"
            * bool(carrying),
            f"{len(self.starting)} still starting" * bool(self.starting),
        ]
        return ", ".join(part for part in parts if part)

    def _wake(self) -> None:
        """Back to the list. What couldn't be brought back is the list's to look after, as
        is what's still starting once it's back, or isn't."""
        self.woken = True
        self.fleet.wake(self.summed())
        for slept in self.record.envs:
            if slept.id not in self.starting:
                self._leave_behind(slept)

    def action_wake(self) -> None:
        """Go back to the list without the ones that couldn't be brought back. Their sessions
        come back once they're running."""
        if self.phase != STUCK:
            self.app.bell()
            return
        left = ", ".join(slept.name for slept in self.record.envs)
        self.fleet.log_line(render.warning_line(f"Started up without {left}."))
        self._wake()

    def action_leave(self) -> None:
        """Quit, leaving it shut down. Not while it's on its way down or up."""
        if self.phase in (ASLEEP, STUCK):
            self.app.exit()
        else:
            self.app.bell()
