"""Writing a prompt or a swarm for your library, or changing one that's there.

A prompt is its words. A swarm is put together from its parts: the job, the agents and what
each is for, and what to make of their answers.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace
from itertools import combinations
from pathlib import Path
from typing import Any, ClassVar

from rich.text import Text
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Label, OptionList, Select, Static, TextArea
from textual.widgets.option_list import Option
from textual.widgets.text_area import Selection

from .. import prompts, render
from ..prompts import (
    BACKGROUND,
    BLANK,
    CHECKS,
    COPY,
    DESKTOP,
    EFFORT,
    EFFORTS,
    KNOWN,
    MAX_COPIES,
    MODEL,
    MODELS,
    RUN,
    THREADS,
    TICKET,
    Agent,
    Draft,
    Prompt,
    Unusable,
)
from . import footer
from .modals import ConfirmScreen

# Where something can be sent, as the choice reads for a prompt, and for a swarm.
WHERE = {
    BACKGROUND: (
        "The background: oo runs it, and keeps what it says",
        "The background: oo runs every agent, and keeps what they say",
    ),
    RUN: (
        "A Claude Code session in the environment",
        "One Claude Code session, which runs them as its subagents",
    ),
    DESKTOP: (
        "The Claude app, typed in for you to send",
        "The Claude app, as one prompt that sets the swarm out",
    ),
    COPY: ("Your clipboard", "Your clipboard"),
}
# And in a few words, as it's said of one that's there.
SENT = {
    BACKGROUND: "the background",
    RUN: "a Claude Code session",
    DESKTOP: "the Claude app",
    COPY: "your clipboard",
}
# The keys in an environment's overview that something can be on: the key itself, and what
# that's for, which oo fills the blank of that name in with.
KEYED = {
    THREADS: ("a", "its pull request's unresolved review threads"),
    CHECKS: ("f", "its pull request's failed checks"),
    TICKET: ("v", "the ticket its branch is named for"),
}
# The choice of them, as it reads, by what a file's `keys:` line would say. None is a choice,
# and so is any of them together.
NO_KEY = "none"
ALONE = {
    THREADS: "a in an environment's overview: its unresolved threads go in {{threads}}",
    CHECKS: "f in an environment's overview: its failed checks go in {{checks}}",
    TICKET: "v in an environment's overview: its ticket goes in {{ticket}}",
}


def _together(keys: tuple[str, ...]) -> str:
    letters = [KEYED[key][0] for key in keys]
    blanks = [f"{{{{{key}}}}}" for key in keys]
    named = f"{', '.join(blanks[:-1])} and {blanks[-1]}"
    both = "Both" if len(keys) == 2 else "All of"
    return (
        f"{both} {', '.join(letters[:-1])} and {letters[-1]} in an environment's overview: {named}"
    )


ON_KEYS = {
    NO_KEY: "None",
    **{
        ", ".join(keys): ALONE[keys[0]] if len(keys) == 1 else _together(keys)
        for size in range(1, len(KEYED) + 1)
        for keys in combinations(KEYED, size)
    },
}
# What a new blank is called until you type over it.
NAME = "name"


def tilde(path: Path) -> str:
    try:
        return f"~/{path.relative_to(Path.home())}"
    except ValueError:
        return str(path)


def described(prompt: Prompt, settings: bool = True) -> Text:
    """What oo makes of a prompt or swarm: its agents, and its blanks.

    An agent that runs on a model or at an effort of its own has that after its name. With
    `settings`, where it's sent, what runs it and at what effort are said too.
    """
    said = Text()
    if prompt.agents:
        agents = "1 agent" if prompt.count == 1 else f"{prompt.count} agents"
        said.append(f"A swarm of {agents}", style="bold")
        swarms = prompt.model or MODEL, prompt.effort or EFFORT
        names = (
            " ".join(
                part
                for part in (a.name, f"x{a.copies}" * (a.copies > 1), a.unlike(*swarms).own)
                if part
            )
            for a in prompt.agents
        )
        said.append(f": {', '.join(names)}.")
        if prompt.then:
            said.append(" Then one more session is given their answers.")
        else:
            said.append(" Their answers go in a report.")
    else:
        said.append("A prompt", style="bold")
        said.append(".")
    if blanks := prompt.blanks:
        said.append(" Blanks: ")
        for i, blank in enumerate(blanks):
            said.append(", " if i else "")
            said.append(blank.name, style=render.ACCENT)
            said.append(f"={blank.default}" if blank.default else "")
        said.append(".")
        if known := [b.name for b in blanks if b.name in KNOWN and not b.default]:
            said.append(f" oo fills in {' and '.join(known)} from the environment.")
    if settings:
        level = prompts.effort(prompt.effort or EFFORT)
        model = (prompt.model or MODEL).title()
        said.append(f" Sent to {SENT[prompt.goes()]}, on {model} at {level} effort.")
    if settings and prompt.args:
        said.append(f" Claude Code is also given {prompt.args}.")
    if settings:
        blanks = {blank.name for blank in prompt.blanks}
        for told in (True, False):
            if keys := [key for key in prompt.keys if (key in blanks) == told]:
                said.append(" ").append_text(keyed(keys, told))
    return said


def keyed(keys: Iterable[str], told: bool) -> Text:
    """What being on `keys` in an environment's overview means for a prompt or swarm.

    `told` is whether it has the blank each key is for. One without is told nothing of what
    the key is about, which is a warning.
    """
    parts = []
    for name in keys:
        key, about = KEYED[name]
        said = Text("On ").append(key, style="bold").append(" in an environment's overview, ")
        said.append(f"{'with' if told else 'but not told'} {about}")
        said.append(" in " if told else " until it has a ")
        said.append(f"{{{{{name}}}}}", style=render.ACCENT if told else "bold")
        parts.append(said.append("." if told else " blank."))
    return Text(" ", style="" if told else render.AMBER).join(parts)


class _Write(ModalScreen[Prompt | None]):
    """What writing a prompt and writing a swarm have in common.

    Where it's kept, what it says of itself, where it's sent, what runs it and at what
    effort, and which key it's on, over whatever it asks. Gives back what was saved, or None
    if you left without saving.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+s", "save", show=False, priority=True),
        Binding("ctrl+f", "blank", show=False, priority=True),
        Binding("ctrl+t", "its_blank", show=False, priority=True),
        Binding("ctrl+o", "more", show=False, priority=True),
        Binding("escape", "cancel", show=False),
    ]
    # Whether it's a swarm being written, and what else its keys do.
    SWARM: ClassVar[bool] = False
    KEYS: ClassVar[list[footer.Key]] = []

    def __init__(self, folder: Path, draft: Draft, was: Path | None = None, heading: str = ""):
        """`was` is the file being changed, if `draft` is one that's already in `folder`."""
        super().__init__()
        self.folder = folder
        self.first = draft
        self.was = was
        self.heading = heading
        self._began: Any = None  # how it stood when it opened, to tell if it has changed

    def compose(self) -> ComposeResult:
        first = self.first
        sends = [(said[self.SWARM], where) for where, said in WHERE.items()]
        with Vertical(classes="box wide write"):
            yield Label(self.heading, classes="title", markup=False)
            with Horizontal(classes="row"):
                yield Label("Name", classes="name")
                yield Input(
                    first.name,
                    id="name",
                    placeholder="like review/pr: a / puts it in a folder",
                    compact=True,
                )
            with Horizontal(classes="row"):
                yield Label("Title", classes="name")
                yield Input(
                    first.title,
                    id="title",
                    placeholder="optional: what it's called in the list, if not its name",
                    compact=True,
                )
            with Horizontal(classes="row"):
                yield Label("About", classes="name")
                yield Input(
                    first.description,
                    id="description",
                    placeholder="optional: a few words on it, shown beside it in the list",
                    compact=True,
                )
            with Horizontal(classes="row"):
                yield Label("Sends to", classes="name")
                yield Select[str](
                    sends,
                    value=first.send or Select.NULL,
                    prompt="Choose where it's sent",
                    id="send",
                    compact=True,
                )
            # On a line of their own: where it's sent takes a line to say.
            with Horizontal(classes="row"):
                yield Label("Model", classes="name")
                yield Select[str](
                    [(model.title(), model) for model in MODELS],
                    value=first.model or MODEL,
                    allow_blank=False,
                    id="model",
                    compact=True,
                )
                yield Label("Effort", classes="name also")
                yield Select[str](
                    [(prompts.effort(level).capitalize(), level) for level in EFFORTS],
                    value=first.effort or EFFORT,
                    allow_blank=False,
                    id="effort",
                    compact=True,
                )
            with Horizontal(classes="row"):
                yield Label("Hotkey", classes="name")
                yield Select[str](
                    [(said, keys) for keys, said in ON_KEYS.items()],
                    value=", ".join(key for key in prompts.KEYS if key in first.keys) or NO_KEY,
                    allow_blank=False,
                    id="keys",
                    compact=True,
                )
            with Horizontal(classes="row", id="more"):
                yield Label("Arguments", classes="name")
                yield Input(
                    first.args,
                    id="args",
                    placeholder="more for Claude Code to run it with, like --permission-mode plan",
                    compact=True,
                )
            yield from self.asks()
            yield Static("", id="reads")
            yield Static("", id="missing")
            yield Static("", id="problem")
            with Horizontal(classes="buttons"):
                yield Button("Save", variant="primary", id="save")
                yield Button("Cancel", id="cancel")
            yield Static("", classes="keys")

    def asks(self) -> Iterator[Widget]:
        """The part of the screen for what it asks."""
        raise NotImplementedError

    def text(self) -> str:
        """What it asks, as its file would say it. Raises Unusable if a file couldn't."""
        raise NotImplementedError

    def stands(self) -> Any:
        """Everything on the screen that's yours to change, to compare with how it began."""
        raise NotImplementedError

    def on_mount(self) -> None:
        # More arguments are out of the way unless it has some.
        self.query_one("#more").display = bool(self.first.args)
        # Somewhere new wants a name first. Something that's there is opened to be changed.
        (self.query_one("#name") if self.was is None else self.query(TextArea).first()).focus()
        self._read()
        self._began = self.stands()

    def on_resize(self) -> None:
        self._keys()

    def _keys(self) -> None:
        more = None if self.query_one("#more").display else ("ctrl+o", "arguments")
        # The blank its key is for comes first while it's missing: without it, the key is
        # of little use.
        its = [("ctrl+t", f"add {{{{{name}}}}}") for name in self.missing()[:1]]
        keys = [("ctrl+s", "save"), *its, *self.KEYS, more, ("esc", "cancel")]
        width = min(self.size.width * 95 // 100, 110) - 6
        self.query_one(".keys", Static).update(footer.line(keys, width))

    def settings(self) -> dict[str, str]:
        """What it says of itself, as it stands on the screen."""
        sends = self.query_one("#send", Select)
        return {
            "name": self.query_one("#name", Input).value.strip(),
            "title": self.query_one("#title", Input).value.strip(),
            "description": self.query_one("#description", Input).value.strip(),
            "send": "" if sends.is_blank() else str(sends.value),
            "model": str(self.query_one("#model", Select).value),
            "effort": str(self.query_one("#effort", Select).value),
            "args": self.query_one("#args", Input).value.strip(),
            "keys": ", ".join(prompts.keys(str(self.query_one("#keys", Select).value))),
        }

    def draft(self) -> Draft:
        """It as it stands on the screen. Raises Unusable if what it asks can't be said."""
        settings = self.settings()
        keys = prompts.keys(settings.pop("keys"))
        return Draft(**settings, keys=keys, body=self.text(), other=self.first.other)

    @on(Input.Changed)
    @on(TextArea.Changed)
    @on(Select.Changed)
    def _read(self) -> None:
        """Say where it would be kept, and what oo makes of it as it stands."""
        said = Text()
        try:
            name, suffix = prompts.place(self.settings()["name"])
        except Unusable:
            name, suffix = "", ".md"
        path = self.folder / f"{name}{suffix}"
        if name:
            said.append(f"Kept as {tilde(path)}. ", style=render.FAINT)
        said.append_text(self.makes(name, path))
        # The key it's on, and on a line of its own, any blank that key is for and it lacks.
        missing = self.missing()
        if told := [key for key in self.keys() if key not in missing]:
            said.append(" ").append_text(keyed(told, True))
        self.query_one("#reads", Static).update(said)
        warning = self.query_one("#missing", Static)
        warning.display = bool(missing)
        warning.update(keyed(missing, False))
        self.query_one("#problem", Static).update("")
        self._keys()

    def keys(self) -> tuple[str, ...]:
        """The keys in an environment's overview that it's on, as the screen stands."""
        return prompts.keys(self.settings()["keys"])

    def written(self) -> str:
        """Everything it asks, as it stands on the screen, whether or not a file could say it."""
        return "\n".join(area.text for area in self.query(TextArea))

    def missing(self) -> list[str]:
        """The keys it's on whose blank is nowhere in what it asks."""
        blanks = {match[1] for match in BLANK.finditer(self.written())}
        return [key for key in self.keys() if key not in blanks]

    def makes(self, name: str, path: Path) -> Text:
        """What oo makes of what it asks, as it stands."""
        try:
            asked = self.text()
        except Unusable:
            return Text()
        if not asked.strip():
            return Text()
        return described(prompts.parse(asked, name, path), settings=False)

    @on(Input.Submitted)
    def _next(self) -> None:
        self.focus_next()

    def action_blank(self) -> None:
        """A blank where the cursor is, in whichever of its texts the cursor is in."""
        area = self.focused if isinstance(self.focused, TextArea) else self.query(TextArea).first()
        row, column = area.cursor_location
        area.insert("{{" + NAME + "}}", (row, column))
        # Its name is picked out, to type over.
        area.selection = Selection((row, column + 2), (row, column + 2 + len(NAME)))
        area.focus()

    def action_its_blank(self) -> None:
        """The blank that the key it's on is for, where the cursor is, if it hasn't one."""
        missing = self.missing()
        if not missing:
            self.app.bell()
            return
        area = self.focused if isinstance(self.focused, TextArea) else self.query(TextArea).first()
        area.insert(f"{{{{{missing[0]}}}}}")
        area.focus()

    def action_more(self) -> None:
        """Bring out the arguments for Claude Code, which are out of the way until wanted."""
        self.query_one("#more").display = True
        self.query_one("#args", Input).focus()
        self._keys()

    @on(Button.Pressed, "#save")
    def action_save(self) -> None:
        try:
            draft = self.draft()
            prompts.place(draft.name)
            if not draft.send:
                raise Unusable("Choose where it's sent.")
            saved = prompts.save(draft, self.folder, self.was)
        except Unusable as e:
            self.query_one("#problem", Static).update(str(e))
            return
        self.dismiss(saved)

    @on(Button.Pressed, "#cancel")
    def action_cancel(self) -> None:
        if self.stands() == self._began:
            self.dismiss(None)
            return

        def answered(yes: bool | None) -> None:
            if yes:
                self.dismiss(None)

        self.app.push_screen(
            ConfirmScreen(
                "Leave without saving it?", "What you've written here would be lost.", yes="Leave"
            ),
            answered,
        )


class PromptScreen(_Write):
    """A prompt to write: what it says of itself, over its words."""

    KEYS: ClassVar[list[footer.Key]] = [("ctrl+f", "add a blank"), ("tab", "next field")]

    def __init__(self, folder: Path, draft: Draft, was: Path | None = None, heading: str = ""):
        super().__init__(folder, draft, was, heading or "A new prompt")

    def asks(self) -> Iterator[Widget]:
        area = TextArea(
            self.first.body,
            id="text",
            compact=True,
            placeholder="What to ask Claude. A blank like {{focus}} is filled in each time "
            "it's used.",
        )
        area.border_title = "What it asks"
        yield area

    def text(self) -> str:
        return self.query_one("#text", TextArea).text

    def stands(self) -> Any:
        return self.settings(), self.text()


class SwarmScreen(_Write):
    """A swarm to put together: the job, its agents and what each is for, and what's then."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+g", "agent", show=False, priority=True),
        Binding("ctrl+r", "remove", show=False, priority=True),
    ]
    SWARM = True
    KEYS: ClassVar[list[footer.Key]] = [
        ("ctrl+g", "add an agent"),
        ("ctrl+r", "remove this one"),
        ("ctrl+f", "add a blank"),
    ]

    def __init__(self, folder: Path, draft: Draft, was: Path | None = None, heading: str = ""):
        super().__init__(folder, draft, was, heading or "A new swarm")
        written = prompts.parse(draft.text, draft.name, folder / "swarm.md")
        self.job, self.then = written.preamble, written.then
        # A new one starts with an agent to say something about. Each has a model and an
        # effort only where they're its own: one that's the same as the swarm's goes where
        # the swarm's goes.
        swarms = draft.model or MODEL, draft.effort or EFFORT
        self.agents = [agent.unlike(*swarms) for agent in written.agents] or [Agent("agent 1", "")]
        self.at = 0  # which of them is being written

    def asks(self) -> Iterator[Widget]:
        job = TextArea(
            self.job,
            id="job",
            compact=True,
            placeholder="What it's all for, and anything every agent should know. Each of "
            "them is told this first.",
        )
        job.border_title = "The job"
        yield job
        with Horizontal(id="crew") as crew:
            crew.border_title = "The agents, and what each is for"
            yield OptionList(id="agents")
            with Vertical(id="agent"):
                with Horizontal(classes="row"):
                    yield Label("Called", classes="name")
                    yield Input(id="agent-name", placeholder="its name", compact=True)
                    yield Label("How many", classes="name also")
                    yield Input(id="agent-copies", type="integer", max_length=2, compact=True)
                with Horizontal(classes="row"):
                    yield Label("Model", classes="name")
                    yield Select[str](
                        [(model.title(), model) for model in MODELS],
                        allow_blank=False,
                        id="agent-model",
                        compact=True,
                    )
                    yield Label("Effort", classes="name also")
                    yield Select[str](
                        [(prompts.effort(level).capitalize(), level) for level in EFFORTS],
                        allow_blank=False,
                        id="agent-effort",
                        compact=True,
                    )
                    yield Label("", id="agent-own")
                yield TextArea(
                    id="agent-body",
                    compact=True,
                    placeholder="What this one is for: its part of the job.",
                )
        then = TextArea(
            self.then,
            id="then",
            compact=True,
            placeholder="Optional: what one more session should make of their answers, like "
            "merging them into one list. Left empty, you get what each one said.",
        )
        then.border_title = "Once they've all answered"
        yield then

    def on_mount(self) -> None:
        self._list()
        super().on_mount()

    def _label(self, agent: Agent) -> Text:
        label = Text(agent.name or "unnamed", no_wrap=True, overflow="ellipsis")
        label.stylize("" if agent.name else render.FAINT)
        if agent.copies > 1:
            label.append(f"  x{agent.copies}", style=render.ACCENT)
        if agent.own:
            # In as few words as will do: there's little room beside its name.
            level = f"{prompts.effort(agent.effort)} effort" if agent.effort else ""
            its = " · ".join(part for part in (agent.model.title(), level) if part)
            label.append(f"  {its}", style=render.ACCENT)
        if first := next(iter(agent.body.strip().splitlines()), ""):
            label.append(f"  {first}", style=render.FAINT)
        return label

    def _list(self) -> None:
        """List the agents, with the cursor on the one being written."""
        listed = self.query_one("#agents", OptionList)
        listed.clear_options()
        listed.add_options([Option(self._label(agent)) for agent in self.agents])
        listed.highlighted = self.at
        self._show()

    def _show(self) -> None:
        """Put the agent being written in the fields beside the list."""
        agent = self.agents[self.at]
        self.query_one("#agent-name", Input).value = agent.name
        self.query_one("#agent-copies", Input).value = str(agent.copies)
        self.query_one("#agent-body", TextArea).load_text(agent.body)
        self._runs()

    def _swarms(self) -> tuple[str, str]:
        """The model that runs the swarm, and the effort that puts in, as they stand."""
        return (
            str(self.query_one("#model", Select).value),
            str(self.query_one("#effort", Select).value),
        )

    def _runs(self) -> None:
        """Show what runs the agent being written: its own, or else the swarm's."""
        agent = self.agents[self.at]
        model, effort = self._swarms()
        self.query_one("#agent-model", Select).value = agent.model or model
        self.query_one("#agent-effort", Select).value = agent.effort or effort
        self.query_one("#agent-own", Label).update("its own" if agent.own else "the swarm's")

    @on(Select.Changed, "#model")
    @on(Select.Changed, "#effort")
    def _follow(self) -> None:
        """Have each agent that runs on what the swarm does go where the swarm has gone."""
        self.agents = [agent.unlike(*self._swarms()) for agent in self.agents]
        listed = self.query_one("#agents", OptionList)
        for i, agent in enumerate(self.agents[: listed.option_count]):
            listed.replace_option_prompt_at_index(i, self._label(agent))
        self._runs()

    @on(OptionList.OptionHighlighted, "#agents")
    def _chose(self, event: OptionList.OptionHighlighted) -> None:
        if event.option_index != self.at:
            self.at = event.option_index
            self._show()

    @on(Input.Changed, "#agent-name")
    @on(Input.Changed, "#agent-copies")
    @on(TextArea.Changed, "#agent-body")
    @on(Select.Changed, "#agent-model")
    @on(Select.Changed, "#agent-effort")
    def _keep(self) -> None:
        """Take what the fields say for the agent being written, and show it in the list.

        A model or an effort that's the swarm's isn't the agent's own.
        """
        copies = self.query_one("#agent-copies", Input).value
        self.agents[self.at] = Agent(
            name=self.query_one("#agent-name", Input).value.strip(),
            body=self.query_one("#agent-body", TextArea).text,
            copies=max(1, min(int(copies), MAX_COPIES)) if copies.isdigit() else 1,
            model=str(self.query_one("#agent-model", Select).value),
            effort=str(self.query_one("#agent-effort", Select).value),
        ).unlike(*self._swarms())
        listed = self.query_one("#agents", OptionList)
        if self.at < listed.option_count:
            listed.replace_option_prompt_at_index(self.at, self._label(self.agents[self.at]))
        self._runs()

    def action_agent(self) -> None:
        """Another agent, after the ones there are, with the cursor on its name."""
        taken = {agent.name for agent in self.agents}
        number = next(n for n in range(len(taken) + 1, 0, -1) if f"agent {n}" not in taken)
        self.agents.append(Agent(f"agent {number}", ""))
        self.at = len(self.agents) - 1
        self._list()
        name = self.query_one("#agent-name", Input)
        name.focus()
        name.action_select_all()

    def action_remove(self) -> None:
        """Take out the agent being written. The last one stays: a swarm needs an agent."""
        if len(self.agents) == 1:
            self.app.bell()
            return
        del self.agents[self.at]
        self.at = min(self.at, len(self.agents) - 1)
        self._list()
        self._read()

    def written(self) -> str:
        # The fields only have the agent being written: the rest are as they were left.
        return "\n".join([super().written(), *(agent.body for agent in self.agents)])

    def text(self) -> str:
        job = self.query_one("#job", TextArea).text
        agents = [agent.unlike(*self._swarms()) for agent in self.agents]
        return prompts.swarm(job, agents, self.query_one("#then", TextArea).text)

    def makes(self, name: str, path: Path) -> Text:
        """The agents that have something to do so far, and the blanks in all of it."""
        model, effort = self._swarms()
        ready = [
            agent.unlike(model, effort)
            for agent in self.agents
            if agent.name and agent.body.strip()
        ]
        try:
            asked = prompts.swarm(
                self.query_one("#job", TextArea).text,
                ready,
                self.query_one("#then", TextArea).text,
            )
        except Unusable:
            return Text()
        made = replace(prompts.parse(asked, name, path), model=model, effort=effort)
        return described(made, settings=False)

    def stands(self) -> Any:
        texts = [self.query_one(f"#{each}", TextArea).text for each in ("job", "then")]
        return self.settings(), texts, [replace(agent) for agent in self.agents]
