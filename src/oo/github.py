"""What GitHub knows about each environment's branch, asked through the gh CLI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from .envs import Env

REPO_URL = re.compile(r"(?:https://|ssh://git@|git@)github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?/?$")
SHA = re.compile(r"[0-9a-f]{40}")


class GitHubError(Exception):
    pass


class NoGh(GitHubError):
    pass


# What an approval is once work has been pushed since it was given: it no longer counts.
STALE = "stale approval"

# What GitHub calls the states of a check, sorted into how it turned out.
PASSED = {"SUCCESS", "NEUTRAL", "COMPLETED"}
FAILED = {"FAILURE", "ERROR", "TIMED_OUT", "CANCELLED", "ACTION_REQUIRED", "STARTUP_FAILURE"}
RUNNING = {"IN_PROGRESS", "PENDING", "QUEUED", "WAITING", "EXPECTED"}
SKIPPED = {"SKIPPED", "STALE"}


def _nodes(data: Any, *path: str) -> list[dict[str, Any]]:
    """The list of things at the end of `path` in what GitHub sent, or none if it isn't there."""
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    found = data.get("nodes") if isinstance(data, dict) else data
    return [node for node in found if isinstance(node, dict)] if isinstance(found, list) else []


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _who(author: Any) -> str:
    """Someone's login, or their team's name. GitHub has no author for accounts since deleted."""
    author = author if isinstance(author, dict) else {}
    return author.get("login") or author.get("name") or "someone"


def _dig(data: Any, *path: str) -> Any:
    """What's at the end of `path` in what GitHub sent, or None if it isn't there."""
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def _place(pr: dict[str, Any]) -> int | None:
    """A pull request's place in the merge queue, counting from 1. None if it isn't in one."""
    place = _dig(pr, "mergeQueueEntry", "position")
    return place if isinstance(place, int) else None


def _generated(commit: dict[str, Any]) -> bool:
    """Whether GitHub made `commit` itself, merging the base in when asked to update the branch."""
    merge = (_dig(commit, "parents", "totalCount") or 0) > 1
    by = (_dig(commit, "committer", "name"), _dig(commit, "committer", "email"))
    return merge and by == ("GitHub", "noreply@github.com")


def _stale(pr: dict[str, Any], review: dict[str, Any]) -> bool:
    """Whether work has been pushed since `review`, so that its approval no longer counts.

    Commits GitHub made itself to bring the branch up to date don't count as work. The
    review names the commit it was of. Where that's no longer among the pull request's
    commits, as after a rebase, it goes by what was committed after the review was given.
    """
    commits = [node.get("commit") or {} for node in _nodes(pr, "recent")]
    oids = [commit.get("oid") for commit in commits]
    of = _dig(review, "commit", "oid")
    if of in oids:
        since = commits[oids.index(of) + 1 :]
    else:
        given = _when(review.get("submittedAt"))
        since = [
            commit
            for commit in commits
            if given and (when := _when(commit.get("committedDate"))) and when > given
        ]
    return any(not _generated(commit) for commit in since)


def _rollup(pr: dict[str, Any]) -> dict[str, Any]:
    """What GitHub makes of the checks on the pull request's latest commit, all told."""
    commits = _nodes(pr, "commits")
    rollup = (commits[-1].get("commit") or {}).get("statusCheckRollup") if commits else None
    return rollup if isinstance(rollup, dict) else {}


