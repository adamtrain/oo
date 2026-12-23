"""What GitHub knows about each environment's branch, asked through the gh CLI."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections.abc import Collection, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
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


# Where a repository's merge queue isn't GitHub's own, whatever runs it leaves a comment on
# each pull request with a box to tick, which is how one is put in the queue. That's told by
# the comment being a program's, and by the merge queue being named by the end of the line
# its first box is on. No more of it is gone by than that, since the rest may change.
QUEUE = re.compile(r"merge[- ]queue", re.IGNORECASE)
BOX = re.compile(r"^([ \t]*[-*+][ \t]+\[)([ xX])(\])", re.MULTILINE)


def _box(comment: dict[str, Any]) -> bool | None:
    """Whether the box that puts a pull request in the merge queue is ticked, in a comment
    that has one. None if this one hasn't."""
    body = comment.get("body")
    if not isinstance(body, str) or _dig(comment, "author", "__typename") != "Bot":
        return None
    box = BOX.search(body)
    if box is None:
        return None
    end = body.find("\n", box.end())
    if not QUEUE.search(body if end < 0 else body[:end]):
        return None
    return box[2] != " "


# The comment may also say where the pull request has got to with the queue, on a line that
# starts by naming the queue: a word or two for it, then perhaps a dash and more, like why
# it was removed. What's hidden in the comment, and where a link goes, aren't part of that.
STANDS = re.compile(r"^[^\w\n]*merge[- ]queue\b[^\w\n]*(\S[^\n]*)$", re.IGNORECASE | re.M)
HIDDEN = re.compile(r"<!--.*?-->", re.DOTALL)
LINKED = re.compile(r"\[([^\]]*)\]\([^)]*\)")
DASH = re.compile(r"\s+[\u2014\u2013-]+\s+")  # an em dash, an en dash or a hyphen
ESCAPED = re.compile(r"\\([^\w\s])")
SENTENCE = re.compile(r"(?<=[.!?])\s+")
# The words for one that's in the queue, as opposed to waiting to go in, or out of it: it's
# `failed` while the queue's own checks have failed on it, which the queue tries again or
# lets it go for. Any other word is taken for not being in it, which is the mistake that
# costs least: a pull request that's in the queue is left alone. The first two are it
# getting on as it should.
IN_QUEUE = ("queued", "testing", "failed")
STEADY = IN_QUEUE[:2]
# How long what's taken for such a word can be. Past this the line is saying something else.
WORD = 24


def _stands(comment: dict[str, Any]) -> tuple[str, str]:
    """Where the comment with the merge queue's box says the pull request has got to, like
    `queued`, and what it adds to that. Nothing for either where it doesn't say, or not in
    a way that can be read.

    What it adds is cut down to what reads in a line: its first sentence, without the
    markup, and without any part that's only there for a link, like where to see its place.
    """
    line = STANDS.search(HIDDEN.sub("", comment.get("body") or ""))
    if line is None:
        return "", ""

    def plain(text: str) -> str:
        return ESCAPED.sub(r"\1", LINKED.sub(r"\1", text)).replace("`", "").replace("*", "")

    word, *more = DASH.split(line[1], 1)
    word = plain(word).strip(" .:").lower()
    if not word or len(word) > WORD:
        return "", ""
    parts = [part.strip() for part in (more[0] if more else "").split(";")]
    note = plain("; ".join(part for part in parts if part and not LINKED.search(part)))
    return word, SENTENCE.split(note.strip(), 1)[0].rstrip(".")


# A link in that line, and what the address of a site is and nothing more.
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
SITE = re.compile(r"https://[A-Za-z0-9.-]+(?::\d+)?")


def _site(comment: dict[str, Any], number: int) -> str:
    """Where the merge queue's own site is, like `https://queue.example.com`, going by the
    comment with its box: the line that says where the pull request has got to links to
    its page there, which is told by the link ending in the pull request's number. Nothing
    where there's no such link, or it isn't to a plain https address."""
    line = STANDS.search(HIDDEN.sub("", comment.get("body") or ""))
    for link in LINK.findall(line[1]) if line and number else ():
        site = SITE.match(link)
        if site and re.fullmatch(rf"(?:/[^/?#]*)*/{number}/?", link[site.end() :]):
            return site[0]
    return ""


def _in_queue(stage: str) -> bool:
    """Whether a merge queue that isn't GitHub's has a pull request in it, going by its
    word for where that's got to."""
    return stage.split(" ")[0] in IN_QUEUE


def _queue_box(pr: dict[str, Any]) -> tuple[dict[str, Any], bool] | None:
    """The comment on a pull request with a box to tick for the merge queue, and whether
    it's ticked. None if nothing GitHub sent of what's under it has one.

    `opening` is the first few comments under it, where there are too many to send them all:
    the box is usually there from when the pull request was opened. The latest comment
    with one is the one that counts, since the queue can be asked to post its comment again.
    """
    for comment in (*reversed(_nodes(pr, "comments")), *reversed(_nodes(pr, "opening"))):
        ticked = _box(comment)
        if ticked is not None and comment.get("id"):
            return comment, ticked
    return None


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


# What's been made of the comments programs leave, by each comment's ID: when it was written
# as it was judged, and whether it wants anything of you. One rewritten since wants judging
# again.
Judged = Mapping[str, tuple[str, bool]]


def _bot(comment: dict[str, Any]) -> bool:
    """Whether a program wrote a comment. Where GitHub doesn't say who did, a person did."""
    return _dig(comment, "author", "__typename") == "Bot"


# Programs whose comments under a pull request only ever report, whatever they say, by who
# they are or by the mark each hides at the top of its comment. Theirs are never counted, nor
# handed to Claude to judge: a summary from a code reviewer whose findings are in threads, the
# merge queue saying where it's got to, coverage, who maintains the files, checks passing,
# needing approval.
REPORTERS = frozenset({"merge-queue-prod", "datadog-vantainc"})
REPORTS = (
    "<!-- greptile_summary -->",
    "<!-- merge-queue:v1 -->",
    "<!-- maintainers-comment -->",
    "<!-- pr-checks-passed -->",
    "<!-- pr-approval-live -->",
)


