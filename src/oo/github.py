"""What GitHub knows about each environment's branch, asked through the gh CLI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Collection, Iterable, Mapping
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
class Check:
    name: str
    state: str  # failed, running, passed or skipped
    url: str = ""


def _sorted_state(state: str) -> str:
    if state in FAILED:
        return "failed"
    if state in RUNNING:
        return "running"
    return "skipped" if state in SKIPPED else "passed"


def _checks(pr: dict[str, Any], blocking: Collection[str] = ()) -> list[Check]:
    """The checks a pull request's merge waits on, as they stand: the latest run of each,
    with the failed first.

    Those are the ones GitHub says are required of it, and any named in `blocking`: checks
    that hold a merge up by some other means, which GitHub can't be asked about. The rest
    are left out, since they change nothing about whether it merges. A pull request with
    none of either has nothing required of it, so there all its checks are given.

    A check that's run again leaves its earlier runs on the commit, often cancelled when
    the new one took over. GitHub has no way to ask for only the current ones, but its
    pages show the latest run of each job in each workflow, for each kind of event that
    sets it off. So does oo: the older ones say nothing about how things stand now.
    """
    latest: dict[tuple[str, str, str], tuple[int, bool, Check]] = {}
    named = {name.strip().lower() for name in blocking}
    for context in _nodes(_rollup(pr), "contexts"):
        if context.get("__typename") == "StatusContext":
            name, state, url = (
                context.get("context"),
                context.get("state"),
                context.get("targetUrl"),
            )
            of, event, run = "", "", 0
        else:
            # One that's still going has no conclusion yet, only a status.
            state = context.get("conclusion") or context.get("status")
            name, url = context.get("name"), context.get("detailsUrl")
            of = _dig(context, "checkSuite", "workflowRun", "workflow", "name") or ""
            event = _dig(context, "checkSuite", "workflowRun", "event") or ""
            run = context.get("databaseId") or 0  # these only ever go up
        key = (of, event, name or "a check")
        if key not in latest or run >= latest[key][0]:
            holds = context.get("isRequired") is True or key[2].lower() in named
            latest[key] = (run, holds, Check(key[2], _sorted_state(state or ""), url or ""))
    held = [check for _, holds, check in latest.values() if holds]
    order = {"failed": 0, "running": 1, "passed": 2, "skipped": 3}
    return sorted(
        held or (check for _, _, check in latest.values()),
        key=lambda c: (order[c.state], c.name.lower()),
    )


@dataclass(frozen=True, slots=True)
class Checks:
    """How a pull request's checks stand: all told, and how many of each."""

    state: str = ""  # failing, running or passing, or nothing if it has no checks that count
    passed: int = 0
    failed: int = 0
    running: int = 0
    skipped: int = 0

    @property
    def total(self) -> int:
        """How many there are that count: skipped ones don't."""
        return self.passed + self.failed + self.running

    @classmethod
    def of(cls, checks: Iterable[Check]) -> Checks:
        """How `checks` stand between them: failing if any failed, or else running if any is."""
        counted = dict.fromkeys(("passed", "failed", "running", "skipped"), 0)
        for check in checks:
            counted[check.state] += 1
        state = (
            "failing"
            if counted["failed"]
            else "running"
            if counted["running"]
            else "passing"
            if counted["passed"]
            else ""
        )
        return cls(state, **counted)

    @classmethod
    def from_json(cls, pr: dict[str, Any], blocking: Collection[str] = ()) -> Checks | None:
        """Checks from a pull request that came with them. None if it didn't."""
        if not isinstance(_rollup(pr).get("contexts"), dict):
            return None
        return cls.of(_checks(pr, blocking))


def _unresolved(thread: dict[str, Any], ignored: Mapping[str, int]) -> bool:
    """Whether a review thread is unresolved, and not one you've said to ignore.

    `ignored` has how many comments each ignored thread had at the time, by its ID. One
    with more in it since is no longer ignored.
    """
    said = _dig(thread, "comments", "totalCount") or 0
    passed_over = thread.get("id") in ignored and said <= ignored[thread["id"]]
    return not thread.get("isResolved") and not passed_over