@dataclass(frozen=True, slots=True)
class Checks:
    """How a pull request's checks stand: all told, and how many of each."""

    state: str = ""  # failing, running or passing, or nothing if it has no checks
    passed: int = 0
    failed: int = 0
    running: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        """How many there are that count: skipped ones don't."""
        return self.passed + self.failed + self.running

    @classmethod
    def count(cls, rollup: dict[str, Any], states: list[str]) -> Checks:
        """Checks from GitHub's own verdict on them, and the state each one is in."""
        verdict = rollup.get("state")
        return cls(
            state="failing"
            if verdict in ("FAILURE", "ERROR")
            else "running"
            if verdict in ("PENDING", "EXPECTED")
            else "passing"
            if verdict == "SUCCESS"
            else "",
            passed=sum(state in PASSED for state in states),
            failed=sum(state in FAILED for state in states),
            running=sum(state in RUNNING for state in states),
            skipped=sum(state in SKIPPED for state in states),
        )

    @classmethod
    def from_json(cls, pr: dict[str, Any]) -> Checks | None:
        """Checks from a pull request that came with counts of them. None if it didn't."""
        rollup = _rollup(pr)
        contexts = rollup.get("contexts")
        if not isinstance(contexts, dict):
            return None
        states: list[str] = []
        for key in ("checkRunCountsByState", "statusContextCountsByState"):
            for counted in contexts.get(key) or []:
                states += [counted.get("state") or ""] * (counted.get("count") or 0)
        return cls.count(rollup, states)


@dataclass(frozen=True, slots=True)
class Reviews:
    """Where a pull request's reviews have got to."""

    approved: tuple[str, ...] = ()  # who has, by login, of the work as it stands
    stale: tuple[str, ...] = ()  # who approved it before work was pushed since
    changes: tuple[str, ...] = ()  # who has asked for changes
    commented: tuple[str, ...] = ()  # who has only commented
    waiting: int = 0  # how many people and teams have been asked and haven't answered
    threads: int = 0  # how many review threads aren't resolved

    @classmethod
    def from_json(cls, pr: dict[str, Any]) -> Reviews | None:
        """Reviews from a pull request that came with them. None if it didn't."""
        if "latestReviews" not in pr:
            return None
        by_state: dict[str, list[str]] = {}
        for review in _nodes(pr, "latestReviews"):
            state = review.get("state") or ""
            if state == "APPROVED" and _stale(pr, review):
                state = "STALE"
            by_state.setdefault(state, []).append(_who(review.get("author")))
        return cls(
            approved=tuple(by_state.get("APPROVED", [])),
            stale=tuple(by_state.get("STALE", [])),
            changes=tuple(by_state.get("CHANGES_REQUESTED", [])),
            commented=tuple(by_state.get("COMMENTED", [])),
            waiting=(pr.get("reviewRequests") or {}).get("totalCount") or 0,
            threads=sum(not thread.get("isResolved") for thread in _nodes(pr, "reviewThreads")),
        )


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    state: str  # draft, open, approved, stale approval, changes requested, merged or closed
    url: str
    # The rest only comes when it's asked for, as the full-screen list does.
    title: str = ""
    checks: Checks | None = None
    reviews: Reviews | None = None
    conflicts: bool = False  # whether it can't be merged into its base as things stand
    comments: int = 0
    updated: datetime | None = None
    queued: int | None = None  # its place in the merge queue, counting from 1, if it's in one
    queue: int = 0  # how many are in that queue with it

    @property
    def open(self) -> bool:
        return self.state in ("draft", "open", "approved", STALE, "changes requested")

    @property
    def ready(self) -> bool:
        """Whether it's approved, passing and clear to merge."""
        return (
            self.state == "approved"
            and self.queued is None
            and self.checks is not None
            and self.checks.state == "passing"
            and not self.conflicts
            and not (self.reviews and self.reviews.threads)
        )

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> PullRequest:
        state = (data.get("state") or "").lower()
        reviews = Reviews.from_json(data)
        if state == "open":
            if data.get("isDraft"):
                state = "draft"
            elif data.get("reviewDecision") == "CHANGES_REQUESTED":
                state = "changes requested"
            elif reviews and reviews.stale and not reviews.approved:
                # Whatever GitHub makes of it, nobody has approved the work as it stands.
                state = STALE
            elif data.get("reviewDecision") == "APPROVED":
                state = "approved"
        return cls(
            number=data.get("number", 0),
            state=state,
            url=data.get("url", ""),
            title=data.get("title") or "",
            checks=Checks.from_json(data),
            reviews=reviews,
            conflicts=data.get("mergeable") == "CONFLICTING",
            comments=(data.get("comments") or {}).get("totalCount") or 0,
            updated=_when(data.get("updatedAt")),
            queued=_place(data),
            queue=_dig(data, "mergeQueueEntry", "mergeQueue", "entries", "totalCount") or 0,
        )