def _report(comment: dict[str, Any]) -> bool:
    """Whether a comment is one of those, that never wants anything of you."""
    if not _bot(comment):
        return False
    body = comment.get("body")
    marked = isinstance(body, str) and body.lstrip().startswith(REPORTS)
    return marked or _dig(comment, "author", "login") in REPORTERS


def _written(comment: dict[str, Any]) -> str:
    """When a comment was last written: rewritten, or else made. Programs often rewrite theirs."""
    return comment.get("lastEditedAt") or comment.get("createdAt") or ""


def _wants(comment: dict[str, Any], judged: Judged) -> bool | None:
    """Whether a program's comment wants anything of you. None until it's judged as it stands.

    One GitHub gave no ID for can't be judged, so it's taken to.
    """
    if not comment.get("id"):
        return True
    found = judged.get(comment["id"])
    return found[1] if found and found[0] == _written(comment) else None


def _counts(comment: dict[str, Any], judged: Judged | None, people: bool = False) -> bool:
    """Whether a comment is one to tell you about: a person's, or a program's that's been
    judged to want something of you. Until one has been, it isn't.

    With nothing `judged` at all, a program's counts unless only `people` do.
    """
    if not _bot(comment):
        return True
    if _report(comment):
        return False
    return not people if judged is None else _wants(comment, judged) is True


def _held(thread: dict[str, Any], judged: Judged | None) -> bool:
    """Whether a review thread is held back: all of it a program's, and none of it judged to
    want anything of you, so far or at all. Once anyone else says something in it, it isn't.
    """
    said = _nodes(thread, "comments")
    return judged is not None and bool(said) and not any(_counts(c, judged) for c in said)


def _fresh(comment: dict[str, Any], since: datetime | None) -> bool:
    """Whether you've yet to see a comment: it's somebody else's, made after you last said
    anything on the pull request, which was `since`, and you haven't put a reaction on it.
    Either is you having seen it. A program's goes by when it was last rewritten.
    """
    when = _when(_written(comment) if _bot(comment) else comment.get("createdAt"))
    groups = comment.get("reactionGroups")
    reacted = any(
        isinstance(group, dict) and group.get("viewerHasReacted") is True
        for group in (groups if isinstance(groups, list) else [])
    )
    return not (_mine(comment) or reacted or (since and when and when <= since))


def _new(
    of: dict[str, Any],
    since: datetime | None,
    judged: Judged | None = None,
    people: bool = False,
) -> int:
    """How many comments are new to you, in a review thread or under a pull request: the
    ones you've yet to see, that count. See `_fresh` and `_counts`."""
    return sum(
        _fresh(comment, since) and _counts(comment, judged, people)
        for comment in _nodes(of, "comments")
    )