@dataclass(frozen=True, slots=True)
class Reviews:
    """Where a pull request's reviews have got to."""

    approved: tuple[str, ...] = ()  # who has, by login, of the work as it stands
    stale: tuple[str, ...] = ()  # who approved it before work was pushed since
    changes: tuple[str, ...] = ()  # who has asked for changes
    commented: tuple[str, ...] = ()  # who has only commented
    waiting: int = 0  # how many people and teams have been asked and haven't answered
    threads: int = 0  # how many review threads aren't resolved, leaving out ignored ones

    @classmethod
    def from_json(
        cls, pr: dict[str, Any], ignored: Mapping[str, int] | None = None
    ) -> Reviews | None:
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
            threads=sum(_unresolved(t, ignored or {}) for t in _nodes(pr, "reviewThreads")),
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
        """Whether it's approved, passing and clear to merge.

        Unresolved review threads don't come into it: GitHub merges with them open.
        """
        return (
            self.state == "approved"
            and self.queued is None
            and self.checks is not None
            and self.checks.state == "passing"
            and not self.conflicts
        )

    @classmethod
    def from_json(
        cls,
        data: dict[str, Any],
        ignored: Mapping[str, int] | None = None,
        blocking: Collection[str] = (),
    ) -> PullRequest:
        state = (data.get("state") or "").lower()
        reviews = Reviews.from_json(data, ignored)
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
            checks=Checks.from_json(data, blocking),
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
    queue: int | None = None  # how many are in its repository's merge queue. None if it has none


def _repo(url: str) -> tuple[str, str] | None:
    match = REPO_URL.match(url)
    return (match[1], match[2]) if match else None


# A commit's checks, a hundred at a time. `@after` is where a later page starts. `@number`
# is the pull request's: whether a check is required depends on where it's merging to.
CONTEXTS = (
    "contexts(first: 100@after) { pageInfo { hasNextPage endCursor } nodes { __typename"
    " ... on CheckRun { name status conclusion detailsUrl databaseId"
    " isRequired(pullRequestNumber: @number)"
    " checkSuite { workflowRun { event workflow { name } } } }"
    " ... on StatusContext { context state targetUrl"
    " isRequired(pullRequestNumber: @number) } } }"
)
# The most pages of them to go back for. More than this is somebody's runaway workflow.
PAGES = 5
REST = (
    "query($owner: String!, $name: String!, $number: Int!, $after: String!) {"
    " repository(owner: $owner, name: $name) { pullRequest(number: $number) {"
    " commits(last: 1) { nodes { commit { statusCheckRollup { "
    + CONTEXTS.replace("@after", ", after: $after").replace("@number", "$number")
    + " } } } } } } }"
)

# What's asked about every pull request, and what more for the full-screen list: how its
# checks and reviews stand. That takes its number, so it's asked once that's known.
BRIEF = "number state isDraft reviewDecision url"
# The last few commits come too, to tell an approval of the work as it stands from an older one.
MORE = (
    " title mergeable updatedAt comments { totalCount } reviewRequests { totalCount }"
    " mergeQueueEntry { position mergeQueue { entries { totalCount } } }"
    " latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }"
    " recent: commits(last: 30) { nodes { commit {"
    " oid committedDate parents { totalCount } committer { name email } } } }"
    " reviewThreads(first: 100) { nodes { id isResolved comments { totalCount } } }"
    " commits(last: 1) { nodes { commit { statusCheckRollup { "
    + CONTEXTS.replace("@after", "")
    + " } } } }"
)


