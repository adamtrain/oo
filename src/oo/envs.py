"""What an Ona environment looks like to us, and how to find one from a few typed characters."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PREFIX_VAR = "OO_BRANCH_PREFIX"
# Where your tickets live on the web, with {} where the ticket goes, like
# https://example.atlassian.net/browse/{}
TICKET_VAR = "OO_TICKET_URL"
# A ticket in a branch name: letters, a hyphen and a number, like fde-390.
TICKET = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,10})-(\d+)(?!\d)")

# IDs are UUIDv7s, which share a timestamp up front, so the end is what tells them apart.
SHORT_ID_LENGTH = 6

# What Ona reports when HEAD isn't on a branch, as jj always leaves it.
DETACHED = "(detached)"

# An environment's group is kept at the front of its name on Ona, with this between the two,
# as in `Exports / FDE-122 API`. Ona has nowhere else that takes it, and its name is the one
# thing about an environment that everything of yours can read and change, wherever it runs.
# One with a group and no name of its own ends with the bare slash: `Exports /`.
GROUP_SEP = " / "
# The longest name Ona takes for an environment, group and all.
MAX_TITLE = 80

# Most settled first, so the list shows what you're working on at the top.
PHASE_ORDER = ["running", "starting", "creating", "updating", "stopping", "stopped"]


def clean_group(group: str) -> str:
    """A group's name as it can be kept: on one line, with no slash to be taken for the end
    of it."""
    return " ".join(group.replace("/", "-").split())


def split_title(title: str) -> tuple[str, str]:
    """The group and the name in an environment's name on Ona. Either can be nothing."""
    title = " ".join(title.split())
    if title.endswith(GROUP_SEP.rstrip()) and title[: -len(GROUP_SEP.rstrip())].strip():
        return title[: -len(GROUP_SEP.rstrip())].strip(), ""
    group, found, name = title.partition(GROUP_SEP)
    return (group.strip(), name.strip()) if found and group.strip() else ("", title)


def join_title(group: str, name: str) -> str:
    """An environment's name on Ona, for it to be in `group` and called `name`."""
    group, name = clean_group(group), " ".join(name.split())
    if not group:
        return name
    return f"{group}{GROUP_SEP}{name}" if name else f"{group}{GROUP_SEP.rstrip()}"


def branch_prefix() -> str:
    """Your branch prefix from $OO_BRANCH_PREFIX, with a trailing slash if you left it off."""
    prefix = os.environ.get(PREFIX_VAR, "").strip()
    if prefix and prefix[-1].isalnum():
        prefix += "/"
    return prefix


def _dig(data: Any, *path: str | int) -> Any:
    for key in path:
        try:
            data = data[key]
        except (KeyError, IndexError, TypeError):
            return None
    return data


def _timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    # Ona can send nanoseconds, which fromisoformat won't take.
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


