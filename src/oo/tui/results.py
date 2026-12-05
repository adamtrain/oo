"""What oo has run in the background for you, and what came of each."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from rich.console import Group
from rich.markdown import Markdown
from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Label, OptionList, Static
from textual.widgets.option_list import Option

from .. import render, store
from ..store import CUT, DONE, FAILED, WORKING, Ran
from . import clipboard, footer

# What marks each in the list, by how it stands.
MARKS = {
    WORKING: ("»", render.ACCENT),
    DONE: ("✓", render.GREEN),
    FAILED: ("✕", render.ERROR),
    CUT: ("-", render.FAINT),
}


def standing(ran: Ran) -> str:
    """How something run in the background stands, in a few words."""
    agents = "" if ran.agents == 1 else f"{ran.agents} agents · "
    if ran.state == WORKING:
        return f"{agents}still working, since {render.ago(ran.when)}"
    how = {
        DONE: "finished",
        FAILED: "couldn't finish",
        CUT: "cut short when oo closed or shut down",
    }
    return f"{agents}{how.get(ran.state, ran.state)} {render.ago(ran.when)}"


def _there(ran: Ran) -> bool:
    return bool(ran.kept) and Path(ran.kept).is_dir()


def kept(ran: Ran) -> str:
    """Where its evidence is, how many files it has, or what became of it, in a few words."""
    if _there(ran):
        files = sum(1 for each in Path(ran.kept).rglob("*") if each.is_file())
        return f"{files} file{'' if files == 1 else 's'} in {ran.kept}"
    if ran.kept:
        return f"was in {ran.kept}, which is gone"
    if ran.evidence and ran.state == WORKING:
        return f"oo copies {ran.evidence} here once it's done"
    return ""


def reveal(folder: Path) -> bool:
    """Open `folder` in the file manager. Says whether that worked."""
    if sys.platform == "win32":
        try:
            os.startfile(folder)
        except OSError:
            return False
        return True
    opener = shutil.which("open" if sys.platform == "darwin" else "xdg-open")
    if not opener:
        return False
    return not subprocess.run([opener, str(folder)], capture_output=True).returncode


class ResultsScreen(ModalScreen[Ran | None]):
    """Everything sent to the background, newest first, with what each came to beside it.

    Gives back the one to go and look at in its environment, if you ask to.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("escape", "cancel", show=False),
        Binding("u", "copy", show=False),
        Binding("o", "evidence", show=False),
        Binding("d", "forget", show=False),
    ]
    AUTO_FOCUS = "#names"

    def __init__(self, ran: list[Ran], reachable: Callable[[Ran], bool]):
        """`ran` is the list's own, and `reachable` says whether one still has a tab to go to."""
        super().__init__()
        self.ran = ran
        self.reachable = reachable

    def compose(self) -> ComposeResult:
        with Vertical(classes="box wide"):
            yield Label("In the background", classes="title")
            with Vertical(id="none"):
                yield Static("Nothing has been sent to the background yet", classes="headline")
                yield Static(
                    "A prompt or a swarm that's sent there from your library is run by oo "
                    "while you get on with something else. What it comes to is kept here.",
                    markup=False,
                )
            with Horizontal(id="shelves"):
                yield OptionList(id="names")
                with VerticalScroll(id="preview"):
                    yield Static("", id="facts")
                    yield Static("", id="body")
            yield Static("", classes="keys")

    def on_mount(self) -> None:
        self.relist()

    def on_resize(self) -> None:
        self._keys()

    def relist(self) -> None:
        """Show them as they stand now, with the cursor on the one it was on."""
        was = self._highlighted()
        names = self.query_one("#names", OptionList)
        names.clear_options()
        self.query_one("#none").display = not self.ran
        self.query_one("#shelves").display = bool(self.ran)
        shown = list(reversed(self.ran))
        for ran in shown:
            mark, style = MARKS.get(ran.state, MARKS[CUT])
            label = Text(no_wrap=True, overflow="ellipsis")
            label.append(f"{mark} ", style).append(ran.title).append(f"  {ran.env}", render.FAINT)
            names.add_option(Option(label))
        if shown:
            names.highlighted = shown.index(was) if was in shown else 0
        self._keys()

    def _highlighted(self) -> Ran | None:
        at = self.query_one("#names", OptionList).highlighted
        shown = list(reversed(self.ran))
        return shown[at] if at is not None and at < len(shown) else None

    @on(OptionList.OptionHighlighted)
    def _preview(self) -> None:
        if ran := self._highlighted():
            facts = Text(f"{ran.title} on {ran.env}\n", style="bold")
            facts.append(standing(ran), style=render.FAINT)
            if evidence := kept(ran):
                facts.append("\nEvidence ", style=render.FAINT).append(evidence)
            self.query_one("#facts", Static).update(facts)
            said = Markdown(ran.result) if ran.state == DONE else Text(ran.result)
            self.query_one("#body", Static).update(Group(said) if ran.result else "")
        self._keys()

    def _keys(self) -> None:
        ran = self._highlighted()
        keys = [
            ("enter", "go to it") if ran and self.reachable(ran) else None,
            ("u", "copy what it said") if ran and ran.result else None,
            ("o", "open its evidence") if ran and _there(ran) else None,
            ("d", "forget it") if ran and ran.state != WORKING else None,
            ("esc", "close"),
        ]
        width = min(self.size.width * 95 // 100, 110) - 6
        self.query_one(".keys", Static).update(footer.line(keys, width))

    @on(OptionList.OptionSelected)
    def _go(self) -> None:
        if (ran := self._highlighted()) and self.reachable(ran):
            self.dismiss(ran)
        else:
            self.app.bell()

    def action_copy(self) -> None:
        if (ran := self._highlighted()) and ran.result:
            clipboard.copy(self.app, ran.result)
            self.app.notify("Copied what it said to your clipboard.", markup=False)
        else:
            self.app.bell()

    def action_evidence(self) -> None:
        """Open the folder oo copied the evidence of the one under the cursor to."""
        ran = self._highlighted()
        if ran is None or not _there(ran):
            self.app.bell()
            return
        if not reveal(Path(ran.kept)):
            self.app.notify(f"Its evidence is in {ran.kept}.", markup=False)

    def action_forget(self) -> None:
        """Drop the one under the cursor from the list. One that's still working stays."""
        ran = self._highlighted()
        if ran is None or ran.state == WORKING:
            self.app.bell()
            return
        self.ran.remove(ran)
        store.save_ran(self.ran)
        self.relist()

    def action_cancel(self) -> None:
        self.dismiss(None)