def _gh(query: str, **values: str | int) -> tuple[dict[str, Any], str]:
    """Put a question to GitHub. Gives what it sent back, and anything gh said went wrong."""
    args = ["gh", "api", "graphql", "-f", f"query={query}"]
    for key, value in values.items():
        args += ["-F" if isinstance(value, int) else "-f", f"{key}={value}"]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=30)
        data = json.loads(done.stdout or "{}")
    except subprocess.TimeoutExpired as e:
        raise GitHubError("GitHub took too long to answer.") from e
    except json.JSONDecodeError:
        data = {}
    return (data if isinstance(data, dict) else {}), done.stderr.strip()


def _rest_of_checks(repo: tuple[str, str], pr: dict[str, Any]) -> None:
    """Add to `pr` the checks past its first hundred, if it has that many.

    Runs pile up on a commit each time its checks are run again. What it can't get, it
    does without.
    """
    contexts = _rollup(pr).get("contexts")
    if not isinstance(contexts, dict):
        return
    for _ in range(PAGES):
        page = contexts.get("pageInfo")
        if not isinstance(page, dict) or not page.get("hasNextPage") or not page.get("endCursor"):
            return
        try:
            data, _ = _gh(
                REST,
                owner=repo[0],
                name=repo[1],
                number=pr.get("number") or 0,
                after=page["endCursor"],
            )
        except GitHubError:
            return
        more = _rollup(_dig(data, "data", "repository", "pullRequest") or {}).get("contexts")
        if not isinstance(more, dict):
            return
        contexts["nodes"] = [*_nodes(contexts), *_nodes(more)]
        contexts["pageInfo"] = more.get("pageInfo")


def _repository(query: str, repo: tuple[str, str], **values: str) -> dict[str, Any]:
    """What GitHub says of `repo`, asked `query`."""
    owner, name = repo
    data, problem = _gh(query, owner=owner, name=name, **values)
    repository = (data.get("data") or {}).get("repository")
    if not isinstance(repository, dict):
        errors = [e.get("message", "") for e in data.get("errors") or []]
        raise GitHubError("; ".join(errors) or problem or f"No answer for {owner}/{name}.")
    return repository


def _ask(
    repo: tuple[str, str],
    envs: list[Env],
    more: bool,
    ignored: Mapping[str, int],
    blocking: Collection[str],
) -> dict[str, BranchStatus]:
    """One GraphQL query per repository, covering every environment in it.

    With `more`, a second follows for the pull requests the first one found.
    """
    params = ["$owner: String!", "$name: String!"]
    fields = []
    values = {}
    for i, env in enumerate(envs):
        params.append(f"$b{i}: String!")
        values[f"b{i}"] = env.branch
        fields.append(
            f"p{i}: pullRequests(headRefName: $b{i}, first: 1, "
            f"orderBy: {{field: CREATED_AT, direction: DESC}}) {{ nodes {{ {BRIEF} }} }}"
        )
        if SHA.fullmatch(env.commit):
            params.append(f"$c{i}: GitObjectID!")
            values[f"c{i}"] = env.commit
            fields.append(f"c{i}: object(oid: $c{i}) {{ oid }}")
    if more:
        fields.append("queue: mergeQueue { entries { totalCount } }")
    query = "query(%s) { repository(owner: $owner, name: $name) { %s } }"
    repository = _repository(query % (", ".join(params), " ".join(fields)), repo, **values)

    pulls: dict[int, dict[str, Any]] = {}
    for i in range(len(envs)):
        nodes = (repository.get(f"p{i}") or {}).get("nodes") or []
        if nodes and isinstance(nodes[0], dict):
            pulls[i] = nodes[0]
    numbered = {i: n for i, pr in pulls.items() if isinstance(n := pr.get("number"), int)}
    if more and numbered:
        fields = [
            f"q{i}: pullRequest(number: {n}) {{ {BRIEF}{MORE.replace('@number', str(n))} }}"
            for i, n in numbered.items()
        ]
        full = _repository(query % (", ".join(params[:2]), " ".join(fields)), repo)
        for i in numbered:
            if isinstance(found := full.get(f"q{i}"), dict):
                pulls[i] = found
                _rest_of_checks(repo, found)

    statuses = {}
    queue = _dig(repository, "queue", "entries", "totalCount")
    for i, env in enumerate(envs):
        pushed = repository[f"c{i}"] is not None if f"c{i}" in repository else None
        statuses[env.id] = BranchStatus(
            pr=PullRequest.from_json(pulls[i], ignored, blocking) if i in pulls else None,
            pushed=pushed,
            queue=queue if isinstance(queue, int) else None,
        )
    return statuses


