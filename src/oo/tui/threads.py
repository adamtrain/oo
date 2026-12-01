"""A pull request's unresolved review threads, as a list in an environment's overview."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from textual import events
from textual.containers import Vertical
from textual.widgets import Static

from ..github import Remark
from . import pr


class ThreadRow(Static):
    """One thread in the list. A click puts the cursor on it, and opens or closes it."""

    def on_click(self, event: events.Click) -> None:
        # A click on a link in it opens the link, and that's all.
        if "@click" not in event.style.meta and isinstance(self.parent, Threads):
            self.parent.pick(self)


class Threads(Vertical):
    """The threads, one under another, each cut short until it's opened.

    The cursor is on one of them. That one opens to all that was said in it, and closes
    again. Asked again, GitHub may list different threads: the cursor stays on the one it
    was on, and the ones that were open stay open.
    """

    def __init__(self, id: str | None = None):
        super().__init__(id=id)
        self.threads: tuple[Remark, ...] = ()
        self.cursor = 0
        self._rows: list[ThreadRow] = []
        self._open: set[str] = set()
        self._now = datetime.now(UTC)

    @staticmethod
    def _key(thread: Remark) -> str:
        return thread.id or f"{thread.where} {thread.author} {thread.when}"

    @property
    def opened(self) -> bool:
        """Whether the thread the cursor is on is open."""
        return bool(self.threads) and self._key(self.threads[self.cursor]) in self._open

    def show(self, threads: Sequence[Remark], now: datetime) -> None:
        """List `threads`, in place of the ones listed before."""
        on = self._key(self.threads[self.cursor]) if self.threads else ""
        keys = [self._key(thread) for thread in threads]
        self.threads, self._now = tuple(threads), now
        self.cursor = keys.index(on) if on in keys else min(self.cursor, max(len(keys) - 1, 0))
        self._open &= set(keys)
        for row in self._rows[len(keys) :]:
            row.remove()
        self._rows = self._rows[: len(keys)]
        if more := [ThreadRow() for _ in keys[len(self._rows) :]]:
            self._rows += more
            self.mount(*more)
        self._draw()

    def _draw(self) -> None:
        for i, (thread, row) in enumerate(zip(self.threads, self._rows, strict=True)):
            row.update(pr.thread(thread, self._now, self._key(thread) in self._open))
            row.set_class(i == self.cursor, "-cursor")

    def move(self, by: int) -> bool:
        """Move the cursor up or down a thread. Says whether there was one to move to."""
        if not 0 <= self.cursor + by < len(self.threads):
            return False
        self.cursor += by
        self._draw()
        self._rows[self.cursor].scroll_visible()
        return True

    def toggle(self) -> None:
        """Open the thread the cursor is on, or close it if it's open."""
        if self.threads:
            self._open ^= {self._key(self.threads[self.cursor])}
            self._draw()
            self._rows[self.cursor].scroll_visible()

    def pick(self, row: ThreadRow) -> None:
        """Put the cursor on `row`, and open or close its thread."""
        if row in self._rows:
            self.cursor = self._rows.index(row)
            self.toggle()
