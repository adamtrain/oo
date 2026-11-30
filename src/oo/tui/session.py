"""A conversation with Claude Code in an environment, run by oo and shown here."""

from __future__ import annotations

import contextlib
import threading
from typing import ClassVar

from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.screen import Screen
from textual.widgets import Footer, Input, RichLog, Static

from .. import headless, render
from ..envs import Env
from . import ops

DENIED_HINT = (
    f"With nobody there to ask, Claude Code turns down what its settings in the environment "
    f"don't allow. ${headless.ARGS_VAR} adds arguments to it, like --permission-mode acceptEdits."
)


class ClaudeScreen(Screen[None]):
    """One session: what Claude says and does as it goes, and a line to answer on."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "leave", "Back to the list")]

    def __init__(self, env: Env, prompt: str, session: headless.Session | None = None):
        super().__init__()
        self.env = env
        self.first = prompt
        self.session = session or headless.Session(env.id, env.checkout)
        self.busy = False
        self._hinted = False
        self._home = threading.get_ident()

    def compose(self) -> ComposeResult:
        yield Static(
            Text.assemble(("Claude Code", "bold"), (f" in {render.names([self.env])}", "")),
            id="head",
        )
        yield RichLog(id="talk", wrap=True, markup=False)
        yield Static("", id="state")
        yield Input(placeholder="Answer Claude here once it's done", id="reply")
        yield Footer()

    def on_mount(self) -> None:
        self.turn(self.first)

    def turn(self, prompt: str) -> None:
        """Send `prompt` as the next thing you say, and show what comes of it."""
        self.busy = True
        self.query_one("#reply", Input).disabled = True
        self.query_one("#talk", RichLog).write(
            Text.assemble(("> ", f"bold {render.ACCENT}"), (prompt, "bold"))
        )
        self.doing("Reaching the environment…")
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
        # It fails once this screen, or oo, has gone.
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
            self.query_one("#state", Static).update(
                render.working(message, seconds) if message else ""
            )

    def _write(self, line) -> None:
        if self.is_attached:
            self.query_one("#talk", RichLog).write(line)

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
        elif event.kind == "failed":
            self._write(render.error_line(event.text or "It stopped before finishing."))

    def _turn_over(self) -> None:
        self.busy = False
        if self.is_attached:
            self._state("")
            reply = self.query_one("#reply", Input)
            reply.disabled = False
            reply.focus()

    @on(Input.Submitted, "#reply")
    def _reply(self, event: Input.Submitted) -> None:
        said = event.value.strip()
        if said and not self.busy:
            event.input.value = ""
            self.turn(said)

    def action_leave(self) -> None:
        """Go back to the list, cutting short a turn that's still running."""
        self.session.stop()
        self.dismiss(None)
