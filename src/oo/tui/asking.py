"""What a Claude Code session puts to you: may it use this tool, or which of these do you want."""

from __future__ import annotations

import json
import time
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from .. import headless, render

# How much of a command, or of what's being written, to show before saying how much more.
SHOWN = 8

ALLOW, ALWAYS, DENY = "allow", "always", "deny"
OWN, DONE, SKIP = "own", "done", "skip"
# Seconds a question is up before a key answers it. One can arrive on the heels of another,
# and the key meant for the first mustn't answer the second unread.
BEAT = 0.4


def _some(text: str, style: str = "") -> list[Text]:
    """The first lines of `text`, indented, and a count of the rest."""
    lines = text.rstrip("\n").split("\n")
    shown = [Text(f"  {line}", style=style) for line in lines[:SHOWN]]
    if len(lines) > SHOWN:
        shown.append(Text(f"  and {len(lines) - SHOWN} more lines", style=render.FAINT))
    return shown


def describe(tool: str, asked: dict[str, Any]) -> Text:
    """What a tool is about to do, in a few lines: the command, the file, or the change to it."""

    def given(key: str) -> str:
        return asked[key] if isinstance(asked.get(key), str) else ""

    if given("command"):
        lines = _some(given("command"))
    elif given("file_path") and (given("old_string") or given("new_string")):
        lines = [Text(f"  {given('file_path')}", style="bold")]
        lines += _some("\n".join(f"- {line}" for line in given("old_string").split("\n")), "red")
        lines += _some("\n".join(f"+ {line}" for line in given("new_string").split("\n")), "green")
    elif given("file_path") and given("content"):
        lines = [Text(f"  {given('file_path')}", style="bold")]
        lines += _some("\n".join(f"+ {line}" for line in given("content").split("\n")), "green")
    elif brief := next(
        (given(k) for k in ("file_path", "path", "url", "query", "pattern") if given(k)), ""
    ):
        lines = [Text(f"  {brief}")]
    else:
        lines = _some(json.dumps(asked, indent=2) if asked else "")
    return Text("\n").join([Text.assemble("Claude wants to use ", (tool, "bold")), *lines])


