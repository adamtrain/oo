"""The real Claude Code in a tab: a terminal attached to a session kept in the environment."""

from __future__ import annotations

import contextlib
import threading
import time

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Static

from .. import render, tmux
from ..envs import Env
from . import ops
from .terminal import QUICK, Terminal


class KeptTab(Vertical):
    """One Claude Code session, as it is: every key you press here is Claude Code's.

    The session runs in the environment whether or not this is looking at it. Given `later`,
    it doesn't connect until it's first shown, which is how sessions found already running
    wait their turn.
    """

    # The frame is always there, so the session keeps its size as the cursor comes and goes.
    # With the cursor in it, it's heavy and Claude's orange: the one frame in oo that is.
    DEFAULT_CSS = f"""
    KeptTab {{ height: 1fr; border: round $panel; }}
    KeptTab:focus-within {{
        border: heavy {render.CLAUDE};
        border-title-color: {render.ON_CLAUDE}; border-title-background: {render.CLAUDE};
        border-title-style: bold;
    }}
    KeptTab .state {{ height: auto; padding: 0 1; }}
    """
    TYPING = "Typing to Claude Code"  # what the frame says while the cursor is in the session

    class Ended(Message):
        """Claude Code has exited, so the session is over."""

        def __init__(self, tab: KeptTab, clean: bool = True):
            super().__init__()
            self.tab = tab
            # Whether Claude Code exited, as opposed to the connection to it being lost.
            self.clean = clean

    def __init__(
        self,
        env: Env,
        kept: str,
        heading: str,
        prompt: str = "",
        later: bool = False,
        args: tuple[str, ...] = (),
    ):
        super().__init__()
        self.env = env
        self.kept = kept  # tmux's name for the session, like `oo-2`
        self.heading = heading  # what its tab is called
        self.prompt = prompt
        self.args = args  # what a new session's Claude Code is given, besides the prompt
        self.later = later
        self.terminal: Terminal | None = None
        self._reaching = False
        self._began = 0.0
        self._wanted = False  # whether the cursor was asked into it before it was there

    def compose(self) -> ComposeResult:
        yield Static("", classes="state")

    def on_mount(self) -> None:
        if not self.later:
            self.connect()

    def connect(self) -> None:
        """Attach to the session, starting the environment first if it's stopped."""
        if self.terminal is None and not self._reaching:
            self._reaching = True
            self.doing("Reaching the environment…")
            threading.Thread(target=self._reach, daemon=True).start()

    def _reach(self) -> None:
        try:
            ops.ensure_ssh(self.env.id)
            ops.wake(self.env, self)
        except ops.ERRORS as e:
            self._on_ui(self._say, render.error_line(" ".join(p for p in ops.problem(e) if p)))
            self._reaching = False
            return
        self._on_ui(self._join)

    def _join(self) -> None:
        if not self.is_attached:
            return
        command = tmux.command(
            self.env.id, self.env.checkout, self.kept, self.heading, self.prompt, self.args
        )
        self.terminal = Terminal(command)
        self._began = time.monotonic()
        self.query_one(".state", Static).display = False
        self.mount(self.terminal)
        self._reaching = False
        if self._wanted and self.showing:
            self.terminal.focus()

    def on_descendant_focus(self) -> None:
        self.border_title = self.TYPING

    def on_descendant_blur(self) -> None:
        self.border_title = ""

    @property
    def unconnected(self) -> bool:
        """Whether nothing has connected to its session, or is trying to."""
        return self.terminal is None and not self._reaching

    @property
    def showing(self) -> bool:
        """Whether this tab is the one you're looking at."""
        return self.screen.is_current and all(node.display for node in self.ancestors_with_self)

    def attend(self) -> None:
        """Put the cursor in the session, connecting to it first if that hasn't happened yet."""
        if self.terminal is not None:
            self.terminal.focus()
        else:
            self._wanted = True
            self.connect()

    @on(Terminal.Finished)
    def _finished(self, event: Terminal.Finished) -> None:
        event.stop()
        # One that ends badly within moments never got going, and says why on its way out.
        if event.code and time.monotonic() - self._began < QUICK:
            self._say(render.error_line(f"It ended with exit code {event.code}. x closes the tab."))
        else:
            self.post_message(self.Ended(self, clean=not event.code))

    def _say(self, line) -> None:
        if self.is_attached:
            state = self.query_one(".state", Static)
            state.display = True
            state.update(line)

    def _on_ui(self, callback, *args) -> None:
        # It fails once this tab, or oo, has gone.
        with contextlib.suppress(Exception):
            self.app.call_from_thread(callback, *args)

    # What ops.wake has to say, while it starts a stopped environment.

    def ok(self, message: str, note: str = "") -> None:
        self._on_ui(self._say, render.success_line(message, note))

    def warn(self, message: str, detail: str | None = None) -> None:
        self._on_ui(self._say, render.warning_line(message))

    def fail(self, message: str, detail: str | None = None) -> None:
        self._on_ui(self._say, render.error_line(message))

    def doing(self, message: str, seconds: float | None = None) -> None:
        if message:
            line = render.working(message, seconds)
            if threading.current_thread() is threading.main_thread():
                self._say(line)
            else:
                self._on_ui(self._say, line)

    def stop(self) -> None:
        """Stop looking at the session. It carries on in the environment."""
        if self.terminal is not None:
            self.terminal.stop()
