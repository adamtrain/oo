"""Zippy, a merge queue that isn't GitHub's own, asked for its line: how long it is, and
where each pull request is in it.

On GitHub, Zippy says only that a pull request is queued, in its comment there. Where it's
in the line is on Zippy's own site, which lets an Ona environment in as itself and nobody
from outside. So the site is asked from inside one, over SSH.

Where the site is is yours to say, in `oo ui`'s settings. Until you have, it comes from
Zippy's comment, which links to the pull request's page there while it's in the queue.
That's the comment whose box oo ticks, so it's trusted as far as that goes, and the
environment tells the site who it is: only a plain https address is taken, only from the
line that says where the pull request has got to, and only from a link that ends in the
pull request's own number.
"""

from __future__ import annotations

import json
import shlex
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from . import ssh
from .envs import Env
from .github import REPO_URL, SITE, BranchStatus, PullRequest
from .ssh import SshError

NAME = "Zippy"
# Where each repository's queue has been seen to be, for as long as oo runs: its comment
# only links there while a pull request is in it, and how long the line is is worth
# knowing the rest of the time too.
KNOWN: dict[tuple[str, str], str] = {}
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
# Each repository's line as Zippy last gave it, and when, for as long as oo runs. Where it
# can't be asked, the line it gave last stands in for a while: going by the queue's comment
# instead would have a pull request that's only waiting to go in seem to go into the line
# and come out again.
SEEN: dict[tuple[str, str], tuple[float, Line]] = {}
STANDS_FOR = 300.0


# What Zippy says holds a pull request back from its line, cut to a few words, by its code
# for each. Any other is said in its own words, as near as its code gives them.
REASONS = {
    "pr_checks_pending": "waiting on checks",
    "pr_checks_failed": "checks failed",
    "not_approved": "needs approval",
    "needs_fresh_approval": "needs fresh approval",
    "lower_layer_not_queued": "waiting on the layer below",
    "draft": "a draft",
    "wrong_base": "wrong base",
}
# The one that wants its checks fixed, and the one that only wants them to finish.
FAILED = REASONS["pr_checks_failed"]
PENDING = REASONS["pr_checks_pending"]


@dataclass(frozen=True, slots=True)
class Line:
    """Who's in a merge queue, and where: each pull request's place, counting from 1. And
    who's waiting to go in, which Zippy gives no place: what holds each one back. One
    that's waiting isn't in the queue yet, whatever the queue's comment on it says."""

    places: dict[int, int] = field(default_factory=dict)
    held: dict[int, tuple[str, ...]] = field(default_factory=dict)

    @property
    def long(self) -> int:
        return len(self.places)


def parse(said: str, repo: tuple[str, str]) -> Line | None:
    """The line in what Zippy's site sent back, if that's `repo`'s queue and it reads as
    one. A pull request with no place given has the one it comes at. One that's waiting to
    go in has none: it comes with what holds it back, which may be nothing that's said."""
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
    held = {}
    waiting = data.get("waiting")
    for entry in waiting if isinstance(waiting, list) else []:
        pr = entry.get("pr") if isinstance(entry, dict) else None
        number = pr.get("number") if isinstance(pr, dict) else None
        if isinstance(number, int) and not isinstance(number, bool) and number not in places:
            held[number] = _why(entry.get("reasons"))
    return Line(places, held)


def _why(reasons: Any) -> tuple[str, ...]:
    """What holds a pull request back from the line, in a few words each, from what Zippy
    gives for it."""
    found = []
    for reason in reasons if isinstance(reasons, list) else []:
        code = reason.get("code") if isinstance(reason, dict) else None
        if isinstance(code, str) and code.strip():
            found.append(REASONS.get(code, code.replace("_", " ").strip()))
    return tuple(found)


def ask(env_id: str, repo: tuple[str, str], site: str) -> Line | None:
    """`repo`'s line, asked of Zippy's `site` from inside the environment `env_id`. None
    where that isn't the plain address of a site, or it can't be asked, or its queue isn't
    that repository's."""
    if not SITE.fullmatch(site):
        return None
    command = ASK.format(site=shlex.quote(site))
    try:
        said = ssh.capture(env_id, command, failed="Zippy didn't answer.", timeout=TIMEOUT)
    except (SshError, OSError):
        return None
    return parse(said, repo)


