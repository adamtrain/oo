"""Your library: a folder of .md and .txt files, each a prompt, or a task for several agents.

Either can have blanks to fill in each time it's used.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from .envs import Env
from .github import BranchStatus

PROMPTS_VAR = "OO_PROMPTS"
SUFFIXES = (".md", ".txt")

# A blank to fill in: {{name}}, or {{name=what it starts as}}. Names are plain words, so the
# likes of ${{ github.ref }} are left alone.
BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*(?:=\s*([^{}]*?)\s*)?\}\}")
# A file can open with a few `key: value` lines between two lines of dashes.
FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)
# What makes a file a task: a `## agent: name` heading over each agent's prompt, with `x3` after
# the name for three of them, and perhaps a `## then` over what to do with their answers.
SECTION = re.compile(r"^##[ \t]+(?:agent[ \t]*:[ \t]*(.*?)|(then))[ \t]*$", re.I | re.MULTILINE)
COPIES = re.compile(r"^(.*?)\s+x\s*(\d+)$", re.I)
# More agents than this from one heading is surely a slip of the keyboard.
MAX_COPIES = 20


def folder() -> Path:
    """Where your prompts live: $OO_PROMPTS, or else oo's folder among your data files."""
    if chosen := os.environ.get(PROMPTS_VAR, "").strip():
        return Path(chosen).expanduser()
    data = os.environ.get("XDG_DATA_HOME", "").strip()
    return (Path(data).expanduser() if data else Path.home() / ".local" / "share") / "oo"


@dataclass(frozen=True, slots=True)
class Blank:
    name: str
    default: str = ""


@dataclass(frozen=True, slots=True)
class Agent:
    """One agent in a task: what to call it, what to ask it, and how many of it to run."""

    name: str
    body: str
    copies: int = 1


@dataclass(frozen=True, slots=True)
class Run:
    """A prompt or task with its blanks filled in: who to start, and what to do afterwards."""

    title: str
    agents: tuple[tuple[str, str], ...]  # each one's name, and its prompt
    then: str = ""  # what to ask of one more session, given what they all said

    @property
    def alone(self) -> bool:
        """Whether it's just the one agent, with nothing to do afterwards: a plain prompt."""
        return len(self.agents) == 1 and not self.then

    @property
    def orchestration(self) -> str:
        """It all as one prompt, for a single session of Claude Code to carry out.

        A task becomes instructions to run its agents as subagents, all at once, and then do
        what follows `## then`, or failing that report what each one said.
        """
        if self.alone:
            return self.agents[0][1]
        agents = "\n\n".join(f"## agent: {name}\n\n{asked}" for name, asked in self.agents)
        after = self.then or "Tell me what each agent said, under its name."
        return (
            f"Use subagents for this. Start all {len(self.agents)} of the agents below at "
            "once, each as a subagent of its own, giving each exactly the prompt under its "
            "name. Wait for every one of them to finish.\n\n"
            f"{agents}\n\n"
            f"## once they have all finished\n\n{after}"
        )

    @property
    def text(self) -> str:
        """It all as one piece of text, to copy."""
        if self.alone:
            return self.agents[0][1]
        parts = [f"## agent: {name}\n\n{asked}" for name, asked in self.agents]
        return "\n\n".join([*parts, *([f"## then\n\n{self.then}"] if self.then else [])])


