"""A terminal in a box: a command on a pseudo-terminal, drawn inside oo, not instead of it."""

from __future__ import annotations

import contextlib
import fcntl
import os
import pty
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from collections import defaultdict
from typing import Any, ClassVar

import pyte
from pyte.screens import StaticDefaultDict
from rich.segment import Segment
from rich.style import Style
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static

# Takes the terminal on its stdin as its own, then becomes the command. A fresh Python does
# this, because it can't be done safely between fork and exec in a process with threads.
ADOPT = (
    "import fcntl, os, sys, termios\n"
    "fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "try:\n"
    "    os.execvp(sys.argv[1], sys.argv[1:])\n"
    "except OSError as e:\n"
    "    sys.exit(f'{sys.argv[1]}: {e.strerror}')\n"
)

# A command that fails within this many seconds stays on screen until you've read why.
QUICK = 3

# The modes that switch to the page full-screen programs draw on, and back.
ALTERNATE = (47, 1047, 1049)

# How many lines that have scrolled off the top to keep, for the mouse wheel to bring back.
HISTORY = 5000

# What to send for the keys that aren't a character.
KEYS = {
    "enter": "\r",
    "tab": "\t",
    "shift+tab": "\x1b[Z",
    "escape": "\x1b",
    "backspace": "\x7f",
    "up": "\x1b[A",
    "down": "\x1b[B",
    "right": "\x1b[C",
    "left": "\x1b[D",
    "ctrl+up": "\x1b[1;5A",
    "ctrl+down": "\x1b[1;5B",
    "ctrl+right": "\x1b[1;5C",
    "ctrl+left": "\x1b[1;5D",
    "home": "\x1b[H",
    "end": "\x1b[F",
    "insert": "\x1b[2~",
    "delete": "\x1b[3~",
    "pageup": "\x1b[5~",
    "pagedown": "\x1b[6~",
    "f1": "\x1bOP",
    "f2": "\x1bOQ",
    "f3": "\x1bOR",
    "f4": "\x1bOS",
    "f5": "\x1b[15~",
    "f6": "\x1b[17~",
    "f7": "\x1b[18~",
    "f8": "\x1b[19~",
    "f9": "\x1b[20~",
    "f10": "\x1b[21~",
    "f11": "\x1b[23~",
    "f12": "\x1b[24~",
}

# pyte's names for the 16 colours, and Rich's.
COLORS = {
    "black": "black",
    "red": "red",
    "green": "green",
    "brown": "yellow",
    "blue": "blue",
    "magenta": "magenta",
    "cyan": "cyan",
    "white": "white",
    "brightblack": "bright_black",
    "brightred": "bright_red",
    "brightgreen": "bright_green",
    "brightbrown": "bright_yellow",
    "brightblue": "bright_blue",
    "brightmagenta": "bright_magenta",
    "brightcyan": "bright_cyan",
    "brightwhite": "bright_white",
}


def typed(key: str, character: str | None) -> str:
    """What a terminal sends for a key press, given Textual's name for it and its character."""
    if key in KEYS:
        return KEYS[key]
    if character:
        return character
    held, _, letter = key.rpartition("+")
    if held == "alt" and len(letter) == 1:
        return f"\x1b{letter}"
    if held == "ctrl" and len(letter) == 1:
        return chr(ord(letter) & 0x1F)
    return ""


def _color(name: str) -> str | None:
    """A pyte colour as Rich takes it: one of the 16 by name, any other as hex, or the default."""
    if name == "default":
        return None
    return COLORS.get(name) or f"#{name}"