def _boxed(status: BranchStatus | None) -> list[PullRequest]:
    """Its pull request and the rest of its stack that are open and have a merge queue's
    box to tick under them, which is what says their repository's queue isn't GitHub's."""
    pulls = (status.pr, *status.stack) if status is not None else ()
    return [pull for pull in pulls if pull is not None and pull.open and pull.box]


def _placed(pull: PullRequest | None, line: Line) -> PullRequest | None:
    """`pull` with what Zippy's `line` says of it: its place there, or that it's waiting to
    go in and why, and how long the line is. Left as it is without the queue's box, or
    where GitHub's own queue has given it a place."""
    if pull is None or not pull.box or pull.queued is not None:
        return pull
    place = line.places.get(pull.number, 0)
    waiting = pull.number in line.held and not place
    held = line.held[pull.number] if waiting else ()
    return replace(pull, place=place, queue=line.long, waiting=waiting, held=held)


def _repos(
    envs: list[Env], statuses: Mapping[str, BranchStatus], site: str
) -> dict[tuple[str, str], tuple[str, list[Env]]]:
    """The repositories to ask Zippy about, each with where to ask and its environments
    that have a pull request with the queue's box, of their own or in their stack. Where
    to ask is `site`, if you've said.
    Otherwise it's where one of those pull requests' comments says the queue is, now or
    when one was seen earlier, and a repository whose queue hasn't said is left out."""
    found: dict[tuple[str, str], list[Env]] = {}
    for env in envs:
        pulls = _boxed(statuses.get(env.id))
        if pulls and (match := REPO_URL.match(env.repo_url)):
            found.setdefault((match[1], match[2]), []).append(env)
            for pull in pulls:
                if pull.site:
                    KNOWN[match[1], match[2]] = pull.site
    return {
        repo: (where, boxed)
        for repo, boxed in found.items()
        if (where := site.strip().rstrip("/") or KNOWN.get(repo, ""))
    }


def wanted(envs: list[Env], statuses: Mapping[str, BranchStatus], site: str = "") -> bool:
    """Whether there's anything to ask Zippy: a pull request among `statuses` has a merge
    queue's box, and where that queue's site is is known. `site` is where you've said it
    is, if you have."""
    return bool(_repos(envs, statuses, site))


def placed(
    envs: list[Env], statuses: Mapping[str, BranchStatus], site: str = ""
) -> dict[str, BranchStatus]:
    """`statuses`, as GitHub gave them for `envs`, with what Zippy says of its line added:
    each pull request's place in it, in each stack as well, and how long it is. `site` is
    where you've said Zippy's site is, if you have.

    Each repository with a pull request that has the queue's box is asked about, from
    inside one of its environments that's running: one whose pull request is in the queue
    for choice. What can't be asked goes by what was last said, for a while, and is done
    without after that.
    """
    return place(envs, statuses, site)[0]


def place(
    envs: list[Env], statuses: Mapping[str, BranchStatus], site: str = ""
) -> tuple[dict[str, BranchStatus], bool | None]:
    """What `placed` gives, and whether Zippy answered: True if it did for each repository
    it was asked about, False if it didn't for one, and None if there was nothing to ask
    it from, with no environment running that could."""
    found = dict(statuses)
    now = time.monotonic()
    answered: bool | None = None
    for repo, (where, boxed) in _repos(envs, statuses, site).items():
        queued = lambda env: bool((pull := found[env.id].pr) and pull.in_queue)  # noqa: E731
        running = sorted((env for env in boxed if env.running), key=lambda env: not queued(env))
        line = None
        for env in running[:TRIES]:
            if (line := ask(env.id, repo, where)) is not None:
                SEEN[repo] = (now, line)
                break
        if running[:TRIES]:
            answered = (answered is not False) and line is not None
        if line is None and (seen := SEEN.get(repo)) and now - seen[0] < STANDS_FOR:
            line = seen[1]
        if line is None:
            continue
        for env in boxed:
            status = found[env.id]
            # The rest of its stack too, which is what a stack's rows show. Its own is the
            # one in the stack, so the two stay the same.
            pull = _placed(status.pr, line)
            stack = tuple(pull if q is status.pr else _placed(q, line) for q in status.stack)
            status = replace(status, pr=pull, stack=stack)
            if status.queue is None:
                status = replace(status, queue=line.long)
            found[env.id] = status
    return found, answered