@dataclass(frozen=True, slots=True)
class BranchStatus:
    pr: PullRequest | None = None
    pushed: bool | None = None  # is the environment's latest commit on GitHub? None if unknown


def _repo(url: str) -> tuple[str, str] | None:
    match = REPO_URL.match(url)
    return (match[1], match[2]) if match else None


# What more to ask about each pull request for the full-screen list: how its checks and
# reviews stand, in counts, so that asking about every one of them stays a small question.
# The last few commits come too, to tell an approval of the work as it stands from an older one.
MORE = (
    " title mergeable updatedAt comments { totalCount } reviewRequests { totalCount }"
    " mergeQueueEntry { position mergeQueue { entries { totalCount } } }"
    " latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }"
    " recent: commits(last: 30) { nodes { commit {"
    " oid committedDate parents { totalCount } committer { name email } } } }"
    " reviewThreads(first: 100) { nodes { isResolved } }"
    " commits(last: 1) { nodes { commit { statusCheckRollup { state contexts {"
    " checkRunCountsByState { state count } statusContextCountsByState { state count }"
    " } } } } }"
)


def _ask(repo: tuple[str, str], envs: list[Env], more: bool = False) -> dict[str, BranchStatus]:
    """One GraphQL query per repository, covering every environment in it."""
    owner, name = repo
    params = ["$owner: String!", "$name: String!"]
    fields = []
    values = {"owner": owner, "name": name}
    for i, env in enumerate(envs):
        params.append(f"$b{i}: String!")
        values[f"b{i}"] = env.branch
        fields.append(
            f"p{i}: pullRequests(headRefName: $b{i}, first: 1, "
            "orderBy: {field: CREATED_AT, direction: DESC}) "
            f"{{ nodes {{ number state isDraft reviewDecision url{MORE if more else ''} }} }}"
        )
        if SHA.fullmatch(env.commit):
            params.append(f"$c{i}: GitObjectID!")
            values[f"c{i}"] = env.commit
            fields.append(f"c{i}: object(oid: $c{i}) {{ oid }}")
    query = (
        f"query({', '.join(params)}) "
        f"{{ repository(owner: $owner, name: $name) {{ {' '.join(fields)} }} }}"
    )
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in values.items():
        args += ["-f", f"{key}={value}"]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=30)
        data = json.loads(done.stdout or "{}")
    except subprocess.TimeoutExpired as e:
        raise GitHubError("GitHub took too long to answer.") from e
    except json.JSONDecodeError:
        data = {}
    repository = (data.get("data") or {}).get("repository")
    if repository is None:
        errors = [e.get("message", "") for e in data.get("errors") or []]
        raise GitHubError(
            "; ".join(errors) or done.stderr.strip() or f"No answer for {owner}/{name}."
        )

    statuses = {}
    for i, env in enumerate(envs):
        nodes = (repository.get(f"p{i}") or {}).get("nodes") or []
        pushed = repository[f"c{i}"] is not None if f"c{i}" in repository else None
        statuses[env.id] = BranchStatus(
            pr=PullRequest.from_json(nodes[0]) if nodes else None, pushed=pushed
        )
    return statuses


