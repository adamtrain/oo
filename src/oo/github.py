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


def _mine(comment: dict[str, Any]) -> bool:
    return comment.get("viewerDidAuthor") is True


def _last_said(pr: dict[str, Any]) -> datetime | None:
    """When you last said anything on a pull request: in a review thread, or under it."""
    said = [c for thread in _nodes(pr, "reviewThreads") for c in _nodes(thread, "comments")]
    yours = (_when(c.get("createdAt")) for c in (*said, *_nodes(pr, "comments")) if _mine(c))
    return max((when for when in yours if when), default=None)


def _new(of: dict[str, Any], since: datetime | None, people: bool = False) -> int:
    """How many comments are new to you, in a review thread or under a pull request.

    Those are somebody else's, made after you last said anything on the pull request, which
    was `since`, and that you haven't put a reaction on. Either is you having seen it.

    With `people`, what a program said isn't counted: under a pull request that's mostly
    reports. Where GitHub doesn't say who or what wrote a comment, it counts.
    """

    def new(comment: dict[str, Any]) -> bool:
        when = _when(comment.get("createdAt"))
        groups = comment.get("reactionGroups")
        reacted = any(
            isinstance(group, dict) and group.get("viewerHasReacted") is True
            for group in (groups if isinstance(groups, list) else [])
        )
        bot = people and _dig(comment, "author", "__typename") == "Bot"
        return not (_mine(comment) or bot or reacted or (since and when and when <= since))

    return sum(new(comment) for comment in _nodes(of, "comments"))


def _asked(pr: dict[str, Any]) -> bool | None:
    """Whether anyone's request for changes still stands. None if GitHub wasn't asked.

    It stands until they're asked to review again: GitHub leaves the last review of anyone
    with a request pending out of a pull request's latest ones. Its own `reviewDecision`
    goes on saying changes are requested until they answer.
    """
    for field in ("latestReviews", "standing"):
        if field in pr:
            return any(r.get("state") == "CHANGES_REQUESTED" for r in _nodes(pr, field))
    return None