class _Screen(pyte.HistoryScreen):
    """pyte's screen, with two things it lacks.

    It answers what programs ask of the terminal, like where the cursor is. And it has the
    second page that full-screen programs draw on, so that leaving one puts back what was there
    before, rather than leaving its last page behind.
    """

    def __init__(self, columns: int, lines: int, answer):
        super().__init__(columns, lines, history=HISTORY, ratio=0.5)
        self._answer = answer
        # What was on the main page, and where the cursor was, while the other one is up.
        self._main: tuple[Any, int, int] | None = None

    def write_process_input(self, data: str) -> None:
        self._answer(data)

    @property
    def alternate(self) -> bool:
        """Whether a full-screen program has the other page up."""
        return self._main is not None

    def set_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private") and any(mode in ALTERNATE for mode in modes):
            modes = tuple(mode for mode in modes if mode not in ALTERNATE)
            if self._main is None:
                self._main = (self.buffer, self.cursor.x, self.cursor.y)
                self.buffer = defaultdict(lambda: StaticDefaultDict(self.default_char))
                self.dirty.update(range(self.lines))
        if modes:
            super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private") and any(mode in ALTERNATE for mode in modes):
            modes = tuple(mode for mode in modes if mode not in ALTERNATE)
            if self._main is not None:
                self.buffer, self.cursor.x, self.cursor.y = self._main
                self._main = None
                self.dirty.update(range(self.lines))
        if modes:
            super().reset_mode(*modes, **kwargs)

    def select_graphic_rendition(self, *attrs: int, **kwargs: Any) -> None:
        # With a ? in it, as vim sends, it's a question about the keyboard, not a colour.
        if not kwargs.get("private"):
            super().select_graphic_rendition(*attrs)

    # What scrolls off the other page isn't history: it's a program redrawing itself.

    def index(self) -> None:
        if self.alternate:
            pyte.Screen.index(self)
        else:
            super().index()

    def reverse_index(self) -> None:
        if self.alternate:
            pyte.Screen.reverse_index(self)
        else:
            super().reverse_index()

    def prev_page(self) -> None:
        if not self.alternate:
            super().prev_page()

    def next_page(self) -> None:
        if not self.alternate:
            super().next_page()


class Terminal(Widget, can_focus=True):
    """Runs `command` on a pseudo-terminal, shows its screen, and types what you type into it.

    It stops at the basics: the mouse only scrolls back, and programs can't be told about it.
    """

    DEFAULT_CSS = "Terminal { height: 1fr; width: 1fr; }"

    class Finished(Message):
        """The command has ended."""

        def __init__(self, terminal: Terminal, code: int):
            super().__init__()
            self.terminal = terminal
            self.code = code

    class Dismissed(Message):
        """A key was pressed after the command ended: whoever shows this can put it away."""

    def __init__(self, command: list[str], *, id: str | None = None):
        super().__init__(id=id)
        self.command = command
        self.code: int | None = None  # how the command ended, once it has
        self._vt = _Screen(80, 24, self.send)
        self._feed = pyte.ByteStream(self._vt)
        self._vt_lock = threading.Lock()
        self._looks: dict[tuple, Style] = {}
        self._child: subprocess.Popen[bytes] | None = None
        self._master: int | None = None
        self._stale = False

    def on_mount(self) -> None:
        self.set_interval(1 / 30, self._redraw)
        self.call_after_refresh(self.start)

    def start(self) -> None:
        """Start the command, on a terminal the size of this widget."""
        if self._child is not None:
            return
        columns, lines = max(self.size.width, 2), max(self.size.height, 2)
        self._fit(lines, columns)
        ours, theirs = pty.openpty()
        fcntl.ioctl(ours, termios.TIOCSWINSZ, struct.pack("HHHH", lines, columns, 0, 0))
        try:
            self._child = subprocess.Popen(
                [sys.executable, "-c", ADOPT, *self.command],
                stdin=theirs,
                stdout=theirs,
                stderr=theirs,
                start_new_session=True,
                env={**os.environ, "TERM": "xterm-256color"},
            )
        finally:
            os.close(theirs)
        self._master = ours
        threading.Thread(target=self._read, daemon=True).start()

    def _fit(self, lines: int, columns: int) -> None:
        """Make the screen this size, with a tab stop every 8 columns all the way across."""
        with self._vt_lock:
            self._vt.resize(lines, columns)
            # pyte only sets tab stops for the width it started at.
            self._vt.tabstops = set(range(8, columns, 8))

    def _read(self) -> None:
        """Feed what the command prints to the screen, until it ends. Runs in its own thread."""
        process, fd = self._child, self._master
        assert process is not None and fd is not None
        while True:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break  # how Linux says the other end has closed
            if not data:
                break
            with self._vt_lock:
                try:
                    self._feed.feed(data)
                except Exception:
                    # Something pyte can't make sense of. Drop it and carry on reading, with
                    # a fresh reader: a terminal that stops showing anything is worse.
                    self._feed = pyte.ByteStream(self._vt)
            self._stale = True
        self.code = process.wait()
        self._master = None
        with contextlib.suppress(OSError):
            os.close(fd)
        self.post_message(self.Finished(self, self.code))

    def _redraw(self) -> None:
        if self._stale:
            self._stale = False
            self.refresh()

    def send(self, text: str) -> None:
        """Send `text` to the command, as if typed."""
        if self._master is not None and text:
            with contextlib.suppress(OSError):
                os.write(self._master, text.encode())

    def stop(self) -> None:
        """Hang up on the command, and everything it started."""
        if self._child is not None and self._child.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(self._child.pid, signal.SIGHUP)

    @property
    def text(self) -> str:
        """What's on the terminal's screen, a line per row."""
        with self._vt_lock:
            return "\n".join(line.rstrip() for line in self._vt.display).rstrip("\n")

    def on_resize(self, event: events.Resize) -> None:
        columns, lines = max(event.size.width, 2), max(event.size.height, 2)
        self._fit(lines, columns)
        if self._master is not None:
            with contextlib.suppress(OSError):
                size = struct.pack("HHHH", lines, columns, 0, 0)
                fcntl.ioctl(self._master, termios.TIOCSWINSZ, size)
        self.refresh()

    def on_key(self, event: events.Key) -> None:
        # Every key is the command's, so none of them reach oo's own bindings from here.
        event.stop()
        event.prevent_default()
        if self.code is not None:
            self.post_message(self.Dismissed())
            return
        self._to_bottom()
        self.send(typed(event.key, event.character))

    def on_paste(self, event: events.Paste) -> None:
        event.stop()
        self.send(event.text)

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        event.stop()
        with self._vt_lock:
            self._vt.prev_page()
        self.refresh()

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        event.stop()
        with self._vt_lock:
            self._vt.next_page()
        self.refresh()

    def on_unmount(self) -> None:
        self.stop()

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()

    def _to_bottom(self) -> None:
        """Come back from scrolling up, to where the command is writing."""
        with self._vt_lock:
            while self._vt.history.bottom:
                self._vt.next_page()

    def _style(self, char, cursor: bool) -> Style:
        key = (char.fg, char.bg, char.bold, char.italics, char.underscore, char.strikethrough)
        key = (*key, char.reverse != cursor)
        style = self._looks.get(key)
        if style is None:
            style = self._looks[key] = Style(
                color=_color(char.fg),
                bgcolor=_color(char.bg),
                bold=char.bold or None,
                italic=char.italics or None,
                underline=char.underscore or None,
                strike=char.strikethrough or None,
                reverse=key[-1] or None,
            )
        return style

    def render_line(self, y: int) -> Strip:
        """One row of the terminal's screen, with the cursor on it if that's where it is."""
        width = self.size.width
        with self._vt_lock:
            screen = self._vt
            if y >= screen.lines:
                return Strip.blank(width)
            row = screen.buffer[y]
            cursor = screen.cursor
            at_bottom = not screen.history.bottom
            cursor_x = (
                cursor.x
                if cursor.y == y and not cursor.hidden and at_bottom and self.has_focus
                else -1
            )
            segments: list[Segment] = []
            run, run_style = "", None
            for x in range(min(screen.columns, width)):
                char = row[x]
                if not char.data:
                    continue  # the second half of a wide character
                style = self._style(char, x == cursor_x)
                if style is not run_style and run:
                    segments.append(Segment(run, run_style))
                    run = ""
                run, run_style = run + char.data, style
            if run:
                segments.append(Segment(run, run_style))
        return Strip(segments).adjust_cell_length(width)