def lookup(envs: list[Env], more: bool = False) -> dict[str, BranchStatus]:
    """Each environment's pull request and push status, keyed by environment ID.

    Environments on main are left out: it has no pull request of its own to show. With
    `more`, each pull request comes with how its checks and reviews stand.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    by_repo: dict[tuple[str, str], list[Env]] = {}
    for env in envs:
        if env.branch and env.branch != "main" and (repo := _repo(env.repo_url)):
            by_repo.setdefault(repo, []).append(env)
    statuses: dict[str, BranchStatus] = {}
    with ThreadPoolExecutor() as pool:
        for found in pool.map(lambda repo: _ask(repo, by_repo[repo], more), by_repo):
            statuses.update(found)
    return statuses


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    state: str  # failed, running, passed or skipped
    url: str = ""


@dataclass(frozen=True, slots=True)
class Reviewer:
    name: str
    state: str  # approved, stale approval, changes requested, commented, dismissed or asked
    when: datetime | None = None


@dataclass(frozen=True, slots=True)
class Remark:
    """Something said on a pull request: a comment, a review, or a thread on a line of code."""

    kind: str  # comment, review or thread
    author: str
    body: str
    when: datetime | None = None
    where: str = ""  # for a thread, the file and line it's on
    resolved: bool = False
    replies: int = 0  # for a thread, how many more comments follow the first
    bot: bool = False  # whether a program said it, not a person
    said: str = ""  # for a review, what it came to: approved, changes requested or commented


@dataclass(frozen=True, slots=True)
class Detail:
    """A pull request in full: what its page on GitHub would tell you."""

    number: int
    title: str
    url: str
    state: str
    base: str = ""
    additions: int = 0
    deletions: int = 0
    files: int = 0
    conflicts: bool = False
    behind: bool = False  # whether its base has moved on since it branched
    blocked: bool = False  # whether GitHub won't let it merge yet
    auto_merge: bool = False
    queued: int | None = None  # its place in the merge queue, counting from 1, if it's in one
    queue: int = 0  # how many are in that queue with it
    updated: datetime | None = None
    checks: tuple[Check, ...] = ()
    reviewers: tuple[Reviewer, ...] = ()
    remarks: tuple[Remark, ...] = ()  # oldest first

    @property
    def tally(self) -> Checks:
        states = {
            "failed": "FAILURE",
            "running": "PENDING",
            "passed": "SUCCESS",
            "skipped": "SKIPPED",
        }
        counted = [states[check.state] for check in self.checks]
        verdict = (
            "FAILURE" if "FAILURE" in counted else "PENDING" if "PENDING" in counted else "SUCCESS"
        )
        return Checks.count({"state": verdict if counted else ""}, counted)


DETAIL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    number title url state isDraft reviewDecision baseRefName additions deletions changedFiles
    mergeable mergeStateStatus updatedAt
    autoMergeRequest { enabledAt }
    mergeQueueEntry { position mergeQueue { entries { totalCount } } }
    recent: commits(last: 100) { nodes { commit {
      oid committedDate parents { totalCount } committer { name email }
    } } }
    commits(last: 1) { nodes { commit { statusCheckRollup { state contexts(first: 100) { nodes {
      __typename
      ... on CheckRun { name status conclusion detailsUrl }
      ... on StatusContext { context state targetUrl }
    } } } } } }
    reviewRequests(first: 30) { nodes { requestedReviewer {
      ... on User { login } ... on Team { name } ... on Bot { login } ... on Mannequin { login }
    } } }
    latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }
    reviews(last: 30) { nodes { state submittedAt body author { __typename login } } }
    comments(last: 40) { nodes { createdAt body author { __typename login } } }
    reviewThreads(last: 50) { nodes { isResolved path line
      comments(first: 1) { totalCount nodes { createdAt body author { __typename login } } }
    } }
  } }
}
"""


def _sorted_state(state: str) -> str:
    if state in FAILED:
        return "failed"
    if state in RUNNING:
        return "running"
    return "skipped" if state in SKIPPED else "passed"


