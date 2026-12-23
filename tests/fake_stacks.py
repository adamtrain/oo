"""GitHub's stacks, as `gh` would have them answer, with a way to have any step go wrong."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

URL = "https://github.com/acme/widgets/pull/%d"
SERVER, SLOW, DROPPED = "server", "slow", "dropped"


class FakeStacks:
    """Pull requests, each its branch, what it's to merge into and its state, and the
    stacks they're in, by number. `fail` is what goes wrong with each step in turn: what
    GitHub says for turning it down, SERVER or SLOW for its failing before doing it, and
    DROPPED for the answer getting lost once it has."""

    def __init__(self, *pulls: tuple[int, str, str, str], stacks: dict[int, list[int]]):
        self.pulls: dict[int, dict[str, Any]] = {
            n: {"branch": branch, "onto": onto, "state": state, "mine": True, "going": False}
            for n, branch, onto, state in pulls
        }
        self.stacks = stacks
        self.fail: dict[str, list[str]] = {}
        self.done: list[tuple[str, tuple[int, ...]]] = []  # what was asked of it, in order
        self.looks = 0
        self.next = 100

    def layer(self, n: int) -> dict[str, Any]:
        pull = self.pulls[n]
        return {
            "number": n,
            "state": pull["state"],
            "url": URL % n,
            "headRefName": pull["branch"],
            "baseRefName": pull["onto"],
            "headRefOid": pull.get("head", "a" * 40),
            "viewerDidAuthor": pull["mine"],
            "autoMergeRequest": {"enabledAt": "2026-12-01T00:00:00Z"} if pull["going"] else None,
            "isInMergeQueue": False,
        }

    def home(self, n: int) -> int | None:
        return next((s for s, pulls in self.stacks.items() if n in pulls), None)

    def run(self, args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "graphql" in args:
            return self.look(next(a for a in args if a.startswith("query=")))
        path = next(a for a in args if a.startswith("repos/"))
        numbers = [int(a.split("=")[1]) for a in args if a.startswith("pull_requests[]=")]
        _, _, _, _, *rest = path.split("/")
        step = rest[-1] if rest else "create"
        self.done.append((step, tuple(numbers)))
        wrong = self.fail.get(step) or []
        how = wrong.pop(0) if wrong else ""
        if how == SLOW:
            raise subprocess.TimeoutExpired(args, 60)
        if how == SERVER:
            return self.answer(args, None, "gh: Server Error (HTTP 502)")
        if how and how != DROPPED:
            return self.answer(args, None, f"gh: {how} (HTTP 422)")
        said = getattr(self, step)(int(rest[0]) if rest else 0, numbers)
        if isinstance(said, str):
            return self.answer(args, None, f"gh: {said} (HTTP 422)")
        if how == DROPPED:
            return self.answer(args, None, "gh: connection reset by peer")
        return self.answer(args, said)

    @staticmethod
    def answer(args: list[str], said: Any, wrong: str = "") -> subprocess.CompletedProcess[str]:
        out = "" if said is None else json.dumps(said)
        return subprocess.CompletedProcess(args, 1 if wrong else 0, out, wrong)

    def look(self, query: str) -> subprocess.CompletedProcess[str]:
        self.looks += 1
        repository = {}
        for n in map(int, re.findall(r"pullRequest\(number: (\d+)\)", query)):
            stack = None
            if (home := self.home(n)) is not None:
                entries = [
                    {"position": i, "pullRequest": self.layer(m)}
                    for i, m in enumerate(self.stacks[home], 1)
                ]
                # In no order in particular: each says its own position.
                shown = {"totalCount": len(entries), "nodes": entries[::-1]}
                stack = {"number": home, "baseRefName": "main", "entries": shown}
            repository[f"q{n}"] = {**self.layer(n), "stack": stack}
        return self.answer([], {"data": {"repository": repository}})

    def unstack(self, stack: int, _: list[int]) -> Any:
        """Takes out all that can be: not what's merged, or on its way to it."""
        left = [
            n for n in self.stacks[stack]
            if self.pulls[n]["state"] == "MERGED" or self.pulls[n]["going"]
        ]  # fmt: skip
        self.stacks[stack] = left
        if not left:
            del self.stacks[stack]
            return None
        return self.holding(stack)

    def create(self, _: int, numbers: list[int]) -> Any:
        if any(self.home(n) is not None for n in numbers):
            return "Pull requests are already part of a stack"
        self.next += 1
        self.stacks[self.next] = numbers
        return self.holding(self.next)

    def add(self, stack: int, numbers: list[int]) -> Any:
        self.stacks[stack] += numbers
        return self.holding(stack)

    def holding(self, stack: int) -> dict[str, Any]:
        return {"number": stack, "pull_requests": [{"number": n} for n in self.stacks[stack]]}
