"""Which environments want a second look: ones costing money for nothing, or holding work."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .envs import Env
from .github import BranchStatus, PullRequest

# How long a running environment can go with nothing happening in it before it's flagged.
IDLE_AFTER = timedelta(hours=1)

# What a pull request's unresolved review threads are to you. They're only counted, or the
# comments in them that are new to you are flagged, or they hold it up until they're resolved.
COUNT, NEW, BLOCK = "count", "new", "block"
THREADS = (COUNT, NEW, BLOCK)


@dataclass(frozen=True, slots=True)
class Flag:
    kind: str  # idle, merged, unpushed, ci, changes, comments, threads, conflicts or ready
    short: str  # for the list, e.g. `idle 3h`
    detail: str  # a sentence saying what's up
    good: bool = False  # whether it's good news, like a pull request that's ready to merge


def span(length: timedelta) -> str:
    """e.g. `45m`, `3h` or `2d`"""
    minutes = int(length.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}m"
    return f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // (24 * 60)}d"


def unpushed(env: Env, status: BranchStatus | None) -> str:
    """The work in `env` that hasn't been pushed, e.g. `3 uncommitted files`, or nothing."""
    parts = []
    if env.changed_count:
        parts.append(f"{env.changed_count} uncommitted file{'s' if env.changed_count > 1 else ''}")
    if status and status.pushed is False:
        parts.append("an unpushed commit")
    return " and ".join(parts)


def flags(
    env: Env,
    status: BranchStatus | None,
    now: datetime | None = None,
    threads: str = NEW,
) -> list[Flag]:
    """What's worth knowing about `env` that its row in the list doesn't already shout.

    `threads` is what its pull request's unresolved review threads are to you.
    """
    pr = status.pr if status else None
    held = status.holding(pr) if status is not None and pr is not None else ()
    return instance(env, status, now) + (review(pr, threads, held) if pr is not None else [])


def instance(env: Env, status: BranchStatus | None, now: datetime | None = None) -> list[Flag]:
    """What's worth knowing about `env` itself, and not how its pull request is getting on:
    whether it's idle, holding work, or done with now its pull request is merged."""
    found = []
    work = unpushed(env, status)
    quiet = (now or datetime.now(UTC)) - env.last_active if env.last_active else None
    if env.running and quiet is not None and quiet >= IDLE_AFTER:
        found.append(
            Flag(
                "idle",
                f"idle {span(quiet)}",
                f"Running, with nothing happening in it for {span(quiet)}.",
            )
        )
    pr = status.pr if status else None
    merged = pr is not None and pr.state == "merged" and env.phase not in ("deleting", "deleted")
    if pr is not None and merged and work:
        found.append(
            Flag(
                "merged",
                "merged, not pushed",
                f"Pull request #{pr.number} is merged, but it still has {work}.",
            )
        )
    elif pr is not None and merged:
        found.append(
            Flag(
                "merged",
                "merged",
                f"Pull request #{pr.number} is merged.",
            )
        )
    elif env.phase == "stopped" and work:
        found.append(Flag("unpushed", "not pushed", f"Stopped with {work}, not yet pushed."))
    return found


def review(pr: PullRequest, threads: str = NEW, held: Sequence[PullRequest] = ()) -> list[Flag]:
    """What an open pull request wants of you, going by its checks and reviews.

    `held` is what below it in its stack keeps it from being ready, as `holding` finds:
    while there's any, it isn't said to be ready, however it stands itself. What's wrong
    with those is said of them, so nothing more is said of it.

    Unresolved review threads don't stop GitHub merging it, so they never keep it from being
    ready unless `threads` is BLOCK, which flags them as if they did. As NEW, what's flagged
    is the comments in them that are new to you: someone else's, made since you last said
    anything on the pull request, with no reaction of yours. So are the ones under the pull
    request that people wrote. As COUNT, nothing is.
    An approval gone stale isn't flagged either: the Review column says so, and that's enough.

    A request for changes is flagged for as long as it stands, which is until whoever made
    it is asked to review again.

    A draft's failing checks aren't flagged: it's a draft because it isn't finished. And
    nothing at all is said of one in the merge queue: it's on its way, and wants nothing of
    you. Nor is one GitHub is to merge itself said to be ready, for the same reason, or one
    with the box ticked that has a merge queue GitHub doesn't run take it.
    """
    found = []
    if not pr.open or pr.in_queue:
        return found
    checks, reviews = pr.checks, pr.reviews
    if checks and checks.state == "failing" and pr.state != "draft":
        found.append(
            Flag(
                "ci",
                "CI failing",
                f"{checks.failed} of {checks.total} checks on #{pr.number} failed.",
            )
        )
    if reviews and reviews.changes:
        who = " and ".join(reviews.changes)
        found.append(Flag("changes", "changes asked", f"{who} asked for changes on #{pr.number}."))
    if reviews and (count := reviews.new + reviews.under) and threads == NEW:
        comments = "1 comment is" if count == 1 else f"{count} comments are"
        since = "since you last said anything there"
        if not reviews.under:
            where = f"in review threads on #{pr.number}, {since}."
        elif not reviews.new:
            where = f"under #{pr.number}, {since}."
        else:
            both = f"{reviews.new} in review threads and {reviews.under} under it"
            where = f"on #{pr.number}, {since}: {both}."
        short = f"{count} new comment{'' if count == 1 else 's'}"
        found.append(Flag("comments", short, f"{comments} new {where}"))
    unresolved = threads == BLOCK and reviews is not None and reviews.threads > 0
    if reviews and unresolved:
        count = reviews.threads
        threads = "1 review thread is" if count == 1 else f"{count} review threads are"
        found.append(
            Flag(
                "threads",
                f"{count} thread{'' if count == 1 else 's'}",
                f"{threads} unresolved on #{pr.number}.",
            )
        )
    if pr.conflicts:
        found.append(Flag("conflicts", "conflicts", f"#{pr.number} conflicts with its base."))
    # One that's asked to merge once it can is on its way as soon as it's ready, with nothing
    # for you to do.
    if pr.ready and not unresolved and not held and not pr.asked:
        found.append(
            Flag(
                "ready",
                "ready to merge",
                f"#{pr.number} is approved, passing and clear to merge.",
                good=True,
            )
        )
    return found