@dataclass(frozen=True, slots=True)
class Reviews:
    """Where a pull request's reviews have got to."""

    approved: tuple[str, ...] = ()  # who has, by login, of the work as it stands
    stale: tuple[str, ...] = ()  # who approved it before work was pushed since
    changes: tuple[str, ...] = ()  # who has asked for changes, and not been asked back since
    commented: tuple[str, ...] = ()  # who has only commented
    waiting: int = 0  # how many people and teams have been asked and haven't answered
    threads: int = 0  # how many review threads aren't resolved, leaving out ignored ones
    new: int = 0  # how many comments in those you've neither answered nor reacted to
    under: int = 0  # how many under the pull request, from people, that you haven't either

    @classmethod
    def from_json(
        cls, pr: dict[str, Any], ignored: Mapping[str, int] | None = None
    ) -> Reviews | None:
        """Reviews from a pull request that came with them. None if it didn't."""
        if "latestReviews" not in pr:
            return None
        by_state: dict[str, list[str]] = {}
        since = _last_said(pr)
        threads = [t for t in _nodes(pr, "reviewThreads") if _unresolved(t, ignored or {})]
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
            threads=len(threads),
            new=sum(_new(thread, since) for thread in threads),
            under=_new(pr, since, people=True),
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
    id: str = ""  # what GitHub knows it by, which is what it takes to change anything about it
    head: str = ""  # the latest commit on its branch
    mine: bool = False  # whether you opened it

    @property
    def open(self) -> bool:
        return self.state in ("draft", "open", "approved", STALE, "changes requested")

    @property
    def failing(self) -> bool:
        """Whether checks its merge waits on have failed, with it open and out of the merge
        queue: when updating its branch would have them run again."""
        failed = self.checks is not None and self.checks.state == "failing"
        return self.open and self.queued is None and failed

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
        asked = _asked(data)
        if asked is None:
            asked = data.get("reviewDecision") == "CHANGES_REQUESTED"
        if state == "open":
            if data.get("isDraft"):
                state = "draft"
            elif asked:
                # Only while someone who asked for changes hasn't been asked to look again.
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
            id=data.get("id") or "",
            head=data.get("headRefOid") or "",
            mine=data.get("viewerDidAuthor") is True,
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
# Its latest reviews say whether a request for changes still stands: see `_asked`.
BRIEF = (
    "number state isDraft reviewDecision url standing: latestReviews(first: 30) { nodes { state } }"
)
# The last few commits come too, to tell an approval of the work as it stands from an older one.
MORE = (
    " id headRefOid viewerDidAuthor"
    " title mergeable updatedAt reviewRequests { totalCount }"
    " comments(last: 30) { totalCount nodes { createdAt viewerDidAuthor"
    " author { __typename } reactionGroups { viewerHasReacted } } }"
    " mergeQueueEntry { position mergeQueue { entries { totalCount } } }"
    " latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }"
    " recent: commits(last: 30) { nodes { commit {"
    " oid committedDate parents { totalCount } committer { name email } } } }"
    " reviewThreads(first: 100) { nodes { id isResolved comments(last: 20) { totalCount"
    " nodes { createdAt viewerDidAuthor reactionGroups { viewerHasReacted } } } } }"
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
class Remark:
    """Something said in review of a pull request: a thread on a line of code, or a reply in one."""

    kind: str  # thread or comment
    author: str
    body: str
    when: datetime | None = None
    where: str = ""  # for a thread, the file and line it's on
    resolved: bool = False
    replies: int = 0  # for a thread, how many more comments follow the first
    id: str = ""  # for a thread, what GitHub knows it by
    ignored: bool = False  # for a thread, whether you've said to ignore it as it stands
    new: int = 0  # for a thread, how many comments in it you've neither answered nor reacted to
    bot: bool = False  # whether a program said it, not a person
    follows: tuple[Remark, ...] = ()  # for a thread, what was said in reply, oldest first


@dataclass(frozen=True, slots=True)
class Detail:
    """What an environment's details want of its pull request, beyond what the list has: its
    checks by name, and what's been said in its review threads."""

    number: int
    url: str
    state: str  # open, merged or closed, as GitHub has it: a draft is open
    queued: int | None = None  # its place in the merge queue, counting from 1, if it's in one
    queue: int = 0  # how many are in that queue with it
    checks: tuple[Check, ...] = ()
    threads: tuple[Remark, ...] = ()  # oldest first

    @property
    def unresolved(self) -> tuple[Remark, ...]:
        """Its review threads that aren't resolved, leaving out the ones you've ignored."""
        return tuple(t for t in self.threads if not t.resolved and not t.ignored)


DETAIL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    number url state
    mergeQueueEntry { position mergeQueue { entries { totalCount } } }
    commits(last: 1) { nodes { commit { statusCheckRollup { @contexts } } } }
    comments(last: 30) { nodes { createdAt viewerDidAuthor } }
    reviewThreads(last: 50) { nodes { id isResolved path line
      comments(first: 30) { totalCount nodes { createdAt body author { __typename login }
        viewerDidAuthor reactionGroups { viewerHasReacted } } }
    } }
  } }
}
""".replace("@contexts", CONTEXTS.replace("@after", "").replace("@number", "$number"))


def parse_detail(
    pr: dict[str, Any], ignored: Mapping[str, int] | None = None, blocking: Collection[str] = ()
) -> Detail:
    """A pull request's checks and review threads, from what GitHub sent about it."""
    ignored = ignored or {}
    since = _last_said(pr)

    def said(kind: str, comment: dict[str, Any], **more: Any) -> Remark:
        author = comment.get("author")
        return Remark(
            kind,
            _who(author),
            comment.get("body") or "",
            _when(comment.get("createdAt")),
            bot=isinstance(author, dict) and author.get("__typename") == "Bot",
            **more,
        )

    threads = []
    for thread in _nodes(pr, "reviewThreads"):
        comments = thread.get("comments") or {}
        first, *rest = _nodes(comments) or [{}]
        line = f":{thread['line']}" if thread.get("line") else ""
        threads.append(
            said(
                "thread",
                first,
                where=f"{thread.get('path') or ''}{line}",
                resolved=bool(thread.get("isResolved")),
                replies=max((comments.get("totalCount") or 1) - 1, 0),
                id=thread.get("id") or "",
                ignored=not thread.get("isResolved") and not _unresolved(thread, ignored),
                new=_new(thread, since) if _unresolved(thread, ignored) else 0,
                follows=tuple(said("comment", reply) for reply in rest),
            )
        )
    threads.sort(key=lambda thread: thread.when.timestamp() if thread.when else 0)
    return Detail(
        number=pr.get("number", 0),
        url=pr.get("url", ""),
        state=(pr.get("state") or "").lower(),
        queued=_place(pr),
        queue=_dig(pr, "mergeQueueEntry", "mergeQueue", "entries", "totalCount") or 0,
        checks=tuple(_checks(pr, blocking)),
        threads=tuple(threads),
    )


def detail(
    repo_url: str,
    number: int,
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
) -> Detail:
    """One pull request's checks and review threads. Raises GitHubError if GitHub won't say."""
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


# The two ways GitHub has of bringing a branch up to date with its base.
MERGE, REBASE = "merge", "rebase"
# `$head` is the commit the branch is expected to be at: GitHub leaves one that's moved on alone.
UPDATE = (
    "mutation($id: ID!, $head: GitObjectID, $method: PullRequestBranchUpdateMethod!) {"
    " updatePullRequestBranch(input:"
    " {pullRequestId: $id, expectedHeadOid: $head, updateMethod: $method})"
    " { pullRequest { number } } }"
)


class UpToDate(GitHubError):
    """The branch already has all of its base, so there's nothing to update it with."""


def update_branch(id: str, head: str = "", method: str = MERGE) -> None:
    """Bring a pull request's branch up to date with its base, as its Update branch button does.

    That starts its checks again. Merging the base in leaves its approvals standing, which
    is why it's what's done unless `method` says to rebase: that rewrites its commits. With
    `head`, it's only updated if that's still its latest commit. `id` is GitHub's own for
    it. Raises UpToDate if its base has nothing new, and GitHubError if GitHub won't.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    if not id:
        raise GitHubError("GitHub hasn't said which pull request that is yet.")
    values = {"id": id, "method": REBASE.upper() if method == REBASE else MERGE.upper()}
    data, problem = _gh(UPDATE, **values, **({"head": head} if head else {}))
    if _dig(data, "data", "updatePullRequestBranch", "pullRequest") is not None:
        return
    errors = [e.get("message", "") for e in data.get("errors") or [] if isinstance(e, dict)]
    said = "; ".join(error for error in errors if error) or problem
    if "no new commits" in said.lower():
        raise UpToDate(said)
    raise GitHubError(said or "GitHub wouldn't update the branch.")
