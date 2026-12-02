"""A terminal in a box: a command on a pseudo-terminal, drawn inside oo, not instead of it."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import os
import pty
import re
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
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.keys import key_to_character
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Static

from . import footer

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
# The modes by which a program asks to be told about the mouse: of buttons pressed and let go,
# of where it's dragged to as well, or of wherever it moves. And the one that says how.
CLICKS, DRAGS, MOVES = 1000, 1002, 1003
MOUSE = (CLICKS, DRAGS, MOVES)
SGR_MOUSE = 1006
# What's added to a button's number for the keys held with it, and for the mouse moving.
SHIFT, ALT, CTRL, MOVING = 4, 8, 16, 32
# The number for no button, which is a movement with none held, or the older form's release.
NO_BUTTON = 3
# A program putting something on your clipboard, as OSC 52: the text is in base64.
CLIPBOARD = re.compile(rb"\x1b\]52;[^;\x07\x1b]*;([A-Za-z0-9+/=]*)(?:\x07|\x1b\\)")
CLIPBOARD_START = b"\x1b]52;"
# Seconds within which the same text again is the same copy. In tmux, Claude Code hands what
# it copies to tmux and sends it itself as well, and tmux passes both on.
SAME_COPY = 2
LINK = re.compile(r"https?://[^\s\"'<>]+")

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
# Moving and deleting a word at a time, with option held as on a Mac, or ctrl as elsewhere.
# These are what a Mac's terminals send for them, which every shell and Claude Code take
# as read. That isn't so of xterm's own codes for an arrow with a key held. An option+arrow
# reaches oo as a ctrl+arrow from a terminal that has already made it one of these.
WORDS = {
    "alt+backspace": "\x1b\x7f",
    "ctrl+backspace": "\x17",
    "alt+delete": "\x1bd",
    "ctrl+delete": "\x1bd",
    "alt+left": "\x1bb",
    "ctrl+left": "\x1bb",
    "alt+right": "\x1bf",
    "ctrl+right": "\x1bf",
    # A new line without sending what's typed, as Claude Code takes it.
    "shift+enter": "\x1b\r",
}
# The keys held that oo can't pass on, since a terminal has no way to say them.
UNSAYABLE = {"super", "hyper", "meta"}

# How big a terminal is taken to be until it has been on the screen to be measured.
UNSEEN = (100, 30)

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
    """What a terminal sends for a key press, given Textual's name for it and its character.

    Keys held come first in the name, like `alt+shift+left`. Option is alt.
    """
    if key in WORDS:
        return WORDS[key]
    if key in KEYS:
        return KEYS[key]
    *held, base = key.split("+")
    if not held:
        return character or ""
    if UNSAYABLE & set(held):
        return ""
    plain = KEYS.get(base, "")
    if plain.startswith(("\x1b[", "\x1bO")):
        # An arrow or the like with keys held, as xterm says it: `ESC [ 1 ; 3 A` for alt+up.
        code = 1 + ("shift" in held) + 2 * ("alt" in held) + 4 * ("ctrl" in held)
        if plain.endswith("~"):
            return f"{plain[:-1]};{code}~"
        return f"\x1b[1;{code}{plain[-1]}"
    alt = "\x1b" if "alt" in held else ""
    if plain:
        return alt + plain  # enter, tab, backspace or escape
    if character and not alt:
        return character
    letter = base if len(base) == 1 else key_to_character(base) or ""
    if len(letter) != 1:
        return ""
    if "ctrl" in held:
        letter = chr(ord(letter) & 0x1F)
    # With alt held it's the letter after an escape, even when the letter came too.
    return alt + letter


def moused(code: int, x: int, y: int, sgr: bool, released: bool = False) -> str:
    """What a terminal sends for the mouse at column `x` of row `y`, both counted from 1.

    `code` is the button, with whatever is added for keys held and for moving. The older form
    can't say which button was let go, or reach past column 223.
    """
    if sgr:
        return f"\x1b[<{code};{x};{y}{'m' if released else 'M'}"
    if x > 223 or y > 223:
        return ""
    if released:
        code |= NO_BUTTON
    return "\x1b[M" + chr(32 + code) + chr(32 + x) + chr(32 + y)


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
        self.tracking: set[int] = set()  # which of MOUSE the program has asked for
        self.sgr = False  # and whether it wants to be told in the newer, roomier form
        # What was on the main page, and where the cursor was, while the other one is up.
        self._main: tuple[Any, int, int] | None = None

    def write_process_input(self, data: str) -> None:
        self._answer(data)

    def _mouse(self, modes: tuple[int, ...], on: bool) -> None:
        asked = {mode for mode in modes if mode in MOUSE}
        self.tracking = self.tracking | asked if on else self.tracking - asked
        if SGR_MOUSE in modes:
            self.sgr = on

    @property
    def mouse(self) -> bool:
        """Whether the program wants to hear about the mouse."""
        return bool(self.tracking)

    @property
    def alternate(self) -> bool:
        """Whether a full-screen program has the other page up."""
        return self._main is not None

    def set_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private"):
            self._mouse(modes, True)
        if kwargs.get("private") and any(mode in ALTERNATE for mode in modes):
            modes = tuple(mode for mode in modes if mode not in ALTERNATE)
            if self._main is None:
                self._main = (self.buffer, self.cursor.x, self.cursor.y)
                self.buffer = defaultdict(lambda: StaticDefaultDict(self.default_char))
                self.dirty.update(range(self.lines))
        if modes:
            super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes: int, **kwargs: Any) -> None:
        if kwargs.get("private"):
            self._mouse(modes, False)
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

    The mouse wheel scrolls back, or is passed to a full-screen program that asks for it, which
    is how scrolling works inside tmux. A program that asks is told about clicks and drags too.
    """

    DEFAULT_CSS = "Terminal { height: 1fr; width: 1fr; }"
    # Dragging here is the program's to make something of, not Textual's to select with.
    ALLOW_SELECT = False

    class Finished(Message):
        """The command has ended."""

        def __init__(self, terminal: Terminal, code: int):
            super().__init__()
            self.terminal = terminal
            self.code = code

    class Dismissed(Message):
        """A key was pressed after the command ended: whoever shows this can put it away."""

    class Copied(Message):
        """The command put `text` on the clipboard."""

        def __init__(self, terminal: Terminal, text: str):
            super().__init__()
            self.terminal = terminal
            self.text = text

    def __init__(self, command: list[str], *, id: str | None = None):
        super().__init__(id=id)
        self.command = command
        self.code: int | None = None  # how the command ended, once it has
        self._vt = _Screen(80, 24, self.send)
        self._unfinished = b""  # the start of something for the clipboard, cut off mid-way
        self._last_copy = ("", 0.0)  # what the command last copied, and when
        self._feed = pyte.ByteStream(self._vt)
        self._vt_lock = threading.Lock()
        self._looks: dict[tuple, Style] = {}
        self._child: subprocess.Popen[bytes] | None = None
        self._master: int | None = None
        self._stale = False
        self._held = 0  # the mouse button the command has been told is down, from 1, if any
        self._mouse_at = (0, 0)  # where the command was last told the mouse is

    def on_mount(self) -> None:
        self.set_interval(1 / 30, self._redraw)
        self.call_after_refresh(self.start)
        # A screen that isn't showing is never drawn, and the command shouldn't wait to be
        # looked at: it starts anyway, at a size to be going on with.
        self.set_timer(0.25, self.start)

    def start(self) -> None:
        """Start the command, on a terminal the size of this widget."""
        if self._child is not None:
            return
        columns, lines = self.size.width or UNSEEN[0], self.size.height or UNSEEN[1]
        columns, lines = max(columns, 2), max(lines, 2)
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
            self._clipboard(data)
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

    def _clipboard(self, data: bytes) -> None:
        """Pass on anything the command is putting on the clipboard, which pyte doesn't."""
        if not self._unfinished and CLIPBOARD_START not in data:
            return
        data = self._unfinished + data
        for found in CLIPBOARD.finditer(data):
            with contextlib.suppress(ValueError):
                text = base64.b64decode(found[1]).decode(errors="replace")
                last, when = self._last_copy
                self._last_copy = (text, time.monotonic())
                if text and (text != last or time.monotonic() - when >= SAME_COPY):
                    self.post_message(self.Copied(self, text))
        # One that hasn't all arrived yet waits for the rest, within reason.
        start = data.rfind(CLIPBOARD_START)
        cut_off = start != -1 and not CLIPBOARD.match(data, start) and len(data) - start < 1 << 20
        self._unfinished = data[start:] if cut_off else b""

    def links(self) -> list[str]:
        """The web addresses on the screen, top to bottom, each put back together if wrapped."""
        with self._vt_lock:
            rows = list(self._vt.display)
        text = ""
        for row in rows:
            # A row filled to its last column runs straight on into the next one.
            text += row if row and not row[-1].isspace() else row.rstrip() + "\n"
        return list(dict.fromkeys(LINK.findall(text)))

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

    def _wheel(self, event: events.MouseEvent, up: bool) -> None:
        """Scroll back, or tell a full-screen program that asked to hear about the mouse."""
        event.stop()
        with self._vt_lock:
            told = self._vt.alternate and self._vt.mouse
            sgr = self._vt.sgr
            if not told:
                self._vt.prev_page() if up else self._vt.next_page()
        if told:
            self.send(moused(64 if up else 65, event.x + 1, event.y + 1, sgr))
        self.refresh()

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel(event, True)

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel(event, False)

    def _tell(
        self, event: events.MouseEvent, button: int, *, moving: bool = False, up: bool = False
    ) -> bool:
        """Tell the command what the mouse did, if it asked to hear. Returns whether it was told.

        `button` is the one pressed, let go or held, counted from 1, or 0 for none.
        """
        with self._vt_lock:
            tracking, sgr = set(self._vt.tracking), self._vt.sgr
            # Scrolled back, what's under the mouse isn't what the command has there.
            scrolled = bool(self._vt.history.bottom) and not self._vt.alternate
        if self.code is not None or scrolled or not tracking:
            return False
        if moving and not tracking & ({DRAGS, MOVES} if button else {MOVES}):
            return False
        # A drag can carry on past the edges. The command hears of it as at the edge.
        x = min(max(int(event.x), 0), max(self.size.width - 1, 0)) + 1
        y = min(max(int(event.y), 0), max(self.size.height - 1, 0)) + 1
        if moving and (x, y) == self._mouse_at:
            return False
        self._mouse_at = (x, y)
        code = (button - 1 if button else NO_BUTTON) + (MOVING if moving else 0)
        code += SHIFT * event.shift + ALT * event.meta + CTRL * event.ctrl
        self.send(moused(code, x, y, sgr, up))
        return True

    def on_mouse_down(self, event: events.MouseDown) -> None:
        if 1 <= event.button <= 3 and self._tell(event, event.button):
            event.stop()
            self._held = event.button
            # So that it hears of the button let go, wherever that happens.
            self.capture_mouse()

    def on_mouse_move(self, event: events.MouseMove) -> None:
        # One with a button down that the command wasn't told of isn't a drag to it.
        if self._held or not event.button:
            self._tell(event, self._held, moving=True)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self._held:
            event.stop()
            self._tell(event, self._held, up=True)
            self._held = 0
            self.release_mouse()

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
            yield Static(Text(self.heading, style="bold"), id="bar")
            yield self.terminal
            yield Static(footer.line([("ctrl+\\", "hide it, and leave it running")]), id="under")

    @on(Terminal.Finished)
    def _finished(self, event: Terminal.Finished) -> None:
        # One that ends badly within moments never got going, and says why on its way out.
        # That stays up until you've read it.
        if event.code and time.monotonic() - self._began < QUICK:
            self.query_one("#bar", Static).update(
                Text(f"{self.heading}  ·  it ended with exit code {event.code}", style="bold")
            )
            self.query_one("#under", Static).update(footer.line([("any key", "close")]))
        else:
            self._end()

    @on(Terminal.Dismissed)
    def _end(self) -> None:
        self.ended = True
        self.post_message(self.Ended(self))

    def action_hide(self) -> None:
        self.dismiss(None)
