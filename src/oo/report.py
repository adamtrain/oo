"""How things stand, as JSON: what `oo ls --json` and its like print.

It's for whatever drives oo that isn't a person at a terminal, like a Claude Code session
that looks after other sessions. It says what the list says, in words that stay put: a
script can count on these names, where it couldn't on a table's columns.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from . import attention, tmux
from .envs import Env
from .github import BranchStatus, PullRequest


def _when(when: datetime | None) -> str | None:
    return when.isoformat() if when else None


def pull_request(pr: PullRequest, status: BranchStatus | None = None) -> dict[str, Any]:
    """A pull request, and how its checks and reviews stand if GitHub was asked for those.
    It's only ready if all it's stacked on in `status`'s stack is too."""
    found: dict[str, Any] = {
        "number": pr.number,
        "state": pr.state,
        "url": pr.url,
        "title": pr.title,
        "conflicts": pr.conflicts,
        "queued": pr.queued if pr.queued is not None else pr.place or None,
        "automerge": pr.automerge,
        "ready": status.ready(pr) if status is not None else pr.ready,
    }
    if pr.checks is not None:
        found["checks"] = {
            "state": pr.checks.state,
            "passed": pr.checks.passed,
            "failed": pr.checks.failed,
            "running": pr.checks.running,
        }
    if pr.reviews is not None:
        found["reviews"] = {
            "approved": list(pr.reviews.approved),
            "stale": list(pr.reviews.stale),
            "changes": list(pr.reviews.changes),
            "unresolved_threads": pr.reviews.threads,
            "new_comments": pr.reviews.new + pr.reviews.under,
        }
    return found


def environment(
    env: Env, status: BranchStatus | None, group: str | None = None, threads: str = attention.NEW
) -> dict[str, Any]:
    """An environment as the list shows it: where it is, its work, its pull request, your
    group for it, and what it wants of you."""
    pr = status.pr if status else None
    flags = attention.flags(env, status, threads=threads)
    return {
        "id": env.id,
        "name": env.name,
        "branch": env.branch,
        "repo": env.repo,
        "phase": env.phase,
        "group": group,
        "ticket": env.ticket,
        "last_active": _when(env.last_active),
        "created": _when(env.created),
        "uncommitted": env.changed_count,
        # Whether its latest commit is on GitHub. None is GitHub not having been asked.
        "pushed": status.pushed if status else None,
        "pull_request": pull_request(pr, status) if pr else None,
        "attention": [flag.short for flag in flags if not flag.good],
    }


def session(env: Env, kept: tmux.Kept, needs: str = "") -> dict[str, Any]:
    """A Claude Code session running in an environment, and what it's doing. `needs` is
    what one that has yet to begin is stopped at, if that's known."""
    return {
        "environment": env.id,
        "branch": env.branch,
        "session": kept.name,
        "label": kept.label,
        # idle is back at its prompt, working is in the middle of a turn, and waiting is
        # stopped at something only a person can answer. None is one with no hooks to say.
        "state": kept.state or None,
        # What a person has to do in it before it begins anything: sign-in, setup, which is
        # Claude Code's first-run screens, or trust, for whether the folder is trusted.
        "needs": needs or None,
        "conversation": kept.session or None,
        "started": _when(kept.created),
    }
