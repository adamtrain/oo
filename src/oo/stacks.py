"""Taking what has merged out of a stack of pull requests, as GitHub itself keeps stacks.

oo works out what's stacked on what from the branches. GitHub keeps stacks of its own as
well, the ones `gh stack` and its site make, and those are what this is about: a merged pull
request stays in one, and while it does the rest can't be updated from main one at a time.

GitHub has no way to take just one out. Unstacking takes out every one that hasn't merged,
and leaves the ones that have. So keeping the rest stacked is two steps: unstack them, then
stack them again without what merged. Between the two they aren't stacked at all, so which
ones go back together is noted before the first step, and the note is only dropped once
GitHub says they're in a stack again. Whatever goes wrong in between, `put_back` works out
from how GitHub has them what's left to do.
"""

from __future__ import annotations

import itertools
import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import github
from .github import GitHubError, NoGh

Repo = tuple[str, str]  # its owner, and its name


class Refused(GitHubError):
    """GitHub turned down what was asked of it, so nothing has changed."""


@dataclass(frozen=True, slots=True)
class Layer:
    """A pull request, as far as its being in a stack goes."""

    number: int
    state: str  # open, merged or closed: a draft is open
    url: str = ""
    branch: str = ""
    onto: str = ""  # the branch it's to be merged into
    head: str = ""  # its latest commit
    mine: bool = False
    going: bool = False  # whether it's in GitHub's merge queue, or GitHub is to merge it itself


@dataclass(frozen=True, slots=True)
class Stack:
    """A stack as GitHub keeps it, bottom first."""

    repo: Repo
    number: int  # what GitHub calls it, from the same count as pull requests
    onto: str  # the branch the whole of it is to be merged into
    layers: tuple[Layer, ...]
    whole: bool = True  # whether those are all of it: GitHub only lists so many at once

    @property
    def numbers(self) -> set[int]:
        return {layer.number for layer in self.layers}

    @property
    def merged(self) -> tuple[Layer, ...]:
        return tuple(layer for layer in self.layers if layer.state == "merged")

    @property
    def rest(self) -> tuple[Layer, ...]:
        """What's in it that hasn't merged."""
        return tuple(layer for layer in self.layers if layer.state != "merged")

    def due(self, busy: Collection[str] = ()) -> bool:
        """Whether what has merged can be taken out of it now, with the rest left stacked.

        Only a stack where everything that hasn't merged is open and yours. Not while GitHub
        won't unstack one, because it's in the merge queue or set to merge itself, nor while
        one is among `busy`, by address: the ones in a merge queue that isn't GitHub's. And
        not before GitHub has done what it does itself when one merges, which is to have the
        next merge into what that one did. Each has to be on the branch of the one before
        it, or GitHub wouldn't stack them again.
        """
        rest = self.rest
        if not (self.whole and self.merged and rest):
            return False
        if any(p.state != "open" or not p.mine or p.going or p.url in busy for p in rest):
            return False
        return rest[0].onto == self.onto and chained(rest)


def chained(layers: Iterable[Layer]) -> bool:
    """Whether each of `layers` is to be merged into the branch of the one before it."""
    return all(up.onto == down.branch for down, up in itertools.pairwise(layers))


@dataclass(frozen=True, slots=True)
class Parted:
    """Pull requests taken out of a stack that are to be put back together, noted before it's
    done, so that they are whatever happens then."""

    repo: Repo
    stack: int  # the stack they were in, by GitHub's number for it
    pulls: tuple[int, ...]  # bottom first
    at: datetime  # when this was last worked on
    refused: int = 0  # how many times GitHub has turned down putting them back


# How things ended: they're in a stack of their own, they're back in the one they were in, or
# there's nothing to put together any more, or somebody has stacked them another way since.
TOGETHER, AS_WAS, MOOT = "together", "as it was", "moot"

# How many times running GitHub is asked to put them back together before it's left for the
# next round, and how long is left between, longer each time.
TRIES = 3
PAUSE = 2.0
# The rounds of being turned down before it's left to you.
ROUNDS = 5
# How long after one was last worked on it's taken up again: another oo may be on it.
GRACE = 45.0

VERSION = "X-GitHub-Api-Version: 2026-03-10"
LAYER = (
    "number state url headRefName baseRefName headRefOid viewerDidAuthor"
    " autoMergeRequest { enabledAt } isInMergeQueue"
)
STACK = (
    "stack { number baseRefName entries(first: 50) { totalCount nodes { position"
    " pullRequest { " + LAYER + " } } } }"
)


def _layer(data: dict[str, Any]) -> Layer:
    return Layer(
        number=data.get("number") or 0,
        state=(data.get("state") or "").lower(),
        url=data.get("url") or "",
        branch=data.get("headRefName") or "",
        onto=data.get("baseRefName") or "",
        head=data.get("headRefOid") or "",
        mine=data.get("viewerDidAuthor") is True,
        going=isinstance(data.get("autoMergeRequest"), dict) or data.get("isInMergeQueue") is True,
    )


