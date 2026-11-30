"""Which environments want a second look: ones costing money for nothing, or holding work."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .envs import Env
from .github import STALE, BranchStatus, PullRequest

# How long a running environment can go with nothing happening in it before it's flagged.
IDLE_AFTER = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Flag:
    kind: str  # idle, merged, unpushed, ci, changes, stale, threads, conflicts, queued or ready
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
    threads_block: bool = False,
) -> list[Flag]:
    """What's worth knowing about `env` that its row in the list doesn't already shout.

    Unresolved review threads on its pull request only come into it with `threads_block`.
    """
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
                f"Pull request #{pr.number} is merged, so it's safe to delete.",
            )
        )
    elif env.phase == "stopped" and work:
        found.append(Flag("unpushed", "not pushed", f"Stopped with {work}, not yet pushed."))
    return found + (review(pr, threads_block) if pr is not None else [])


def review(pr: PullRequest, threads_block: bool = False) -> list[Flag]:
    """What an open pull request wants of you, going by its checks and reviews.

    Unresolved review threads don't stop GitHub merging it, so they aren't flagged, and
    don't keep it from being ready, unless `threads_block` says to treat them as if they did.

    A draft's failing checks aren't flagged: it's a draft because it isn't finished. Nor are
    those of one in the merge queue, which has its checks in hand.
    """
    found = []
    if not pr.open:
        return found
    checks, reviews = pr.checks, pr.reviews
    waiting = pr.queued is not None
    if checks and checks.state == "failing" and pr.state != "draft" and not waiting:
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
    if reviews and reviews.stale and not reviews.approved:
        who = " and ".join(reviews.stale)
        found.append(
            Flag(
                "stale",
                STALE,
                f"{who} approved #{pr.number} before its latest work was pushed, so the "
                "approval no longer counts.",
            )
        )
    held = threads_block and reviews is not None and reviews.threads > 0
    if reviews and held:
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
    if waiting:
        of = f" of {pr.queue}" if pr.queue >= (pr.queued or 0) else ""
        found.append(
            Flag(
                "queued",
                "in merge queue",
                f"#{pr.number} is in the merge queue: {pr.queued}{of}.",
                good=True,
            )
        )
    if pr.ready and not held:
        found.append(
            Flag(
                "ready",
                "ready to merge",
                f"#{pr.number} is approved, passing and clear to merge.",
                good=True,
            )
        )
    return found