def lookup(
    envs: list[Env],
    more: bool = False,
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
) -> dict[str, BranchStatus]:
    """Each environment's pull request and push status, keyed by environment ID.

    Environments on main are left out: it has no pull request of its own to show. With
    `more`, each pull request comes with how its checks and reviews stand. Review threads
    in `ignored` aren't counted, until more is said in them. Only the checks its merge
    waits on are: the required ones, and any named in `blocking`.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    by_repo: dict[tuple[str, str], list[Env]] = {}
    for env in envs:
        if env.branch and env.branch != "main" and (repo := _repo(env.repo_url)):
            by_repo.setdefault(repo, []).append(env)
    statuses: dict[str, BranchStatus] = {}
    with ThreadPoolExecutor() as pool:
        ask = lambda repo: _ask(repo, by_repo[repo], more, ignored or {}, blocking)  # noqa: E731
        asked = pool.map(ask, by_repo)
        for found in asked:
            statuses.update(found)
    return statuses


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
    id: str = ""  # for a thread, what GitHub knows it by
    ignored: bool = False  # for a thread, whether you've said to ignore it as it stands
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
        return Checks.of(self.checks)

    @property
    def unresolved(self) -> tuple[Remark, ...]:
        """Its review threads that aren't resolved, leaving out the ones you've ignored."""
        return tuple(
            r for r in self.remarks if r.kind == "thread" and not r.resolved and not r.ignored
        )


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
    commits(last: 1) { nodes { commit { statusCheckRollup { @contexts } } } }
    reviewRequests(first: 30) { nodes { requestedReviewer {
      ... on User { login } ... on Team { name } ... on Bot { login } ... on Mannequin { login }
    } } }
    latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }
    reviews(last: 30) { nodes { state submittedAt body author { __typename login } } }
    comments(last: 40) { nodes { createdAt body author { __typename login } } }
    reviewThreads(last: 50) { nodes { id isResolved path line
      comments(first: 1) { totalCount nodes { createdAt body author { __typename login } } }
    } }
  } }
}
""".replace("@contexts", CONTEXTS.replace("@after", "").replace("@number", "$number"))


def parse_detail(
    pr: dict[str, Any], ignored: Mapping[str, int] | None = None, blocking: Collection[str] = ()
) -> Detail:
    """A pull request in full, from what GitHub sent about it."""
    ignored = ignored or {}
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
                id=thread.get("id") or "",
                ignored=not thread.get("isResolved") and not _unresolved(thread, ignored),
            )
        )
    remarks.sort(key=lambda remark: remark.when.timestamp() if remark.when else 0)

    summary = PullRequest.from_json(pr, ignored, blocking)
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
        checks=tuple(_checks(pr, blocking)),
        reviewers=tuple(reviewers),
        remarks=tuple(remarks),
    )


def detail(
    repo_url: str,
    number: int,
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
) -> Detail:
    """Everything about one pull request. Raises GitHubError if GitHub won't say."""
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    repo = _repo(repo_url)
    if repo is None:
        raise GitHubError("That repository isn't on GitHub.")
    data, problem = _gh(DETAIL, owner=repo[0], name=repo[1], number=number)
    pr = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")
    if not isinstance(pr, dict):
        errors = [e.get("message", "") for e in data.get("errors") or []]
        raise GitHubError("; ".join(errors) or problem or f"No pull request #{number}.")
    _rest_of_checks(repo, pr)
    return parse_detail(pr, ignored, blocking)
