"""A conversation with Claude Code in an environment, run by oo and shown in a pane of its own."""

from __future__ import annotations

import contextlib
import threading

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, RichLog, Static

from .. import headless, render
from ..envs import Env
from . import ops

DENIED_HINT = (
    f"With nobody there to ask, Claude Code turns down what its settings in the environment "
    f"don't allow. ${headless.ARGS_VAR} adds arguments to it, like --permission-mode acceptEdits."
)


class ClaudePane(Vertical):
    """One session: what Claude says and does as it goes, and a line to answer on.

    Give it a `prompt` to start on straight away, or none to wait for you to type one.
    """

    DEFAULT_CSS = """
    ClaudePane { height: 1fr; }
    ClaudePane .talk { height: 1fr; padding: 0 1; }
    ClaudePane .state { height: 1; padding: 0 1; }
    """

    class Changed(Message):
        """It has started working, or stopped."""

        def __init__(self, pane: ClaudePane):
            super().__init__()
            self.pane = pane

    class Turned(Message):
        """A turn is over: Claude has answered, or couldn't."""

        def __init__(self, pane: ClaudePane, ok: bool, text: str):
            super().__init__()
            self.pane = pane
            self.ok = ok
            self.text = text

    def __init__(self, env: Env, heading: str, prompt: str = ""):
        super().__init__()
        self.env = env
        self.heading = heading  # what its tab is called
        self.first = prompt
        self.session = headless.Session(env.id, env.checkout)
        self.busy = False
        self.turns = 0  # how many it has finished
        self.failed = False  # whether the last one ended badly
        self.result = ""  # what Claude said at the end of the last one
        self._hinted = False
        self._home = threading.get_ident()

    def compose(self) -> ComposeResult:
        yield RichLog(classes="talk", wrap=True, markup=False)
        yield Static("", classes="state")
        yield Input(
            placeholder=f"Ask Claude Code something, in {render.names([self.env])}",
            classes="reply",
        )

    def on_mount(self) -> None:
        if self.first:
            self.turn(self.first)

    def on_unmount(self) -> None:
        self.stop()

    def focus_reply(self) -> None:
        self.query_one(Input).focus()

    def turn(self, prompt: str) -> None:
        """Send `prompt` as the next thing you say, and show what comes of it."""
        self.busy, self.failed = True, False
        self.query_one(Input).disabled = True
        self.query_one(RichLog).write(
            Text.assemble(("> ", f"bold {render.ACCENT}"), (prompt, "bold"))
        )
        self.doing("Reaching the environment…")
        self.post_message(self.Changed(self))
        threading.Thread(target=self._run, args=(prompt,), daemon=True).start()

    def _run(self, prompt: str) -> None:
        """A turn, start to finish. Runs off to one side."""
        try:
            ops.ensure_ssh(self.env.id)
            ops.wake(self.env, self)
            self._on_ui(self.doing, "Waiting for Claude…")
            for event in self.session.send(prompt):
                self._on_ui(self.show, event)
        except ops.ERRORS as e:
            said = " ".join(part for part in ops.problem(e) if part)
            self._on_ui(self.show, headless.Event("failed", text=said))
        finally:
            self._on_ui(self._turn_over)

    def _on_ui(self, callback, *args) -> None:
        # It fails once this pane, or oo, has gone.
        with contextlib.suppress(Exception):
            self.app.call_from_thread(callback, *args)

    # What ops.wake has to say, while it starts a stopped environment.

    def ok(self, message: str, note: str = "") -> None:
        self._on_ui(self._write, render.success_line(message, note))

    def warn(self, message: str, detail: str | None = None) -> None:
        self._on_ui(self._write, render.warning_line(message))

    def fail(self, message: str, detail: str | None = None) -> None:
        self._on_ui(self._write, render.error_line(message))

    def doing(self, message: str, seconds: float | None = None) -> None:
        if threading.get_ident() == self._home:
            self._state(message, seconds)
        else:
            self._on_ui(self._state, message, seconds)

    def _state(self, message: str, seconds: float | None = None) -> None:
        if self.is_attached:
            self.query_one(".state", Static).update(
                render.working(message, seconds) if message else ""
            )

    def _write(self, line) -> None:
        if self.is_attached:
            self.query_one(RichLog).write(line)

    def show(self, event: headless.Event) -> None:
        """Add one thing that happened to the conversation."""
        if event.kind == "started":
            self._state(f"{event.text or 'Claude'} is working…")
        elif event.kind == "said":
            self._write(Markdown(event.text))
        elif event.kind == "tool":
            asked = event.text if len(event.text) <= 200 else event.text[:199] + "…"
            self._write(
                Text.assemble(
                    ("⏺ ", render.ACCENT), (event.name, "bold"), (f"  {asked}", render.FAINT)
                )
            )
        elif event.kind == "denied":
            self._write(render.warning_line(f"Wasn't allowed to use {event.name}: {event.text}"))
            if not self._hinted:
                self._hinted = True
                self._write(Text(f"  {DENIED_HINT}", style=render.FAINT))
        elif event.kind == "done":
            notes = [
                f"in {render.duration(event.seconds)}" if event.seconds is not None else "",
                f"${event.cost:.2f}" if event.cost is not None else "",
            ]
            self._write(render.success_line("Done", " · ".join(n for n in notes if n)))
            self.result = event.text
        elif event.kind == "failed":
            self._write(render.error_line(event.text or "It stopped before finishing."))
            self.failed, self.result = True, event.text or "It stopped before finishing."

    def _turn_over(self) -> None:
        self.busy = False
        self.turns += 1
        if self.is_attached:
            self._state("")
            self.query_one(Input).disabled = False
        self.post_message(self.Changed(self))
        self.post_message(self.Turned(self, not self.failed, self.result))

    @on(Input.Submitted)
    def _reply(self, event: Input.Submitted) -> None:
        event.stop()
        said = event.value.strip()
        if said and not self.busy:
            event.input.value = ""
            self.turn(said)

    def stop(self) -> None:
        """Cut short a turn that's still running."""
        self.session.stop()