class TerminalScreen(ModalScreen[None]):
    """A terminal over whatever you were looking at, which stays put underneath.

    Hiding it leaves the command running, to come back to. `ended` is set once the command has
    finished and there's nothing left to read, which is when whoever opened this should close it.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+backslash", "hide", "Hide", priority=True)
    ]
    AUTO_FOCUS = "Terminal"

    class Ended(Message):
        """The command is over, and you've seen anything it had to say about why."""

        def __init__(self, screen: TerminalScreen):
            super().__init__()
            self.screen = screen

    def __init__(self, command: list[str], title: str):
        super().__init__()
        self.command = command
        self.heading = title
        self.terminal = Terminal(command)
        self.ended = False
        self._began = time.monotonic()

    def compose(self) -> ComposeResult:
        with Vertical(classes="box terminal"):
            yield Static(
                f"{self.heading}  ·  ctrl+\\ hides it and leaves it running", id="bar", markup=False
            )
            yield self.terminal

    @on(Terminal.Finished)
    def _finished(self, event: Terminal.Finished) -> None:
        # One that ends badly within moments never got going, and says why on its way out.
        # That stays up until you've read it.
        if event.code and time.monotonic() - self._began < QUICK:
            self.query_one("#bar", Static).update(
                f"{self.heading}  ·  it ended with exit code {event.code}. Press a key to close."
            )
        else:
            self._end()

    @on(Terminal.Dismissed)
    def _end(self) -> None:
        self.ended = True
        self.post_message(self.Ended(self))

    def action_hide(self) -> None:
        self.dismiss(None)
