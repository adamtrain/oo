"""Your library: a folder of .md and .txt files, each a prompt, or a swarm of several agents.

Either can have blanks to fill in each time it's used, and says where it's sent, which model
runs it and how much effort that model puts in. They're yours to write in `oo ui`, or by hand.
"""

from __future__ import annotations

import contextlib
import os
import re
import secrets
import shlex
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from .envs import Env
from .github import BranchStatus, Detail

PROMPTS_VAR = "OO_PROMPTS"
SUFFIXES = (".md", ".txt")

# A blank to fill in: {{name}}, or {{name=what it starts as}}. Names are plain words, so the
# likes of ${{ github.ref }} are left alone.
BLANK = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*(?:=\s*([^{}]*?)\s*)?\}\}")
# A file can open with a few `key: value` lines between two lines of dashes.
FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)
HEADING = re.compile(r"^#\s+(.+?)\s*#*\s*$", re.MULTILINE)
# What makes a file a swarm: a `## agent: name` heading over what each agent is for, with `x3`
# after the name for three of them, and perhaps a `## then` over what to do with their answers.
# An agent that runs on a model or at an effort of its own says so in the lines straight under
# its heading, as `model: sonnet` and `effort: low`.
SECTION = re.compile(r"^##[ \t]+(?:agent[ \t]*:[ \t]*(.*?)|(then))[ \t]*$", re.I | re.MULTILINE)
COPIES = re.compile(r"^(.*?)\s+x\s*(\d+)$", re.I)
# More agents than this from one heading is surely a slip of the keyboard.
MAX_COPIES = 20
# Where something can be sent. To the background, where oo runs it and keeps what comes of
# it: a prompt as one agent, a swarm as all of its agents at once. To a session of Claude
# Code itself in the environment. To the Claude desktop app. Or to your clipboard.
BACKGROUND, RUN, DESKTOP, COPY = "background", "run", "desktop", "copy"
SENDS = (BACKGROUND, RUN, DESKTOP, COPY)
# What the background used to be called in a file, when only a swarm could go there.
ONCE = {"agents": BACKGROUND}
# The models Claude Code can be asked for, best first, and the one it's asked for unless a
# file says another.
MODELS = ("fable", "opus", "sonnet", "haiku")
MODEL = "opus"
# How much effort Claude Code can be asked to put in, least first, and how much it's asked for
# unless a file says otherwise. Every model takes every one of them.
EFFORTS = ("low", "medium", "high", "xhigh", "max")
EFFORT = "high"
# The keys in an environment's overview that something in your library can be on: `a`, for
# its pull request's unresolved review threads, `f`, for its failed checks, and `v`, for the
# ticket its branch is named for, to check the work against. A key does nothing until
# something is on it. Each is also a blank, which oo fills in with them.
THREADS, CHECKS, TICKET = "threads", "checks", "ticket"
KEYS = (THREADS, CHECKS, TICKET)
# A blank for a folder in the environment, new each time, for an agent sent to the background
# to leave what it made in: screenshots, logs, a report. Once it's done, oo copies the folder
# to this machine and keeps it with what the agent said.
EVIDENCE = "evidence"
# Where those folders go in an environment.
EVIDENCE_IN = "/tmp/oo-evidence"
# The blanks oo can fill in by itself, from the environment something is used on.
KNOWN = ("branch", "repo", "env", "pr", "pr_url", "ticket_url", EVIDENCE, *KEYS)
# What oo reads from the lines a file can open with. Any others are kept as they're written.
SETTINGS = ("title", "description", "send", "model", "effort", "args", "keys")


class Unusable(ValueError):
    """Why something can't be kept in the library as it stands, in words for whoever wrote it."""


def effort(level: str) -> str:
    """One of EFFORTS in words, as it's said: `xhigh` is extra high."""
    return {"xhigh": "extra high"}.get(level, level)


def on(model: str, level: str) -> str:
    """What something runs on, in words, like `on Sonnet at low effort`. Either can be left out."""
    said = [f"on {model.title()}"] if model else []
    return " ".join([*said, *([f"at {effort(level)} effort"] if level else [])])


def keys(text: str) -> tuple[str, ...]:
    """Which of KEYS a file's `keys:` line names, like `threads, checks`, in their order."""
    named = set(re.split(r"[\s,]+", text.lower()))
    return tuple(key for key in KEYS if key in named)


