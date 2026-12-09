"""Zippy, a merge queue that isn't GitHub's own, asked for its line: how long it is, and
where each pull request is in it.

On GitHub, Zippy says only that a pull request is queued, in its comment there. Where it's
in the line is on Zippy's own site, which lets an Ona environment in as itself and nobody
from outside. So the site is asked from inside one, over SSH, and only once you've said
where it is: oo never takes that from anything written on a pull request, since it's where
the environment says who it is.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import ssh
from .envs import Env
from .github import REPO_URL, BranchStatus, PullRequest
from .ssh import SshError

NAME = "Zippy"
# Where Zippy's site is, like https://zippy.example.com. Nothing but that: no path.
VAR = "OO_ZIPPY"
SITE = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?")
# What the site lets an environment in by: who Ona says it is, made out to that site alone.
# It goes from the one program to the other inside the environment, down a pipe, so it's on
# no command line there and never comes back here.
ASK = (
    "ona idp token --audience {site} | sed 's/^/x-vercel-trusted-oidc-idp-token: /'"
    " | curl -fsS -m 10 -H @- {site}/api/queue"
)
TIMEOUT = 15.0
# How many environments to try asking from, before going without a repository's line.
TRIES = 2


def site() -> str:
    """Where you've said Zippy's site is, or nothing if you haven't, or it isn't the plain
    address of one."""
    said = os.environ.get(VAR, "").strip().rstrip("/")
    return said if SITE.fullmatch(said) else ""


@dataclass(frozen=True, slots=True)
class Line:
    """Who's in a merge queue, and where: each pull request's place, counting from 1."""

    places: dict[int, int] = field(default_factory=dict)

    @property
    def long(self) -> int:
        return len(self.places)


def parse(said: str, repo: tuple[str, str]) -> Line | None:
    """The line in what Zippy's site sent back, if that's `repo`'s queue and it reads as
    one. A pull request with no place given has the one it comes at."""
    try:
        data: Any = json.loads(said)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(entries := data.get("entries"), list):
        return None
    queue = data.get("queue")
    named = (queue.get("owner"), queue.get("repo")) if isinstance(queue, dict) else ()
    if [str(part).lower() for part in named] != [part.lower() for part in repo]:
        return None
    places = {}
    for at, entry in enumerate(entries, 1):
        pr = entry.get("pr") if isinstance(entry, dict) else None
        number = pr.get("number") if isinstance(pr, dict) else None
        if isinstance(number, int) and not isinstance(number, bool):
            place = entry.get("position")
            places[number] = place if isinstance(place, int) and place > 0 else at
    return Line(places)


def ask(env_id: str, repo: tuple[str, str]) -> Line | None:
    """`repo`'s line, asked for from inside the environment `env_id`. None where you haven't
    said where Zippy's site is, or it can't be asked, or its queue isn't that repository's."""
    if not (where := site()):
        return None
    command = ASK.format(site=shlex.quote(where))
    try:
        said = ssh.capture(env_id, command, failed="Zippy didn't answer.", timeout=TIMEOUT)
    except (SshError, OSError):
        return None
    return parse(said, repo)


def _boxed(status: BranchStatus | None) -> PullRequest | None:
    """The pull request, if it's open and has a merge queue's box to tick under it, which
    is what says its repository's queue isn't GitHub's."""
    pull = status.pr if status is not None else None
    return pull if pull is not None and pull.open and pull.box else None


def wanted(statuses: Mapping[str, BranchStatus]) -> bool:
    """Whether there's anything to ask Zippy: you've said where it is, and a pull request
    among `statuses` has a merge queue's box."""
    return bool(site()) and any(_boxed(status) for status in statuses.values())


def placed(envs: list[Env], statuses: Mapping[str, BranchStatus]) -> dict[str, BranchStatus]:
    """`statuses`, as GitHub gave them for `envs`, with what Zippy says of its line added:
    each pull request's place in it, and how long it is.

    Each repository with a pull request that has the queue's box is asked about, from
    inside one of its environments that's running: one whose pull request is in the queue
    for choice. What can't be asked is done without.
    """
    found = dict(statuses)
    by_repo: dict[tuple[str, str], list[Env]] = {}
    for env in envs:
        if _boxed(found.get(env.id)) and (match := REPO_URL.match(env.repo_url)):
            by_repo.setdefault((match[1], match[2]), []).append(env)
    for repo, boxed in by_repo.items():
        waiting = lambda env: bool((pull := found[env.id].pr) and pull.in_queue)  # noqa: E731
        running = sorted((env for env in boxed if env.running), key=lambda env: not waiting(env))
        line = None
        for env in running[:TRIES]:
            if (line := ask(env.id, repo)) is not None:
                break
        if line is None:
            continue
        for env in boxed:
            status = found[env.id]
            pull = status.pr
            if pull is not None and pull.queued is None:
                place = line.places.get(pull.number, 0)
                status = replace(status, pr=replace(pull, place=place, queue=line.long))
            if status.queue is None:
                status = replace(status, queue=line.long)
            found[env.id] = status
    return found