def _unjudged(
    pr: dict[str, Any], ignored: Mapping[str, int], judged: Judged | None
) -> tuple[tuple[str, str], ...]:
    """What programs have said on an open pull request that wants judging, and hasn't been:
    each comment's ID, and when it was written.

    That's everything of theirs in its unresolved threads, which decides whether each is
    counted as one, and what's under it that you've yet to see.
    """
    if judged is None or pr.get("state") != "OPEN":
        return ()
    since = _last_said(pr)
    said = [
        comment
        for thread in _nodes(pr, "reviewThreads")
        if _unresolved(thread, ignored)
        for comment in _nodes(thread, "comments")
    ]
    # The merge queue's box is rewritten every time the pull request moves in the queue, and
    # is never something to answer, so it isn't judged.
    under = [c for c in _nodes(pr, "comments") if _box(c) is None and not _report(c)]
    said += [comment for comment in under if _fresh(comment, since)]
    due = (c for c in said if _bot(c) and _wants(c, judged) is None)
    return tuple({c["id"]: _written(c) for c in due}.items())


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
    # Whether GitHub wants more review before it'll merge, whoever has approved: another
    # approval, or a code owner's.
    short: bool = False
    threads: int = 0  # how many review threads aren't resolved, leaving out ignored ones
    new: int = 0  # how many comments in those you've neither answered nor reacted to
    under: int = 0  # how many under the pull request that you haven't either

    @classmethod
    def from_json(
        cls,
        pr: dict[str, Any],
        ignored: Mapping[str, int] | None = None,
        judged: Judged | None = None,
    ) -> Reviews | None:
        """Reviews from a pull request that came with them. None if it didn't.

        With `judged`, what a program said only counts once it's been judged to want
        something of you, and a thread that's all a program's only counts once some of it
        has. Without, a program's comments count in threads and not under the pull request.
        """
        if "latestReviews" not in pr:
            return None
        by_state: dict[str, list[str]] = {}
        since = _last_said(pr)
        threads = [
            thread
            for thread in _nodes(pr, "reviewThreads")
            if _unresolved(thread, ignored or {}) and not _held(thread, judged)
        ]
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
            short=pr.get("reviewDecision") == "REVIEW_REQUIRED",
            threads=len(threads),
            new=sum(_new(thread, since, judged) for thread in threads),
            under=_new(pr, since, judged, people=True),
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
    # Its place in a merge queue that isn't GitHub's own, where that queue could be asked:
    # see `zippy`. Nothing where it couldn't, or the pull request isn't in the line.
    place: int = 0
    # Whether that queue has it waiting to go into its line instead, which gives it no place
    # there yet and isn't being in the queue, and what holds it back, like `waiting on
    # checks`: see `zippy`.
    waiting: bool = False
    held: tuple[str, ...] = ()
    # Where that queue's own site is, while its comment links to the pull request there.
    site: str = ""
    id: str = ""  # what GitHub knows it by, which is what it takes to change anything about it
    head: str = ""  # the latest commit on its branch
    base: str = ""  # the latest commit on the branch it's to be merged into
    branch: str = ""  # its branch's name
    onto: str = ""  # the name of the branch it's to be merged into
    mine: bool = False  # whether you opened it
    automerge: bool = False  # whether GitHub is to merge it itself, once it can
    # Where the merge queue isn't GitHub's own: the comment on it that has the box to tick
    # to put it in the queue, by GitHub's ID for it, and whether the box is ticked.
    box: str = ""
    ticked: bool = False
    # And where that comment says it's got to with the queue, like `testing`, with whatever
    # it adds, like why it was removed. Nothing where the comment doesn't say.
    stage: str = ""
    note: str = ""
    # What programs have said on it that hasn't been judged yet: each comment's ID, and when
    # it was written. They're kept from you until it has.
    unjudged: tuple[tuple[str, str], ...] = ()

    @property
    def open(self) -> bool:
        return self.state in ("draft", "open", "approved", STALE, "changes requested")

    @property
    def asked(self) -> bool:
        """Whether it's been asked to merge once it can. Where it has a box to tick for the
        merge queue that's the box being ticked, whatever GitHub was told before there was
        one: GitHub isn't doing the merging there. Otherwise GitHub is to merge it itself."""
        return self.ticked if self.box else self.automerge

    @property
    def in_queue(self) -> bool:
        """Whether it's in the merge queue. GitHub's own gives it a place there. One that
        isn't GitHub's says so in its comment, whatever its box says: the queue unticks the
        box itself as it comes to merge one, and takes a while to let go of one you untick.
        Unless the queue's own site has it waiting to go in instead, which its comment calls
        queued too: it isn't in the queue until the queue has given it a place there.
        """
        if self.queued is not None:
            return True
        return bool(self.box) and not self.waiting and _in_queue(self.stage)

    @property
    def dropped(self) -> str:
        """Why a merge queue that isn't GitHub's let go of it, where its comment says: what
        it adds once the box is unticked and it's out, unless all it says is that it isn't
        queued."""
        out = self.box and not self.ticked and not self.in_queue
        return self.note if out and self.stage and not self.stage.startswith("not") else ""

    @property
    def troubled(self) -> bool:
        """Whether it's in a merge queue that isn't GitHub's and not getting on as it
        should, going by the queue's word for it: its checks there have failed, say."""
        return self.queued is None and self.in_queue and self.stage.split(" ")[0] not in STEADY

    @property
    def merging(self) -> bool:
        """Whether its merge is out of your hands: it's open, and in the merge queue or
        asked to merge once it can."""
        return self.open and (self.asked or self.in_queue)

    @property
    def failing(self) -> bool:
        """Whether checks its merge waits on have failed, with it open and out of the merge
        queue: when updating its branch would have them run again."""
        failed = self.checks is not None and self.checks.state == "failing"
        return self.open and not self.in_queue and failed

    @property
    def ready(self) -> bool:
        """Whether it's approved, passing and clear to merge.

        Unresolved review threads don't come into it: GitHub merges with them open.
        """
        return (
            self.state == "approved"
            and not self.in_queue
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
        judged: Judged | None = None,
    ) -> PullRequest:
        state = (data.get("state") or "").lower()
        reviews = Reviews.from_json(data, ignored, judged)
        box = _queue_box(data)
        stage, note = _stands(box[0]) if box else ("", "")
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
            base=_dig(data, "baseRef", "target", "oid") or "",
            branch=data.get("headRefName") or "",
            onto=data.get("baseRefName") or "",
            mine=data.get("viewerDidAuthor") is True,
            automerge=isinstance(data.get("autoMergeRequest"), dict),
            box=box[0]["id"] if box else "",
            ticked=bool(box and box[1]),
            stage=stage,
            note=note,
            site=_site(box[0], data.get("number", 0)) if box else "",
            unjudged=_unjudged(data, ignored or {}, judged),
        )


@dataclass(frozen=True, slots=True)
class BranchStatus:
    pr: PullRequest | None = None
    pushed: bool | None = None  # is the environment's latest commit on GitHub? None if unknown
    queue: int | None = None  # how many are in its repository's merge queue. None if it has none
    # The pull requests stacked with its own, its own among them, bottom first: each is to be
    # merged into the branch of one above it in the list. Nothing where it's on its own.
    stack: tuple[PullRequest, ...] = ()
    # How far each of those is set in: past the first of a fork, one more than where it forked.
    indents: tuple[int, ...] = ()

    def below(self, pull: PullRequest) -> tuple[PullRequest, ...]:
        """What `pull` is stacked on in its stack, nearest first: the one whose branch it's to
        be merged into, then the one that one is to be merged into, and so on down."""
        by_branch: dict[str, PullRequest] = {}
        for each in sorted(self.stack, key=lambda p: (p.open, p.number)):
            if each.branch:
                by_branch[each.branch] = each  # an open one over a merged one on the same branch
        found: list[PullRequest] = []
        seen = {pull.number}
        while (under := by_branch.get(pull.onto)) is not None and under.number not in seen:
            found.append(under)
            seen.add(under.number)
            pull = under
        return tuple(found)

    def holding(self, pull: PullRequest) -> tuple[PullRequest, ...]:
        """What below `pull` in its stack keeps it from being ready to merge, nearest first:
        any that's open and neither ready itself nor in the merge queue. Whatever's on top
        can't merge before what it's stacked on, so it isn't ready until all of that is."""
        return tuple(p for p in self.below(pull) if p.open and not p.ready and not p.in_queue)

    def ready(self, pull: PullRequest) -> bool:
        """Whether `pull` is ready to merge, and so is all it's stacked on: see `holding`."""
        return pull.ready and not self.holding(pull)