@dataclass(frozen=True, slots=True)
class Prompt:
    name: str  # its path in the library without the suffix, e.g. `review/pr`
    title: str
    description: str
    body: str
    path: Path
    # A task's agents, the text above them that each one's prompt starts with, and what
    # follows `## then`. A plain prompt has none of these.
    agents: tuple[Agent, ...] = ()
    preamble: str = ""
    then: str = ""

    @property
    def count(self) -> int:
        """How many agents it starts."""
        return sum(agent.copies for agent in self.agents) or 1

    @property
    def blanks(self) -> list[Blank]:
        """Each blank in the body once, in the order they come up.

        The first one to give a blank something to start as decides it for all of them.
        """
        found: dict[str, str] = {}
        for match in BLANK.finditer(self.body):
            name, default = match[1], match[2] or ""
            if name not in found or (default and not found[name]):
                found[name] = default
        return [Blank(name, default) for name, default in found.items()]

    def fill(self, values: dict[str, str], text: str | None = None) -> str:
        """The body with its blanks filled in from `values`, or with what they start as.

        Give `text` to fill in some part of the body instead.
        """
        defaults = {blank.name: blank.default for blank in self.blanks}
        asked = self.body if text is None else text
        return BLANK.sub(lambda m: values.get(m[1]) or defaults[m[1]], asked)

    def run(self, values: dict[str, str]) -> Run:
        """What to start, with the blanks filled in: one agent for a prompt, or a task's lot."""
        if not self.agents:
            return Run(self.title, ((self.title, self.fill(values)),))
        agents = []
        for agent in self.agents:
            asked = "\n\n".join(part for part in (self.preamble, agent.body) if part)
            for i in range(agent.copies):
                name = agent.name if agent.copies == 1 else f"{agent.name} {i + 1}"
                agents.append((name, self.fill(values, asked)))
        return Run(self.title, tuple(agents), self.fill(values, self.then))


def parse(text: str, name: str, path: Path) -> Prompt:
    """A prompt from a file's text. Its title is `title:` up top, its first heading, or its name."""
    settings: dict[str, str] = {}
    if front := FRONT_MATTER.match(text):
        for line in front[1].splitlines():
            key, colon, value = line.partition(":")
            if colon and key.strip():
                settings[key.strip().lower()] = value.strip().strip("\"'")
        text = text[front.end() :]
    body = text.strip()
    heading = HEADING.search(body) if path.suffix == ".md" else None
    title = settings.get("title") or (heading[1] if heading else "") or name
    agents, preamble, then = _sections(body)
    return Prompt(
        name=name,
        title=title,
        description=settings.get("description", ""),
        body=body,
        path=path,
        agents=agents,
        preamble=preamble,
        then=then,
    )


def _sections(body: str) -> tuple[tuple[Agent, ...], str, str]:
    """A task's agents, what comes above them, and what follows `## then`.

    A body with no `## agent:` heading isn't a task, and has none of them.
    """
    found = list(SECTION.finditer(body))
    if all(match[2] for match in found):
        return (), "", ""
    agents, then = [], ""
    for match, after in zip(found, [*found[1:], None], strict=True):
        text = body[match.end() : after.start() if after else len(body)].strip()
        if match[2]:
            then = text
        elif text:
            name, copies = match[1].strip(), 1
            if counted := COPIES.match(name):
                name, copies = counted[1].strip(), max(1, min(int(counted[2]), MAX_COPIES))
            agents.append(Agent(name or f"agent {len(agents) + 1}", text, copies))
    return tuple(agents), body[: found[0].start()].strip(), then


def library(root: Path | None = None) -> list[Prompt]:
    """Every prompt under `root`, by name. Hidden, empty and unreadable files are left out."""
    root = root or folder()
    found = []
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        inside = path.relative_to(root)
        if path.suffix not in SUFFIXES or any(part.startswith(".") for part in inside.parts):
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        prompt = parse(text, inside.with_suffix("").as_posix(), path)
        if prompt.body:
            found.append(prompt)
    return sorted(found, key=lambda p: p.name.lower())


def about(env: Env, status: BranchStatus | None) -> dict[str, str]:
    """What oo can fill in by itself for an environment, by the blank's name."""
    pr = status.pr if status else None
    return {
        "branch": env.branch,
        "repo": env.repo,
        "env": env.name or env.branch or env.id,
        "pr": f"#{pr.number}" if pr else "",
        "pr_url": pr.url if pr else "",
    }