def look(repo: Repo, numbers: Iterable[int]) -> dict[int, tuple[Layer, Stack | None]]:
    """How GitHub has each of these pull requests, by number, with the stack it's in if it's
    in one. Raises GitHubError if it won't say of them all."""
    asked = sorted(set(numbers))
    if not asked:
        return {}
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    fields = " ".join(f"q{n}: pullRequest(number: {n}) {{ {LAYER} {STACK} }}" for n in asked)
    query = (
        "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }"
    )
    answer = github._repository(query % fields, repo)
    found = {}
    for n in asked:
        pull = answer.get(f"q{n}")
        if not isinstance(pull, dict):
            raise GitHubError(f"GitHub didn't say how #{n} stands.")
        stack = None
        if isinstance(data := pull.get("stack"), dict):
            entries = data.get("entries") or {}
            nodes = [e for e in github._nodes(entries) if isinstance(e.get("pullRequest"), dict)]
            nodes.sort(key=lambda entry: entry.get("position") or 0)
            stack = Stack(
                repo,
                data.get("number") or 0,
                data.get("baseRefName") or "",
                tuple(_layer(entry["pullRequest"]) for entry in nodes),
                whole=len(nodes) == entries.get("totalCount"),
            )
        found[n] = (_layer(pull), stack)
    return found


def _post(repo: Repo, path: str, numbers: Collection[int] = ()) -> list[int]:
    """Have GitHub do something to a stack, and give what's then in it, bottom first.

    Raises Refused if it says it won't, and GitHubError if there's no telling whether it
    did: it took too long, say, or something went wrong on its side.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    args = ["gh", "api", "-X", "POST", "-H", VERSION, f"repos/{repo[0]}/{repo[1]}/stacks{path}"]
    for n in numbers:
        args += ["-F", f"pull_requests[]={n}"]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as e:
        raise GitHubError("GitHub took too long to answer.") from e
    if done.returncode:
        said = done.stderr.strip().removeprefix("gh: ") or "GitHub didn't say why."
        raise (Refused if re.search(r"\(HTTP 4\d\d\)", said) else GitHubError)(said)
    if not done.stdout.strip():
        return []  # nothing's left in it, so it's gone
    try:
        data = json.loads(done.stdout)
        return [pull["number"] for pull in data["pull_requests"]]
    except (ValueError, KeyError, TypeError) as e:
        raise GitHubError("GitHub's answer made no sense.") from e


def part(stack: Stack, note: Callable[[Parted | None], None]) -> str:
    """Take what has merged out of `stack`, and leave the rest stacked. Gives how it ended.

    `note` keeps what's to be put back together before anything is done, and is given None
    once there's nothing to. Raises Refused if GitHub wouldn't unstack it, with everything
    as it was, and GitHubError if it's not done yet: whatever's still noted is for
    `put_back`, a while later.
    """
    rest = tuple(layer.number for layer in stack.rest)
    parted = Parted(stack.repo, stack.number, rest, datetime.now(UTC))
    if len(rest) > 1:
        note(parted)
    try:
        left = _post(stack.repo, f"/{stack.number}/unstack")
    except Refused:
        note(None)
        raise
    # Where GitHub hasn't said whether it did it, or only did it to some, there's no going by
    # how things look so soon after. That's left for later, once it's settled.
    if stuck := [n for n in rest if n in left]:
        listed = " and ".join(f"#{n}" for n in stuck)
        raise GitHubError(f"GitHub left {listed} in the stack.")
    if len(rest) > 1:
        put_back(parted, fresh=True)
        note(None)
    return TOGETHER


def put_back(parted: Parted, fresh: bool = False) -> str:
    """Put what was taken out of a stack back together, from however GitHub has it now. Gives
    how it ended.

    `fresh` is that GitHub has just said they're all out of it, so there's no need to look
    first, and if it then has any in it still, that's from before.

    What's merged or closed since is left out. If GitHub kept the lower ones where they
    were, because one had just gone in the merge queue, say, the others go back on top of
    them. Raises Refused or GitHubError if it couldn't be done, which is worth trying again.
    """
    repo, problem = parted.repo, GitHubError("GitHub wouldn't stack them again.")
    apart = fresh
    for attempt in range(TRIES):
        if attempt:
            time.sleep(PAUSE * attempt)
        try:
            numbers = parted.pulls
            if not apart:
                found = look(repo, numbers)
                numbers = tuple(n for n in numbers if found[n][0].state == "open")
                homes = [stack.number if (stack := found[n][1]) else None for n in numbers]
                if len(numbers) < 2:
                    return MOOT
                if fresh and parted.stack in homes:
                    raise GitHubError("GitHub hasn't caught up with their being unstacked.")
                if None not in homes:
                    if len(set(homes)) > 1:
                        return MOOT
                    return AS_WAS if homes[0] == parted.stack else TOGETHER
                kept = [home for home in homes if home is not None]
                if kept:
                    if set(kept) != {parted.stack} or homes[: len(kept)] != kept:
                        return MOOT  # it isn't oo that did that
                    _post(repo, f"/{parted.stack}/add", numbers[len(kept) :])
                    return AS_WAS
                if not chained(found[n][0] for n in numbers):
                    raise Refused("They're no longer each on the branch of the one before.")
            _post(repo, "", numbers)
            return TOGETHER
        except GitHubError as e:
            # It may have been done all the same, or by another oo, so the next try looks.
            problem, apart = e, False
    raise problem