def repo_of(url: str) -> tuple[str, str] | None:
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
    "number state isDraft reviewDecision url headRefName baseRefName"
    " standing: latestReviews(first: 30) { nodes { state } }"
)
# The last few commits come too, to tell an approval of the work as it stands from an older one.
MORE = (
    " id headRefOid baseRef { target { oid } } viewerDidAuthor"
    " title mergeable updatedAt reviewRequests { totalCount }"
    " comments(last: 30) { totalCount nodes { id body createdAt lastEditedAt viewerDidAuthor"
    " author { __typename login } reactionGroups { viewerHasReacted } } }"
    " opening: comments(first: 5) { nodes { id body author { __typename } } }"
    " mergeQueueEntry { position mergeQueue { entries { totalCount } } }"
    " autoMergeRequest { enabledAt }"
    " latestReviews(first: 30) { nodes { state submittedAt author { login } commit { oid } } }"
    " recent: commits(last: 30) { nodes { commit {"
    " oid committedDate parents { totalCount } committer { name email } } } }"
    " reviewThreads(first: 100) { nodes { id isResolved comments(last: 20) { totalCount"
    " nodes { id createdAt lastEditedAt viewerDidAuthor author { __typename }"
    " reactionGroups { viewerHasReacted } } } } }"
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


# How many rounds of asking oo goes to for the pull requests stacked with one: each finds
# those one further up and down.
TALLEST = 10
# The pull requests stacked on a branch, the oldest first. A closed one isn't in the stack.
ON = (
    "pullRequests(baseRefName: %s, first: 20, states: [OPEN, MERGED],"
    " orderBy: {field: CREATED_AT, direction: ASC}) { nodes { " + BRIEF + " } }"
)
UNDER = (
    "pullRequests(headRefName: %s, first: 1,"
    " orderBy: {field: CREATED_AT, direction: DESC}) { nodes { " + BRIEF + " } }"
)


# What each round asks for is called: the ones under or on a branch, and one by its number.
ROUND, ONE = re.compile(r"[du]\d+"), re.compile(r"n\d+")


def _numbered(repo: tuple[str, str], address: str) -> int | None:
    """The number of the pull request at `address`, if it's one in `repo`."""
    match = PULL_URL.search(address)
    return int(match[3]) if match and (match[1], match[2]) == repo else None


def _gather(
    repo: tuple[str, str],
    found: dict[int, dict[str, Any]],
    fresh: list[dict[str, Any]],
    main: str,
    stacked: Mapping[str, str],
) -> None:
    """Add to `found`, by number, the pull requests stacked with those in it: ones to be
    merged into their branches, and the ones theirs are to be merged into, as far as
    that goes. `fresh` is ones already found stacked on their branches. `stacked` is
    what's been seen stacked on what before, by address, which finds one that's merged
    after GitHub has had the one stacked on it merge into `main` instead.
    """
    asked_on = {pr.get("headRefName") for pr in found.values()}
    asked_under: set[str] = set()
    asked: set[int] = set(found)
    for _ in range(TALLEST):
        for pr in fresh:
            if isinstance(n := pr.get("number"), int) and pr.get("state") != "CLOSED":
                found.setdefault(n, pr)
        heads = {pr.get("headRefName") for pr in found.values()}
        known = {pr.get("url") for pr in found.values()}
        under = {
            base
            for pr in found.values()
            if (base := pr.get("baseRefName")) and base != main and base not in heads
        } - asked_under
        on = {head for pr in found.values() if (head := pr.get("headRefName"))} - asked_on
        # The ones seen stacked with these before, whether on them or under them.
        seen = {
            n
            for upper, lower in stacked.items()
            for address in (upper, lower)
            if (upper in known or lower in known) and address not in known
            if (n := _numbered(repo, address)) is not None
        } - asked
        if not (under or on or seen):
            return
        asked_under |= under
        asked_on |= on
        asked |= seen
        params, fields, values = ["$owner: String!", "$name: String!"], [], {}
        for k, branch in enumerate(sorted(under)):
            params.append(f"$d{k}: String!")
            values[f"d{k}"] = branch
            fields.append(f"d{k}: {UNDER % f'$d{k}'}")
        for k, branch in enumerate(sorted(on)):
            params.append(f"$u{k}: String!")
            values[f"u{k}"] = branch
            fields.append(f"u{k}: {ON % f'$u{k}'}")
        fields += [f"n{n}: pullRequest(number: {n}) {{ {BRIEF} }}" for n in sorted(seen)]
        query = "query(%s) { repository(owner: $owner, name: $name) { %s } }"
        repository = _repository(query % (", ".join(params), " ".join(fields)), repo, **values)
        fresh = [
            *(pr for key in repository if ROUND.fullmatch(key) for pr in _nodes(repository, key)),
            *(pr for key, pr in repository.items() if ONE.fullmatch(key) and isinstance(pr, dict)),
        ]


def _stacks(
    pulls: Mapping[int, PullRequest], stacked: Mapping[str, str]
) -> dict[int, tuple[tuple[PullRequest, ...], tuple[int, ...]]]:
    """The stack each of `pulls` is in, by number, with how far each in it is set in. One
    on its own is left out.

    Each is stacked on the one whose branch it's to be merged into, or failing that the one
    it's been seen stacked on before, in `stacked`. They go bottom first, and where two are
    stacked on the same one, the newer comes straight after it, set in further, and the
    older follows once that's done with. A stack with nothing in it open is left out too.
    """
    return _ordered(pulls, _under(pulls, stacked))


def _under(pulls: Mapping[int, PullRequest], stacked: Mapping[str, str]) -> dict[int, PullRequest]:
    """What each of `pulls` is stacked on, by number, as `_stacks` has it."""
    by_branch: dict[str, PullRequest] = {}
    for pull in sorted(pulls.values(), key=lambda p: (p.open, p.number)):
        if pull.branch:
            by_branch[pull.branch] = pull  # an open one over a merged one on the same branch
    by_url = {pull.url: pull for pull in pulls.values() if pull.url}
    under: dict[int, PullRequest] = {}
    for pull in pulls.values():
        below = by_branch.get(pull.onto) or by_url.get(stacked.get(pull.url, ""))
        if below is not None and below.number != pull.number:
            under[pull.number] = below
    return under


def _ordered(
    pulls: Mapping[int, PullRequest], under: Mapping[int, PullRequest]
) -> dict[int, tuple[tuple[PullRequest, ...], tuple[int, ...]]]:
    """The stack each of `pulls` is in, as `_stacks` has it, going by what's `under` each."""
    on: dict[int, list[PullRequest]] = {}
    for n, below in under.items():
        on.setdefault(below.number, []).append(pulls[n])
    stacks: dict[int, tuple[tuple[PullRequest, ...], tuple[int, ...]]] = {}
    for pull in sorted(pulls.values(), key=lambda p: p.number):
        if pull.number in stacks:
            continue
        bottom, seen = pull, {pull.number}
        while (below := under.get(bottom.number)) is not None and below.number not in seen:
            bottom = below
            seen.add(below.number)
        order: list[tuple[PullRequest, int]] = []
        _climb(bottom, 0, on, order)
        # Once it's all merged it's done with, and each is on its own again.
        if len(order) > 1 and any(p.open for p, _ in order):
            stack = (tuple(p for p, _ in order), tuple(i for _, i in order))
            for p, _ in order:
                stacks[p.number] = stack
    return stacks


def without_merged(
    statuses: Mapping[str, BranchStatus], stacked: Mapping[str, str]
) -> dict[str, BranchStatus]:
    """`statuses` as if no pull request in a stack had ever been there once it's merged:
    for showing, and no more than that, since GitHub still has them in the stack.

    What's left of a stack is one still, or more than one where it forked at one that's
    merged. One left on its own is in no stack at all, and nor is an environment's own
    that's merged: that's still its pull request. `stacked` is as `lookup` has it.

    No open one is lost by it. If any would be in no stack of an environment's, what's left
    is kept together, with each set in as far as it was. If no environment is on any of
    what's left, that's with the merged one of an environment that's on the stack.
    """

    def key(status: BranchStatus) -> tuple[tuple[str, int], ...]:
        return tuple((pull.url, pull.number) for pull in status.stack)

    own: dict[tuple[tuple[str, int], ...], set[int]] = {}
    for status in statuses.values():
        if status.stack and status.pr is not None:
            own.setdefault(key(status), set()).add(status.pr.number)
    left: dict[tuple[tuple[str, int], ...], dict[int, Any]] = {}
    shown = {}
    for id, status in statuses.items():
        if status.stack and status.pr is not None:
            if (which := key(status)) not in left:
                left[which] = _left(status.stack, status.indents, own[which], stacked)
            stack, indents = left[which].get(status.pr.number, ((), ()))
            status = replace(status, stack=stack, indents=indents)
        shown[id] = status
    return shown


def _left(
    stack: tuple[PullRequest, ...],
    indents: tuple[int, ...],
    own: set[int],
    stacked: Mapping[str, str],
) -> dict[int, tuple[tuple[PullRequest, ...], tuple[int, ...]]]:
    """The stacks `stack` comes to without its merged ones, by the number of each in them.
    `own` is the numbers of the ones that are environments' own: see `without_merged`."""
    pulls = {pull.number: pull for pull in stack}
    under = _under(pulls, stacked)

    def down(n: int) -> list[int]:
        """What's under one, nearest first, all the way down."""
        found: list[int] = []
        while (below := under.get(n)) is not None and below.number not in (*found, n):
            found.append(n := below.number)
        return found

    def only(kept: set[int]) -> dict[int, tuple[tuple[PullRequest, ...], tuple[int, ...]]]:
        """The stacks of the `kept` ones, each on the nearest under it that's kept too."""
        nearest = {n: next((b for b in down(n) if b in kept), None) for n in kept}
        return _ordered(
            {n: pulls[n] for n in kept},
            {n: pulls[below] for n, below in nearest.items() if below is not None},
        )

    kept = {n for n, pull in pulls.items() if pull.state != "merged"}
    found = only(kept)
    reached = own & kept
    reached |= {pull.number for n in reached for pull in found.get(n, ((), ()))[0]}
    if kept <= reached:
        return found
    if not own & kept:
        kept |= own & pulls.keys()
    left = [
        (pull, indent) for pull, indent in zip(stack, indents, strict=True) if pull.number in kept
    ]
    least = min(indent for _, indent in left)
    whole = (tuple(pull for pull, _ in left), tuple(indent - least for _, indent in left))
    return dict.fromkeys(kept, whole)


def _climb(
    at: PullRequest,
    indent: int,
    on: Mapping[int, list[PullRequest]],
    order: list[tuple[PullRequest, int]],
) -> None:
    """Add `at` to `order`, set in `indent` far, and then what's stacked on it, by `on`:
    the newer of a fork first and set in further, then the oldest, as far in as `at`."""
    if any(pull.number == at.number for pull, _ in order):
        return
    order.append((at, indent))
    above = sorted(on.get(at.number, []), key=lambda pull: pull.number)
    for later in reversed(above[1:]):
        _climb(later, indent + 1, on, order)
    if above:
        _climb(above[0], indent, on, order)


def _ask(
    repo: tuple[str, str],
    envs: list[Env],
    more: bool,
    ignored: Mapping[str, int],
    blocking: Collection[str],
    judged: Judged | None = None,
    stacked: Mapping[str, str] | None = None,
) -> dict[str, BranchStatus]:
    """One GraphQL query per repository, covering every environment in it.

    With `more`, a second follows for the pull requests the first one found. With
    `stacked`, more follow for the pull requests stacked with them: see `_gather`.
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
        if stacked is not None:
            fields.append(f"u{i}: {ON % f'$b{i}'}")
        if SHA.fullmatch(env.commit):
            params.append(f"$c{i}: GitObjectID!")
            values[f"c{i}"] = env.commit
            fields.append(f"c{i}: object(oid: $c{i}) {{ oid }}")
    if more:
        fields.append("queue: mergeQueue { entries { totalCount } }")
    if stacked is not None:
        fields.append("defaultBranchRef { name }")
    query = "query(%s) { repository(owner: $owner, name: $name) { %s } }"
    repository = _repository(query % (", ".join(params), " ".join(fields)), repo, **values)

    # Each environment's pull request by number, and every one found by its number.
    mine: dict[int, int] = {}
    found: dict[int, dict[str, Any]] = {}
    for i in range(len(envs)):
        nodes = (repository.get(f"p{i}") or {}).get("nodes") or []
        if nodes and isinstance(nodes[0], dict) and isinstance(n := nodes[0].get("number"), int):
            mine[i] = n
            found[n] = nodes[0]
    if stacked is not None:
        main = _dig(repository, "defaultBranchRef", "name") or "main"
        ups = [pr for i in range(len(envs)) for pr in _nodes(repository, f"u{i}")]
        _gather(repo, found, ups, main, stacked)
    if more and found:
        fields = [
            f"q{n}: pullRequest(number: {n}) {{ {BRIEF}{MORE.replace('@number', str(n))} }}"
            for n in sorted(found)
        ]
        full = _repository(query % (", ".join(params[:2]), " ".join(fields)), repo)
        for n in found:
            if isinstance(pr := full.get(f"q{n}"), dict):
                found[n] = pr
                _rest_of_checks(repo, pr)
    pulls = {n: PullRequest.from_json(pr, ignored, blocking, judged) for n, pr in found.items()}
    stacks = _stacks(pulls, stacked) if stacked is not None else {}

    statuses = {}
    queue = _dig(repository, "queue", "entries", "totalCount")
    for i, env in enumerate(envs):
        pushed = repository[f"c{i}"] is not None if f"c{i}" in repository else None
        stack, indents = stacks.get(mine[i], ((), ())) if i in mine else ((), ())
        statuses[env.id] = BranchStatus(
            pr=pulls[mine[i]] if i in mine else None,
            pushed=pushed,
            queue=queue if isinstance(queue, int) else None,
            stack=stack,
            indents=indents,
        )
    return statuses


def lookup(
    envs: list[Env],
    more: bool = False,
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
    judged: Judged | None = None,
    stacked: Mapping[str, str] | None = None,
) -> dict[str, BranchStatus]:
    """Each environment's pull request and push status, keyed by environment ID.

    Environments on main are left out: it has no pull request of its own to show. With
    `more`, each pull request comes with how its checks and reviews stand. Review threads
    in `ignored` aren't counted, until more is said in them. Only the checks its merge
    waits on are: the required ones, and any named in `blocking`. With `judged`, what
    programs have said only counts once it's been judged to want something of you, and
    each pull request comes with what of theirs hasn't been judged yet. With `stacked`,
    each comes with the pull requests stacked with it: `stacked` is what's been seen
    stacked on what before, each by its address, which keeps a merged one in its stack.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    by_repo: dict[tuple[str, str], list[Env]] = {}
    for env in envs:
        if env.branch and env.branch != "main" and (repo := repo_of(env.repo_url)):
            by_repo.setdefault(repo, []).append(env)
    statuses: dict[str, BranchStatus] = {}
    with ThreadPoolExecutor() as pool:
        ask = lambda repo: _ask(  # noqa: E731
            repo, by_repo[repo], more, ignored or {}, blocking, judged, stacked
        )
        asked = pool.map(ask, by_repo)
        for found in asked:
            statuses.update(found)
    return statuses


def links(statuses: Iterable[BranchStatus]) -> dict[str, str]:
    """What each pull request in a stack among `statuses` is stacked on, by address: the one
    whose branch it's to be merged into."""
    found = {}
    for status in statuses:
        by_branch = {pull.branch: pull for pull in status.stack if pull.branch}
        for pull in status.stack:
            below = by_branch.get(pull.onto)
            if below is not None and below.url and pull.url and below is not pull:
                found[pull.url] = below.url
    return found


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
    # For a thread that's all a program's: whether none of it has been judged to want
    # anything of you, which sets it aside, or it's still to be judged, which keeps it back.
    aside: bool = False
    pending: bool = False
    # For a thread, what programs said in it: each comment's ID, and when it was written.
    bots: tuple[tuple[str, str], ...] = ()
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
    # Whether a merge queue that isn't GitHub's has it, going by the queue's comment on it.
    taken: bool = False
    checks: tuple[Check, ...] = ()
    threads: tuple[Remark, ...] = ()  # oldest first
    # What programs have said on it that hasn't been judged yet, as a pull request has it.
    unjudged: tuple[tuple[str, str], ...] = ()

    @property
    def unresolved(self) -> tuple[Remark, ...]:
        """Its review threads that aren't resolved, leaving out the ones you've ignored, and
        the ones that are all a program's with nothing in them judged to want you."""
        return tuple(
            thread
            for thread in self.threads
            if not (thread.resolved or thread.ignored or thread.aside or thread.pending)
        )

    @property
    def failed(self) -> tuple[Check, ...]:
        """Its checks that have failed, unless it's in the merge queue, where they aren't
        yours to fix."""
        if self.in_queue:
            return ()
        return tuple(check for check in self.checks if check.state == "failed")

    @property
    def in_queue(self) -> bool:
        """Whether it's in the merge queue, GitHub's own or another."""
        return self.queued is not None or self.taken


DETAIL = """
query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { pullRequest(number: $number) {
    number url state
    mergeQueueEntry { position mergeQueue { entries { totalCount } } }
    commits(last: 1) { nodes { commit { statusCheckRollup { @contexts } } } }
    comments(last: 30) { nodes { id body createdAt lastEditedAt viewerDidAuthor
      author { __typename login } reactionGroups { viewerHasReacted } } }
    reviewThreads(last: 50) { nodes { id isResolved path line
      comments(first: 30) { totalCount nodes { id createdAt lastEditedAt body
        author { __typename login } viewerDidAuthor reactionGroups { viewerHasReacted } } }
    } }
  } }
}
""".replace("@contexts", CONTEXTS.replace("@after", "").replace("@number", "$number"))


def parse_detail(
    pr: dict[str, Any],
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
    judged: Judged | None = None,
) -> Detail:
    """A pull request's checks and review threads, from what GitHub sent about it.

    `judged` is as `lookup` has it.
    """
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
        open_ = _unresolved(thread, ignored)
        theirs = [c for c in _nodes(comments) if _bot(c) and c.get("id")]
        held = open_ and _held(thread, judged)
        waiting = held and any(_wants(c, judged or {}) is None for c in theirs)
        threads.append(
            said(
                "thread",
                first,
                where=f"{thread.get('path') or ''}{line}",
                resolved=bool(thread.get("isResolved")),
                replies=max((comments.get("totalCount") or 1) - 1, 0),
                id=thread.get("id") or "",
                ignored=not thread.get("isResolved") and not _unresolved(thread, ignored),
                new=_new(thread, since, judged) if open_ and not held else 0,
                aside=held and not waiting,
                pending=waiting,
                bots=tuple((c["id"], _written(c)) for c in theirs),
                follows=tuple(said("comment", reply) for reply in rest),
            )
        )
    threads.sort(key=lambda thread: thread.when.timestamp() if thread.when else 0)
    box = _queue_box(pr)
    return Detail(
        number=pr.get("number", 0),
        url=pr.get("url", ""),
        state=(pr.get("state") or "").lower(),
        queued=_place(pr),
        queue=_dig(pr, "mergeQueueEntry", "mergeQueue", "entries", "totalCount") or 0,
        taken=bool(box and _in_queue(_stands(box[0])[0])),
        checks=tuple(_checks(pr, blocking)),
        threads=tuple(threads),
        unjudged=_unjudged(pr, ignored, judged),
    )


def detail(
    repo_url: str,
    number: int,
    ignored: Mapping[str, int] | None = None,
    blocking: Collection[str] = (),
    judged: Judged | None = None,
) -> Detail:
    """One pull request's checks and review threads. Raises GitHubError if GitHub won't say."""
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    repo = repo_of(repo_url)
    if repo is None:
        raise GitHubError("That repository isn't on GitHub.")
    data, problem = _gh(DETAIL, owner=repo[0], name=repo[1], number=number)
    pr = ((data.get("data") or {}).get("repository") or {}).get("pullRequest")
    if not isinstance(pr, dict):
        errors = [e.get("message", "") for e in data.get("errors") or []]
        raise GitHubError("; ".join(errors) or problem or f"No pull request #{number}.")
    _rest_of_checks(repo, pr)
    return parse_detail(pr, ignored, blocking, judged)


@dataclass(frozen=True, slots=True)
class Said:
    """What a program said on a pull request, for judging whether it wants anything of you."""

    id: str
    author: str
    body: str
    where: str = ""  # the file it's about, if it's in a review thread


# How many things GitHub is asked about by ID at once: it takes no more.
AT_ONCE = 100
SAID = (
    "{ nodes(ids: @ids) { __typename ... on PullRequestReviewComment"
    " { id body path author { login } } ... on IssueComment { id body author { login } } } }"
)
# A thread's comments and a pull request's own are each asked which pull request they're on.
OVER = (
    "{ nodes(ids: @ids) { __typename"
    " ... on PullRequestReviewThread { isResolved pullRequest { state } }"
    " ... on PullRequestReviewComment { pullRequest { state } }"
    " ... on IssueComment { pullRequest { state } } } }"
)


def _by_id(query: str, ids: Collection[str]) -> list[tuple[str, dict[str, Any] | None, bool]]:
    """Ask GitHub about things by their IDs: each with what it said of it, and whether it
    said there's no such thing any more. Raises GitHubError if it won't answer.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    asked = sorted(ids)
    found: list[tuple[str, dict[str, Any] | None, bool]] = []
    for start in range(0, len(asked), AT_ONCE):
        some = asked[start : start + AT_ONCE]
        data, problem = _gh(query.replace("@ids", json.dumps(some)))
        nodes = _dig(data, "data", "nodes")
        if not isinstance(nodes, list) or len(nodes) != len(some):
            errors = [e.get("message", "") for e in data.get("errors") or [] if isinstance(e, dict)]
            raise GitHubError("; ".join(errors) or problem or "GitHub didn't answer.")
        missing = {
            e["path"][1]
            for e in data.get("errors") or []
            if isinstance(e, dict)
            and e.get("type") == "NOT_FOUND"
            and isinstance(e.get("path"), list)
            and len(e["path"]) == 2
            and e["path"][0] == "nodes"
        }
        for i, (id, node) in enumerate(zip(some, nodes, strict=True)):
            found.append((id, node if isinstance(node, dict) else None, i in missing))
    return found


def said(ids: Collection[str]) -> list[Said]:
    """What was written in the comments with these IDs, leaving out any that are gone."""
    return [
        Said(id, _who(node.get("author")), node.get("body") or "", node.get("path") or "")
        for id, node, _ in _by_id(SAID, ids)
        if node is not None
    ]


def over(ids: Collection[str]) -> set[str]:
    """Which of these review threads and comments, by ID, are done with: the thread is
    resolved, the pull request it's on is merged or closed, or it's not there any more.

    Only what GitHub says outright is taken for it: one it won't tell of isn't done with.
    """
    done = set()
    for id, node, gone in _by_id(OVER, ids):
        state = _dig(node, "pullRequest", "state")
        if gone or (node is not None and (node.get("isResolved") is True or state != "OPEN")):
            done.add(id)
    return done


PULL_URL = re.compile(r"github\.com[/:]([^/]+)/([^/]+?)(?:\.git)?/?(?:/pull/|#)(\d+)/?$")


def closed(addresses: Collection[str]) -> set[str]:
    """Which of these pull requests, by where they are on GitHub, are merged, closed or gone.

    One whose address makes no sense, or that GitHub won't tell of, is left out.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    by_repo: dict[tuple[str, str], dict[int, str]] = {}
    for address in addresses:
        if match := PULL_URL.search(address):
            by_repo.setdefault((match[1], match[2]), {})[int(match[3])] = address
    done = set()
    query = (
        "query($owner: String!, $name: String!) { repository(owner: $owner, name: $name) { %s } }"
    )
    for repo, pulls in by_repo.items():
        fields = " ".join(f"q{n}: pullRequest(number: {n}) {{ state }}" for n in pulls)
        data, _ = _gh(query % fields, owner=repo[0], name=repo[1])
        repository = _dig(data, "data", "repository")
        if not isinstance(repository, dict):
            continue
        gone = {
            e["path"][-1]
            for e in data.get("errors") or []
            if isinstance(e, dict) and e.get("type") == "NOT_FOUND" and e.get("path")
        }
        for n, address in pulls.items():
            state = _dig(repository, f"q{n}", "state")
            if (state is not None and state != "OPEN") or f"q{n}" in gone:
                done.add(address)
    return done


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


# Which way the repository a pull request is in merges them, as far as you're concerned:
# the way you last did there, or its own usual one.
METHOD = (
    "query($id: ID!) { node(id: $id) { ... on PullRequest {"
    " repository { viewerDefaultMergeMethod } } } }"
)
AUTO_ON = (
    "mutation($id: ID!, $method: PullRequestMergeMethod) {"
    " enablePullRequestAutoMerge(input: {pullRequestId: $id, mergeMethod: $method})"
    " { pullRequest { number } } }"
)
AUTO_OFF = (
    "mutation($id: ID!) { disablePullRequestAutoMerge(input: {pullRequestId: $id})"
    " { pullRequest { number } } }"
)
DEQUEUE = "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { clientMutationId } }"


class Clean(GitHubError):
    """The pull request can be merged as it stands, so there's nothing for GitHub to wait for."""


def _change(query: str, done: str, wouldnt: str, **values: str) -> None:
    """Have GitHub change something about a pull request, as `query` says to.

    `done` is what it sends back once it has. Raises GitHubError with what it said if it
    wouldn't, or `wouldnt` if it said nothing.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    if not values.get("id"):
        raise GitHubError("GitHub hasn't said which pull request that is yet.")
    data, problem = _gh(query, **values)
    if isinstance(_dig(data, "data", done), dict):
        return
    errors = [e.get("message", "") for e in data.get("errors") or [] if isinstance(e, dict)]
    raise GitHubError("; ".join(error for error in errors if error) or problem or wouldnt)


def auto_merge(id: str, on: bool = True) -> None:
    """Have GitHub merge a pull request itself once everything its merge waits on is done,
    as its Enable auto-merge button does, or with `on` false, stop it doing that.

    Where the repository has a merge queue, that's joining it as soon as it can: at once,
    if it already can. It's merged the way you last merged there, or the way the repository
    usually does. `id` is GitHub's own for it. Raises Clean if there's nothing left for it
    to wait for and no queue to join, and GitHubError if GitHub won't.
    """
    if not on:
        wouldnt = "GitHub wouldn't turn auto-merge off."
        return _change(AUTO_OFF, "disablePullRequestAutoMerge", wouldnt, id=id)
    method = ""
    if id and shutil.which("gh"):
        data, _ = _gh(METHOD, id=id)
        method = _dig(data, "data", "node", "repository", "viewerDefaultMergeMethod") or ""
    try:
        _change(
            AUTO_ON,
            "enablePullRequestAutoMerge",
            "GitHub wouldn't turn auto-merge on.",
            id=id,
            **({"method": method} if method else {}),
        )
    except NoGh:
        raise
    except GitHubError as e:
        if "clean status" in str(e).lower():
            raise Clean(str(e)) from e
        raise


# Everything under a pull request that could have the merge queue's box in it, from both ends.
BOXES = (
    "query($id: ID!) { node(id: $id) { ... on PullRequest {"
    " opening: comments(first: 50) { nodes { id body author { __typename } } }"
    " comments(last: 50) { nodes { id body author { __typename } } } } } }"
)
TICK = (
    "mutation($id: ID!, $body: String!) { updateIssueComment(input: {id: $id, body: $body})"
    " { issueComment { id } } }"
)


class NoBox(GitHubError):
    """Nothing under the pull request has a box to tick for the merge queue."""


def tick(id: str, on: bool = True) -> str:
    """Tick the box that puts a pull request in a merge queue GitHub doesn't run, as you
    would on its page, or with `on` false, untick it, which takes it out or stops it going in.

    The comment is read afresh first, and sent back with only the box's mark changed: what
    runs the queue rewrites the rest as the pull request moves. The other boxes in it are
    left as they are. Nothing is sent if the box is already as it's wanted.

    `id` is GitHub's own for the pull request. Gives the ID of the comment the box is in.
    Raises NoBox if nothing under it has one, and GitHubError if GitHub won't.
    """
    if not shutil.which("gh"):
        raise NoGh("gh isn't installed.")
    if not id:
        raise GitHubError("GitHub hasn't said which pull request that is yet.")
    data, problem = _gh(BOXES, id=id)
    pr = _dig(data, "data", "node")
    if not isinstance(pr, dict):
        errors = [e.get("message", "") for e in data.get("errors") or [] if isinstance(e, dict)]
        raise GitHubError("; ".join(e for e in errors if e) or problem or "GitHub didn't answer.")
    found = _queue_box(pr)
    if found is None:
        raise NoBox("Nothing under it has a box to tick for the merge queue.")
    comment, ticked = found
    if ticked != on:
        body = BOX.sub(lambda box: f"{box[1]}{'x' if on else ' '}{box[3]}", comment["body"], 1)
        wouldnt = f"GitHub wouldn't {'tick' if on else 'untick'} the merge queue's box."
        _change(TICK, "updateIssueComment", wouldnt, id=comment["id"], body=body)
    return comment["id"]


def dequeue(id: str) -> None:
    """Take a pull request out of the merge queue. `id` is GitHub's own for it. Raises
    GitHubError if GitHub won't."""
    _change(DEQUEUE, "dequeuePullRequest", "GitHub wouldn't take it out of the queue.", id=id)