def parse_detail(pr: dict[str, Any]) -> Detail:
    """A pull request in full, from what GitHub sent about it."""
    checks = []
    for context in _nodes(_rollup(pr), "contexts"):
        if context.get("__typename") == "StatusContext":
            name, state, url = (
                context.get("context"),
                context.get("state"),
                context.get("targetUrl"),
            )
        else:
            # One that's still going has no conclusion yet, only a status.
            state = context.get("conclusion") or context.get("status")
            name, url = context.get("name"), context.get("detailsUrl")
        checks.append(Check(name or "a check", _sorted_state(state or ""), url or ""))
    order = {"failed": 0, "running": 1, "passed": 2, "skipped": 3}
    checks.sort(key=lambda check: (order[check.state], check.name.lower()))

    said = {
        "APPROVED": "approved",
        "CHANGES_REQUESTED": "changes requested",
        "COMMENTED": "commented",
        "DISMISSED": "dismissed",
    }
    reviewers = [
        Reviewer(
            _who(r.get("author")),
            STALE
            if r.get("state") == "APPROVED" and _stale(pr, r)
            else said.get(r.get("state") or "", "commented"),
            _when(r.get("submittedAt")),
        )
        for r in _nodes(pr, "latestReviews")
    ]
    answered = {reviewer.name for reviewer in reviewers}
    for request in _nodes(pr, "reviewRequests"):
        name = _who(request.get("requestedReviewer"))
        if name not in answered:
            reviewers.append(Reviewer(name, "asked"))

    def bot(author: Any) -> bool:
        return isinstance(author, dict) and author.get("__typename") == "Bot"

    remarks = [
        Remark(
            "comment",
            _who(c.get("author")),
            c.get("body") or "",
            _when(c.get("createdAt")),
            bot=bot(c.get("author")),
        )
        for c in _nodes(pr, "comments")
    ]
    for review in _nodes(pr, "reviews"):
        # A review with nothing written in it is only its verdict, which the reviewers show.
        if (review.get("body") or "").strip():
            remarks.append(
                Remark(
                    "review",
                    _who(review.get("author")),
                    review["body"],
                    _when(review.get("submittedAt")),
                    said=said.get(review.get("state") or "", "commented"),
                    bot=bot(review.get("author")),
                )
            )
    for thread in _nodes(pr, "reviewThreads"):
        comments = thread.get("comments") or {}
        first = (_nodes(comments) or [{}])[0]
        line = f":{thread['line']}" if thread.get("line") else ""
        remarks.append(
            Remark(
                "thread",
                _who(first.get("author")),
                first.get("body") or "",
                _when(first.get("createdAt")),
                where=f"{thread.get('path') or ''}{line}",
                resolved=bool(thread.get("isResolved")),
                replies=max((comments.get("totalCount") or 1) - 1, 0),
                bot=bot(first.get("author")),
            )
        )
    remarks.sort(key=lambda remark: remark.when.timestamp() if remark.when else 0)

    summary = PullRequest.from_json(pr)
    return Detail(
        number=summary.number,
        title=summary.title,
        url=summary.url,
        state=summary.state,
        base=pr.get("baseRefName") or "",
        additions=pr.get("additions") or 0,
        deletions=pr.get("deletions") or 0,
        files=pr.get("changedFiles") or 0,
        conflicts=summary.conflicts,
        behind=pr.get("mergeStateStatus") == "BEHIND",
        blocked=pr.get("mergeStateStatus") == "BLOCKED",
        auto_merge=bool(pr.get("autoMergeRequest")),
        queued=summary.queued,
        queue=summary.queue,
        updated=summary.updated,
        checks=tuple(checks),
        reviewers=tuple(reviewers),
        remarks=tuple(remarks),
    )


def detail(repo_url: str, number: int) -> Detail:
    """Everything about one pull request. Raises GitHubError if GitHub won't say."""
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    repo = _repo(repo_url)
    if repo is None:
        raise GitHubError("That repository isn't on GitHub.")
    args = ["gh", "api", "graphql", "-f", f"query={DETAIL}", "-f", f"owner={repo[0]}"]
    args += ["-f", f"name={repo[1]}", "-F", f"number={number}"]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=30)
        data = json.loads(done.stdout or "{}")
    except subprocess.TimeoutExpired as e:
        raise GitHubError("GitHub took too long to answer.") from e
    except json.JSONDecodeError:
        data = {}
    pr = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")
    if not isinstance(pr, dict):
        errors = [e.get("message", "") for e in data.get("errors") or []]
        raise GitHubError("; ".join(errors) or done.stderr.strip() or f"No pull request #{number}.")
    return parse_detail(pr)
