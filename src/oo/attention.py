"""Which environments want a second look: ones costing money for nothing, or holding work."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .envs import Env
from .github import BranchStatus

# How long a running environment can go with nothing happening in it before it's flagged.
IDLE_AFTER = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Flag:
    kind: str  # idle, merged or unsaved
    short: str  # for the list, e.g. `idle 3h`
    detail: str  # a sentence saying what's up, and what to do about it


def span(length: timedelta) -> str:
    """e.g. `45m`, `3h` or `2d`"""
    minutes = int(length.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)}m"
    return f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // (24 * 60)}d"


def unsaved(env: Env, status: BranchStatus | None) -> str:
    """The work in `env` that GitHub doesn't have, e.g. `3 uncommitted files`, or nothing."""
    parts = []
    if env.changed_count:
        parts.append(f"{env.changed_count} uncommitted file{'s' if env.changed_count > 1 else ''}")
    if status and status.pushed is False:
        parts.append("an unpushed commit")
    return " and ".join(parts)


def flags(env: Env, status: BranchStatus | None, now: datetime | None = None) -> list[Flag]:
    """What's worth knowing about `env` that its row in the list doesn't already shout."""
    found = []
    work = unsaved(env, status)
    quiet = (now or datetime.now(UTC)) - env.last_active if env.last_active else None
    if env.running and quiet is not None and quiet >= IDLE_AFTER:
        found.append(
            Flag(
                "idle",
                f"idle {span(quiet)}",
                f"Running, with nothing happening in it for {span(quiet)}. Press s to stop it.",
            )
        )
    pr = status.pr if status else None
    merged = pr is not None and pr.state == "merged" and env.phase not in ("deleting", "deleted")
    if pr is not None and merged and work:
        found.append(
            Flag(
                "merged",
                "merged, unsaved work",
                f"Pull request #{pr.number} is merged, but it still has {work}.",
            )
        )
    elif pr is not None and merged:
        found.append(
            Flag(
                "merged",
                "merged",
                f"Pull request #{pr.number} is merged, so it's safe to delete. Press d.",
            )
        )
    elif env.phase == "stopped" and work:
        found.append(
            Flag("unsaved", "unsaved work", f"Stopped with {work}, which GitHub doesn't have.")
        )
    return found