class Permission(Vertical, can_focus=True):
    """Claude Code wanting your say-so to use a tool: what it would do, and keys to answer with."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", f"say('{ALLOW}')", "Allow"),
        Binding("a", f"say('{ALWAYS}')", "Always allow"),
        Binding("n", f"say('{DENY}')", "Deny"),
    ]

    class Said(Message):
        def __init__(self, asked: headless.Event, how: str):
            super().__init__()
            self.asked = asked
            self.how = how

    def __init__(self, asked: headless.Event):
        super().__init__()
        self.asked = asked
        # The rule that would stop it asking about the likes of this again, if there is one.
        self.standing: tuple[str, str] | None = asked.data.get("always")
        self.since = time.monotonic()

    def compose(self) -> ComposeResult:
        yield Static(describe(self.asked.name, self.asked.data["input"]), classes="what")
        keys = Text.assemble(("y", "bold"), " allow")
        if self.standing:
            keys.append_text(
                Text.assemble("  ·  ", ("a", "bold"), f" always allow {self.standing[1]}")
            )
        keys.append_text(Text.assemble("  ·  ", ("n", "bold"), " deny"))
        yield Static(keys, classes="keys")

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        return bool(self.standing) if parameters == (ALWAYS,) else True

    def action_say(self, how: str) -> None:
        if time.monotonic() - self.since >= BEAT:
            self.post_message(self.Said(self.asked, how))

    def attend(self) -> None:
        self.focus()


class Question(Vertical):
    """Claude asking you something: each question in turn, with its choices to pick from.

    Enter picks the choice the cursor is on. Where several can be picked, Enter ticks them and
    Done moves on. Something else lets you type an answer of your own, and Don't answer says
    so to Claude. Escape never answers anything: it only backs out of typing.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "back", show=False)]

    class Answered(Message):
        """You've answered, with what you chose by each question's text, or declined to."""

        def __init__(self, asked: headless.Event, answers: dict[str, str] | None):
            super().__init__()
            self.asked = asked
            self.answers = answers

    def __init__(self, asked: headless.Event):
        super().__init__()
        self.asked = asked
        questions = asked.data["input"].get("questions")
        self.questions: list[dict[str, Any]] = (
            [q for q in questions if isinstance(q, dict)] if isinstance(questions, list) else []
        )
        self.answers: dict[str, str] = {}
        self.at = 0  # which question is up
        self.ticked: list[str] = []  # what's picked so far, where several can be

    def compose(self) -> ComposeResult:
        yield Static("", classes="what")
        yield OptionList(classes="choices")
        yield Input(placeholder="Type your answer, then Enter", classes="own")

    def on_mount(self) -> None:
        self.query_one(Input).display = False
        self._put()

    @property
    def _question(self) -> dict[str, Any]:
        return self.questions[self.at] if self.at < len(self.questions) else {}

    @property
    def _several(self) -> bool:
        return bool(self._question.get("multiSelect"))

    def _options(self) -> list[dict[str, Any]]:
        options = self._question.get("options")
        return [o for o in options if isinstance(o, dict)] if isinstance(options, list) else []

    def _labels(self) -> list[str]:
        return [str(option.get("label") or "") for option in self._options()]

    def _put(self, cursor: int = 0) -> None:
        """Show the question that's up, and its choices."""
        if not self.questions:
            self.post_message(self.Answered(self.asked, {}))
            return
        question = self._question
        count = f"  {self.at + 1} of {len(self.questions)}" if len(self.questions) > 1 else ""
        head = Text.assemble(
            (str(question.get("header") or "Claude asks"), f"bold {render.ACCENT}"),
            (count, render.FAINT),
            "\n",
            str(question.get("question") or ""),
        )
        self.query_one(".what", Static).update(head)
        choices = self.query_one(OptionList)
        choices.clear_options()
        for i, option in enumerate(self._options()):
            label = str(option.get("label") or "")
            box = ("[x] " if label in self.ticked else "[ ] ") if self._several else ""
            said = Text.assemble(box, (label, "bold"))
            if option.get("description"):
                said.append(f"  {option['description']}", style=render.FAINT)
            choices.add_option(Option(said, id=f"choice-{i}"))
        for extra in (t for t in self.ticked if t not in self._labels()):
            choices.add_option(Option(Text.assemble("[x] ", (extra, "bold")), disabled=True))
        choices.add_option(Option(Text("Something else…", style=render.FAINT), id=OWN))
        if self._several:
            choices.add_option(Option(Text("Done", style="bold"), id=DONE))
        choices.add_option(Option(Text("Don't answer", style=render.FAINT), id=SKIP))
        choices.highlighted = min(cursor, choices.option_count - 1)

    @on(OptionList.OptionSelected)
    def _picked(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        picked = event.option.id or ""
        if picked == SKIP:
            self.post_message(self.Answered(self.asked, None))
        elif picked == OWN:
            own = self.query_one(Input)
            own.display = True
            own.focus()
        elif picked == DONE:
            self._answer(", ".join(self.ticked))
        elif picked.startswith("choice-"):
            label = self._labels()[int(picked.removeprefix("choice-"))]
            if not self._several:
                self._answer(label)
            else:
                # Tick it, or untick it, and stay where the cursor is.
                if label in self.ticked:
                    self.ticked.remove(label)
                else:
                    self.ticked.append(label)
                self._put(event.option_index)

    @on(Input.Submitted)
    def _typed(self, event: Input.Submitted) -> None:
        event.stop()
        said = event.value.strip()
        own = self.query_one(Input)
        own.value, own.display = "", False
        self.attend()
        if not said:
            return
        if self._several:
            self.ticked.append(said)
            # On to Done, which is the likely next thing, and never onto Don't answer.
            choices = self.query_one(OptionList)
            self._put(choices.option_count)
            choices.highlighted = choices.get_option_index(DONE)
        else:
            self._answer(said)

    def _answer(self, said: str) -> None:
        """Take `said` as the answer to the question that's up, and move on to the next."""
        self.answers[str(self._question.get("question") or "")] = said
        self.at += 1
        self.ticked = []
        if self.at < len(self.questions):
            self._put()
        else:
            self.post_message(self.Answered(self.asked, self.answers))

    def action_back(self) -> None:
        """Back out of typing an answer of your own, to the choices."""
        own = self.query_one(Input)
        if not own.display:
            raise SkipAction()  # nothing to back out of here: Escape is someone else's
        own.value, own.display = "", False
        self.attend()

    def attend(self) -> None:
        self.query_one(OptionList).focus()