@dataclass(frozen=True, slots=True)
class Env:
    id: str
    name: str
    branch: str
    repo_url: str
    phase: str
    last_active: datetime | None
    changes: tuple[str, ...] = ()
    changed_count: int = 0
    commit: str = ""
    project_id: str = ""
    class_id: str = ""
    created: datetime | None = None
    checkout: str = ""
    started: str = ""  # when Ona last started it, as Ona says it: a new one for each start
    group: str = ""  # the group it's in, which is the front of its name on Ona

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Env:
        git = _dig(data, "status", "content", "git") or {}
        # Before the content is cloned, only the spec knows what's coming.
        initializer = _dig(data, "spec", "content", "initializer", "specs", 0, "git") or {}
        changes = tuple(c.get("path", "") for c in git.get("changedFiles") or [])
        phase = (_dig(data, "status", "phase") or "").removeprefix("ENVIRONMENT_PHASE_").lower()
        # Ona marks a stop or deletion in the spec straight away, but the phase lags behind.
        desired = (_dig(data, "spec", "desiredPhase") or "").removeprefix("ENVIRONMENT_PHASE_")
        if desired == "DELETED" and phase != "deleted":
            phase = "deleting"
        elif desired == "STOPPED" and phase in ("running", "starting", "creating", "updating"):
            phase = "stopping"
        created = _timestamp(_dig(data, "metadata", "createdAt"))
        checkout = _dig(data, "status", "content", "contentLocationInMachine") or ""
        if not checkout and initializer.get("checkoutLocation"):
            checkout = f"/workspaces/{initializer['checkoutLocation']}"
        branch = git.get("branch") or initializer.get("cloneTarget") or ""
        # The branch it was cloned from says nothing about where a detached HEAD is now, so go
        # without, and let the name or ID stand in for it.
        if branch == DETACHED:
            branch = ""
        group, name = split_title(_dig(data, "metadata", "name") or "")
        return cls(
            id=data.get("id", ""),
            name=name,
            branch=branch,
            repo_url=git.get("cloneUrl") or initializer.get("remoteUri") or "",
            phase=phase if phase and phase != "unspecified" else "unknown",
            last_active=_timestamp(_dig(data, "status", "activitySignal", "timestamp"))
            or _timestamp(_dig(data, "metadata", "lastStartedAt"))
            or created,
            changes=changes,
            changed_count=max(git.get("totalChangedFiles") or 0, len(changes)),
            commit=git.get("latestCommit") or "",
            project_id=_dig(data, "metadata", "projectId") or "",
            class_id=_dig(data, "spec", "machine", "class") or "",
            created=created,
            checkout=checkout,
            started=_dig(data, "metadata", "lastStartedAt") or "",
            group=group,
        )

    @property
    def title(self) -> str:
        """Its name on Ona: its group, if it's in one, and then its own name."""
        return join_title(self.group, self.name)

    @property
    def running(self) -> bool:
        return self.phase == "running"

    @property
    def short_id(self) -> str:
        return self.id[-SHORT_ID_LENGTH:]

    @property
    def repo(self) -> str:
        """Just the repository's name, e.g. `web`."""
        return self.repo_url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")

    @property
    def ticket(self) -> str:
        """The ticket its branch is named for, like `FDE-390`, or nothing if it isn't."""
        found = TICKET.search(self.branch)
        return f"{found[1].upper()}-{found[2]}" if found else ""

    @property
    def ticket_url(self) -> str:
        """Where that ticket is on the web, if $OO_TICKET_URL says where tickets are."""
        return self.ticket_at()

    def ticket_at(self, where: str = "") -> str:
        """Where that ticket is on the web, with tickets living at `where`.

        `where` has `{}` for the ticket to go in, or the ticket goes on the end of it. With
        none given, $OO_TICKET_URL says where they live, if it's set.
        """
        where = where.strip() or os.environ.get(TICKET_VAR, "").strip()
        if not where or not self.ticket:
            return ""
        return where.replace("{}", self.ticket) if "{}" in where else f"{where}/{self.ticket}"

    def short_branch(self, prefix: str) -> str:
        """What you'd type to mean this environment: its branch without your prefix."""
        if not self.branch:
            return self.name or self.id
        if prefix and self.branch.startswith(prefix) and len(self.branch) > len(prefix):
            return self.branch.removeprefix(prefix)
        return self.branch


def newest(envs: list[Env]) -> Env | None:
    """The most recently created environment."""
    dated = [e for e in envs if e.created]
    return max(dated, key=lambda e: e.created) if dated else None


def sort_envs(envs: list[Env]) -> list[Env]:
    """Running first, then everything else by how recently it was used."""

    def key(env: Env) -> tuple[int, float]:
        rank = PHASE_ORDER.index(env.phase) if env.phase in PHASE_ORDER else len(PHASE_ORDER)
        return rank, -(env.last_active.timestamp() if env.last_active else 0)

    return sorted(envs, key=key)


def by_branch(envs: list[Env]) -> list[Env]:
    """In order of branch, A to Z, whatever each is doing: where to look for one stays put.

    Numbers in a branch count as numbers, so `fde-9` comes before `fde-10`. Environments on
    the same branch go oldest first.
    """

    def key(env: Env) -> tuple[list[tuple[int, int, str]], float, str]:
        called = (env.branch or env.name or env.id).lower()
        parts = [
            (0, int(part), "") if part.isdigit() else (1, 0, part)
            for part in re.split(r"(\d+)", called)
            if part
        ]
        return parts, env.created.timestamp() if env.created else 0, env.id

    return sorted(envs, key=key)


class NoMatch(Exception):
    def __init__(self, query: str):
        super().__init__(query)
        self.query = query


class Ambiguous(Exception):
    def __init__(self, query: str, candidates: list[Env]):
        super().__init__(query)
        self.query = query
        self.candidates = candidates


def matches(envs: list[Env], query: str, prefix: str) -> list[Env]:
    """Environments matching `query`, from the tightest kind of match that finds any."""
    q = query.strip()
    if not q:
        return []
    lowered = q.lower()
    tiers = [
        lambda e: q in (e.id, e.name, e.title),
        lambda e: e.branch in (q, prefix + q),
        lambda e: e.branch.endswith("/" + q),
        lambda e: lowered in e.branch.lower() or (e.name and lowered in e.name.lower()),
        lambda e: e.id.startswith(lowered) or e.id.endswith(lowered),
    ]
    for tier in tiers:
        if hits := [e for e in envs if tier(e)]:
            return hits
    return []


def pick(envs: list[Env], query: str, prefix: str) -> Env:
    """The one environment `query` means, or Ambiguous if it could be several."""
    hits = matches(envs, query, prefix)
    if not hits:
        raise NoMatch(query)
    if len(hits) > 1:
        raise Ambiguous(query, sort_envs(hits))
    return hits[0]