def arguments(text: str) -> tuple[str, ...]:
    """Arguments for Claude Code, from how they'd be typed in a shell."""
    try:
        return tuple(shlex.split(text))
    except ValueError:
        raise Unusable("Those arguments have a quote that's never closed.") from None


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
    """One agent in a swarm: what to call it, what it's for, and how many of it to run.

    And the model that runs it, and the effort that puts in, where they're its own. One
    that doesn't say runs on the swarm's.
    """

    name: str
    body: str
    copies: int = 1
    model: str = ""
    effort: str = ""

    @property
    def own(self) -> str:
        """What's its own about how it runs, in words, like `on Sonnet at low effort`."""
        return on(self.model, self.effort)

    def unlike(self, model: str, level: str) -> Agent:
        """It, saying only what's its own in a swarm that runs on `model` at that `level`."""
        return replace(
            self,
            model="" if self.model == model else self.model,
            effort="" if self.effort == level else self.effort,
        )


@dataclass(frozen=True, slots=True)
class Run:
    """A prompt or swarm with its blanks filled in: who to start, and what to do afterwards."""

    title: str
    agents: tuple[tuple[str, str], ...]  # each one's name, and its prompt
    then: str = ""  # what to ask of one more session, given what they all said
    args: tuple[str, ...] = ()  # what Claude Code is given besides, in every session it starts
    # Where an agent runs on a model or at an effort of its own: what Claude Code is given for
    # each agent in turn, in place of `args`, and what's its own about each in words.
    each: tuple[tuple[str, ...], ...] = ()
    own: tuple[str, ...] = ()
    # The folder in the environment its {{evidence}} blank was filled in with, if it has one.
    evidence: str = ""

    def given(self, i: int) -> tuple[str, ...]:
        """What Claude Code is given besides for the agent at `i`."""
        return self.each[i] if self.each else self.args

    @property
    def alone(self) -> bool:
        """Whether it's just the one agent, with nothing to do afterwards: a plain prompt."""
        return len(self.agents) == 1 and not self.then

    @property
    def orchestration(self) -> str:
        """It all as one prompt, for a single session of Claude Code to carry out.

        A swarm becomes instructions to run its agents as subagents, all at once, and then
        do what follows `## then`, or failing that report what each one said. An agent with
        a model or an effort of its own has it in brackets after its name.
        """
        if self.alone:
            return self.agents[0][1]
        own = self.own or ("",) * len(self.agents)
        agents = "\n\n".join(
            f"## agent: {name}{f' ({its})' if its else ''}\n\n{asked}"
            for (name, asked), its in zip(self.agents, own, strict=True)
        )
        after = self.then or "Tell me what each agent said, under its name."
        bracketed = (
            "Where a name is followed by a model or an effort in brackets, start that "
            "subagent on that model and at that effort. "
            if any(own)
            else ""
        )
        return (
            f"Use subagents for this. Start all {len(self.agents)} of the agents below at "
            "once, each as a subagent of its own, giving each exactly the prompt under its "
            f"name. {bracketed}Wait for every one of them to finish.\n\n"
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
    # A swarm's agents, the job they share, which each one's prompt starts with, and what
    # follows `## then`. A plain prompt has none of these.
    agents: tuple[Agent, ...] = ()
    preamble: str = ""
    then: str = ""
    # Where it's sent, one of SENDS, the model that runs it, one of MODELS, how much effort
    # that puts in, one of EFFORTS, and any more arguments for Claude Code. Each is only
    # what the file says, and yours to change when you use it.
    send: str = ""
    model: str = ""
    effort: str = ""
    args: str = ""
    keys: tuple[str, ...] = ()  # which of KEYS it's on, in an environment's overview

    @property
    def count(self) -> int:
        """How many agents it starts."""
        return sum(agent.copies for agent in self.agents) or 1

    def goes(self, anywhere: bool = True) -> str:
        """Where it's sent unless you say otherwise: where its file says.

        A file that doesn't say sends a swarm to the background and a prompt to Claude Code.
        With nowhere to run them, which is `anywhere` being False, it can only be copied.
        """
        if not anywhere:
            return COPY
        return self.send or (BACKGROUND if self.agents else RUN)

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

    def run(
        self,
        values: dict[str, str],
        args: str | None = None,
        model: str | None = None,
        effort: str | None = None,
    ) -> Run:
        """What to start, with the blanks filled in: one agent for a prompt, or a swarm's lot.

        Claude Code is asked for `model` and for that much `effort`, or else the file's, and
        given `args`, or else the file's, after those. An agent of a swarm that has a model
        or an effort of its own keeps it. Raises Unusable if they can't be made sense of.
        """
        asked = model if model in MODELS else self.model or MODEL
        level = effort if effort in EFFORTS else self.effort or EFFORT
        more = arguments(self.args if args is None else args)

        def given(model: str, level: str) -> tuple[str, ...]:
            return ("--model", model, "--effort", level, *more)

        evidence = ""
        if any(blank.name == EVIDENCE for blank in self.blanks):
            evidence = self.fill(values, f"{{{{{EVIDENCE}}}}}")
        if not self.agents:
            return Run(
                self.title,
                ((self.title, self.fill(values)),),
                args=given(asked, level),
                evidence=evidence,
            )
        agents, each, own = [], [], []
        for agent in self.agents:
            body = "\n\n".join(part for part in (self.preamble, agent.body) if part)
            its = agent.unlike(asked, level)
            for i in range(agent.copies):
                name = agent.name if agent.copies == 1 else f"{agent.name} {i + 1}"
                agents.append((name, self.fill(values, body)))
                each.append(given(its.model or asked, its.effort or level))
                own.append(its.own)
        return Run(
            self.title,
            tuple(agents),
            self.fill(values, self.then),
            given(asked, level),
            # Only a swarm with an agent that's unlike the rest says what each is given.
            *((tuple(each), tuple(own)) if any(own) else ((), ())),
            evidence=evidence,
        )


def _opening(text: str) -> tuple[list[str], str]:
    """The lines a file opens with between its two lines of dashes, and the rest of it."""
    if front := FRONT_MATTER.match(text):
        return front[1].splitlines(), text[front.end() :]
    return [], text


def _setting(line: str) -> tuple[str, str]:
    """What one of those lines sets, and to what. A line that sets nothing has no key."""
    key, colon, value = line.partition(":")
    return (key.strip().lower(), value.strip().strip("\"'")) if colon else ("", "")


def parse(text: str, name: str, path: Path) -> Prompt:
    """A prompt from a file's text. Its title is `title:` up top, its first heading, or its name."""
    lines, text = _opening(text)
    settings = {key: value for key, value in map(_setting, lines) if key}
    body = text.strip()
    heading = HEADING.search(body) if path.suffix == ".md" else None
    title = settings.get("title") or (heading[1] if heading else "") or name
    agents, preamble, then = _sections(body)
    sent = settings.get("send", "").lower()
    return Prompt(
        name=name,
        title=title,
        description=settings.get("description", ""),
        body=body,
        path=path,
        agents=agents,
        preamble=preamble,
        then=then,
        send=send if (send := ONCE.get(sent, sent)) in SENDS else "",
        model=model if (model := settings.get("model", "").lower()) in MODELS else "",
        effort=level if (level := settings.get("effort", "").lower()) in EFFORTS else "",
        args=settings.get("args", ""),
        keys=keys(settings.get("keys", "")),
    )


def _sections(body: str) -> tuple[tuple[Agent, ...], str, str]:
    """A swarm's agents, what comes above them, and what follows `## then`.

    A body with no `## agent:` heading isn't a swarm, and has none of them.
    """
    found = list(SECTION.finditer(body))
    if all(match[2] for match in found):
        return (), "", ""
    agents, then = [], ""
    for match, after in zip(found, [*found[1:], None], strict=True):
        under = body[match.end() : after.start() if after else len(body)]
        if match[2]:
            then = under.strip()
            continue
        # The lines straight under its heading can say what runs it. The rest is what it's for.
        lines, its = under.split("\n")[1:], {}
        while lines and (said := _runs(lines[0])) and said[0] not in its:
            its[said[0]] = said[1]
            del lines[0]
        if text := "\n".join(lines).strip():
            name, copies = match[1].strip(), 1
            if counted := COPIES.match(name):
                name, copies = counted[1].strip(), max(1, min(int(counted[2]), MAX_COPIES))
            agents.append(Agent(name or f"agent {len(agents) + 1}", text, copies, **its))
    return tuple(agents), body[: found[0].start()].strip(), then


def _runs(line: str) -> tuple[str, str] | None:
    """What a line says runs an agent: `model` or `effort`, and which. None if it's neither."""
    key, value = _setting(line)
    allowed = {"model": MODELS, "effort": EFFORTS}.get(key, ())
    return (key, value.lower()) if value.lower() in allowed else None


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


def on_key(key: str, found: Iterable[Prompt]) -> list[Prompt]:
    """The prompts and swarms among `found` that are on `key`, one of KEYS."""
    return [prompt for prompt in found if key in prompt.keys]


@dataclass(frozen=True, slots=True)
class Draft:
    """A prompt or swarm as it's written: where it's kept, what it says of itself, and its text.

    `name` is its path in the library, like `review/pr`, with `.txt` on the end for a file of
    plain text rather than markdown. `title` is only what the file says its title is.
    """

    name: str = ""
    title: str = ""
    description: str = ""
    send: str = ""
    model: str = ""
    effort: str = ""
    args: str = ""
    keys: tuple[str, ...] = ()
    body: str = ""
    other: tuple[str, ...] = ()  # the opening lines oo doesn't read, kept as they were written

    @classmethod
    def of(cls, prompt: Prompt) -> Draft:
        """What's written in a prompt's file. One that can't be read again is as it was read."""
        try:
            lines, _ = _opening(prompt.path.read_text())
        except (OSError, UnicodeDecodeError):
            lines = []
        settings = {key: value for key, value in map(_setting, lines) if key}
        markdown = prompt.path.suffix == ".md" and not prompt.name.endswith(SUFFIXES)
        return cls(
            name=prompt.name if markdown else f"{prompt.name}{prompt.path.suffix}",
            title=settings.get("title", ""),
            description=prompt.description,
            send=prompt.send,
            model=prompt.model,
            effort=prompt.effort,
            args=prompt.args,
            keys=prompt.keys,
            body=prompt.body,
            other=tuple(line for line in lines if _setting(line)[0] not in SETTINGS),
        )

    @property
    def text(self) -> str:
        """The file it makes."""
        said = {"title": self.title, "description": self.description}
        said |= {"send": self.send if self.send in SENDS else ""}
        said |= {"model": self.model if self.model in MODELS else ""}
        said |= {"effort": self.effort if self.effort in EFFORTS else "", "args": self.args}
        said |= {"keys": ", ".join(key for key in KEYS if key in self.keys)}
        lines = [f"{key}: {' '.join(said[key].split())}" for key in said if said[key].strip()]
        lines += self.other
        body = self.body.strip()
        if not lines and _opening(f"{body}\n")[0]:
            lines = [""]  # so that what the body opens with isn't taken for these lines
        return ("---\n" + "\n".join(lines) + "\n---\n" if lines else "") + body + "\n"


def swarm(task: str, agents: Iterable[Agent], then: str = "") -> str:
    """A swarm's text: the job its agents share, what each of them is for, and what's then.

    Raises Unusable if there's something in it that a file couldn't say.
    """
    agents = list(agents)
    if not agents:
        raise Unusable("A swarm needs an agent.")
    parts = [task.strip()] if task.strip() else []
    for agent in agents:
        name = " ".join(agent.name.split())
        if not name or COPIES.match(name):
            raise Unusable("Each agent needs a name, and not one that ends in a count.")
        if not agent.body.strip():
            raise Unusable(f"Say what {name} is for.")
        copies = max(1, min(agent.copies, MAX_COPIES))
        lines = [f"## agent: {name}{f' x{copies}' if copies > 1 else ''}"]
        lines += [f"model: {agent.model}"] if agent.model in MODELS else []
        lines += [f"effort: {agent.effort}"] if agent.effort in EFFORTS else []
        asked = agent.body.strip()
        # A line apart from what runs it, and from anything it asks that reads like that.
        if len(lines) > 1 or _runs(asked.split("\n")[0]):
            lines.append("")
        parts.append("\n".join([*lines, asked]))
    if any(SECTION.search(text) for text in (task, then, *(agent.body for agent in agents))):
        raise Unusable("No line in it can start with '## agent:', or be '## then'.")
    return "\n\n".join([*parts, *([f"## then\n{then.strip()}"] if then.strip() else [])])


def starters() -> list[Draft]:
    """A few prompts and a swarm to start a library from, and to see how they're made.

    The last two are on the keys in an environment's overview, which do nothing without.
    """
    review = swarm(
        "You're reviewing the changes on {{branch}} against main. Don't change anything.",
        [
            Agent("correctness", "Look for bugs and edge cases."),
            Agent("tests", "Look for behaviour that has no test.", 2),
        ],
        "Merge these reviews into one list, most important first.",
    )
    return [
        Draft(
            name="review-pr",
            title="Review a pull request",
            description="read the diff, then the tests",
            send=RUN,
            model=MODEL,
            effort=EFFORT,
            body="Review pull request {{pr}} on {{branch}}.\n\n"
            "Focus on {{focus=correctness and missing tests}}.",
        ),
        Draft(
            name="whats-changed",
            title="What has changed",
            description="a summary to read later",
            send=BACKGROUND,
            model="sonnet",
            effort="medium",
            body="Summarize what {{branch}} changes against main, and what's left to do. "
            "Don't change anything.",
        ),
        Draft(
            name="self-review",
            title="Self-review",
            description="three reviewers, then one verdict",
            send=BACKGROUND,
            model=MODEL,
            effort=EFFORT,
            body=review,
        ),
        Draft(
            name="address-threads",
            title="Address review threads",
            description="on a, in an environment's overview",
            send=RUN,
            model=MODEL,
            effort=EFFORT,
            keys=(THREADS,),
            body="Pull request {{pr}} ({{pr_url}}) has these unresolved review threads. For "
            "each one, make the change it asks for, or tell me why you wouldn't. Read the "
            "code around each before changing it. Don't push, and don't reply on GitHub: "
            "tell me what you did for each, so that I can.\n\n{{threads}}",
        ),
        Draft(
            name="fix-checks",
            title="Fix failed checks",
            description="on f, in an environment's overview",
            send=RUN,
            model=MODEL,
            effort=EFFORT,
            keys=(CHECKS,),
            body="These checks failed on pull request {{pr}} ({{pr_url}}):\n\n{{checks}}\n\n"
            "Find out why each failed, from its logs, with gh or bk as it calls for. Fix "
            "what's wrong in the code, and run what you can here to check. Don't push: tell "
            "me what you found and what you changed.",
        ),
        Draft(
            name="check-ticket",
            title="Check against the ticket",
            description="on v, in an environment's overview",
            send=BACKGROUND,
            model=MODEL,
            effort=EFFORT,
            keys=(TICKET,),
            body="Check that {{branch}} does what ticket {{ticket}} asks for. Read the "
            "ticket ({{ticket_url}}) for what it should do, then check each thing it asks "
            "for in the running app, not only in tests. Don't change any code, and don't "
            "push.\n\n"
            "Keep what shows each result, like screenshots, command output or a response, "
            "in {{evidence}}. Make the folder first. Save something there when a check "
            "fails, too.\n\n"
            "Then write {{evidence}}/report.md: a table of each thing checked, whether it "
            "passed, failed or couldn't be checked, and the files that show it. Never say "
            "something passed without a file that shows it.",
        ),
    ]


def place(typed: str) -> tuple[str, str]:
    """A prompt's name in the library and its file's suffix, from what was typed for them.

    A `/` puts it in a folder. It's markdown unless `.txt` is on the end.
    """
    parts = [part.strip() for part in typed.replace("\\", "/").split("/")]
    parts = [part for part in parts if part]
    suffix = ".md"
    if parts and parts[-1].endswith(SUFFIXES):
        suffix = Path(parts[-1]).suffix
        parts[-1] = parts[-1].removesuffix(suffix).strip()
    if not parts or not parts[-1]:
        raise Unusable("It needs a name.")
    if any(part.startswith(".") for part in parts):
        raise Unusable("No part of its name can start with a dot: oo leaves hidden files out.")
    if any(ord(c) < 32 for part in parts for c in part):
        raise Unusable("Its name can't have that in it.")
    return "/".join(parts), suffix


def _tidy(emptied: Path, root: Path) -> None:
    """Remove the folders above a file that's gone, as far as the first with anything in it."""
    while emptied != root and root in emptied.parents:
        try:
            emptied.rmdir()
        except OSError:
            return
        emptied = emptied.parent


def save(draft: Draft, root: Path | None = None, was: Path | None = None) -> Prompt:
    """Keep `draft` in the library, in place of the file at `was` if it's that one changed.

    A changed name moves the file. Raises Unusable, saying why, if it can't be kept.
    """
    root = root or folder()
    name, suffix = place(draft.name)
    if not draft.body.strip():
        raise Unusable("It has nothing in it to ask.")
    arguments(draft.args)
    path = root / f"{name}{suffix}"
    try:
        replacing = was is not None and was.exists()
        for other in (root / f"{name}{each}" for each in SUFFIXES):
            if other.exists() and not (replacing and was and other.samefile(was)):
                raise Unusable(f"There's already one called {name}.")
        path.parent.mkdir(parents=True, exist_ok=True)
        # All at once, by way of a hidden file, which the library leaves out.
        with tempfile.NamedTemporaryFile(
            "w", dir=path.parent, prefix=".", suffix=".tmp", delete=False
        ) as f:
            temp = Path(f.name)
            try:
                f.write(draft.text)
            except BaseException:
                f.close()
                temp.unlink(missing_ok=True)
                raise
        temp.replace(path)
        # Not when the old name is the new one in other capitals, where those are all one.
        if replacing and was and was.exists() and not was.samefile(path):
            was.unlink()
            _tidy(was.parent, root)
    except OSError as e:
        raise Unusable(f"Couldn't keep it: {e.strerror or e}.") from e
    return parse(draft.text, name, path)


def remove(prompt: Prompt, root: Path | None = None) -> None:
    """Delete a prompt's file, and any folder that leaves empty. Raises Unusable if it can't."""
    try:
        with contextlib.suppress(FileNotFoundError):
            prompt.path.unlink()
    except OSError as e:
        raise Unusable(f"Couldn't delete it: {e.strerror or e}.") from e
    _tidy(prompt.path.parent, root or folder())


def spare(name: str, taken: set[str]) -> str:
    """A name for a copy of the prompt called `name` that none of `taken` has."""
    base = name.removesuffix(".txt")
    suffix = name[len(base) :]
    have = {each.lower() for each in taken}
    tried = (f"{base}-copy{f'-{i}' if i > 1 else ''}" for i in range(1, len(have) + 3))
    return next(each for each in tried if each.lower() not in have) + suffix


def about(
    env: Env, status: BranchStatus | None, detail: Detail | None = None, tickets: str = ""
) -> dict[str, str]:
    """What oo can fill in by itself for an environment, by the blank's name.

    `detail` is what GitHub said of its pull request, if its details have asked. While
    that's open, its unresolved review threads and its failed checks are filled in from it.
    `tickets` is where tickets live, as the settings say, for the link to its ticket.
    """
    detail = detail if detail and detail.state == "open" else None
    pr = (status.pr if status else None) or detail
    return {
        "branch": env.branch,
        "repo": env.repo,
        "env": env.name or env.branch or env.id,
        "pr": f"#{pr.number}" if pr else "",
        "pr_url": pr.url if pr else "",
        "ticket_url": env.ticket_at(tickets),
        EVIDENCE: evidence_folder(),
        THREADS: threads(detail) if detail else "",
        CHECKS: checks(detail) if detail else "",
        TICKET: env.ticket,
    }


def evidence_folder(now: datetime | None = None) -> str:
    """A folder in an environment that nothing has used yet, for an agent's evidence."""
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%d-%H%M%S")
    return f"{EVIDENCE_IN}/{stamp}-{secrets.token_hex(3)}"


def threads(detail: Detail) -> str:
    """A pull request's unresolved review threads, to ask something about: where each is,
    who started it, and what they said. The ones you've ignored are left out."""
    return "\n\n".join(
        f"- {thread.where or 'general'} ({thread.author}):\n  "
        + thread.body.strip().replace("\n", "\n  ")
        for thread in detail.unresolved
    )


def checks(detail: Detail) -> str:
    """A pull request's failed checks, to ask something about: each one's name, and its link."""
    return "\n".join(
        f"- {check.name}" + (f": {check.url}" if check.url else "") for check in detail.failed
    )
